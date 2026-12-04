"""Node configuration migrations, revisions and atomic resource validation."""

import json
import unittest
from copy import deepcopy

from fastapi import FastAPI
from fastapi.testclient import TestClient
from node_settings_fixtures import NodeSettingsFixture
from server.api.node_assets import node_asset_router
from server.components.manager import ComponentManager
from server.core.errors import ServiceError
from server.services.node_assets import NodeAssetService


class NodeConfigurationTests(NodeSettingsFixture, unittest.TestCase):
    def test_snapshot_migrates_for_editor_without_writing_or_constructing_nodes(self):
        before = self.path.read_bytes()
        original = deepcopy(self.configuration)
        snapshot = self.service.snapshot()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.configuration, original)
        normalized = snapshot["configuration"]
        detector = self.config_for(normalized, "detector")
        self.assertNotIn("model", detector)
        self.assertEqual(detector["confidence"], .4)
        self.assertFalse(detector["motion"]["enabled"])
        self.assertEqual(self.config_for(normalized, "detector__model"), {
            "path": "detector.pt", "image_size": 640, "device": None, "torch_threads": 4})
        self.assertEqual(self.config_for(normalized, "actions__model"), {
            "path": "action.onnx", "label_path": "labels.txt", "config_path": "action.json"})
        self.assertEqual(self.config_for(normalized, "reid__model"), {
            "path": "reid.onnx", "config_path": "reid.json", "intra_op_threads": 1})
        self.assertEqual(self.config_for(normalized, "reid")["batch_size"], 4)
        self.assertNotIn("model", self.config_for(normalized, "reid"))
        for identifier in ("detector", "actions", "reid"):
            node = next(node for node in normalized["workflow"]["nodes"] if node["id"] == identifier)
            self.assertEqual(node["connections"]["model"], {"node_id": identifier + "__model", "port": "model"})
        self.assertEqual(self.service.snapshot()["configuration"], normalized)

    def test_revision_tracks_saved_representation_even_when_normalized_values_match(self):
        before = self.service.snapshot()
        self.path.write_text(json.dumps(before["configuration"]), encoding="utf-8")
        after = self.service.snapshot()
        self.assertEqual(after["configuration"], before["configuration"])
        self.assertNotEqual(after["revision"], before["revision"])
        with self.assertRaises(ServiceError) as rejected:
            self.service.replace(before["configuration"], before["revision"])
        self.assertEqual(rejected.exception.code, "pipeline_revision_conflict")

    def test_apply_writes_canonical_settings_atomically_without_mutating_caller(self):
        snapshot = self.service.snapshot()
        supplied = deepcopy(self.configuration)
        original = deepcopy(supplied)
        settings, components = self.service.replace(supplied, snapshot["revision"])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(supplied, original)
        self.assertEqual(saved, snapshot["configuration"])
        self.assertEqual(settings.pipeline, saved)
        self.assertEqual(components.settings.pipeline, saved)
        self.assertEqual(self.service.snapshot()["configuration"], saved)

    def test_invalid_config_is_retained_for_repair_and_apply_preserves_saved_file(self):
        invalid = deepcopy(self.configuration)
        self.config_for(invalid, "detector")["image_size"] = "repair-me"
        self.path.write_text(json.dumps(invalid), encoding="utf-8")
        before = self.path.read_bytes()
        snapshot = self.service.snapshot()
        self.assertEqual(self.config_for(snapshot["configuration"], "detector"), self.config_for(invalid, "detector"))
        with self.assertRaises(ServiceError) as rejected:
            self.service.replace(snapshot["configuration"], snapshot["revision"])
        self.assertEqual(rejected.exception.code, "pipeline_configuration_invalid")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob(".pipeline-*.tmp")), [])

    def test_model_provider_resources_resolve_inside_the_discovered_package(self):
        canonical = self.service.snapshot()["configuration"]
        for identifier, port, expected in (
                ("detector", "detections", ["detector.pt"]),
                ("reid", "features", ["reid.onnx", "reid.json"])):
            with self.subTest(node=identifier):
                configured = deepcopy(canonical)
                configured["workflow"]["nodes"].append({"id": "final", "kind": "settings_final", "config": {},
                    "connections": {"value": {"node_id": identifier, "port": port}}})
                configured["workflow"]["outputs"]["analysis"] = {"node_id": "final", "port": "analysis"}
                manager = ComponentManager(self.settings.with_pipeline(configured))
                self.assertEqual(manager.required_assets(), [self.resources / name for name in expected])

    def test_model_provider_resource_path_escape_is_rejected_before_atomic_apply(self):
        snapshot = self.service.snapshot()
        before = self.path.read_bytes()
        for identifier, field in (("detector", "path"), ("reid", "path"), ("reid", "config_path")):
            with self.subTest(node=identifier, field=field):
                configured = deepcopy(snapshot["configuration"])
                self.config_for(configured, identifier + "__model")[field] = "../outside.onnx"
                with self.assertRaises(ServiceError) as rejected:
                    self.service.replace(configured, snapshot["revision"])
                self.assertEqual(rejected.exception.code, "pipeline_configuration_invalid")
                self.assertEqual(self.path.read_bytes(), before)

    def test_optional_action_assets_are_checked_for_path_escape_without_becoming_required(self):
        snapshot = self.service.snapshot()
        before = self.path.read_bytes()
        for field in ("path", "config_path", "label_path"):
            with self.subTest(field=field):
                configured = deepcopy(snapshot["configuration"])
                self.config_for(configured, "actions__model")[field] = "../outside.onnx"
                with self.assertRaises(ValueError):
                    ComponentManager(self.settings.with_pipeline(configured))
                with self.assertRaises(ServiceError) as rejected:
                    self.service.replace(configured, snapshot["revision"])
                self.assertEqual(rejected.exception.code, "pipeline_configuration_invalid")
                self.assertEqual(self.path.read_bytes(), before)

        configured = deepcopy(snapshot["configuration"])
        configured["workflow"]["outputs"]["analysis"] = {"node_id": "actions", "port": "analysis"}
        manager = ComponentManager(self.settings.with_pipeline(configured))
        self.assertEqual(manager.required_assets(), [])
        self.assertTrue(manager.status_metadata()["model_available"])
        self.assertIn("actions", manager.active_order)
        self.assertFalse((self.resources / "action.onnx").exists())

    def test_model_provider_asset_endpoint_uses_its_own_root_field(self):
        (self.resources / "weights.pt").write_bytes(b"opaque model fixture")
        (self.resources / "deploy.json").write_text("{}", encoding="utf-8")
        app = FastAPI()
        app.include_router(node_asset_router(NodeAssetService(self.settings)))
        with TestClient(app) as client:
            response = client.get("/api/node-assets", params=[
                ("node_kind", "yolo_model"), ("field", "path")])
        self.assertEqual(response.status_code, 200)
        listing = response.json()
        self.assertEqual(listing["asset_kind"], "model")
        self.assertEqual([item["path"] for item in listing["assets"]], ["weights.pt"])
        self.assertIn(".pt", listing["extensions"])

    def test_disconnected_model_is_rejected_without_reintroducing_default_models(self):
        snapshot = self.service.snapshot()
        before = self.path.read_bytes()
        configured = deepcopy(snapshot["configuration"])
        detector = next(node for node in configured["workflow"]["nodes"] if node["id"] == "detector")
        del detector["connections"]["model"]
        with self.assertRaises(ServiceError) as rejected:
            self.service.replace(configured, snapshot["revision"])
        self.assertEqual(rejected.exception.code, "pipeline_configuration_invalid")
        self.assertIn("model", rejected.exception.detail)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
