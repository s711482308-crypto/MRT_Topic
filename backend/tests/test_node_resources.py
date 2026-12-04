"""Node-owned resources stay portable, isolated and outside source snapshots."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filesystem_fixtures import directory_link
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.nodes import NodeContext
from server.nodes.registry import NodeRegistry

NODE_SOURCE = '''from server.nodes import AnalysisResult, FrameAnalysis, FrameInput, NodeConfig, WorkflowNode

class Config(NodeConfig):
    model_path: str = "model.bin"

class ResourceNode(WorkflowNode):
    kind = "resource_kind_unrelated_to_directory"
    config_type = Config
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    resource_fields = ("model_path",)
    constructions = 0

    def __init__(self, config, context):
        super().__init__(config, context)
        type(self).constructions += 1

    def execute(self, inputs):
        frame = inputs["frame"]
        marker = self.context.asset_path(self.config.model_path).read_text()
        return {"analysis": FrameAnalysis(frame, AnalysisResult([{"id": 1, "marker": marker}], [], "normal", frame.timestamp))}

class SharedPackageNode(ResourceNode):
    kind = "second_kind_in_same_package"
'''


class NodeResourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.package = self.root / "nodes" / "portable_package"
        implementation = self.package / "implementation"
        implementation.mkdir(parents=True)
        (implementation / "__init__.py").write_text("", encoding="utf-8")
        (implementation / "node.py").write_text(NODE_SOURCE, encoding="utf-8")
        (self.package / "__init__.py").write_text(
            'from .implementation.node import ResourceNode, SharedPackageNode\n'
            '__all__ = ["ResourceNode", "SharedPackageNode"]\n', encoding="utf-8")
        self.resources = self.package / "resources"
        self.manifest = self.root / "assets" / "backend" / "pipeline.json"
        self.manifest.parent.mkdir(parents=True)
        self.configuration = dict(
            input={"queue_capacity": 2}, defaults={"confidence": .35, "device": "cpu"},
            node_paths=["nodes"], workflow={"nodes": [dict(
                id="result", kind="resource_kind_unrelated_to_directory", config={},
                connections={"frame": {"node_id": None, "port": "frame"}})],
                "outputs": {"analysis": {"node_id": "result", "port": "analysis"}}})

    def tearDown(self):
        self.temporary.cleanup()

    def settings(self):
        self.manifest.write_text(json.dumps(self.configuration), encoding="utf-8")
        return Settings(root=self.root)

    def test_discovered_package_root_is_shared_and_renaming_package_preserves_config_and_execution(self):
        manager = ComponentManager(self.settings())
        self.assertFalse(self.resources.exists())
        self.assertEqual(manager.registry.resource_root("resource_kind_unrelated_to_directory"), self.resources)
        self.assertEqual(manager.registry.resource_root("second_kind_in_same_package"), self.resources)
        self.assertEqual(manager.required_assets(), [self.resources / "model.bin"])
        self.assertFalse(manager.status_metadata()["model_available"])
        self.assertTrue(all(provider.constructions == 0 for provider in manager.registry.providers.values()))

        self.resources.mkdir()
        (self.resources / "model.bin").write_text("package-owned", encoding="utf-8")
        original_configuration = json.dumps(self.configuration, sort_keys=True)
        renamed = self.root / "nodes" / "completely_different_name"
        self.package.rename(renamed)
        moved = ComponentManager(self.settings())
        self.assertEqual(json.dumps(self.configuration, sort_keys=True), original_configuration)
        self.assertEqual(moved.required_assets(), [renamed / "resources" / "model.bin"])
        self.assertTrue(moved.status_metadata()["model_available"])
        analyzer = moved.create_analyzer(.5)
        try:
            self.assertEqual(analyzer.nodes["result"].context.resource_root, renamed / "resources")
            self.assertEqual(analyzer.analyze(None, 1).persons[0]["marker"], "package-owned")
        finally:
            analyzer.close()

    def test_resources_are_neither_read_nor_hashed_as_package_source(self):
        self.resources.mkdir()
        (self.resources / "model.bin").write_bytes(b"opaque model")
        (self.resources / "uploaded.py").write_text("not valid python !!!", encoding="utf-8")
        (self.resources / "locales.json").write_text("not valid json", encoding="utf-8")
        settings = self.settings()
        read_bytes = Path.read_bytes

        def source_only(path):
            self.assertFalse(path.is_relative_to(self.resources), f"Resource bytes entered source discovery: {path}")
            return read_bytes(path)

        with patch.object(Path, "read_bytes", source_only):
            before = NodeRegistry(settings)
            before.catalog()
            (self.resources / "model.bin").write_bytes(b"new model")
            (self.resources / "uploaded.py").write_text("changed invalid python", encoding="utf-8")
            after = NodeRegistry(settings)
        self.assertIs(before.providers["resource_kind_unrelated_to_directory"],
                      after.providers["resource_kind_unrelated_to_directory"])
        self.assertTrue(all(provider.constructions == 0 for provider in after.providers.values()))

    def test_explicit_provider_uses_its_defining_package_without_constructing_resources(self):
        package = self.root / "canonical_resource_fixture"
        package.mkdir()
        (package / "__init__.py").write_text(NODE_SOURCE, encoding="utf-8")
        self.configuration.pop("node_paths")
        self.configuration["node_providers"] = ["canonical_resource_fixture:ResourceNode"]
        sys.path.insert(0, str(self.root))
        try:
            manager = ComponentManager(self.settings())
            self.assertEqual(manager.registry.resource_root("resource_kind_unrelated_to_directory"),
                             package / "resources")
            self.assertEqual(manager.required_assets(), [package / "resources" / "model.bin"])
            self.assertEqual(manager.registry.providers["resource_kind_unrelated_to_directory"].constructions, 0)
            self.assertFalse((package / "resources").exists())
        finally:
            sys.path.remove(str(self.root))
            sys.modules.pop("canonical_resource_fixture", None)

    def test_apply_and_runtime_reject_cross_package_paths_absolute_names_and_traversal(self):
        self.resources.mkdir()
        manager = ComponentManager(self.settings())
        context = manager.node_context(manager.nodes["result"].provider)
        for value in ("../other/resources/model.bin", "uploads/../../other.bin", "..\\other.bin",
                      str(self.root / "outside.bin"), "C:\\private\\model.bin", "C:relative.bin", ""):
            with self.subTest(path=value):
                self.configuration["workflow"]["nodes"][0]["config"]["model_path"] = value
                with self.assertRaises(ValueError):
                    ComponentManager(self.settings())
                with self.assertRaises(ValueError):
                    context.asset_path(value)
        self.assertEqual(context.asset_path("uploads/version/model.bin"),
                         self.resources / "uploads" / "version" / "model.bin")

    def test_resource_root_and_nested_link_cannot_redirect_to_another_node(self):
        other = self.root / "nodes" / "other_package" / "resources"
        other.mkdir(parents=True)
        (other / "private.bin").write_text("private", encoding="utf-8")
        settings = self.settings()
        registry = NodeRegistry(settings)
        bound_root = registry.resource_root("resource_kind_unrelated_to_directory")
        with directory_link(self.resources, other):
            self.assertEqual(registry.resource_root("resource_kind_unrelated_to_directory"), self.resources)
            with self.assertRaisesRegex(ValueError, "redirected"):
                NodeContext(settings, resource_root=bound_root).asset_path("private.bin")
            with self.assertRaisesRegex(ValueError, "redirected"):
                ComponentManager(settings)
        self.resources.mkdir()
        link = self.resources / "borrowed"
        with directory_link(link, other):
            with self.assertRaisesRegex(ValueError, "inside its package resources"):
                NodeContext(settings, resource_root=bound_root).asset_path("borrowed/private.bin")

    def test_legacy_standalone_without_resources_runs_but_cannot_bind_global_assets(self):
        standalone = self.root / "legacy.py"
        standalone.write_text(NODE_SOURCE.replace('resource_fields = ("model_path",)', 'resource_fields = ()')
                              .replace('marker = self.context.asset_path(self.config.model_path).read_text()',
                                       'marker = "legacy"'), encoding="utf-8")
        self.configuration["node_paths"] = ["legacy.py"]
        manager = ComponentManager(self.settings())
        self.assertIsNone(manager.registry.resource_root("resource_kind_unrelated_to_directory"))
        self.assertEqual(manager.required_assets(), [])
        analyzer = manager.create_analyzer(.5)
        try:
            self.assertEqual(analyzer.analyze(None, 0).persons[0]["marker"], "legacy")
            with self.assertRaisesRegex(ValueError, "node package"):
                analyzer.nodes["result"].context.asset_path("model.bin")
        finally:
            analyzer.close()


if __name__ == "__main__":
    unittest.main()
