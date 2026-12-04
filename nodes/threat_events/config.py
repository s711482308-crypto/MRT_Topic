"""Configuration schema for independently replaceable alert and event policy."""

from pydantic import Field, model_validator
from server.nodes import NodeConfig


class ThreatConfig(NodeConfig):
    levels: dict[str, str] = Field(default_factory=lambda: {"none": "normal", "single": "alert", "combined": "extreme"}, json_schema_extra={"title_key": "nodes.threat_events.levels"})

    @model_validator(mode="after")
    def required_levels(self):
        if set(self.levels) != {"none", "single", "combined"}:
            raise ValueError("levels requires exactly none, single and combined")
        if not all(self.levels.values()):
            raise ValueError("levels must contain non-empty strings")
        return self
