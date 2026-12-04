"""Explicit source-owned action model resource."""

from server.nodes import ActionModel, ModelProviderNode

from .config import ActionModelConfig
from .model import OnnxActionModel


class ActionModelNode(ModelProviderNode[ActionModel]):
    kind = "action_model"
    title_key = "nodes.action_model.title"
    category_key = "nodes.action_model.category"
    config_type = ActionModelConfig
    output_ports = {"model": ActionModel}

    def create_model(self):
        return OnnxActionModel(*(self.context.asset_path(value) for value in
            (self.config.path, self.config.label_path, self.config.config_path)))
