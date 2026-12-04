"""Explicit ONNX embedding resource; crop and identity policy live downstream."""

from server.nodes import EmbeddingModel, ModelProviderNode

from .config import ReIDModelConfig
from .model import OnnxEmbeddingModel


class ReIDModelNode(ModelProviderNode[EmbeddingModel]):
    kind = "reid_model"
    title_key = "nodes.reid_model.title"
    category_key = "nodes.reid_model.category"
    config_type = ReIDModelConfig
    output_ports = {"model": EmbeddingModel}
    resource_fields = ("path", "config_path")

    def create_model(self):
        return OnnxEmbeddingModel(self.context.asset_path(self.config.path),
            self.context.asset_path(self.config.config_path), intra_op_threads=self.config.intra_op_threads)
