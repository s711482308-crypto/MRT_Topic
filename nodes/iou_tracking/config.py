"""Source-local person tracking configuration."""

from pydantic import Field
from server.nodes import NodeConfig


class TrackingConfig(NodeConfig):
    minimum_new_confidence: float | None = Field(default=None, ge=0, le=1, json_schema_extra={
        "title_key": "nodes.iou_tracking.minimum_new_confidence"})
    minimum_iou: float = Field(default=0.25, ge=0, le=1, json_schema_extra={"title_key": "nodes.iou_tracking.minimum_iou"})
    max_absence_seconds: float = Field(default=2.0, gt=0, json_schema_extra={"title_key": "nodes.iou_tracking.max_absence_seconds"})
    person_labels: list[str] = Field(default_factory=lambda: ["person"], min_length=1, json_schema_extra={"title_key": "nodes.iou_tracking.person_labels"})
    object_labels: list[str] = Field(default_factory=lambda: ["knife", "scissors"], json_schema_extra={"title_key": "nodes.iou_tracking.object_labels"})
