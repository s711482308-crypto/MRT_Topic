"""Typed group-owned embedding association with explicit frame provenance."""

from server.nodes import FrameAnalysis, FunctionNode, PersonFeatures

from .association import EmbeddingIdentityAssociation
from .config import EmbeddingIdentityConfig


class EmbeddingIdentityNode(FunctionNode):
    kind = "embedding_identity"
    title_key = "nodes.embedding_identity.title"
    category_key = "nodes.embedding_identity.category"
    category = "tracking"
    scope = "group"
    config_type = EmbeddingIdentityConfig
    output_port = "analysis"
    capabilities = ("multicamera_tracking",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.association = EmbeddingIdentityAssociation(
            **config.model_dump(), reactivate_same_source=context.source_count == 1,
            source_progress=context.source_progress)

    def prepare(self):
        self.association.prepare()

    def detect(self, analysis: FrameAnalysis, features: PersonFeatures) -> FrameAnalysis:
        return self.association.associate(analysis, features)

    def close(self):
        self.association.close()
