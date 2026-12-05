"""Core built-in dataflow with real tracking, policy, OSNet and identity matching."""

import sys
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.nodes import (
    ActionModel,
    DetectionModel,
    FrameAnalysis,
    FrameInput,
    PersonFeatures,
)
from server.types.contracts import AnalysisResult, Detection
from server.types.stream import FramePacket

ROOT = Path(__file__).resolve().parents[2]
PERSON = Detection("person", (0, 0, 32, 64), .95)
KNIFE = Detection("knife", (10, 25, 16, 35), .9)


class _Detector:
    def __init__(self, observations):
        self.observations = observations
        self.calls = self.prepared = self.closed = 0

    def prepare(self):
        self.prepared += 1

    def detect(self, frame):
        values = self.observations[min(self.calls, len(self.observations) - 1)]
        self.calls += 1
        return list(values)

    def close(self):
        self.closed += 1


class _DetectionResource(DetectionModel):
    def __init__(self, detector):
        self.detector = detector

    def prepare(self):
        self.detector.prepare()

    def predict(self, frame, *, confidence, labels):
        return [item for item in self.detector.detect(frame) if item.label in labels]

    def close(self):
        self.detector.close()


class _ActionResource(ActionModel):
    def prepare(self): pass
    def configuration(self): return {}, {}
    def status(self): return {"state": "ready"}
    def run(self, outputs, feed): raise AssertionError("Controlled action policy supplies predictions")
    def close(self): pass


class _Actions:
    def __init__(self, observations):
        self.observations = observations
        self.calls = self.prepared = self.closed = 0
        self.state = "warming_up"

    def prepare(self):
        self.prepared += 1

    def process(self, frame, persons, timestamp):
        self.state, violent = self.observations[min(self.calls, len(self.observations) - 1)]
        self.calls += 1
        persons = [dict(person, violence=violent, action_label=None if violent is None else "Fight" if violent else "Normal",
                        action_score=None if violent is None else .9, action_timestamp=timestamp) for person in persons]
        return persons, self.status()

    def status(self):
        return dict(state=self.state, buffered_frames=1, required_frames=1)

    def close(self):
        self.closed += 1


def image():
    frame = np.zeros((64, 32, 3), dtype=np.uint8)
    frame[:24] = (30, 60, 180)
    frame[24:] = (120, 40, 20)
    return frame


