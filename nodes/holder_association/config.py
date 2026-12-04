"""Configuration for candidate object holders and source-local mark memory."""

from pydantic import Field
from server.nodes import NodeConfig


class AssociationConfig(NodeConfig):
    minimum_overlap: float = Field(default=0.15, ge=0, le=1, json_schema_extra={"title_key": "nodes.holder_association.minimum_overlap"})
    threat_memory_seconds: float = Field(default=3.0, ge=0, json_schema_extra={"title_key": "nodes.holder_association.threat_memory_seconds"})
