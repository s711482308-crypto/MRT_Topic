"""Motion and detection policy operate on an explicitly connected model."""

from server.nodes import (
    DetectionBatch,
    DetectionModel,
    FrameInput,
    FunctionNode,
    ModelWorker,
)

from .config import ObjectDetectionConfig
from .detector import create_detector, detect_frame


class ObjectDetectionNode(FunctionNode):
    kind = "object_detection"
    title_key = "nodes.object_detection.title"
    category_key = "nodes.object_detection.category"
    category = "detection"
    config_type = ObjectDetectionConfig
    output_port = "detections"
    capabilities = ("person_detection",)

    @classmethod
    def capabilities_for(cls, config: ObjectDetectionConfig) -> tuple[str, ...]:
        return cls.capabilities if "person" in config.labels else ()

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
