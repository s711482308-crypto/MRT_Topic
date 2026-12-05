"""Apply and execute packaged validation and threat-policy settings."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from server.app import create_app
from server.core.config import Settings
from server.nodes import (
    AnalysisResult,
    FrameAnalysis,
    FrameInput,
    NodeConfig,
    WorkflowNode,
)


class SceneConfig(NodeConfig):
    weapon: bool = False
    violence: bool = False


class SceneNode(WorkflowNode):
    kind = "config_test_scene"
    config_type = SceneConfig
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def execute(self, inputs):
        frame = inputs["frame"]
        person = dict(id=1, violence=self.config.violence, holder=False, marked=False)
        objects = [dict(label="knife", holder_id=None)] if self.config.weapon else []
        return {"analysis": FrameAnalysis(frame, AnalysisResult([person], objects, "unknown", frame.timestamp,
                                                                 weapon_detected=self.config.weapon))}


class PackagedNodeConfigTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.path = self.root / "assets" / "backend" / "pipeline.json"
        self.path.parent.mkdir(parents=True)
        self.configuration = {
            "input": {"queue_capacity": 3}, "defaults": {"confidence": .35, "device": "cpu"},
            "node_providers": [f"{__name__}:SceneNode", "nodes.threat_events.node:ThreatEventsNode",
                               "nodes.object_detection.node:ObjectDetectionNode",
                               "nodes.yolo_detection.model_node:YoloModelNode"],
            "workflow": {"nodes": [
                {"id": "scene", "kind": SceneNode.kind,
                 "connections": {"frame": {"node_id": None, "port": "frame"}}},
                {"id": "policy", "kind": "threat_events",
                 "connections": {"analysis": {"node_id": "scene", "port": "analysis"}}}],
                "outputs": {"analysis": {"node_id": "policy", "port": "analysis"}}}}
        self.path.write_text(json.dumps(self.configuration), encoding="utf-8")
        self.app = create_app(Settings(root=self.root))
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temporary.cleanup()

    def test_invalid_alert_levels_are_rejected_before_policy_construction_or_publication(self):
        current = self.client.get("/api/pipeline").json()
        before, manager = self.path.read_bytes(), self.app.state.service.components
        invalid_values = (
            {"none": "normal", "single": "alert"},
            {"none": "normal", "single": "alert", "combined": "extreme", "other": "unknown"},
            {"none": "normal", "single": "", "combined": "extreme"},
            {"none": "normal", "single": 1, "combined": "extreme"},
        )
        with patch("nodes.threat_events.signals.SignalAlertPolicy.__init__",
                   side_effect=AssertionError("Policy must not be constructed during validation")) as constructor:
            for levels in invalid_values:
                with self.subTest(levels=levels):
                    invalid = deepcopy(self.configuration)
                    invalid["workflow"]["nodes"][1]["config"] = {"levels": levels}
                    response = self.client.put("/api/pipeline", json=dict(configuration=invalid,
                                                                          revision=current["revision"]))
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertEqual(response.json()["detail"]["code"], "pipeline_configuration_invalid")
                    self.assertIn("levels", response.json()["detail"]["detail"])
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertIs(self.app.state.service.components, manager)
            constructor.assert_not_called()

    def test_custom_nonempty_alert_names_apply_and_execute_with_the_same_policy(self):
        revision = self.client.get("/api/pipeline").json()["revision"]
        for weapon, violence, expected in ((False, False, "clear"), (True, False, "watch"), (True, True, "urgent")):
            with self.subTest(weapon=weapon, violence=violence):
                changed = deepcopy(self.configuration)
                changed["workflow"]["nodes"][0]["config"] = dict(weapon=weapon, violence=violence)
                changed["workflow"]["nodes"][1]["config"] = dict(
                    levels={"none": "clear", "single": "watch", "combined": "urgent"})
                response = self.client.put("/api/pipeline", json=dict(configuration=changed, revision=revision))
                self.assertEqual(response.status_code, 200, response.text)
                revision = response.json()["revision"]
                analyzer = self.app.state.service.components.create_analyzer(.35)
                try:
                    result = analyzer.analyze(None, 0)
                    self.assertEqual(result.alert_level, expected)
                    self.assertTrue(all(event["level"] == expected for event in result.events))
                finally:
                    analyzer.close()

    def test_blank_detection_labels_are_rejected_during_apply_without_loading_model(self):
        current = self.client.get("/api/pipeline").json()
        before = self.path.read_bytes()
        with patch("nodes.object_detection.detector.ObjectDetector.__init__",
                   side_effect=AssertionError("Detector must not be constructed during validation")) as constructor:
            for labels in ([""], [" "], ["person", "\t"]):
                with self.subTest(labels=labels):
                    invalid = deepcopy(self.configuration)
                    invalid["workflow"]["nodes"].append({
                        "id": "detector_model", "kind": "yolo_model", "config": {"path": "unused.pt"}})
                    invalid["workflow"]["nodes"].append({
                        "id": "detection", "kind": "object_detection", "config": {"labels": labels},
                        "connections": {"frame": {"node_id": None, "port": "frame"},
                                        "model": {"node_id": "detector_model", "port": "model"}}})
                    response = self.client.put("/api/pipeline", json=dict(configuration=invalid,
                                                                          revision=current["revision"]))
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertIn("labels", response.json()["detail"]["detail"])
                    self.assertEqual(self.path.read_bytes(), before)
            constructor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
