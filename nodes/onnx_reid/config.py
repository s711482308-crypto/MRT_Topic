"""Strict deployment and crop configuration for person embeddings."""

from pydantic import Field
from server.nodes import NodeConfig


class ReIDModelConfig(NodeConfig):
    path: str = Field(default="reid-osnet-x0_25-msmt17.onnx", min_length=1,
                            json_schema_extra={"widget": "asset", "asset_kind": "model", "title_key": "nodes.onnx_reid.model_path", "extensions": [".onnx"]})
    config_path: str = Field(default="reid-osnet-x0_25-msmt17.json", min_length=1,
                             json_schema_extra={"widget": "asset", "asset_kind": "config", "title_key": "nodes.onnx_reid.config_path", "extensions": [".json"]})
    intra_op_threads: int = Field(default=2, ge=1, json_schema_extra={"title_key": "nodes.onnx_reid.intra_op_threads"})


class OnnxReIDConfig(NodeConfig):
    batch_size: int = Field(default=16, ge=1, json_schema_extra={"title_key": "nodes.onnx_reid.batch_size"})
    torso_features: bool = Field(default=False, json_schema_extra={"title_key": "nodes.onnx_reid.torso_features"})
    minimum_crop_pixels: int = Field(default=64, ge=1, json_schema_extra={"title_key": "nodes.onnx_reid.minimum_crop_pixels"})
    minimum_crop_width: int = Field(default=4, ge=1, json_schema_extra={"title_key": "nodes.onnx_reid.minimum_crop_width"})
    minimum_crop_height: int = Field(default=8, ge=1, json_schema_extra={"title_key": "nodes.onnx_reid.minimum_crop_height"})


