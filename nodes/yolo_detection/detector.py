"""Detection policy adapter; borrowed models remain owned by their provider."""

from server.nodes import DetectionBatch, FrameInput
from server.types.components import BaseDetector

from .model import YoloModel
from .motion import MotionDetector


def create_detector(model, config, *, confidence, frame_stride):
    """Build source-local detection policy around the connected model."""
    detector = YoloDetector(confidence=confidence if config.confidence is None else config.confidence,
                            labels=config.labels, model=model)
    if config.motion.enabled:
        motion = config.motion.model_dump(exclude={"enabled"})
        motion["detection_stride"] = motion["detection_stride"] or frame_stride
        return MotionDetector(detector, **motion)
    return detector


def detect_frame(frame: FrameInput, detector: BaseDetector) -> DetectionBatch:
    return DetectionBatch(frame, detector.detect_at(frame.frame, frame.timestamp))


class YoloDetector(BaseDetector):
    def __init__(self, model_path=None, confidence=.35, image_size=640, device="cpu", *,
                 labels, torch_threads=4, model_factory=None, model=None):
        if isinstance(labels, str) or not labels or any(not isinstance(label, str) or not label.strip() for label in labels):
            raise ValueError("Configured YOLO labels must be a non-empty sequence of names.")
        if type(torch_threads) is not int or torch_threads < 1:
            raise ValueError("torch_threads must be a positive integer")
        self.labels = tuple(dict.fromkeys(label.strip().lower() for label in labels))
        self.confidence = confidence
        self._owns_model = model is None
        self.model = model if model is not None else YoloModel(model_path, image_size, device, torch_threads, model_factory)

    def prepare(self):
        if self._owns_model:
            self.model.prepare()

    def detect(self, frame):
        return self.model.predict(frame, confidence=self.confidence, labels=self.labels)

    def close(self):
        if self._owns_model:
            self.model.close()
