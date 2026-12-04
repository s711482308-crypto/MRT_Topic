"""Execute source-aware graphs with shared state and rollback ownership."""

import unittest

import component_fixtures as fixtures
from component_fixtures import (
    BadOutputNode,
    ComponentFixture,
    ConnectedOptionalNode,
    DetectorNode,
    FinalNode,
    JoinNode,
    OmitNode,
    OptionalNode,
    RollbackNode,
    RollbackSharedNode,
    SharedNode,
    connection,
    specification,
)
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


if __name__ == "__main__":
    unittest.main()
