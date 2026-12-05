"""YOLO model deployment schema."""

from pydantic import Field
from server.nodes import NodeConfig


class YoloModelConfig(NodeConfig):
    path: str = Field(default="yolo26n.pt", min_length=1, json_schema_extra={
        "widget": "asset", "asset_kind": "model", "title_key": "nodes.yolo_model.model_path", "extensions": [".pt", ".onnx"]})
    image_size: int = Field(default=640, ge=32, json_schema_extra={"title_key": "nodes.yolo_model.image_size"})
    device: str | None = Field(default=None, json_schema_extra={"title_key": "nodes.yolo_model.device"})
