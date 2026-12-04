"""Strict node schemas, aliases and legacy settings parsing."""

import json
import unittest
from copy import deepcopy
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from node_settings_fixtures import NodeSettingsFixture
from pydantic import AliasChoices, Field, ValidationError
from server.api.node_assets import node_asset_router
from server.nodes import (
    AnalysisResult,
    FrameAnalysis,
    FrameInput,
    NodeConfig,
    WorkflowNode,
)
from server.nodes.registry import NodeRegistry
from server.services.node_assets import NodeAssetService

from nodes.onnx_action.compat import LegacyActionConfig
from nodes.onnx_reid.compat import LegacyOnnxReIDConfig
from nodes.yolo_detection.compat import LegacyYoloConfig


class NodeSchemaTests(NodeSettingsFixture, unittest.TestCase):
    def test_legacy_and_nested_settings_have_identical_values_without_mutating_input(self):
        cases = (
            (LegacyYoloConfig, {"model_path": "weights.pt", "confidence": .4, "image_size": 320,
                          "device": "cpu", "labels": ["person"], "torch_threads": 2,
                          "motion": {"enabled": False}},
             {"model": {"path": "weights.pt", "confidence": .4, "image_size": 320,
                        "device": "cpu", "labels": ["person"], "torch_threads": 2},
              "motion": {"enabled": False}}),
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
        for config_type in (LegacyYoloConfig, LegacyActionConfig, LegacyOnnxReIDConfig):
            with self.subTest(config=config_type.__name__):
                value = {"model_path": "same.onnx", "model": {"path": "same.onnx"}}
                with self.assertRaisesRegex(ValidationError, "Both model_path and model.path"):
                    config_type.model_validate(value)

    def test_nested_models_keep_strict_types_limits_and_unknown_field_rejection(self):
        cases = (
            (LegacyYoloConfig, {"model": {"image_size": "640"}}),
            (LegacyYoloConfig, {"model": {"confidence": float("nan")}}),
            (LegacyYoloConfig, {"model": {"labels": [" "]}}),
            (LegacyYoloConfig, {"model": {"unknown": 1}}),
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
        for kind in ("settings_yolo", "settings_action", "settings_reid"):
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
