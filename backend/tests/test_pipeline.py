"""Workflow schema editing, external-node reload and atomic runtime publication."""

import json
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from component_fixtures import connection, specification
from fastapi.testclient import TestClient
from pydantic import Field
from runtime_fixtures import write_test_video
from server.app import create_app
from server.core.config import Settings
from server.core.errors import ServiceError
from server.nodes import (
    AnalysisResult,
    Detection,
    DetectionBatch,
    FrameAnalysis,
    FrameInput,
    NodeConfig,
    PersonTracks,
    WorkflowNode,
)
from server.services.pipeline import PipelineService
from server.services.runs.session import Run


class UnifiedConfig(NodeConfig):
    label: str = "before"
    confidence: float = Field(default=.9, ge=0, le=1)
    stride: int = Field(default=2, ge=1)


class UnifiedNode(WorkflowNode):
    kind = "test_unified"
    config_type = UnifiedConfig
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    capabilities = ("person_detection", "tracking", "action_detection")
    constructions = 0

    def __init__(self, config, context):
        super().__init__(config, context)
        type(self).constructions += 1

    def execute(self, inputs):
        frame = inputs["frame"]
        person = dict(id=17, bbox=[1, 1, 20, 30], confidence=self.config.confidence,
                      holder=False, marked=False, label=self.config.label, action_label="Walk")
        return {"analysis": FrameAnalysis(frame, AnalysisResult([person], [], "normal", frame.timestamp,
                                                                 action=self.action_status()))}

    def action_status(self):
        return dict(state="ready", buffered_frames=1, required_frames=1)


class SplitDetector(WorkflowNode):
    kind = "split_detector"
    input_ports = {"frame": FrameInput}
    output_ports = {"detections": DetectionBatch}

    def execute(self, inputs):
        return {"detections": DetectionBatch(inputs["frame"], [Detection("person", (1, 1, 20, 30), .9)])}


class SplitTracker(WorkflowNode):
    kind = "split_tracker"
    input_ports = {"detections": DetectionBatch}
    output_ports = {"tracks": PersonTracks}

    def execute(self, inputs):
        batch = inputs["detections"]
        return {"tracks": PersonTracks(batch.frame, [dict(id=1, bbox=list(item.bbox), confidence=item.confidence)
                                                    for item in batch.detections])}


class SplitFinal(WorkflowNode):
    kind = "split_final"
    input_ports = {"tracks": PersonTracks}
    output_ports = {"analysis": FrameAnalysis}

    def execute(self, inputs):
        tracks = inputs["tracks"]
        return {"analysis": FrameAnalysis(tracks.frame, AnalysisResult(tracks.persons, [], "normal",
                                                                        tracks.frame.timestamp))}


def configuration():
    return dict(input={"queue_capacity": 3}, defaults={"confidence": .35, "device": "cpu"},
                metadata={"classes": ["person"]},
                node_providers=[f"{__name__}:{kind.__name__}"
                                for kind in (UnifiedNode, SplitDetector, SplitTracker, SplitFinal)],
                workflow=dict(nodes=[specification("analysis", UnifiedNode.kind, {"frame": connection(None, "frame")})],
                              outputs={"analysis": connection("analysis", "analysis")}))


EXTERNAL_NODE = '''from server.nodes import AnalysisResult, FrameAnalysis, FrameInput, WorkflowNode

class ExternalNode(WorkflowNode):
    kind = "external_one"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    marker = "first"

    def execute(self, inputs):
        frame = inputs["frame"]
        return {"analysis": FrameAnalysis(frame, AnalysisResult([{"id": 1, "marker": self.marker}], [], "normal", frame.timestamp))}
'''


class PipelineConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.path = self.root / "assets" / "backend" / "pipeline.json"
        self.path.parent.mkdir(parents=True)
        self.configuration = configuration()
        self.path.write_text(json.dumps(self.configuration), encoding="utf-8")
        self.settings = Settings(root=self.root)
        self.pipeline = PipelineService(self.settings)
        UnifiedNode.constructions = 0

    def tearDown(self):
        self.temporary.cleanup()

    def assert_invalid_preserves_configuration(self, configuration):
        before = self.path.read_bytes()
        revision = self.pipeline.snapshot()["revision"]
        with self.assertRaises(ServiceError) as error:
            self.pipeline.replace(configuration, revision)
        self.assertEqual(error.exception.code, "pipeline_configuration_invalid")
        self.assertEqual(error.exception.status, 422)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(list(self.path.parent.glob(".pipeline-*.tmp")))

    def test_snapshot_uses_sdk_ports_and_config_schema_without_constructing_nodes(self):
        snapshot = self.pipeline.snapshot()
        self.assertEqual(snapshot["configuration"], self.configuration)
        self.assertEqual(snapshot["root_ports"], [dict(name="frame", type="FrameInput")])
        entry = next(item for item in snapshot["catalog"] if item["kind"] == UnifiedNode.kind)
        self.assertEqual(entry["input_ports"][0]["type"], "FrameInput")
        self.assertEqual(entry["output_ports"], [dict(name="analysis", type="FrameAnalysis", is_analysis=True)])
        self.assertEqual(entry["default_config"], dict(label="before", confidence=.9, stride=2))
        self.assertFalse(entry["config_schema"]["additionalProperties"])
        self.assertEqual(UnifiedNode.constructions, 0)
        snapshot["configuration"]["workflow"]["nodes"].clear()
        self.assertEqual(self.pipeline.snapshot()["configuration"], self.configuration)

    def test_snapshot_retains_malformed_node_data_with_the_catalog(self):
        saved = deepcopy(self.configuration)
        nodes = saved["workflow"]["nodes"]
        nodes[0]["connections"] = None
        nodes.extend([None, {"id": "malformed", "kind": ["invalid"]}])
        self.path.write_text(json.dumps(saved), encoding="utf-8")

        snapshot = self.pipeline.snapshot()

        self.assertEqual(snapshot["configuration"], saved)
        self.assertIn(UnifiedNode.kind, {entry["kind"] for entry in snapshot["catalog"]})
        self.assert_invalid_preserves_configuration(saved)

    def test_replacement_updates_capacity_and_preserves_schema_defaults_and_prior_settings(self):
        revision = self.pipeline.snapshot()["revision"]
        changed = deepcopy(self.configuration)
        changed["input"]["queue_capacity"] = 7
        changed["workflow"]["nodes"][0]["config"] = dict(label="after", confidence=.8, stride=4)
        settings, components = self.pipeline.replace(changed, revision)
        self.assertEqual(settings.input_queue_capacity, 7)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), changed)
        self.assertNotEqual(self.pipeline.snapshot()["revision"], revision)
        self.assertEqual(UnifiedNode.constructions, 0)
        descriptor = next(item for item in self.pipeline.snapshot()["catalog"] if item["kind"] == UnifiedNode.kind)
        self.assertEqual(descriptor["default_config"]["label"], "before")
        self.assertEqual(self.settings.pipeline["workflow"]["nodes"][0]["config"], {})
        analyzer = components.create_analyzer(.4, 5)
        try:
            self.assertEqual(analyzer.analyze(None, 0).persons[0]["label"], "after")
        finally:
            analyzer.close()

    def test_invalid_node_schema_fields_types_ports_and_legacy_di_never_modify_disk(self):
        cases = []
        for invalid in (dict(extra=True), dict(stride=True), dict(stride="2"),
                        dict(confidence=".5"), dict(confidence=2), dict(confidence=float("nan"))):
            changed = deepcopy(self.configuration)
            changed["workflow"]["nodes"][0]["config"] = invalid
            cases.append(changed)
        for mutate in (
                lambda value: value["workflow"]["nodes"][0].update(extra=True),
                lambda value: value["workflow"]["nodes"][0].update(kind="unknown"),
                lambda value: value["workflow"]["nodes"][0]["connections"].update(frame=connection(None, "unknown")),
                lambda value: value["workflow"]["nodes"][0]["connections"].update(other=connection(None, "frame")),
                lambda value: value["workflow"]["nodes"][0]["connections"].clear(),
                lambda value: value.update(node_paths=["../outside"]),
                lambda value: value.update(workflow=dict(nodes=[], outputs={})),
                lambda value: value["workflow"]["outputs"].update(analysis=connection(None, "frame"))):
            changed = deepcopy(self.configuration)
            mutate(changed)
            cases.append(changed)
        legacy = deepcopy(self.configuration)
        del legacy["workflow"]
        legacy["pipeline"] = {"class": "old.package:Pipeline", "options": {}}
        cases.append(legacy)
        for value in cases:
            with self.subTest(configuration=value):
                self.assert_invalid_preserves_configuration(value)
        self.assertEqual(UnifiedNode.constructions, 0)

    def test_stale_revision_and_external_edits_do_not_overwrite_new_configuration(self):
        original = self.pipeline.snapshot()
        external = deepcopy(self.configuration)
        external["workflow"]["nodes"][0]["config"]["label"] = "external"
        self.path.write_text(json.dumps(external), encoding="utf-8")
        with self.assertRaises(ServiceError) as error:
            self.pipeline.replace(self.configuration, original["revision"])
        self.assertEqual(error.exception.code, "pipeline_revision_conflict")
        self.assertEqual(self.pipeline.snapshot()["configuration"], external)

    def test_write_failure_retains_disk_and_memory_configuration(self):
        before = self.path.read_bytes()
        changed = deepcopy(self.configuration)
        changed["workflow"]["nodes"][0]["config"]["label"] = "after"
        revision = self.pipeline.snapshot()["revision"]
        with patch("server.services.pipeline.os.replace", side_effect=OSError("fixture failure")):
            with self.assertRaises(ServiceError) as error:
                self.pipeline.replace(changed, revision)
        self.assertEqual(error.exception.code, "pipeline_write_failed")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.pipeline.snapshot()["revision"], revision)
        self.assertFalse(list(self.path.parent.glob(".pipeline-*.tmp")))

    def test_external_edit_during_publication_is_checked_again_before_replacement(self):
        revision = self.pipeline.snapshot()["revision"]
        external = deepcopy(self.configuration)
        external["workflow"]["nodes"][0]["config"]["label"] = "external"

        def external_edit(_):
            self.path.write_text(json.dumps(external), encoding="utf-8")

        with patch("server.services.pipeline.os.fsync", side_effect=external_edit):
            with self.assertRaises(ServiceError) as error:
                self.pipeline.replace(self.configuration, revision)
        self.assertEqual(error.exception.code, "pipeline_revision_conflict")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), external)
        self.assertFalse(list(self.path.parent.glob(".pipeline-*.tmp")))

    def test_reload_discovers_changed_external_kind_without_changing_active_graph_or_disk(self):
        directory = self.root / "nodes"
        directory.mkdir()
        path = directory / "external.py"
        path.write_text(EXTERNAL_NODE, encoding="utf-8")
        external = deepcopy(self.configuration)
        external["node_paths"] = ["nodes"]
        external["workflow"]["nodes"][0]["kind"] = "external_one"
        self.path.write_text(json.dumps(external), encoding="utf-8")
        app = create_app(Settings(root=self.root))
        with TestClient(app) as client:
            manager = app.state.service.components
            analyzer = manager.create_analyzer(.5)
            try:
                before = self.path.read_bytes()
                path.write_text(EXTERNAL_NODE.replace("external_one", "external_two").replace('"first"', '"later"'),
                                encoding="utf-8")
                # Reload is read-only even while another source is active.
                active = Run(dict(id="active", kind="video", fps=30, total_frames=6), .5, 2)
                app.state.runs.runs[active.data["id"]] = active
                response = client.post("/api/pipeline/reload", json={})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("external_two", {item["kind"] for item in response.json()["catalog"]})
                self.assertEqual(response.json()["configuration"]["workflow"]["nodes"][0]["kind"], "external_one")
                self.assertIs(app.state.service.components, manager)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(analyzer.analyze(None, 0).persons[0]["marker"], "first")
                repaired = response.json()["configuration"]
                repaired["workflow"]["nodes"][0]["kind"] = "external_two"
                blocked = client.put("/api/pipeline", json=dict(configuration=repaired,
                                                                 revision=response.json()["revision"]))
                self.assertEqual(blocked.status_code, 409, blocked.text)
                active.data["state"] = "stopped"
                saved = client.put("/api/pipeline", json=dict(configuration=repaired,
                                                               revision=response.json()["revision"]))
                self.assertEqual(saved.status_code, 200, saved.text)
                updated = app.state.service.components.create_analyzer(.5)
                try:
                    self.assertEqual(updated.analyze(None, 0).persons[0]["marker"], "later")
                finally:
                    updated.close()
            finally:
                analyzer.close()

    def test_api_applies_graph_rejects_busy_changes_and_keeps_completed_playback(self):
        app = create_app(self.settings)
        video = write_test_video(self.root / "workflow-input.avi")
        with TestClient(app) as client:
            response = client.get("/api/pipeline")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            changed = response.json()["configuration"]
            changed["workflow"]["nodes"][0]["config"]["label"] = "applied"
            saved = client.put("/api/pipeline", json=dict(configuration=changed, revision=response.json()["revision"]))
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(UnifiedNode.constructions, 0)
            release, entered = threading.Event(), threading.Event()
            execute = UnifiedNode.execute

            def blocking(instance, inputs):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Test did not release the node")
                return execute(instance, inputs)

            try:
                with patch.object(UnifiedNode, "execute", blocking):
                    run = app.state.runs.start(dict(id="input", kind="video", fps=30, total_frames=6), video, .35, 2)
                    self.assertTrue(entered.wait(timeout=3))
                    rejected = client.put("/api/pipeline", json=dict(configuration=self.configuration,
                                                                     revision=saved.json()["revision"]))
                    self.assertEqual(rejected.status_code, 409, rejected.text)
                    self.assertEqual(rejected.json()["detail"]["code"], "pipeline_in_use")
                    release.set()
                    run.thread.join(timeout=5)
                self.assertEqual(run.snapshot()["state"], "completed", run.snapshot())
                self.assertEqual(run.snapshot()["persons"][0]["label"], "applied")
                metadata = deepcopy(run.metadata_for(1))
                app.state.runs.acquire_media(run)
                try:
                    changed["workflow"]["nodes"][0]["config"]["label"] = "next graph"
                    response = client.put("/api/pipeline", json=dict(configuration=changed,
                                                                    revision=saved.json()["revision"]))
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertIs(app.state.runs.get(run.data["id"]), run)
                    self.assertEqual(run.metadata_for(1), metadata)
                    self.assertTrue(app.state.runs.source_is_active("input"))
                finally:
                    app.state.runs.release_media(run)
            finally:
                release.set()

    def test_api_replaces_split_model_chain_with_one_unified_node_and_runs_public_video_flow(self):
        split = deepcopy(self.configuration)
        split["workflow"]["nodes"] = [
            specification("detect", SplitDetector.kind, {"frame": connection(None, "frame")}),
            specification("track", SplitTracker.kind, {"detections": connection("detect", "detections")}),
            specification("analysis", SplitFinal.kind, {"tracks": connection("track", "tracks")})]
        self.path.write_text(json.dumps(split), encoding="utf-8")
        app = create_app(Settings(root=self.root))
        video = write_test_video(self.root / "workflow-input.avi")
        with TestClient(app) as client, patch.object(SplitDetector, "__init__", side_effect=AssertionError("old node")), \
                patch.object(SplitTracker, "__init__", side_effect=AssertionError("old node")), \
                patch.object(SplitFinal, "__init__", side_effect=AssertionError("old node")):
            current = client.get("/api/pipeline")
            standalone = deepcopy(self.configuration)
            standalone["workflow"]["nodes"][0]["config"]["label"] = "standalone"
            saved = client.put("/api/pipeline", json=dict(configuration=standalone,
                                                          revision=current.json()["revision"]))
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(len(saved.json()["configuration"]["workflow"]["nodes"]), 1)
            self.assertEqual(UnifiedNode.constructions, 0)
            source = client.post("/api/sources", files={"file": ("input.avi", video.read_bytes())})
            self.assertEqual(source.status_code, 201, source.text)
            started = client.post("/api/runs/batch", json={"source_ids": [source.json()["id"]], "frame_stride": 3})
            self.assertEqual(started.status_code, 201, started.text)
            run = app.state.runs.get(started.json()["runs"][0]["id"])
            run.thread.join(timeout=5)
            result = client.get("/api/runs/batch/current").json()["runs"][0]
            self.assertEqual(result["state"], "completed", result)
            self.assertEqual(result["processed_frames"], 6)
            self.assertEqual(result["persons"][0]["label"], "standalone")
            self.assertEqual(UnifiedNode.constructions, 1)
            status = client.get("/api/status").json()
            self.assertTrue(status["capabilities"]["action_detection"])

    def test_api_returns_fixable_schema_errors_and_closed_service_preserves_disk(self):
        app = create_app(self.settings)
        before = self.path.read_bytes()
        with TestClient(app) as client:
            current = client.get("/api/pipeline").json()
            invalid = deepcopy(self.configuration)
            invalid["workflow"]["nodes"][0]["config"]["stride"] = True
            response = client.put("/api/pipeline", json=dict(configuration=invalid, revision=current["revision"]))
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()["detail"]["code"], "pipeline_configuration_invalid")
            self.assertIn("stride", response.json()["detail"]["detail"])
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(client.post("/api/pipeline/describe", json={"class": "old:Class"}).status_code, 404)
            app.state.runs.close()
            rejected = client.put("/api/pipeline", json=dict(configuration=self.configuration,
                                                             revision=current["revision"]))
            self.assertEqual(rejected.status_code, 503, rejected.text)
            self.assertEqual(rejected.json()["detail"]["code"], "service_closed")
            self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
