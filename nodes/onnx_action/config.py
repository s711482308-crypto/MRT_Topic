"""Strict action-model configuration."""

from typing import Literal

from pydantic import Field
from server.nodes import NodeConfig


class ActionModelConfig(NodeConfig):
    path: str = Field(default="stdet.onnx", min_length=1, json_schema_extra={
        "widget": "asset", "asset_kind": "model", "title_key": "nodes.onnx_action.model_path", "extensions": [".onnx"]})
    label_path: str = Field(default="ava_action_list.pbtxt", min_length=1, json_schema_extra={
        "widget": "asset", "asset_kind": "labels", "title_key": "nodes.onnx_action.label_path", "extensions": [".pbtxt", ".txt"]})
    config_path: str = Field(default="stdet.config.json", min_length=1, json_schema_extra={
        "widget": "asset", "asset_kind": "config", "title_key": "nodes.onnx_action.config_path", "extensions": [".json"]})


class ActionConfig(NodeConfig):
    execution_mode: Literal["complete", "latest"] | None = Field(default=None, json_schema_extra={"title_key": "nodes.onnx_action.execution_mode"})
    prediction_interval_seconds: float | None = Field(default=None, gt=0, json_schema_extra={"title_key": "nodes.onnx_action.prediction_interval_seconds"})
    result_ttl_seconds: float | None = Field(default=None, gt=0, json_schema_extra={"title_key": "nodes.onnx_action.result_ttl_seconds"})
    threshold: float | None = Field(default=None, gt=0, lt=1, json_schema_extra={"title_key": "nodes.onnx_action.threshold"})
    violence_label_ids: list[int] | None = Field(default=None, min_length=1, json_schema_extra={"title_key": "nodes.onnx_action.violence_label_ids"})
