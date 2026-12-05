"""Same-frame detection near a recently descending person."""

from dataclasses import dataclass

import cv2
from server.types.components import BaseDetector
from server.types.contracts import Detection
from server.utils.geometry import smaller_box_overlap

RECOVERY_SECONDS = .4
MINIMUM_REGION_SCORE = .30
MINIMUM_DESCENT_STEPS = 2


def _descending(previous, current):
    x1, y1, x2, y2 = current
    height = y2 - y1
    previous_height = previous[3] - previous[1]
    return (x2 - x1 >= .75 * height
            and y1 - previous[1] >= .05 * previous_height
            and y1 + y2 - previous[1] - previous[3] >= .05 * previous_height)


@dataclass(frozen=True)
class _Anchor:
    observation: Detection
    timestamp: float


class FallenPersonRecovery(BaseDetector):
    def __init__(self, detector):
        self.detector = detector
        self._previous = ()
        self._anchors = []

    def prepare(self):
        self.detector.prepare()

    def detect(self, frame):
        return self.detector.detect(frame)

    def detect_at(self, frame, timestamp):
        confirmed = self.detector.detect(frame)
        active = [anchor for anchor in self._anchors if 0 < timestamp - anchor.timestamp <= RECOVERY_SECONDS]
        missing = [anchor for anchor in active if all(
            smaller_box_overlap(anchor.observation.bbox, item.bbox) < .30 for item in confirmed)]
        next_anchors = list(missing)
        observed = []
        for item in confirmed:
            preceding = [steps for previous, steps in self._previous
                         if smaller_box_overlap(previous.bbox, item.bbox) >= .50 and _descending(previous.bbox, item.bbox)]
            steps = preceding[0] + 1 if len(preceding) == 1 else 0
            observed.append((item, steps))
            if steps >= MINIMUM_DESCENT_STEPS or any(
                    smaller_box_overlap(anchor.observation.bbox, item.bbox) >= .50 for anchor in active):
                next_anchors.append(_Anchor(item, timestamp))
        self._anchors, self._previous = next_anchors, observed
        if len(missing) == 1:
            candidate = self._recover(frame, missing[0].observation.bbox, confirmed)
            if candidate is not None:
                return [*confirmed, candidate]
        return confirmed

    def _recover(self, frame, anchor, confirmed):
        x, y, right, bottom = anchor
        width, height = right - x, bottom - y
        low = width >= 1.2 * height
        side, head, foot = (.12, .12, .69) if low else (.25, .21, .78)
        x1, y1 = max(0, int(x - side * width)), max(0, int(y - head * height))
        x2 = min(frame.shape[1], int(right + side * width))
        y2 = min(frame.shape[0], int(bottom + foot * height))
        crop = frame[y1:y2, x1:x2]
        crop_height, crop_width = crop.shape[:2]
        if min(crop_width, crop_height) < 2:
            return None
        candidates = []
        rotations = (cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_90_CLOCKWISE)
        images = tuple(cv2.rotate(crop, rotation) for rotation in rotations)
        results = self.detector.detect_batch(images, confidence=MINIMUM_REGION_SCORE)
        for rotation, observations in zip(rotations, results):
            for observation in observations:
                a, b, c, d = observation.bbox
                if rotation == cv2.ROTATE_90_COUNTERCLOCKWISE:
                    box = (x1 + crop_width - d, y1 + a, x1 + crop_width - b, y1 + c)
                else:
                    box = (x1 + b, y1 + crop_height - c, x1 + d, y1 + crop_height - a)
                left, top, right, bottom = box
                if (right - left < (bottom - top) * (1.0 if low else 1.15)
                        or bottom - top < .45 * height or smaller_box_overlap(anchor, box) < .4
                        or any(smaller_box_overlap(box, item.bbox) >= .30 for item in confirmed)):
                    continue
                candidates.append(Detection(observation.label, box, observation.confidence, recovered=True))
        return max(candidates, key=lambda item: item.confidence, default=None)

    def reset(self):
        self._previous = ()
        self._anchors.clear()

    def close(self):
        self.reset()
        self.detector.close()
