"""Explicit source-owned YOLO model resource."""

from server.nodes import DetectionModel, ModelProviderNode

from .config import YoloModelConfig
from .model import YoloModel


class YoloModelNode(ModelProviderNode[DetectionModel]):
    kind = "yolo_model"
    title_key = "nodes.yolo_model.title"
    category_key = "nodes.yolo_model.category"
    config_type = YoloModelConfig
    output_ports = {"model": DetectionModel}
    resource_fields = ("path",)

    def create_model(self):
        return YoloModel(self.context.asset_path(self.config.path), self.config.image_size,
                         self.config.device or self.context.device, self.config.torch_threads)
