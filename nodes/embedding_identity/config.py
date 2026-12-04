"""Strict group-local candidate matcher configuration."""

from pydantic import Field, model_validator
from server.nodes import NodeConfig


class EmbeddingIdentityConfig(NodeConfig):
    minimum_similarity: float = Field(default=.88, ge=-1, le=1, json_schema_extra={"title_key": "nodes.embedding_identity.minimum_similarity"})
    ambiguity_margin: float = Field(default=.05, ge=0, le=2, json_schema_extra={"title_key": "nodes.embedding_identity.ambiguity_margin"})
    gallery_ttl_seconds: float = Field(default=30, gt=0, json_schema_extra={"title_key": "nodes.embedding_identity.gallery_ttl_seconds"})
    local_ttl_seconds: float = Field(default=2, gt=0, json_schema_extra={"title_key": "nodes.embedding_identity.local_ttl_seconds"})
    max_identities: int = Field(default=256, ge=1, json_schema_extra={"title_key": "nodes.embedding_identity.max_identities"})
    max_local_tracks: int = Field(default=1024, ge=1, json_schema_extra={"title_key": "nodes.embedding_identity.max_local_tracks"})
    template_weight: float = Field(default=.2, ge=0, le=1, json_schema_extra={"title_key": "nodes.embedding_identity.template_weight"})

    @model_validator(mode="after")
    def validate_expiry(self):
        if self.local_ttl_seconds > self.gallery_ttl_seconds:
            raise ValueError("local_ttl_seconds must not exceed gallery_ttl_seconds")
        return self
