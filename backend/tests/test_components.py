"""Verify configuration-selected subclasses and isolated child composition."""

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.services.workbench import WorkbenchService
from server.types.components import (
    BaseActionRecognizer,
    BaseAlertPolicy,
    BaseDetector,
    BaseFrameAnalyzer,
    BaseTracker,
)
from server.types.contracts import AnalysisResult, Detection


class FixtureDetector(BaseDetector):
    created = []

    def __init__(self, model_path, confidence, image_size, device, labels, torch_threads=4):
        self.model_path = model_path
        self.confidence = confidence
        self.image_size = image_size
        self.device = device
        self.labels = labels
        type(self).created.append(self)

    def detect(self, frame):
        detections = [Detection(self.labels[0], (0, 0, 100, 200), self.confidence),
                      Detection(self.labels[1], (50, 100, 60, 120), 0.8)]
        return detections[:1] if frame is False else detections


class PersonOnlyDetector(FixtureDetector):
    def detect(self, frame):
        return super().detect(frame)[:1]


class FixtureTracker(BaseTracker):
    def __init__(self, identifier):
        self.identifier = identifier
        self.marks = {}

    def update(self, boxes, timestamp):
        return [self.identifier + index for index, _ in enumerate(boxes)]

    def mark(self, identifier, timestamp, memory_seconds):
        self.marks[identifier] = timestamp + memory_seconds

    def is_marked(self, identifier, timestamp):
        return self.marks.get(identifier, -1) > timestamp


class FixtureActions(BaseActionRecognizer):
    def __init__(self, model_path, label_path, config_path):
        self.paths = (model_path, label_path, config_path)

    def status(self):
        return {"state": "ready"}

    def needs_frame(self, timestamp):
        return False

    def process(self, frame, persons, timestamp):
        return [dict(person, violence=None) for person in persons], self.status()


class UnrelatedDetector:
    def detect(self, frame):
        return []


class IncompleteDetector(BaseDetector):
    pass


class MinimalDetector(BaseDetector):
    def __init__(self, token):
        self.token = token

    def detect(self, frame):
        return [Detection(self.token, (0, 0, 2, 2), 1.0)]


class DelegatingDetector(BaseDetector):
    def __init__(self, detector, stride):
        self.detector, self.stride = detector, stride

    def detect(self, frame):
        return self.detector.detect(frame)


class MinimalPipeline(BaseFrameAnalyzer):
    def __init__(self, detector, identifier):
        self.detector = detector
        self.identifier = identifier

    def needs_frame(self, timestamp):
        return False

    def analyze(self, frame, timestamp):
        detections = self.detector.detect(frame)
        return AnalysisResult([], [{"label": item.label} for item in detections], self.identifier, timestamp,
                              events=[{"kind": "custom_event", "level": self.identifier}])


