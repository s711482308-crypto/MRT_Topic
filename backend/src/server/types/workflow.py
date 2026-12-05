"""Typed, memory-only values exchanged by workflow data ports."""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from .contracts import AnalysisResult, Detection


@dataclass(frozen=True)
class FrameInput:
    frame: Any
    timestamp: float
    source_id: str
    index: int = 0
    capture_timestamp: float | None = None
    group_id: str | None = None

    @property
    def identity(self):
        return self.source_id, self.index, self.timestamp, self.capture_timestamp, self.group_id

    @property
    def observed_at(self):
        return self.timestamp if self.capture_timestamp is None else self.capture_timestamp


@dataclass(frozen=True)
class DetectionBatch:
    frame: FrameInput
    detections: list[Detection]


@dataclass(frozen=True)
class PersonTracks:
    frame: FrameInput
    persons: list[dict[str, Any]]
    objects: list[Detection] = field(default_factory=list)


@dataclass(frozen=True)
class PersonFeatures:
    frame: FrameInput
    vectors: dict[int, Any]
    model_signature: str
    state: str = "ready"
    torso_vectors: dict[int, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FrameAnalysis:
    frame: FrameInput
    result: AnalysisResult


class PortConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    node_id: StrictStr | None
    port: StrictStr = Field(min_length=1, max_length=100)


class WorkflowNodeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: StrictStr = Field(min_length=1, max_length=100)
    kind: StrictStr = Field(min_length=1, max_length=100)
    config: dict[str, Any] = Field(default_factory=dict)
    connections: dict[str, PortConnection] = Field(default_factory=dict)


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    nodes: list[WorkflowNodeSpec] = Field(min_length=1, max_length=128)
    outputs: dict[str, PortConnection]


@dataclass(frozen=True)
class CompiledNode:
    id: str
    provider: Any
    config: Any
    connections: dict[str, PortConnection]

