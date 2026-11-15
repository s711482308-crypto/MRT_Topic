"""Coordinate detection, run-local tracking and candidate-holder analysis.

Each instance owns detection, action, alert and event state for one video
timeline; its IDs do not represent cross-camera person identity.
"""

from __future__ import annotations

from math import isfinite
from typing import Any, Sequence

from server.types.components import (
    BaseActionRecognizer,
    BaseAlertPolicy,
    BaseAssociator,
    BaseDetector,
    BaseFrameAnalyzer,
    BaseTracker,
)
from server.types.contracts import AnalysisResult


class FrameAnalyzer(BaseFrameAnalyzer):
    """Coordinate injected components without selecting models or strategies."""

    def __init__(
        self,
        detector: BaseDetector,
        tracker: BaseTracker,
        associator: BaseAssociator,
        alert_policy: BaseAlertPolicy,
        action_recognizer: BaseActionRecognizer,
        person_labels: Sequence[str],
        threat_labels: Sequence[str],
        threat_memory_seconds: float,
    ):
        self.threat_memory_seconds = threat_memory_seconds
        self._detector = detector
        self._tracker = tracker
        self._associator = associator
        self._alert_policy = alert_policy
        self._actions = action_recognizer
        self._person_labels = frozenset(person_labels)
        self._threat_labels = frozenset(threat_labels)
        self._previous_holders = set()
        self._previous_objects = set()
        self._previous_violence = set()
        self._event_number = 0

    def needs_frame(self, timestamp: float) -> bool:
        return self._detector.needs_frame(timestamp) or self._actions.needs_frame(timestamp)

    def prepare(self) -> None:
        self._detector.prepare()
        self._actions.prepare()

    def close(self) -> None:
        try:
            self._detector.close()
        finally:
            self._actions.close()

    def metrics(self) -> dict[str, float | None]:
        return self._detector.metrics()

    def action_status(self) -> dict[str, Any]:
        return self._actions.status()

    def analyze(self, frame: Any, timestamp: float) -> AnalysisResult:
        if not isfinite(timestamp) or timestamp < 0:
            raise ValueError("Video timestamp must be finite and non-negative.")
        detections = self._detector.detect_at(frame, timestamp)
        people = [item for item in detections if item.label in self._person_labels]
        objects = [item for item in detections if item.label in self._threat_labels]
        identifiers = self._tracker.update([item.bbox for item in people], timestamp)
        persons = [
            {"id": identifier, "label": item.label, "bbox": list(item.bbox),
             "confidence": item.confidence, "holder": False, "marked": False}
            for identifier, item in zip(identifiers, people)
        ]
        holders = self._associator.associate(persons, objects)
        holder_ids = {identifier for identifier in holders if identifier is not None}
        for identifier in holder_ids:
            self._tracker.mark(identifier, timestamp, self.threat_memory_seconds)
        for person in persons:
            person["holder"] = person["id"] in holder_ids
            person["marked"] = person["holder"] or self._tracker.is_marked(
                person["id"], timestamp
            )
        object_results = [
            {"label": item.label, "bbox": list(item.bbox),
             "confidence": item.confidence, "holder_id": holder_id}
            for item, holder_id in zip(objects, holders)
        ]
        has_weapon_signal = bool(objects) or any(person["marked"] for person in persons)
        persons, action = self._actions.process(frame, persons, timestamp)
        violent_ids = {person["id"] for person in persons if person.get("violence")}
        level = self._alert_policy.evaluate(has_weapon_signal, bool(violent_ids))
        events = self._events(persons, object_results, violent_ids, timestamp, level)
        return AnalysisResult(
            persons=persons,
            objects=object_results,
            alert_level=level,
            timestamp=timestamp,
            weapon_detected=has_weapon_signal,
            events=events,
            action=action,
        )

    def _events(self, persons, objects, violent_ids, timestamp, level):
        """Emit signal edges once, using this frame's single policy decision."""
        holders = {person["id"] for person in persons if person["holder"]}
        object_keys = {(item["label"], item.get("holder_id")) for item in objects}
        events = []

        def emit(kind, label, track_id):
            self._event_number += 1
            events.append(dict(id=self._event_number, video_seconds=round(timestamp, 3),
                               track_id=track_id, kind=kind, label=label, level=level))

        for label, holder_id in object_keys - self._previous_objects:
            emit("weapon_detected", label, holder_id)
        for holder_id in holders - self._previous_holders:
            person = next(item for item in persons if item["id"] == holder_id)
            emit("holder_marked", person.get("label", ""), holder_id)
        for track_id in violent_ids - self._previous_violence:
            person = next(item for item in persons if item["id"] == track_id)
            emit("violence_detected", person.get("action_label") or "", track_id)
        self._previous_holders = holders
        self._previous_objects = object_keys
        self._previous_violence = violent_ids
        return events
