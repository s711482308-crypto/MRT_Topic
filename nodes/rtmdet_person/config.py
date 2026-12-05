"""Deployment settings for the one-class RTMDet-m ONNX graph."""

from pydantic import Field
from server.nodes import NodeConfig


class RTMDetPersonConfig(NodeConfig):
    path: str = Field(default="rtmdet-m-person.onnx", min_length=1, json_schema_extra={
        "widget": "asset", "asset_kind": "model", "extensions": [".onnx"],
        "title_key": "nodes.rtmdet_person.path"})
    device: str | None = Field(default=None, min_length=1, json_schema_extra={
        "title_key": "nodes.rtmdet_person.device"})
    intra_op_threads: int = Field(default=4, ge=1, json_schema_extra={
        "title_key": "nodes.rtmdet_person.intra_op_threads"})
