"""Detection policy adapter; borrowed models remain owned by their provider."""

from server.nodes import DetectionBatch, DetectionModel, FrameInput
from server.types.components import BaseDetector

from .fall_recovery import FallenPersonRecovery
from .motion import MotionDetector


def create_detector(model, config, *, confidence, frame_stride):
    """Build source-local detection policy around the connected model."""
    detector = ObjectDetector(model, confidence=confidence if config.confidence is None else config.confidence,
                              labels=config.labels)
    if config.motion.enabled:
        motion = config.motion.model_dump(exclude={"enabled", "fallen_person_recovery"})
        motion["detection_stride"] = motion["detection_stride"] or frame_stride
        if config.motion.fallen_person_recovery and config.motion.execution_mode == "complete" and detector.labels == ("person",):
            detector = FallenPersonRecovery(detector)
        return MotionDetector(detector, **motion)
    return detector


def detect_frame(frame: FrameInput, detector: BaseDetector) -> DetectionBatch:
    return DetectionBatch(frame, detector.detect_at(frame.frame, frame.timestamp))


class ObjectDetector(BaseDetector):
    def __init__(self, model: DetectionModel, *, confidence=.35, labels):
        self.labels = tuple(labels)
        self.confidence = confidence
        self.model = model

    def detect(self, frame):
        return self.model.predict(frame, confidence=self.confidence, labels=self.labels)

    def detect_batch(self, frames, *, confidence):
        detected = self.model.predict_batch(frames, confidence=confidence, labels=self.labels)
        if len(detected) != len(frames):
            raise ValueError("Detection model returned a different batch size")
        return detected