class BuiltinNodeTests(unittest.TestCase):
    def settings(self, *, output=None, bypass_action=False, bypass_reid=False):
        settings = Settings(root=ROOT)
        configuration = deepcopy(settings.pipeline)
        workflow = configuration["workflow"]
        if output is not None:
            workflow["outputs"]["analysis"] = {"node_id": output, "port": "analysis"}
        policy = next(node for node in workflow["nodes"] if node["id"] == "policy")
        if bypass_action or bypass_reid:
            policy["connections"]["analysis"] = {"node_id": "associate", "port": "analysis"}
            for node in workflow["nodes"]:
                for edge in node["connections"].values():
                    if edge == {"node_id": "local_ids", "port": "tracks"}:
                        edge["node_id"] = "track"
        if bypass_action:
            policy["connections"].pop("actions")
        return settings.with_pipeline(configuration)

    def model_provider(self, manager, logic):
        return manager.nodes[manager.nodes[logic].connections["model"].node_id].provider

    def model_id(self, manager, logic):
        return manager.nodes[logic].connections["model"].node_id

    def mock_detector(self, manager, logic, *detectors):
        return patch.object(self.model_provider(manager, logic), "create_model",
                            side_effect=[_DetectionResource(detector) for detector in detectors])

    def test_person_detection_capability_follows_active_detection_labels(self):
        settings = self.settings(bypass_action=True)
        configuration = deepcopy(settings.pipeline)
        nodes = {node["id"]: node for node in configuration["workflow"]["nodes"]}
        nodes["track"]["connections"]["detections"]["node_id"] = "weapon_detect"
        manager = ComponentManager(settings.with_pipeline(configuration))
        self.assertNotIn("detect", manager.active_order)
        self.assertNotIn("person_detection", manager.status_metadata()["capabilities"])

        nodes["weapon_detect"]["config"]["labels"].append(" PERSON ")
        manager = ComponentManager(settings.with_pipeline(configuration))
        self.assertIn("person_detection", manager.status_metadata()["capabilities"])

    def test_model_prepare_failure_is_released_once_and_cannot_reopen_after_graph_cleanup(self):
        manager = ComponentManager(self.settings(output="policy", bypass_action=True))
        detector = _Detector([])
        with self.mock_detector(manager, "detect", detector) as factory, \
                patch.object(detector, "prepare", side_effect=RuntimeError("partial model setup")):
            analyzer = manager.create_analyzer(.35, 1)
            model_node = analyzer.nodes[self.model_id(manager, "detect")]
            factory.assert_not_called()
            self.assertIs(model_node.input_type, dict)
            self.assertIs(model_node.output_type, DetectionModel)
            try:
                with self.assertRaisesRegex(RuntimeError, "partial model setup"):
                    analyzer.prepare()
            finally:
                analyzer.close()
            analyzer.close()
            self.assertEqual(detector.closed, 1)
            self.assertIsNone(model_node.model)
            with self.assertRaisesRegex(RuntimeError, "provider is closed"):
                model_node.prepare()
            factory.assert_called_once()

    def test_partial_logic_prepare_failure_closes_worker_once_and_preserves_model_ownership(self):
        manager = ComponentManager(self.settings(output="actions"))
        detector, actions, model = _Detector([[PERSON]]), _Actions([]), _ActionResource()
        logic_module = sys.modules[manager.nodes["actions"].provider.__module__]
        with self.mock_detector(manager, "detect", detector), \
                patch.object(self.model_provider(manager, "actions"), "create_model", return_value=model), \
                patch.object(logic_module, "ActionAnalyzer", return_value=actions), \
                patch.object(actions, "prepare", side_effect=RuntimeError("partial logic setup")), \
                patch.object(model, "close", wraps=model.close) as close_model:
            analyzer = manager.create_analyzer(.35, 1)
            try:
                analyzer.prepare()
                with self.assertRaisesRegex(RuntimeError, "partial logic setup"):
                    analyzer.analyze_packet(FramePacket(0, 0., image()), "camera")
                self.assertIs(analyzer.nodes["actions"].worker.value, actions)
                self.assertEqual(actions.closed, 0)
                close_model.assert_not_called()
            finally:
                analyzer.close()
            analyzer.close()
            self.assertEqual(actions.closed, 1)
            self.assertEqual(detector.closed, 1)
            close_model.assert_called_once()

    def test_default_model_and_logic_graph_keeps_source_state_separate_and_matches_actual_osnet_features(self):
        manager = ComponentManager(self.settings())
        self.assertEqual(len(manager.active_order), 13)
        self.assertEqual(manager.nodes["actions"].connections["analysis"].node_id, "local_ids")
        self.assertEqual(manager.nodes["associate"].connections["tracks"].node_id, "local_ids")
        self.assertEqual(manager.nodes["identity"].connections["features"].node_id, "local_ids")
        self.assertEqual(manager.nodes["local_ids"].connections["features"].node_id, "reid")
        self.assertEqual(manager.active_order[-1], "policy")
        self.assertEqual(manager.nodes["detect"].config.labels, ["person"])
        self.assertEqual(manager.nodes["weapon_detect"].config.labels, ["gun", "heavy-weapon", "knife"])
        self.assertEqual(manager.status_metadata()["labels"], ["person", "gun", "heavy-weapon", "knife"])
        self.assertEqual(manager.nodes["associate"].connections["objects"].node_id, "weapon_detect")
        self.assertEqual(manager.status_metadata()["model_name"], "rtmdet-m-person.onnx")
        self.assertEqual(manager.nodes[self.model_id(manager, "weapon_detect")].config.path, "best.pt")
        self.assertTrue(manager.status_metadata()["model_available"])
        people = (_Detector([[PERSON], [PERSON]]), _Detector([[PERSON]]))
        gun = Detection("gun", (10, 25, 16, 35), .9)
        weapons = (_Detector([[gun], []]), _Detector([[]]))
        first_actions, second_actions = _Actions([("ready", True), ("ready", False)]), _Actions([("ready", False)])
        job = manager.create_job()
        first = second = None
        action = iter((first_actions, second_actions))
        with self.mock_detector(manager, "detect", *people), \
                self.mock_detector(manager, "weapon_detect", *weapons), \
                patch.object(self.model_provider(manager, "actions"), "create_model", side_effect=_ActionResource), \
                patch.object(sys.modules[manager.nodes["actions"].provider.__module__], "ActionAnalyzer", side_effect=lambda *args, **kwargs: next(action)):
            try:
                first, second = job.create_analyzer(.35, 1), job.create_analyzer(.35, 1)
                first.prepare()
                second.prepare()
                self.assertIs(first.nodes["identity"], second.nodes["identity"])
                self.assertIsNot(first.nodes["track"], second.nodes["track"])
                self.assertIsNot(first.nodes["associate"], second.nodes["associate"])
                self.assertIsNot(first.nodes["policy"], second.nodes["policy"])
                self.assertIsNot(first.nodes[self.model_id(manager, "reid")].model._session, second.nodes[self.model_id(manager, "reid")].model._session)
                traces, wrapped = [], set()
                for analyzer in (first, second):
                    for node in analyzer.nodes.values():
                        if id(node) in wrapped:
                            continue
                        wrapped.add(id(node))

                        def execute(inputs, implementation=node.execute, kind=node.kind):
                            output = implementation(inputs)
                            if not inputs:
                                self.assertIn("model", output)
                                return output
                            incoming = next(value for value in inputs.values() if isinstance(value, FrameInput) or hasattr(value, "frame"))
                            expected = incoming.identity if isinstance(incoming, FrameInput) else incoming.frame.identity
                            for value in output.values():
                                self.assertEqual(value.frame.identity, expected)
                                if hasattr(value, "result"):
                                    self.assertEqual(value.result.timestamp, expected[2])
                                if isinstance(value, PersonFeatures):
                                    self.assertEqual(value.state, "ready")
                                    self.assertEqual(value.vectors[1].shape, (512,))
                                    self.assertAlmostEqual(float(np.linalg.norm(value.vectors[1])), 1, places=5)
                            traces.append((kind, expected))
                            return output

                        node.execute = execute
                frame = image()
                original = frame.copy()
                armed = first.analyze_packet(FramePacket(7, 0., frame, 100.), "camera-a", "group-a")
                quiet = second.analyze_packet(FramePacket(11, 20., frame.copy(), 100.1), "camera-b", "group-a")
                remembered = first.analyze_packet(FramePacket(8, .1, frame.copy(), 100.2), "camera-a", "group-a")
                np.testing.assert_array_equal(frame, original)
                self.assertEqual(armed.persons[0]["id"], quiet.persons[0]["id"])
                identifier = armed.persons[0]["global_id"]
                self.assertEqual(quiet.persons[0]["global_id"], identifier)
                self.assertEqual(quiet.persons[0]["identity_status"], "candidate")
                self.assertEqual(remembered.persons[0]["global_id"], identifier)
                self.assertEqual(armed.alert_level, "extreme")
                self.assertTrue(armed.persons[0]["holder"])
                self.assertTrue(armed.persons[0]["violence"])
                self.assertEqual(armed.objects[0]["label"], "gun")
                self.assertEqual(armed.objects[0]["holder_global_id"], identifier)
                self.assertEqual({event["kind"] for event in armed.events},
                                 {"weapon_detected", "holder_marked", "violence_detected"})
                self.assertTrue(all(event["global_id"] == identifier for event in armed.events))
                self.assertFalse(quiet.persons[0]["holder"])
                self.assertFalse(quiet.persons[0]["marked"])
                self.assertFalse(quiet.persons[0]["violence"])
                self.assertEqual(quiet.persons[0]["action_label"], "Normal")
                self.assertEqual(quiet.alert_level, "normal")
                self.assertEqual(quiet.events, [])
                self.assertFalse(remembered.persons[0]["holder"])
                self.assertTrue(remembered.persons[0]["marked"])
                self.assertFalse(remembered.persons[0]["violence"])
                self.assertEqual(remembered.events, [])
                expected_frames = {("camera-a", 7, 0., 100., "group-a"),
                                   ("camera-b", 11, 20., 100.1, "group-a"),
                                   ("camera-a", 8, .1, 100.2, "group-a")}
                self.assertEqual(Counter(identity for _, identity in traces), Counter({key: 9 for key in expected_frames}))
                for identity in expected_frames:
                    kinds = [kind for kind, observed in traces if observed == identity]
                    self.assertEqual(kinds[-1], "threat_events")
                    self.assertIn("embedding_identity", kinds[:-1])
                self.assertEqual([model.calls for model in (*people, *weapons)], [2, 1, 2, 1])
                first_model = first.nodes[self.model_id(manager, "reid")].model
                first.close()
                self.assertIsNone(first_model._session)
                self.assertIsNotNone(second.nodes[self.model_id(manager, "reid")].model._session)
                self.assertTrue(first.nodes["identity"].association.matcher._gallery)
            finally:
                if first is not None:
                    first.close()
                if second is not None:
                    second.close()
                job.close()
        self.assertEqual(first.nodes["identity"].association.matcher._gallery, {})
        self.assertEqual([model.closed for model in (*people, *weapons, first_actions, second_actions)], [1] * 6)

    def test_action_unknown_retains_unknown_while_positive_signals_keep_policy_levels(self):
        people = _Detector([[PERSON]])
        weapons = _Detector([[], [], [], [KNIFE], [], [KNIFE], []])
        actions = _Actions([("warming_up", None), ("unconfigured", None), ("failed", None),
                            ("warming_up", None), ("warming_up", True), ("ready", True), ("ready", False)])
        manager = ComponentManager(self.settings(bypass_reid=True))
        with self.mock_detector(manager, "detect", people), self.mock_detector(manager, "weapon_detect", weapons), \
                patch.object(self.model_provider(manager, "actions"), "create_model", return_value=_ActionResource()), \
                patch.object(sys.modules[manager.nodes["actions"].provider.__module__], "ActionAnalyzer", return_value=actions), \
                patch.object(self.model_provider(manager, "reid"), "create_model") as unused_reid:
            analyzer = manager.create_analyzer(.35, 1)
            try:
                analyzer.prepare()
                levels = [analyzer.analyze_packet(FramePacket(index, timestamp, image()), "camera").alert_level
                          for index, timestamp in enumerate((0., .1, .2, .3, 4., 4.1, 8.))]
                self.assertEqual(levels, ["unknown", "unknown", "unknown", "alert", "alert", "extreme", "normal"])
                self.assertNotIn("reid", analyzer.nodes)
                self.assertNotIn("identity", analyzer.nodes)
                unused_reid.assert_not_called()
            finally:
                analyzer.close()

    def test_policy_joins_action_fields_by_local_id_only_within_one_frame(self):
        manager = ComponentManager(self.settings())
        spec = manager.nodes["policy"]
        policy = spec.provider(spec.config, manager.node_context(spec.provider))
        frame = FrameInput(image(), 0., "camera-a")
        other_frame = FrameInput(frame.frame, 0., "camera-b")
        persons = [dict(id=1, holder=True, global_id=20), dict(id=2, holder=False, global_id=10)]
        analysis = FrameAnalysis(frame, AnalysisResult(persons, [], "unknown", 0., weapon_detected=True))
        actions = AnalysisResult([dict(id=2, action_label="Fight", violence=True, global_id=999),
                                   dict(id=1, action_label="Normal", violence=False, holder=False)],
                                  [], "unknown", 0., action={"state": "ready"})
        with self.assertRaisesRegex(ValueError, "same source frame"):
            policy.execute({"analysis": analysis, "actions": FrameAnalysis(other_frame, actions)})
        result = policy.execute({"analysis": analysis, "actions": FrameAnalysis(frame, actions)})["analysis"].result
        self.assertEqual(result.alert_level, "extreme")
        self.assertTrue(result.persons[0]["holder"])
        self.assertEqual([person["action_label"] for person in result.persons], ["Normal", "Fight"])
        self.assertEqual([(event["id"], event["track_id"], event["global_id"]) for event in result.events],
                         [(1, 1, 20), (2, 2, 10)])
        self.assertNotIn("action_label", persons[0])

    def test_bypassing_action_and_reid_runs_only_connected_weapon_analysis(self):
        people = _Detector([[PERSON]])
        weapons = _Detector([[], [KNIFE]])
        manager = ComponentManager(self.settings(output="policy", bypass_action=True))
        with self.mock_detector(manager, "detect", people), self.mock_detector(manager, "weapon_detect", weapons), \
                patch.object(self.model_provider(manager, "actions"), "create_model", return_value=_ActionResource()), \
                patch.object(sys.modules[manager.nodes["actions"].provider.__module__], "ActionAnalyzer") as unused_actions, \
                patch.object(self.model_provider(manager, "reid"), "create_model") as unused_reid:
            self.assertEqual(set(manager.active_order), {"detect", "track", "associate", "policy", "weapon_detect",
                                                         self.model_id(manager, "detect"), self.model_id(manager, "weapon_detect")})
            self.assertEqual(manager.status_metadata()["capabilities"], {"person_detection", "tracking", "holder_association"})
            analyzer = manager.create_analyzer(.35, 1)
            try:
                analyzer.prepare()
                quiet = analyzer.analyze_packet(FramePacket(0, 0., image()), "camera")
                armed = analyzer.analyze_packet(FramePacket(1, .1, image()), "camera")
                self.assertEqual(quiet.alert_level, "normal")
                self.assertIsNone(quiet.action)
                self.assertEqual(armed.alert_level, "alert")
                self.assertTrue(armed.persons[0]["holder"])
                self.assertTrue(armed.events)
                self.assertNotIn("global_id", armed.persons[0])
                unused_actions.assert_not_called()
                unused_reid.assert_not_called()
            finally:
                analyzer.close()


if __name__ == "__main__":
    unittest.main()
