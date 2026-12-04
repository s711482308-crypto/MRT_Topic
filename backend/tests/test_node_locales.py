"""Node packages own catalog translations without model allocation or core labels."""

import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from server.app import create_app
from server.core.config import Settings
from server.nodes.registry import NodeRegistry

NODE_SOURCE = '''from server.nodes import FrameAnalysis, FrameInput, WorkflowNode

class FirstNode(WorkflowNode):
    kind = "locale_fixture"
    title_key = "nodes.locale_fixture.title"
    category_key = "nodes.locale_fixture.category"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def __init__(self, config, context):
        raise AssertionError("Catalog discovery must not allocate a model")

    def execute(self, inputs):
        return {}

class SecondNode(FirstNode):
    kind = "locale_fixture_second"
'''


class NodeLocaleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.package = self.root / "nodes" / "locale_fixture"
        self.package.mkdir(parents=True)
        (self.package / "__init__.py").write_text(
            'from .node import FirstNode, SecondNode\n__all__ = ["FirstNode", "SecondNode"]\n',
            encoding="utf-8")
        (self.package / "node.py").write_text(NODE_SOURCE, encoding="utf-8")
        self.locales = self.package / "locales.json"
        self.translations = {"en": {"nodes.locale_fixture.title": "External node",
                                    "nodes.locale_fixture.category": "External analysis"},
                             "zh-TW": {"nodes.locale_fixture.title": "外部節點"}}
        self.write_locales(self.translations)
        self.configuration = dict(
            input={"queue_capacity": 2}, defaults={"confidence": .35, "device": "cpu"},
            node_paths=["nodes"],
            workflow={"nodes": [dict(id="result", kind="locale_fixture", config={},
                                     connections={"frame": {"node_id": None, "port": "frame"}})],
                      "outputs": {"analysis": {"node_id": "result", "port": "analysis"}}})
        self.manifest = self.root / "assets" / "backend" / "pipeline.json"
        self.manifest.parent.mkdir(parents=True)
        self.write_manifest(self.configuration)

    def tearDown(self):
        self.temporary.cleanup()

    def write_locales(self, translations):
        self.locales.write_text(json.dumps(translations, ensure_ascii=False), encoding="utf-8")

    def write_manifest(self, configuration):
        self.manifest.write_text(json.dumps(configuration), encoding="utf-8")

    def test_package_exports_share_one_table_and_reload_keeps_active_snapshot(self):
        reads = []
        read_bytes = Path.read_bytes

        def capture(path):
            if path == self.locales:
                reads.append(path)
            return read_bytes(path)

        with patch.object(Path, "read_bytes", capture):
            registry = NodeRegistry(Settings(root=self.root))
        self.assertEqual(reads, [self.locales])
        first, second = registry.catalog()
        self.assertEqual(first["title_key"], "nodes.locale_fixture.title")
        self.assertEqual(first["category_key"], "nodes.locale_fixture.category")
        self.assertEqual(first["locales"], self.translations)
        self.assertEqual(second["locales"], self.translations)
        first["locales"]["en"].clear()
        self.assertEqual(registry.catalog()[0]["locales"], self.translations)

        app = create_app(Settings(root=self.root))
        with TestClient(app) as client:
            manager = app.state.service.components
            old_provider = manager.registry.providers["locale_fixture"]
            original = self.manifest.read_bytes()
            changed = deepcopy(self.translations)
            changed["en"]["nodes.locale_fixture.title"] = "Updated package text"
            self.write_locales(changed)
            response = client.post("/api/pipeline/reload", json={})
            self.assertEqual(response.status_code, 200, response.text)
            catalog = response.json()["catalog"]
            self.assertEqual(catalog[0]["locales"], changed)
            self.assertIs(app.state.service.components, manager)
            self.assertIs(manager.registry.providers["locale_fixture"], old_provider)
            self.assertEqual(manager.catalog()[0]["locales"], self.translations)
            self.assertEqual(registry.catalog()[0]["locales"], self.translations)
            self.assertEqual(self.manifest.read_bytes(), original)
            # The locale bytes participate in the external package snapshot.
            self.assertIsNot(NodeRegistry(Settings(root=self.root)).providers["locale_fixture"], old_provider)

    def test_invalid_or_duplicate_translations_return_machine_readable_error_without_writes(self):
        app = create_app(Settings(root=self.root))
        cases = ['[]', '{"en": []}', '{"en": {"label": 3}}', '{"en": {"label": null}}',
                 '{"en": {"label": "first", "label": "second"}}', '{"en": {}, "en": {}}', '{']
        with TestClient(app) as client:
            manager = app.state.service.components
            original = self.manifest.read_bytes()
            for invalid in cases:
                with self.subTest(locales=invalid):
                    self.locales.write_text(invalid, encoding="utf-8")
                    response = client.post("/api/pipeline/reload", json={})
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertEqual(response.json()["detail"]["code"], "pipeline_configuration_invalid")
                    self.assertIn("locales.json", response.json()["detail"]["detail"])
                    self.assertIs(app.state.service.components, manager)
                    self.assertEqual(self.manifest.read_bytes(), original)

    def test_explicit_provider_reads_defining_package_and_legacy_has_no_project_translation(self):
        configuration = deepcopy(self.configuration)
        configuration.pop("node_paths")
        configuration["node_providers"] = ["locale_fixture.node:FirstNode", "locale_fixture:SecondNode"]
        self.write_manifest(configuration)
        sys.path.insert(0, str(self.package.parent))
        try:
            registry = NodeRegistry(Settings(root=self.root))
            self.assertTrue(all(item["locales"] == self.translations for item in registry.catalog()))
            self.write_locales({"en": {"nodes.locale_fixture.title": "Canonical update"}})
            updated = NodeRegistry(Settings(root=self.root)).catalog()
            self.assertEqual(updated[0]["locales"]["en"]["nodes.locale_fixture.title"], "Canonical update")
            self.assertEqual(registry.catalog()[0]["locales"], self.translations)
        finally:
            sys.path.remove(str(self.package.parent))
            for name in tuple(sys.modules):
                if name == "locale_fixture" or name.startswith("locale_fixture."):
                    sys.modules.pop(name)

        standalone = self.root / "legacy.py"
        standalone.write_text(NODE_SOURCE, encoding="utf-8")
        (self.root / "locales.json").write_text('{"en": "not a node table"}', encoding="utf-8")
        configuration.pop("node_providers")
        configuration["node_paths"] = ["legacy.py"]
        self.write_manifest(configuration)
        self.assertTrue(all(item["locales"] == {} for item in NodeRegistry(Settings(root=self.root)).catalog()))


if __name__ == "__main__":
    unittest.main()
