"""Compile typed graphs and reject invalid declarations before allocation."""

import json
import unittest

import component_fixtures as fixtures
from component_fixtures import (
    BadOutputNode,
    BareResultNode,
    ComponentFixture,
    DetectorConfig,
    DetectorNode,
    RelayNode,
    RequiredNestedConfig,
    RequiredNestedNode,
    configuration,
    connection,
    specification,
)
from pydantic import ValidationError
from server.components.manager import ComponentManager


class ComponentCompilationTests(ComponentFixture, unittest.TestCase):
    def test_schema_and_strict_config_share_defaults_and_do_not_create_models(self):
        manager = ComponentManager(self.settings())
        item = next(item for item in manager.catalog() if item["kind"] == DetectorNode.kind)
        self.assertEqual(item["config_schema"]["additionalProperties"], False)
        self.assertEqual(item["config_schema"]["properties"]["confidence"]["minimum"], 0)
        self.assertEqual(item["default_config"], dict(confidence=.5, stride=2, labels=["person"]))
        self.assertEqual(item["input_ports"][0]["accepted_types"], ["FrameInput"])
        self.assertEqual(item["output_ports"], [dict(name="detections", type="DetectionBatch")])
        self.assertEqual(DetectorNode.created, [])
        one, two = DetectorConfig(), DetectorConfig()
        one.labels.append("changed")
        self.assertEqual(two.labels, ["person"])
        for invalid in ({"stride": True}, {"stride": "2"}, {"confidence": "0.5"},
                        {"confidence": float("nan")}, {"confidence": 2}, {"extra": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                DetectorConfig.model_validate(invalid)

    def test_final_sink_requires_frame_analysis_even_when_bare_result_port_is_typed(self):
        self.manifest["node_providers"].append(f"{fixtures.__name__}:BareResultNode")
        self.manifest["workflow"]["nodes"] = [specification(
            "final", BareResultNode.kind, {"frame": connection(None, "frame")})]
        with self.assertRaisesRegex(ValueError, "FrameAnalysis with source identity"):
            ComponentManager(self.settings())
        self.assertEqual(DetectorNode.created, [])

    def test_misspelled_required_if_connected_port_is_rejected_at_registration(self):
        self.manifest["node_providers"].append(f"{fixtures.__name__}:TypoOptionalNode")
        with self.assertRaisesRegex(ValueError, "Unknown required-if-connected input port"):
            ComponentManager(self.settings())
        self.assertEqual(DetectorNode.created, [])

    def test_required_model_config_catalog_serializes_nested_defaults_without_allocating_nodes(self):
        self.manifest["node_providers"].append(f"{fixtures.__name__}:RequiredNestedNode")
        manager = ComponentManager(self.settings())
        catalog = manager.catalog()
        json.dumps(catalog, allow_nan=False)
        descriptor = next(item for item in catalog if item["kind"] == RequiredNestedNode.kind)
        self.assertEqual(descriptor["config_schema"]["required"], ["model_path"])
        defaults = descriptor["default_config"]
        self.assertNotIn("model_path", defaults)
        self.assertIsInstance(defaults["motion"], dict)
        parsed = RequiredNestedConfig.model_validate(dict(defaults, model_path="custom.onnx"))
        self.assertEqual(parsed.motion.confidence, .5)
        self.assertEqual(DetectorNode.created, [])

    def test_unconnected_nodes_impose_no_resources_or_instances(self):
        package = self.root / "nodes" / "unused"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text('''from server.nodes import FrameAnalysis, FrameInput, NodeConfig, WorkflowNode
class Config(NodeConfig):
    model_path: str = "unused.onnx"
class Unused(WorkflowNode):
    kind = "packaged_unused"
    config_type = Config
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    resource_fields = ("model_path",)
    def __init__(self, config, context):
        raise AssertionError("Unconnected resource nodes must not be constructed")
    def execute(self, inputs):
        return {}
''', encoding="utf-8")
        self.manifest["node_paths"] = ["nodes"]
        self.manifest["workflow"]["nodes"].append(
            specification("unused", "packaged_unused", {"frame": connection(None, "frame")}))
        manager = ComponentManager(self.settings())
        self.assertEqual(manager.required_assets(), [])
        self.assertNotIn("unused", manager.status_metadata()["providers"])
        analyzer = manager.create_analyzer(.5)
        try:
            self.assertNotIn("unused", analyzer.nodes)
            self.assertEqual(analyzer.analyze(None, 0).alert_level, "normal")
        finally:
            analyzer.close()

    def test_unknown_or_incompatible_named_ports_and_cycles_fail_before_construction(self):
        cases = []
        for mutate in (
                lambda nodes: nodes[1]["connections"].update(detections=connection(None, "frame")),
                lambda nodes: nodes[1]["connections"].update(detections=connection("detect", "missing")),
                lambda nodes: nodes[1]["connections"].update(extra=connection(None, "frame")),
                lambda nodes: nodes[1]["connections"].clear(),
                lambda nodes: nodes[1].update(kind="missing_kind"),
                lambda nodes: nodes[1].update(id="detect")):
            manifest = configuration()
            mutate(manifest["workflow"]["nodes"])
            cases.append(manifest)
        cyclic = configuration()
        cyclic["workflow"]["nodes"] = [
            specification("one", RelayNode.kind, {"frame": connection("two", "frame")}),
            specification("two", RelayNode.kind, {"frame": connection("one", "frame")}),
            specification("final", BadOutputNode.kind, {"frame": connection("one", "frame")})]
        cases.append(cyclic)
        for manifest in cases:
            with self.subTest(workflow=manifest["workflow"]), self.assertRaises(ValueError):
                self.manifest = manifest
                ComponentManager(self.settings())
        self.assertEqual(DetectorNode.created, [])


if __name__ == "__main__":
    unittest.main()
