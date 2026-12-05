"""Non-constructing node packages and configuration transaction fixtures."""

import json
import tempfile
from pathlib import Path

from server.core.config import Settings
from server.services.pipeline import PipelineService

PACKAGE = '''from server.nodes import (AnalysisResult, DetectionBatch, FrameAnalysis,
    FrameInput, NodeConfig, PersonFeatures, PersonTracks, WorkflowNode)
from pydantic import Field
from nodes.object_detection.node import ObjectDetectionNode
from nodes.onnx_action.node import OnnxActionNode
from nodes.onnx_reid.node import OnnxReIDNode
from nodes.yolo_detection.model_node import YoloModelNode
from nodes.onnx_action.model_node import ActionModelNode
from nodes.onnx_reid.model_node import ReIDModelNode

def _no_construction(*args, **kwargs):
    raise AssertionError("Catalog and settings validation must not construct nodes or models")

class SettingsDetection(ObjectDetectionNode):
    kind = "settings_detection"
    __init__ = _no_construction

class SettingsAction(OnnxActionNode):
    kind = "settings_action"
    __init__ = _no_construction

class SettingsReID(OnnxReIDNode):
    kind = "settings_reid"
    __init__ = _no_construction

class SettingsYoloModel(YoloModelNode):
    __init__ = _no_construction

class SettingsActionModel(ActionModelNode):
    __init__ = _no_construction

class SettingsReIDModel(ReIDModelNode):
    __init__ = _no_construction

class SettingsRoot(WorkflowNode[FrameInput, FrameAnalysis]):
    kind = "settings_root"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    __init__ = _no_construction
    def detect(self, frame):
        return FrameAnalysis(frame, AnalysisResult([], [], "unknown", frame.timestamp))

class SettingsTracks(WorkflowNode[FrameInput, PersonTracks]):
    kind = "settings_tracks"
    input_ports = {"frame": FrameInput}
    output_ports = {"tracks": PersonTracks}
    __init__ = _no_construction
    def detect(self, frame):
        return PersonTracks(frame, [])

class SettingsFinal(WorkflowNode[object, FrameAnalysis]):
    kind = "settings_final"
    input_ports = {"value": (DetectionBatch, PersonFeatures)}
    output_ports = {"analysis": FrameAnalysis}
    __init__ = _no_construction
    def detect(self, value):
        return FrameAnalysis(value.frame, AnalysisResult([], [], "unknown", value.frame.timestamp))

class AliasedResources(NodeConfig):
    weights: str = Field(default="weights.onnx", alias="modelFile", json_schema_extra={
        "widget": "asset", "asset_kind": "model", "extensions": [".onnx"]})

class AliasedSettings(NodeConfig):
    resources: AliasedResources = Field(default_factory=AliasedResources, alias="modelSettings")

class SettingsAlias(WorkflowNode[FrameInput, FrameAnalysis]):
    kind = "settings_alias"
    config_type = AliasedSettings
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    resource_fields = ("resources.weights",)
    __init__ = _no_construction
    def detect(self, frame):
        return FrameAnalysis(frame, AnalysisResult([], [], "unknown", frame.timestamp))

__all__ = ["SettingsDetection", "SettingsAction", "SettingsReID", "SettingsYoloModel", "SettingsActionModel", "SettingsReIDModel", "SettingsRoot", "SettingsTracks", "SettingsFinal", "SettingsAlias"]
'''


class NodeSettingsFixture:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.path = self.root / "assets" / "backend" / "pipeline.json"
        self.path.parent.mkdir(parents=True)
        package = self.root / "nodes" / "settings_models"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(PACKAGE, encoding="utf-8")
        self.resources = package / "resources"
        self.resources.mkdir()
        self.configuration = {
            "input": {"queue_capacity": 3}, "defaults": {"confidence": .35, "device": "cpu"},
            "node_paths": ["nodes"],
            "workflow": {"nodes": [
                {"id": "root", "kind": "settings_root", "config": {},
                 "connections": {"frame": {"node_id": None, "port": "frame"}}},
                {"id": "tracks", "kind": "settings_tracks", "config": {},
                 "connections": {"frame": {"node_id": None, "port": "frame"}}},
                {"id": "detector__model", "kind": "yolo_model", "config": {"path": "detector.pt"}},
                {"id": "detector", "kind": "settings_detection",
                 "config": {"confidence": .4, "motion": {"enabled": False}},
                 "connections": {"frame": {"node_id": None, "port": "frame"},
                                 "model": {"node_id": "detector__model", "port": "model"}}},
                {"id": "actions", "kind": "settings_action",
                 "config": {"model_path": "action.onnx", "label_path": "labels.txt", "config_path": "action.json"},
                 "connections": {"analysis": {"node_id": "root", "port": "analysis"}}},
                {"id": "reid", "kind": "settings_reid",
                 "config": {"model_path": "reid.onnx", "config_path": "reid.json",
                            "batch_size": 4, "intra_op_threads": 1},
                 "connections": {"tracks": {"node_id": "tracks", "port": "tracks"}}}],
                "outputs": {"analysis": {"node_id": "root", "port": "analysis"}}}}
        self.path.write_text(json.dumps(self.configuration, indent=2), encoding="utf-8")
        self.settings = Settings(root=self.root)
        self.service = PipelineService(self.settings)

    @staticmethod
    def config_for(configuration, identifier):
        return next(node["config"] for node in configuration["workflow"]["nodes"] if node["id"] == identifier)
