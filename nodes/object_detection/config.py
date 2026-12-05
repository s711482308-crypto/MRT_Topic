"""Object detection and motion policy schemas."""

from typing import Literal

from pydantic import Field, field_validator, model_validator
from server.nodes import NodeConfig


class MotionConfig(NodeConfig):
    enabled: bool = Field(default=True, json_schema_extra={"title_key": "nodes.object_detection.enabled"})
    execution_mode: Literal["complete", "latest"] = Field(default="complete", json_schema_extra={"title_key": "nodes.object_detection.execution_mode", "enum_labels": {"complete": "nodes.object_detection.modeComplete", "latest": "nodes.object_detection.modeLatest"}})
    detection_stride: int | None = Field(default=None, ge=1, le=12, json_schema_extra={"title_key": "nodes.object_detection.detection_stride"})
    working_width: int = Field(default=320, ge=16, json_schema_extra={"title_key": "nodes.object_detection.working_width"})
    history_frames: int = Field(default=90, ge=2, json_schema_extra={"title_key": "nodes.object_detection.history_frames"})
    history_seconds: float = Field(default=1.5, gt=0, json_schema_extra={"title_key": "nodes.object_detection.history_seconds"})
    max_detection_age: float = Field(default=1.0, gt=0, json_schema_extra={"title_key": "nodes.object_detection.max_detection_age"})
    feature_count: int = Field(default=24, ge=1, json_schema_extra={"title_key": "nodes.object_detection.feature_count"})
    min_features: int = Field(default=4, ge=1, json_schema_extra={"title_key": "nodes.object_detection.min_features"})
    flow_error: float = Field(default=1.5, gt=0, json_schema_extra={"title_key": "nodes.object_detection.flow_error"})
    scene_change_threshold: float = Field(default=45.0, gt=0, json_schema_extra={"title_key": "nodes.object_detection.scene_change_threshold"})
    fallen_person_recovery: bool = Field(default=False, json_schema_extra={"title_key": "nodes.object_detection.fallen_person_recovery"})

    @model_validator(mode="after")
    def feature_capacity(self):
        if self.feature_count < self.min_features:
            raise ValueError("feature_count must cover min_features")
        return self


class ObjectDetectionConfig(NodeConfig):
    confidence: float | None = Field(default=None, ge=0.05, le=0.95, json_schema_extra={"title_key": "nodes.object_detection.confidence"})
    labels: list[str] = Field(default_factory=lambda: ["person", "knife", "scissors"], min_length=1,
                              json_schema_extra={"title_key": "nodes.object_detection.labels"})
    motion: MotionConfig = Field(default_factory=MotionConfig, json_schema_extra={"title_key": "nodes.object_detection.motion"})

    @field_validator("labels")
    @classmethod
    def normalize_labels(cls, labels):
        if any(not label.strip() for label in labels):
            raise ValueError("labels must contain non-blank names")
        return list(dict.fromkeys(label.strip().lower() for label in labels))
