"""Associate object detections with tracked people from the same source frame."""

from server.nodes import DetectionBatch, FrameAnalysis, PersonTracks, WorkflowNode

from .association import HolderAssociation
from .config import AssociationConfig
from .overlap import OverlapAssociator


class HolderAssociationNode(WorkflowNode[dict, FrameAnalysis]):
    kind = "holder_association"
    title_key = "nodes.holder_association.title"
    category_key = "nodes.holder_association.category"
    category = "association"
    config_type = AssociationConfig
    input_ports = {"tracks": PersonTracks, "objects": DetectionBatch}
    output_ports = {"analysis": FrameAnalysis}
    required_input_ports = ("tracks",)
    required_if_connected_input_ports = ("objects",)
    capabilities = ("holder_association",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.algorithm = HolderAssociation(OverlapAssociator(config.minimum_overlap), config.threat_memory_seconds)

    def _invoke(self, inputs: dict) -> FrameAnalysis:
        return self.detect(**inputs)

    def detect(self, tracks: PersonTracks, objects: DetectionBatch | None = None) -> FrameAnalysis:
        return self.algorithm.analyze(tracks, objects)

    def close(self):
        self.algorithm.close()
