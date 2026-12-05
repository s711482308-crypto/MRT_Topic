"""Source-local tracking produces typed person tracks for downstream nodes."""

from server.nodes import DetectionBatch, FunctionNode

from .config import TrackingConfig
from .iou import IoUTracker, track_people
from .types import GeometricTracks


class IoUTrackingNode(FunctionNode):
    kind = "iou_tracking"
    title_key = "nodes.iou_tracking.title"
    category_key = "nodes.iou_tracking.category"
    category = "tracking"
    config_type = TrackingConfig
    output_port = "tracks"
    capabilities = ("tracking",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.tracker = IoUTracker(config.minimum_iou, config.max_absence_seconds)

    def detect(self, detections: DetectionBatch) -> GeometricTracks:
        return track_people(detections, self.config, self.tracker)
