"""Validate node schemas, migrate settings, and apply configuration atomically."""

import json
import unittest
from copy import deepcopy
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from node_settings_fixtures import NodeSettingsFixture
from pydantic import AliasChoices, Field, ValidationError
from server.api.node_assets import node_asset_router
from server.components.manager import ComponentManager
from server.core.errors import ServiceError
from server.nodes import (
    AnalysisResult,
    FrameAnalysis,
    FrameInput,
    NodeConfig,
    WorkflowNode,
)
from server.nodes.registry import NodeRegistry
from server.services.node_assets import NodeAssetService

from nodes.object_detection.config import ObjectDetectionConfig
from nodes.onnx_action.compat import LegacyActionConfig
from nodes.onnx_reid.compat import LegacyOnnxReIDConfig
from nodes.yolo_detection.config import YoloModelConfig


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
        self.assertEqual(self.config_for(normalized, "detector__model"), {"path": "detector.pt"})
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


class NodeSchemaTests(NodeSettingsFixture, unittest.TestCase):
    def test_legacy_and_nested_settings_have_identical_values_without_mutating_input(self):
        cases = (
            (LegacyActionConfig, {"model_path": "actions.onnx", "label_path": "actions.txt", "config_path": "deploy.json"},
             {"model": {"path": "actions.onnx", "label_path": "actions.txt", "config_path": "deploy.json"}}),
            (LegacyOnnxReIDConfig, {"model_path": "person.onnx", "config_path": "person.json",
                             "intra_op_threads": 1, "batch_size": 8, "minimum_crop_width": 5},
             {"model": {"path": "person.onnx", "config_path": "person.json", "intra_op_threads": 1},
              "batch_size": 8, "minimum_crop_width": 5}))
        for config_type, flat, nested in cases:
            with self.subTest(config=config_type.__name__):
                original_flat, original_nested = deepcopy(flat), deepcopy(nested)
                self.assertEqual(config_type.model_validate(flat).model_dump(), config_type.model_validate(nested).model_dump())
                self.assertEqual(flat, original_flat)
                self.assertEqual(nested, original_nested)

    def test_duplicate_legacy_and_nested_leaf_is_rejected_even_when_equal(self):
        for config_type in (LegacyActionConfig, LegacyOnnxReIDConfig):
            with self.subTest(config=config_type.__name__):
                value = {"model_path": "same.onnx", "model": {"path": "same.onnx"}}
                with self.assertRaisesRegex(ValidationError, "Both model_path and model.path"):
                    config_type.model_validate(value)

    def test_nested_models_keep_strict_types_limits_and_unknown_field_rejection(self):
        cases = (
            (YoloModelConfig, {"image_size": "640"}),
            (ObjectDetectionConfig, {"confidence": float("nan")}),
            (ObjectDetectionConfig, {"labels": [" "]}),
            (YoloModelConfig, {"unknown": 1}),
            (LegacyActionConfig, {"model": {"path": False}}),
            (LegacyActionConfig, {"model": {"unknown": 1}}),
            (LegacyOnnxReIDConfig, {"model": {"intra_op_threads": "2"}}),
            (LegacyOnnxReIDConfig, {"model": {"intra_op_threads": 0}}),
            (LegacyOnnxReIDConfig, {"batch_size": "4"}),
            (LegacyOnnxReIDConfig, {"model": {"unknown": 1}}))
        for config_type, value in cases:
            with self.subTest(config=config_type.__name__, value=value), self.assertRaises(ValidationError):
                config_type.model_validate(value)

    def test_catalog_separates_model_assets_from_logic_settings_and_requires_model_ports(self):
        catalog = {entry["kind"]: entry for entry in NodeRegistry(self.settings).catalog()}
        for kind in ("settings_detection", "settings_action", "settings_reid"):
            with self.subTest(kind=kind):
                descriptor = catalog[kind]
                self.assertNotIn("model", descriptor["config_schema"]["properties"])
                self.assertNotIn("path", descriptor["default_config"])
                self.assertTrue(next(port for port in descriptor["input_ports"] if port["name"] == "model")["required"])
                self.assertNotIn("model_path", descriptor["config_schema"]["properties"])
                self.assertNotIn("model_path", descriptor["default_config"])
        for kind in ("yolo_model", "action_model", "reid_model"):
            self.assertEqual(catalog[kind]["input_ports"], [])
            self.assertIn("path", catalog[kind]["config_schema"]["properties"])
            self.assertNotIn("model", catalog[kind]["config_schema"]["properties"])

    def test_aliased_nested_assets_round_trip_without_constructing_runtime_nodes(self):
        (self.resources / "weights.onnx").write_bytes(b"opaque model fixture")
        registry = NodeRegistry(self.settings)
        provider = registry.providers["settings_alias"]
        descriptor = next(item for item in registry.catalog() if item["kind"] == provider.kind)
        expected = {"modelSettings": {"modelFile": "weights.onnx"}}
        self.assertEqual(descriptor["default_config"], expected)
        self.assertIn("modelSettings", descriptor["config_schema"]["properties"])
        parsed = provider.config_type(resources={"weights": "weights.onnx"})
        self.assertEqual(parsed.model_dump(by_alias=True), expected)
        grouped = NodeConfig.group_settings({"modelSettings": parsed.resources, "oldThreshold": .5},
                                           "modelSettings", {"oldThreshold": "threshold"})
        self.assertEqual(grouped, {"modelSettings": {"modelFile": "weights.onnx", "threshold": .5}})

        configured = deepcopy(self.configuration)
        configured["workflow"]["nodes"].append({
            "id": "alias", "kind": provider.kind, "config": {"resources": {"weights": "weights.onnx"}},
            "connections": {"frame": {"node_id": None, "port": "frame"}}})
        configured["workflow"]["outputs"]["analysis"] = {"node_id": "alias", "port": "analysis"}
        self.path.write_text(json.dumps(configured), encoding="utf-8")
        snapshot = self.service.snapshot()
        self.assertEqual(self.config_for(snapshot["configuration"], "alias"), expected)
        settings, manager = self.service.replace(snapshot["configuration"], snapshot["revision"])
        self.assertEqual(self.config_for(settings.pipeline, "alias"), expected)
        self.assertEqual(manager.required_assets(), [self.resources / "weights.onnx"])
        self.assertEqual(manager.nodes["alias"].config.resources.weights, "weights.onnx")
        self.assertEqual(self.service.snapshot()["configuration"], settings.pipeline)

        app = FastAPI()
        app.include_router(node_asset_router(NodeAssetService(settings)))
        with TestClient(app) as client:
            response = client.get("/api/node-assets", params=[
                ("node_kind", provider.kind), ("field", "modelSettings"), ("field", "modelFile")])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([item["path"] for item in response.json()["assets"]], ["weights.onnx"])

    def test_registry_rejects_aliases_that_cannot_use_one_wire_field_name(self):
        class DifferentAliases(NodeConfig):
            value: str = Field(default="test", validation_alias="incoming", serialization_alias="outgoing")

        class MultipleAliases(NodeConfig):
            value: str = Field(default="test", validation_alias=AliasChoices("first", "second"))

        class InvalidAliasNode(WorkflowNode[FrameInput, FrameAnalysis]):
            kind = "invalid_alias"
            input_ports = {"frame": FrameInput}
            output_ports = {"analysis": FrameAnalysis}

            def detect(self, frame):
                return FrameAnalysis(frame, AnalysisResult([], [], "unknown", frame.timestamp))

        registry = NodeRegistry(self.settings)
        for config_type in (DifferentAliases, MultipleAliases):
            with self.subTest(config=config_type.__name__):
                InvalidAliasNode.config_type = config_type
                with self.assertRaisesRegex(ValueError, "same simple alias"):
                    registry.register(InvalidAliasNode)

    def test_registry_rejects_unimplemented_and_malformed_typed_nodes(self):
        class Unimplemented(WorkflowNode):
            kind = "unimplemented"
            input_ports = {"frame": FrameInput}
            output_ports = {"analysis": FrameAnalysis}

        class MissingTypes(Unimplemented):
            kind = "missing_types"

            def detect(self, data):
                return data

        class BadRuntimeType(WorkflowNode[FrameInput, FrameAnalysis]):
            kind = "bad_runtime_type"
            input_type = "FrameInput"
            input_ports = {"frame": FrameInput}
            output_ports = {"analysis": FrameAnalysis}

            def detect(self, data):
                return data

        class BadPortType(WorkflowNode[FrameInput, FrameAnalysis]):
            kind = "bad_port_type"
            input_ports = {"frame": "FrameInput"}
            output_ports = {"analysis": FrameAnalysis}

            def detect(self, data):
                return data

        class AnyRuntimeType(WorkflowNode[FrameInput, FrameAnalysis]):
            kind = "any_runtime_type"
            input_type = Any
            input_ports = {"frame": FrameInput}
            output_ports = {"analysis": FrameAnalysis}

            def detect(self, data):
                return data

        class AnyPortType(WorkflowNode[FrameInput, FrameAnalysis]):
            kind = "any_port_type"
            input_ports = {"frame": Any}
            output_ports = {"analysis": FrameAnalysis}

            def detect(self, data):
                return data

        registry = NodeRegistry(self.settings)
        for provider in (Unimplemented, MissingTypes, BadRuntimeType, BadPortType, AnyRuntimeType, AnyPortType):
            with self.subTest(provider=provider.__name__), self.assertRaises(ValueError):
                registry.register(provider)

if __name__ == "__main__":
    unittest.main()
