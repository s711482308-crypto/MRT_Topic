"""Source-local IDs from one-to-one box matching."""

from typing import Sequence

from server.types.components import BaseTracker
from server.types.contracts import Box
from server.types.workflow import DetectionBatch, PersonTracks
from server.utils.geometry import area, intersection

from .config import TrackingConfig
from .types import TrackState


def box_iou(first: Sequence[float], second: Sequence[float]) -> float:
    intersection_area = intersection(first, second)
    union = area(first) + area(second) - intersection_area
    return intersection_area / union if union else 0.0


def track_people(detections: DetectionBatch, config: TrackingConfig, tracker: BaseTracker) -> PersonTracks:
    """Assign source-local person IDs while keeping objects and the original frame."""
    people = [item for item in detections.detections if item.label in config.person_labels]
    identifiers = tracker.update([item.bbox for item in people], detections.frame.timestamp)
    persons = [dict(id=identifier, label=item.label, bbox=list(item.bbox), confidence=item.confidence,
                    holder=False, marked=False) for identifier, item in zip(identifiers, people)]
    objects = [item for item in detections.detections if item.label in config.object_labels]
    return PersonTracks(detections.frame, persons, objects)


class IoUTracker(BaseTracker):
    """Assign IDs with one-to-one overlap matching for a single video timeline."""

    def __init__(self, minimum_iou: float = 0.25, max_absence_seconds: float = 2.0):
        self.minimum_iou = minimum_iou
        self.max_absence_seconds = max_absence_seconds
        self._tracks: dict[int, TrackState] = {}
        self._next_id = 1

    def update(self, boxes: Sequence[Box], timestamp: float) -> list[int]:
        self._tracks = {
            identifier: track for identifier, track in self._tracks.items()
            if timestamp - track.last_seen <= self.max_absence_seconds
        }
        candidates = sorted(
            ((box_iou(box, track.bbox), index, identifier)
             for index, box in enumerate(boxes)
             for identifier, track in self._tracks.items()),
            reverse=True,
        )
        assignments: dict[int, int] = {}
        used_tracks: set[int] = set()
        for score, index, identifier in candidates:
            if score < self.minimum_iou:
                break
            if index not in assignments and identifier not in used_tracks:
                assignments[index] = identifier
                used_tracks.add(identifier)

        result = []
        for index, box in enumerate(boxes):
            box = tuple(box)
            identifier = assignments.get(index)
            if identifier is None:
                identifier = self._next_id
                self._next_id += 1
                self._tracks[identifier] = TrackState(box, timestamp)
            track = self._tracks[identifier]
            track.bbox = box
            track.last_seen = timestamp
            result.append(identifier)
        return result

