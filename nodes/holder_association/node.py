"""Candidate-holder association consumes tracks without coupling to a tracker."""

from server.nodes import FrameAnalysis, FunctionNode, PersonTracks

from .association import HolderAssociation
from .config import AssociationConfig
from .overlap import OverlapAssociator


class HolderAssociationNode(FunctionNode):
    kind = "holder_association"
    title_key = "nodes.holder_association.title"
    category_key = "nodes.holder_association.category"
    category = "association"
    config_type = AssociationConfig
    output_port = "analysis"
    capabilities = ("holder_association",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.algorithm = HolderAssociation(OverlapAssociator(config.minimum_overlap), config.threat_memory_seconds)

    def detect(self, tracks: PersonTracks) -> FrameAnalysis:
        return self.algorithm.analyze(tracks)

    def close(self):
        self.algorithm.close()
