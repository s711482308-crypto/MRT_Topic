"""Motion and detection policy operate on an explicitly connected model."""

from server.nodes import (
    DetectionBatch,
    DetectionModel,
    FrameInput,
    FunctionNode,
    ModelWorker,
)

from .compat import normalize_legacy
from .config import YoloConfig
from .detector import create_detector, detect_frame


class YoloDetectionNode(FunctionNode):
    kind = "yolo_detection"
    title_key = "nodes.yolo_detection.title"
    category_key = "nodes.yolo_detection.category"
    category = "detection"
    config_type = YoloConfig
    output_port = "detections"
    capabilities = ("person_detection",)
    normalize_spec = staticmethod(normalize_legacy)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.worker = ModelWorker(
            lambda model: create_detector(model, config, confidence=context.confidence, frame_stride=context.frame_stride),
            prepare=lambda detector: detector.prepare())

    def detect(self, frame: FrameInput, model: DetectionModel) -> DetectionBatch:
        return detect_frame(frame, self.worker.get(model))

    def close(self):
        self.worker.close()

    def metrics(self):
        return self.worker.value.metrics() if self.worker.value is not None else {}
