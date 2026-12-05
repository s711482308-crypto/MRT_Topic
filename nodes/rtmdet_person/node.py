"""RTMDet person model provider for the workbench detection port."""

from server.nodes import DetectionModel, ModelProviderNode

from .config import RTMDetPersonConfig
from .model import RTMDetPersonModel


class RTMDetPersonModelNode(ModelProviderNode[DetectionModel]):
    kind = "rtmdet_person_model"
    title_key = "nodes.rtmdet_person.title"
    category_key = "nodes.rtmdet_person.category"
    config_type = RTMDetPersonConfig
    resource_fields = ("path",)
    output_ports = {"model": DetectionModel}

    def create_model(self):
        return RTMDetPersonModel(self.context.asset_path(self.config.path),
                                 self.config.device or self.context.device, self.config.intra_op_threads)
