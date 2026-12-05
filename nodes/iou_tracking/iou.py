"""Source-local IDs from one-to-one box matching."""

from typing import Sequence

from server.types.components import BaseTracker
from server.types.contracts import Box
from server.types.workflow import DetectionBatch
from server.utils.geometry import area, intersection

from .config import TrackingConfig
from .matching import assign_by_overlap
from .types import GeometricTracks, TrackObservation, TrackState

MOTION_WINDOW_SECONDS = .4
PROJECTION_HORIZON_SECONDS = .2
CONTINUATION_MINIMUM_IOU = .4


def box_iou(first: Sequence[float], second: Sequence[float]) -> float:
    intersection_area = intersection(first, second)
    if not intersection_area:
        return 0.0
    union = area(first) + area(second) - intersection_area
    return intersection_area / union if union else 0.0


def _project_box(track: TrackState, timestamp: float, minimum_samples: int = 2) -> Box | None:
    """Project the observed box using a short, bounded center trajectory."""
    gap = timestamp - track.last_seen
    if not 0 < gap <= MOTION_WINDOW_SECONDS:
        return None
    samples = [(time - track.last_seen, x, y) for time, x, y in track.centers
               if track.last_seen - time <= MOTION_WINDOW_SECONDS]
    if len(samples) < minimum_samples:
        return None
    mean_time = sum(time for time, _, _ in samples) / len(samples)
    centered = [(time - mean_time, x, y) for time, x, y in samples]
    variance = sum(time * time for time, _, _ in centered)
    if variance <= 1e-12:
        return None
    scale = min(gap, PROJECTION_HORIZON_SECONDS) / variance
    left, top, right, bottom = track.bbox
    width, height = right - left, bottom - top
    dx = max(-width, min(width, scale * sum(time * x for time, x, _ in centered)))
    dy = max(-height, min(height, scale * sum(time * y for time, _, y in centered)))
    return left + dx, top + dy, right + dx, bottom + dy


def track_people(detections: DetectionBatch, config: TrackingConfig, tracker: BaseTracker) -> GeometricTracks:
    """Assign source-local person IDs while keeping objects and the original frame."""
    people = [item for item in detections.detections if item.label in config.person_labels]
    threshold = config.minimum_new_confidence
    continuation = {i for i, item in enumerate(people)
                    if threshold is not None and not item.recovered and item.confidence < threshold}
    if isinstance(tracker, IoUTracker):
        identifiers = tracker.update([item.bbox for item in people], detections.frame.timestamp,
                                     recovered={index for index, item in enumerate(people) if item.recovered},
                                     continuation=continuation)
    else:
        people = [item for i, item in enumerate(people) if not item.recovered and i not in continuation]
        continuation = set()
        identifiers = tracker.update([item.bbox for item in people], detections.frame.timestamp)
    persons = []
    for index, (identifier, item) in enumerate(zip(identifiers, people)):
        if identifier is None:
            continue
        person = dict(id=identifier, label=item.label, bbox=list(item.bbox), confidence=item.confidence,
                      holder=False, marked=False)
        if item.recovered:
            person["detection_recovered"] = True
        elif index in continuation:
            person["tracking_continuation"] = True
        persons.append(person)
    objects = [item for item in detections.detections if item.label in config.object_labels]
    retained = (tracker.observations() if isinstance(tracker, IoUTracker) else
                {person["id"]: TrackObservation(tuple(person["bbox"]), detections.frame.timestamp) for person in persons})
    return GeometricTracks(detections.frame, persons, objects, retained)


class IoUTracker(BaseTracker):
    """Assign IDs using observed overlap and bounded motion predictions."""

    def __init__(self, minimum_iou: float = 0.25, max_absence_seconds: float = 2.0):
        self.minimum_iou = minimum_iou
        self.max_absence_seconds = max_absence_seconds
        self._tracks: dict[int, TrackState] = {}
        self._next_id = 1
        self._previous_timestamp: float | None = None

    def observations(self) -> dict[int, TrackObservation]:
        return {identifier: TrackObservation(track.bbox, track.last_seen) for identifier, track in self._tracks.items()}

    def update(self, boxes: Sequence[Box], timestamp: float, *, recovered=frozenset(),
               continuation=frozenset()) -> list[int | None]:
        self._tracks = {
            identifier: track for identifier, track in self._tracks.items()
            if timestamp - track.last_seen <= self.max_absence_seconds
        }
        previous = self._previous_timestamp
        self._previous_timestamp = timestamp
        projections = {}
        if previous is not None and timestamp > previous:
            for identifier, track in self._tracks.items():
                if track.last_seen > previous:
                    continue
                minimum_samples = 2 if track.last_seen < previous else 3
                prediction = _project_box(track, timestamp, minimum_samples)
                if prediction is not None:
                    projections[identifier] = prediction
        elif previous is not None and timestamp < previous:
            for track in self._tracks.values():
                track.centers.clear()
        # Treat older overlap-only links as fallback candidates. A retained
        # track must not steal a detection from a recent compatible track.
        recent = {identifier for identifier, track in self._tracks.items()
                  if 0 <= timestamp - track.last_seen <= MOTION_WINDOW_SECONDS}
        recent_candidates, older_candidates, recovery_choices = [], [], {}
        continuation_candidates = []
        continuation_iou = max(self.minimum_iou, CONTINUATION_MINIMUM_IOU)
        for index, box in enumerate(boxes):
            for identifier, track in self._tracks.items():
                score = box_iou(box, track.bbox)
                if index in continuation:
                    if identifier in recent and score >= continuation_iou:
                        continuation_candidates.append((score, index, identifier))
                    continue
                prediction = projections.get(identifier)
                if prediction is not None and (index not in recovered or track.last_seen != previous):
                    score = (score + box_iou(box, prediction)) / 2
                if score >= self.minimum_iou:
                    if index in recovered:
                        regular = track.last_regular_seen
                        if regular is not None and 0 <= timestamp - regular <= MOTION_WINDOW_SECONDS:
                            recovery_choices.setdefault(index, []).append(identifier)
                        continue
                    candidates = recent_candidates if identifier in recent else older_candidates
                    candidates.append((score, index, identifier))
        assignments: dict[int, int] = {}
        claims: set[int] = set()
        assign_by_overlap(recent_candidates, assignments, claims)
        assign_by_overlap(older_candidates, assignments, claims)
        for index, choices in recovery_choices.items():
            if len(choices) == 1 and choices[0] not in claims:
                identifier = choices[0]
                assignments[index] = identifier
                claims.add(identifier)

        for _, index, identifier in sorted(continuation_candidates, reverse=True):
            if index not in assignments and identifier not in claims:
                assignments[index] = identifier
                claims.add(identifier)

        secondary = recovered | continuation
        result = []
        for index, box in enumerate(boxes):
            box = tuple(box)
            identifier = assignments.get(index)
            if identifier is None:
                if index in secondary:
                    result.append(None)
                    continue
                identifier = self._next_id
                self._next_id += 1
                self._tracks[identifier] = TrackState(box, timestamp)
            track = self._tracks[identifier]
            track.bbox = box
            track.last_seen = timestamp
            if index not in secondary:
                track.last_regular_seen = timestamp
            left, top, right, bottom = box
            sample = (timestamp, (left + right) / 2, (top + bottom) / 2)
            if track.centers and track.centers[-1][0] == timestamp:
                track.centers[-1] = sample
            else:
                track.centers.append(sample)
            result.append(identifier)
        return result

