"""Discover and reload node snapshots without import-time side effects."""

import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path

import server
from component_fixtures import (
    EXTERNAL_NODE,
    ComponentFixture,
    connection,
    specification,
)
from server.components.manager import ComponentManager


class ComponentDiscoveryTests(ComponentFixture, unittest.TestCase):
    def test_node_paths_discover_new_kinds_and_keep_existing_snapshot_after_reload(self):
        directory = self.root / "nodes"
        directory.mkdir()
        path = directory / "custom.py"
        path.write_text(EXTERNAL_NODE, encoding="utf-8")
        self.manifest["node_providers"] = []
        self.manifest["node_paths"] = ["nodes"]
        self.manifest["workflow"]["nodes"] = [specification(
            "final", "external_one", {"frame": connection(None, "frame")})]
        original = ComponentManager(self.settings())
        analyzer = original.create_analyzer(.5)
        try:
            stamp = path.stat()
            path.write_text(EXTERNAL_NODE.replace("external_one", "external_two").replace('"first"', '"later"'),
                            encoding="utf-8")
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.manifest["workflow"]["nodes"][0]["kind"] = "external_two"
            refreshed = ComponentManager(self.settings())
            self.assertIn("external_two", refreshed.registry.providers)
            self.assertNotIn("external_two", original.registry.providers)
            self.assertEqual(analyzer.analyze(None, 0).persons[0]["marker"], "first")
            updated = refreshed.create_analyzer(.5)
            try:
                self.assertEqual(updated.analyze(None, 0).persons[0]["marker"], "later")
            finally:
                updated.close()
        finally:
            analyzer.close()

    def test_package_helper_reload_uses_updated_helper_without_mutating_existing_instances(self):
        directory = self.root / "nodes" / "external"
        directory.mkdir(parents=True)
        initializer = directory / "__init__.py"
        initializer.write_text("from .helper import MARKER\n" + EXTERNAL_NODE.replace('marker = "first"', "marker = MARKER"),
                               encoding="utf-8")
        helper = directory / "helper.py"
        helper.write_text('MARKER = "first"\n', encoding="utf-8")
        self.manifest["node_providers"] = []
        self.manifest["node_paths"] = ["nodes"]
        self.manifest["workflow"]["nodes"] = [specification(
            "final", "external_one", {"frame": connection(None, "frame")})]
        original = ComponentManager(self.settings())
        analyzer = original.create_analyzer(.5)
        try:
            stamp = helper.stat()
            helper.write_text('MARKER = "later"\n', encoding="utf-8")
            os.utime(helper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            refreshed = ComponentManager(self.settings())
            updated = refreshed.create_analyzer(.5)
            try:
                self.assertEqual(analyzer.analyze(None, 0).persons[0]["marker"], "first")
                self.assertEqual(updated.analyze(None, 0).persons[0]["marker"], "later")
                self.assertIsNot(refreshed.registry.providers["external_one"], original.registry.providers["external_one"])
            finally:
                updated.close()
        finally:
            analyzer.close()

    def test_library_import_does_not_load_application_or_create_resources(self):
        script = '''import importlib.abc
import sys
from pathlib import Path
class BlockApplication(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "app" or fullname.startswith("app."):
            raise ImportError("No application providers")
sys.meta_path.insert(0, BlockApplication())
before = set(Path.cwd().rglob("*"))
from server.nodes import WorkflowNode, FrameInput, NodeConfig
from server.components.manager import ComponentManager
from server.app import create_app
assert callable(create_app)
assert not any(name in sys.modules for name in ("torch", "ultralytics", "onnxruntime", "mmaction"))
assert set(Path.cwd().rglob("*")) == before
'''
        process = subprocess.run([sys.executable, "-c", script], cwd=self.root, capture_output=True, text=True,
                                 env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), timeout=15)
        self.assertEqual(process.returncode, 0, process.stderr)
        for path in Path(server.__file__).resolve().parent.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imports = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.append(node.module)
            self.assertFalse(any(name == "app" or name.startswith("app.") for name in imports), str(path))


if __name__ == "__main__":
    unittest.main()
