"""Compile and execute typed component graphs with scoped runtime ownership."""

import json
import unittest

import component_fixtures as fixtures
from component_fixtures import (
    BadOutputNode,
    BareResultNode,
    ComponentFixture,
    ConnectedOptionalNode,
    DetectorConfig,
    DetectorNode,
    FinalNode,
    JoinNode,
    OmitNode,
    OptionalNode,
    RelayNode,
    RequiredNestedConfig,
    RequiredNestedNode,
    RollbackNode,
    RollbackSharedNode,
    SharedNode,
    configuration,
    connection,
    specification,
)
from pydantic import ValidationError
from server.components.manager import ComponentManager
from server.types.stream import FramePacket


class ComponentExecutionTests(ComponentFixture, unittest.TestCase):
    def test_named_ports_execute_shared_ancestor_once_per_frame_and_preserve_stamp(self):
        self.manifest["workflow"]["nodes"][-1] = specification(
            "final", JoinNode.kind, {"left": connection("track", "tracks"), "right": connection("track", "tracks")})
        manager = ComponentManager(self.settings())
        analyzer = manager.create_analyzer(.61, 5)
        try:
            analyzer.prepare()
            frame = object()
            result = analyzer.analyze_packet(FramePacket(7, .7, frame, capture_timestamp=100.), "camera-a", "group")
            self.assertEqual(result.persons[0]["id"], 1)
            self.assertEqual(result.timestamp, .7)
            self.assertTrue(analyzer.nodes["final"].asserted_same_input)
            self.assertEqual([node.calls for node in analyzer.nodes.values()], [1, 1, 1])
            self.assertEqual(analyzer.nodes["detect"].context.confidence, .61)
            self.assertEqual(analyzer.nodes["detect"].context.frame_stride, 5)
            self.assertTrue(all(node.context.source_count == 1 for node in analyzer.nodes.values()))
            analyzer.analyze_packet(FramePacket(8, .8, frame, capture_timestamp=100.1), "camera-a", "group")
            self.assertEqual([node.calls for node in analyzer.nodes.values()], [2, 2, 2])
        finally:
            analyzer.close()
        self.assertTrue(all(node.closed == 1 for node in analyzer.nodes.values()))

    def test_omitted_outputs_skip_only_required_descendants(self):
        self.manifest["workflow"]["nodes"] = [
            specification("omit", OmitNode.kind, {"frame": connection(None, "frame")}),
            specification("branch", FinalNode.kind, {"tracks": connection("omit", "tracks")}),
            specification("final", OptionalNode.kind,
                          {"frame": connection(None, "frame"), "branch": connection("branch", "analysis")})]
        analyzer = ComponentManager(self.settings()).create_analyzer(.5)
        try:
            self.assertEqual(analyzer.analyze(None, 1).alert_level, "normal")
            self.assertEqual(analyzer.nodes["branch"].calls, 0)
            self.assertEqual(analyzer.nodes["final"].received, {"frame"})
        finally:
            analyzer.close()
        self.manifest["workflow"]["nodes"][-1]["kind"] = ConnectedOptionalNode.kind
        analyzer = ComponentManager(self.settings()).create_analyzer(.5)
        try:
            self.assertEqual(analyzer.analyze(None, 1).alert_level, "unknown")
            self.assertEqual(analyzer.nodes["final"].calls, 0)
        finally:
            analyzer.close()

    def test_only_group_scoped_state_is_shared_and_close_releases_each_owner(self):
        self.manifest["workflow"]["nodes"].append(
            specification("shared", SharedNode.kind, {"analysis": connection("final", "analysis")}))
        self.manifest["workflow"]["outputs"]["analysis"] = connection("shared", "analysis")
        manager = ComponentManager(self.settings())
        job = manager.create_job()
        first, second = job.create_analyzer(.5), job.create_analyzer(.5)
        try:
            self.assertIsNot(first.nodes["track"], second.nodes["track"])
            self.assertIs(first.nodes["shared"], second.nodes["shared"])
            for analyzer in (first, second):
                self.assertTrue(all(node.context.source_count is None for node in analyzer.nodes.values()))
            first.prepare()
            second.prepare()
            self.assertEqual(first.nodes["shared"].prepared, 1)
            self.assertEqual(first.analyze(None, 0).persons[0]["id"], 1)
            self.assertEqual(second.analyze(None, 0).persons[0]["id"], 1)
            self.assertEqual(first.nodes["shared"].calls, 2)
            first.close()
            second.close()
            self.assertEqual(first.nodes["shared"].closed, 0)
            job.close()
            self.assertEqual(first.nodes["shared"].closed, 1)
            with self.assertRaisesRegex(RuntimeError, "closed"):
                job.create_analyzer(.5)
            isolated = manager.create_analyzer(.5)
            try:
                self.assertIsNot(isolated.nodes["shared"], first.nodes["shared"])
            finally:
                isolated.close()
        finally:
            first.close()
            second.close()
            job.close()

    def test_invalid_runtime_types_ports_and_source_frame_identity_are_rejected(self):
        for mode, message in (("type", "invalid runtime type"), ("port", "undeclared output"),
                              ("stamp", "different source frame"), ("time", "timestamp")):
            with self.subTest(mode=mode):
                self.manifest["workflow"]["nodes"] = [specification(
                    "final", BadOutputNode.kind, {"frame": connection(None, "frame")}, dict(mode=mode))]
                analyzer = ComponentManager(self.settings()).create_analyzer(.5)
                try:
                    with self.assertRaisesRegex(ValueError, message):
                        analyzer.analyze_packet(FramePacket(0, 1., None, 100.), "camera", "group")
                finally:
                    analyzer.close()

    def test_intermediate_analysis_timestamp_is_rejected_before_stateful_descendant_executes(self):
        self.manifest["workflow"]["nodes"] = [
            specification("bad", BadOutputNode.kind, {"frame": connection(None, "frame")}, dict(mode="time")),
            specification("final", SharedNode.kind, {"analysis": connection("bad", "analysis")})]
        analyzer = ComponentManager(self.settings()).create_analyzer(.5)
        try:
            with self.assertRaisesRegex(ValueError, "timestamp"):
                analyzer.analyze_packet(FramePacket(0, 1., None, 100.), "camera", "group")
            self.assertEqual(analyzer.nodes["final"].calls, 0)
        finally:
            analyzer.close()

    def test_constructor_rollback_closes_all_completed_nodes_and_preserves_original_error(self):
        self.manifest["node_providers"].extend(
            f"{fixtures.__name__}:{provider.__name__}" for provider in (RollbackNode, RollbackSharedNode))
        self.manifest["workflow"]["nodes"] = [
            specification("first", RollbackNode.kind, {"frame": connection(None, "frame")}, dict(name="first")),
            specification("second", RollbackNode.kind, {"frame": connection("first", "frame")},
                          dict(name="second", close_fails=True)),
            specification("shared", RollbackSharedNode.kind, {"frame": connection("second", "frame")},
                          dict(name="shared", close_fails=True)),
            specification("failed", RollbackNode.kind, {"frame": connection("shared", "frame")},
                          dict(name="failed", constructor_fails=True)),
            specification("final", BadOutputNode.kind, {"frame": connection("failed", "frame")})]
        manager = ComponentManager(self.settings())
        with self.assertLogs("server.components", level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "original constructor failure"):
                manager.create_analyzer(.5)
        completed = {instance.config.name: instance.closed for instance in DetectorNode.created
                     if isinstance(instance, RollbackNode) and instance.config.name != "failed"}
        self.assertEqual(completed, dict(first=1, second=1, shared=1))


class ComponentCompilationTests(ComponentFixture, unittest.TestCase):
    def test_schema_and_strict_config_share_defaults_and_do_not_create_models(self):
        manager = ComponentManager(self.settings())
        item = next(item for item in manager.catalog() if item["kind"] == DetectorNode.kind)
        self.assertEqual(item["config_schema"]["additionalProperties"], False)
        self.assertEqual(item["config_schema"]["properties"]["confidence"]["minimum"], 0)
        self.assertEqual(item["default_config"], dict(confidence=.5, stride=2, labels=["person"]))
        self.assertEqual(item["input_ports"][0]["accepted_types"], ["FrameInput"])
        self.assertEqual(item["output_ports"], [dict(name="detections", type="DetectionBatch", is_analysis=False)])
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