class CountingPolicy(BaseAlertPolicy):
    created = []

    def __init__(self, levels):
        self.levels = levels
        self.calls = 0
        self.created.append(self)

    def evaluate(self, weapon, violence):
        self.calls += 1
        return self.levels["single"] if weapon or violence else self.levels["none"]


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        source = Path(__file__).resolve().parents[2] / "assets" / "backend" / "pipeline.json"
        self.manifest = json.loads(source.read_text(encoding="utf-8"))
        self.manifest.pop("components", None)
        self.manifest["pipeline"]["dependencies"]["detector"] = "detector"
        self.manifest["input"]["queue_capacity"] = 3
        self.manifest["detector"]["class"] = f"{__name__}:FixtureDetector"
        self.manifest["tracker"] = {
            "class": f"{__name__}:FixtureTracker", "options": {"identifier": 73},
        }
        self.manifest["action"]["class"] = f"{__name__}:FixtureActions"
        self.manifest["parameters"]["person_labels"] = ["passenger"]
        self.manifest["parameters"]["threat_labels"] = ["object"]
        self.path = self.root / "assets" / "backend" / "pipeline.json"
        self.path.parent.mkdir(parents=True)
        FixtureDetector.created.clear()

    def tearDown(self):
        self.temporary.cleanup()

    def settings(self, **overrides):
        self.path.write_text(json.dumps(self.manifest), encoding="utf-8")
        return Settings(root=self.root, **overrides)

    def test_manifest_replaces_inherited_detector_and_tracker_without_pipeline_changes(self):
        manager = ComponentManager(self.settings())
        first = manager.create_analyzer(0.61)
        result = first.analyze(None, 0)
        self.assertEqual(result.persons[0]["id"], 73)
        self.assertTrue(result.persons[0]["holder"])
        self.assertEqual(result.objects[0]["label"], "object")
        self.assertEqual(result.alert_level, "alert")
        detector = FixtureDetector.created[-1]
        self.assertEqual(detector.labels, ["passenger", "object"])
        self.assertEqual(detector.confidence, 0.61)
        self.assertEqual(detector.model_path, self.root / "assets" / "model" / "yolo26n.pt")

        self.manifest["detector"]["class"] = f"{__name__}:PersonOnlyDetector"
        self.manifest["tracker"]["options"]["identifier"] = 91
        second = ComponentManager(self.settings()).create_analyzer(0.42)
        changed = second.analyze(None, 0)
        self.assertIs(type(first), type(second))
        self.assertEqual(changed.persons[0]["id"], 91)
        self.assertFalse(changed.persons[0]["holder"])
        self.assertEqual(changed.objects, [])
        self.assertEqual(changed.alert_level, "normal")

    def test_each_run_gets_fresh_stateful_children(self):
        manager = ComponentManager(self.settings())
        first, second = manager.create_analyzer(0.5), manager.create_analyzer(0.5)
        first.analyze(None, 0)
        self.assertEqual(len(FixtureDetector.created), 2)
        self.assertIsNot(FixtureDetector.created[0], FixtureDetector.created[1])
        # The second pipeline has its own tracker: no mark inherited from first.
        result = second.analyze(False, 0.5)
        self.assertFalse(result.persons[0]["marked"])
        self.assertIsNot(manager.create_actions(), manager.create_actions())

    def test_additional_inherited_provider_receives_shared_child_and_runtime_stride(self):
        self.manifest["components"] = {"projection": {
            "contract": "detector", "class": f"{__name__}:DelegatingDetector",
            "options": {"stride": {"$runtime": "frame_stride"}},
            "dependencies": {"detector": "detector"},
        }}
        self.manifest["pipeline"]["dependencies"]["detector"] = "projection"
        analyzer = ComponentManager(self.settings()).create_analyzer(0.6, frame_stride=5)
        self.assertEqual(analyzer._detector.stride, 5)
        self.assertIs(analyzer._detector.detector, FixtureDetector.created[0])
        self.assertEqual(len(FixtureDetector.created), 1)
        self.assertEqual(analyzer.analyze(None, 0).persons[0]["id"], 73)

    def test_additional_provider_contract_and_cycles_are_validated(self):
        for role, contract in (("detector", "detector"), ("extra", "missing")):
            self.manifest["components"] = {role: {
                "contract": contract, "class": f"{__name__}:DelegatingDetector", "options": {},
            }}
            with self.assertRaisesRegex(ValueError, "additional component"):
                ComponentManager(self.settings())
        self.manifest["components"] = {"extra": {
            "contract": "detector", "class": f"{__name__}:DelegatingDetector",
            "options": {"stride": 1}, "dependencies": {"detector": "extra"},
        }}
        with self.assertRaisesRegex(ValueError, "cycle"):
            ComponentManager(self.settings())

    def test_settings_are_a_single_cached_snapshot_and_paths_follow_manifest(self):
        self.manifest["detector"]["options"]["model_path"] = "assets/model/replacement.pt"
        self.manifest["action"]["options"]["config_path"] = "assets/model/custom-action.json"
        settings = self.settings()
        self.assertEqual(settings.input_queue_capacity, 3)
        manager = ComponentManager(settings)
        self.assertEqual(manager.component_options("detector")["model_path"],
                         self.root / "assets" / "model" / "replacement.pt")
        expected_action_path = self.root / "assets" / "model" / "custom-action.json"
        self.assertEqual(manager.component_options("action")["config_path"], expected_action_path)
        self.manifest["input"]["queue_capacity"] = 6
        self.path.write_text(json.dumps(self.manifest), encoding="utf-8")
        self.assertEqual(settings.pipeline["input"]["queue_capacity"], 3)
        self.assertEqual(Settings(root=self.root).input_queue_capacity, 6)
        self.assertEqual(Settings(root=self.root, input_queue_capacity=2).input_queue_capacity, 2)
        actions = manager.create_actions()
        self.assertEqual(actions.paths[2], expected_action_path)

    def test_resource_bindings_are_shared_by_status_preflight_and_construction(self):
        self.manifest["parameters"]["weights"] = "assets/model/bound.pt"
        self.manifest["detector"]["options"]["model_path"] = {"$ref": "parameters.weights"}
        settings = self.settings()
        model_path = self.root / "assets" / "model" / "bound.pt"
        model_path.parent.mkdir(parents=True)
        model_path.write_bytes(b"fixture; never loaded")
        service = WorkbenchService(settings)
        status = service.status()
        self.assertEqual(status["model"]["name"], "bound.pt")
        self.assertTrue(status["model"]["available"])
        options = service.components.component_options("detector")
        self.assertEqual(options["model_path"], model_path)
        options["labels"].append("independent copy")
        self.assertNotIn("independent copy", service.components.component_options("detector")["labels"])
        source = {"id": "bound-source", "total_frames": 6, "fps": 30}
        with patch("server.services.runs.manager.threading.Thread.start"):
            run = service.runs.start(source, self.root / "input.avi", 0.4, 2)
        self.assertEqual(run.snapshot()["state"], "starting")
        analyzer = service.components.create_analyzer(0.4)
        self.assertIsNotNone(analyzer)
        self.assertEqual(FixtureDetector.created[-1].model_path, model_path)

    def test_invalid_binding_shapes_fail_clearly_before_child_construction(self):
        for dependencies in ({"detector": []}, {"detector": {"role": "detector"}}):
            with self.subTest(dependencies=dependencies):
                self.manifest["pipeline"]["dependencies"] = dependencies
                with self.assertRaisesRegex(ValueError, "invalid dependencies"):
                    ComponentManager(self.settings())
        del self.manifest["pipeline"]["dependencies"]
        self.manifest["detector"]["options"]["confidence"] = {"$runtime": []}
        with self.assertRaisesRegex(ValueError, "Unknown runtime binding"):
            ComponentManager(self.settings())
        self.assertEqual(FixtureDetector.created, [])

    def test_concat_handles_json_records_without_hashing_or_mutating_them(self):
        self.manifest["parameters"]["records"] = [{"key": 1}, [2], {"key": 1}]
        self.manifest["detector"]["options"]["records"] = {
            "$concat": [{"$ref": "parameters.records"}, [{"key": 2}, [2]]],
        }
        manager = ComponentManager(self.settings())
        records = manager.component_options("detector")["records"]
        self.assertEqual(records, [{"key": 1}, [2], {"key": 2}])
        records[0]["key"] = 99
        self.assertEqual(manager.component_options("detector")["records"][0], {"key": 1})

    def test_invalid_defaults_and_metadata_are_rejected_at_startup(self):
        for confidence in (True, None, "0.5", float("nan"), float("inf"), 0.99):
            with self.subTest(confidence=confidence):
                self.manifest["defaults"]["confidence"] = confidence
                with self.assertRaisesRegex(ValueError, "defaults.confidence"):
                    self.settings()
        self.manifest["defaults"]["confidence"] = 0.35
        self.manifest["defaults"]["device"] = ""
        with self.assertRaisesRegex(ValueError, "defaults.device"):
            self.settings()
        self.manifest["defaults"]["device"] = "cpu"
        self.manifest["metadata"]["classes"] = "not a class list"
        with self.assertRaisesRegex(ValueError, "metadata.classes"):
            ComponentManager(self.settings())

    def test_metadata_and_configuration_are_not_mutated_by_child_construction(self):
        settings = self.settings()
        before = json.dumps(settings.pipeline, sort_keys=True)
        manager = ComponentManager(settings)
        self.assertEqual(FixtureDetector.created, [])
        manager.create_analyzer(0.7)
        self.assertEqual(json.dumps(settings.pipeline, sort_keys=True), before)
        metadata = manager.status_metadata()
        self.assertEqual(metadata["labels"], ["passenger", "object"])
        self.assertEqual(metadata["providers"]["detector"], f"{__name__}:FixtureDetector")

    def test_environment_device_override_is_explicit(self):
        manager = ComponentManager(self.settings())
        with patch.dict("os.environ", {"APP_DEVICE": "cuda:1"}):
            manager.create_analyzer(0.4)
        self.assertEqual(FixtureDetector.created[-1].device, "cuda:1")

    def test_wrong_inheritance_and_abstract_providers_fail_at_composition(self):
        for name, message in [("UnrelatedDetector", "must inherit BaseDetector"),
                              ("IncompleteDetector", "must implement every abstract method")]:
            with self.subTest(provider=name):
                self.manifest["detector"]["class"] = f"{__name__}:{name}"
                with self.assertRaisesRegex(ValueError, message):
                    ComponentManager(self.settings())

    def test_missing_class_and_escaping_resource_path_are_rejected(self):
        self.manifest["detector"]["class"] = "app.detectors.yolo:MissingDetector"
        with self.assertRaisesRegex(ValueError, "Cannot load component detector"):
            ComponentManager(self.settings())
        self.manifest["detector"]["class"] = f"{__name__}:FixtureDetector"
        self.manifest["detector"]["options"]["model_path"] = "../external.pt"
        with self.assertRaisesRegex(ValueError, "inside assets"):
            ComponentManager(self.settings())

    def test_missing_manifest_and_invalid_queue_configuration_fail_clearly(self):
        with self.assertRaisesRegex(ValueError, "Invalid pipeline configuration"):
            Settings(root=self.root)
        self.manifest["input"]["queue_capacity"] = 0
        with self.assertRaisesRegex(ValueError, "positive integer"):
            self.settings()

    def test_dependency_cycles_and_overlapping_constructor_arguments_fail_before_models_load(self):
        self.manifest["detector"]["dependencies"] = {"parent": "pipeline"}
        with self.assertRaisesRegex(ValueError, "dependency cycle"):
            ComponentManager(self.settings())
        self.assertEqual(FixtureDetector.created, [])
        del self.manifest["detector"]["dependencies"]
        self.manifest["pipeline"]["options"]["detector"] = "conflicting argument"
        with self.assertRaisesRegex(ValueError, "overlap dependency arguments"):
            ComponentManager(self.settings())

    def test_missing_data_and_runtime_bindings_fail_before_construction(self):
        cases = [({"$runtime": "missing"}, "Unknown runtime binding"),
                 ({"$ref": "parameters.missing"}, "Unknown manifest reference")]
        for binding, message in cases:
            with self.subTest(binding=binding):
                self.manifest["detector"]["options"]["confidence"] = binding
                with self.assertRaisesRegex(ValueError, message):
                    ComponentManager(self.settings())
                self.assertEqual(FixtureDetector.created, [])

    def test_generic_constructor_does_not_receive_unconfigured_mrt_arguments(self):
        self.manifest["detector"] = {"class": f"{__name__}:MinimalDetector", "options": {"token": "parcel"}}
        self.manifest["pipeline"] = {
            "class": f"{__name__}:MinimalPipeline", "options": {"identifier": "plugin-result"},
            "dependencies": {"detector": "detector"},
        }
        analyzer = ComponentManager(self.settings()).create_analyzer(0.61)
        result = analyzer.analyze(None, 0)
        self.assertEqual(result.objects, [{"label": "parcel"}])
        self.assertEqual(result.alert_level, "plugin-result")
        self.assertEqual(result.events, [{"kind": "custom_event", "level": "plugin-result"}])
        self.assertEqual(FixtureDetector.created, [])

    def test_dependency_graph_creates_one_policy_owned_by_the_pipeline(self):
        CountingPolicy.created.clear()
        self.manifest["alerts"]["class"] = f"{__name__}:CountingPolicy"
        manager = ComponentManager(self.settings())
        self.assertEqual(CountingPolicy.created, [])
        analyzer = manager.create_analyzer(0.5)
        self.assertEqual(len(CountingPolicy.created), 1)
        for timestamp in (0, 0.1):
            analyzer.analyze(None, timestamp)
        self.assertEqual(CountingPolicy.created[0].calls, 2)

    def test_library_imports_without_application_providers_or_runtime_side_effects(self):
        code = '''
import importlib.abc
import sys
from pathlib import Path

class BlockApplication(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "app" or fullname.startswith("app."):
            raise ImportError("Application providers are unavailable in this library-only environment")
        return None

sys.meta_path.insert(0, BlockApplication())
before = set(Path.cwd().rglob("*"))
from server.app import create_app
from server.components.manager import ComponentManager
from server.core.config import Settings
assert callable(create_app) and callable(ComponentManager)
for heavy_module in ("torch", "ultralytics", "onnxruntime", "mmaction"):
    assert heavy_module not in sys.modules, heavy_module
assert set(Path.cwd().rglob("*")) == before
'''
        completed = subprocess.run(
            [sys.executable, "-c", code], cwd=self.root, capture_output=True, text=True,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_library_has_no_static_import_of_concrete_application(self):
        library = Path(server.__file__).resolve().parent
        for path in library.rglob("*.py"):
            with self.subTest(module=path.relative_to(library)):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                imports = []
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        imports.extend(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        imports.append(node.module)
                self.assertFalse(any(name == "app" or name.startswith("app.") for name in imports))

    def test_library_has_no_project_event_or_drawing_policy(self):
        library = Path(server.__file__).resolve().parent
        project_kinds = {"weapon_detected", "holder_marked", "violence_detected"}
        drawing_calls = {"rectangle", "putText", "draw_box"}
        for path in library.rglob("*.py"):
            with self.subTest(module=path.relative_to(library)):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                values = {node.value for node in ast.walk(tree)
                          if isinstance(node, ast.Constant) and isinstance(node.value, str)}
                self.assertEqual(values & project_kinds, set())
                calls = {node.func.attr for node in ast.walk(tree)
                         if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
                self.assertEqual(calls & drawing_calls, set())


if __name__ == "__main__":
    unittest.main()
