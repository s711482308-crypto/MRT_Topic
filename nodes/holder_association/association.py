"""Source-local holder evidence and its configured memory window."""

from copy import deepcopy

from server.types.components import BaseAssociator
from server.types.contracts import AnalysisResult
from server.types.workflow import DetectionBatch, FrameAnalysis, PersonTracks


class HolderAssociation:
    """Enrich copied tracks using a geometric strategy and retained holder marks."""

    def __init__(self, associator: BaseAssociator, threat_memory_seconds: float):
        self.associator = associator
        self.threat_memory_seconds = threat_memory_seconds
        self.marks = {}

    def analyze(self, tracks: PersonTracks, detected_objects: DetectionBatch | None = None) -> FrameAnalysis:
        if detected_objects is not None and detected_objects.frame.identity != tracks.frame.identity:
            raise ValueError("Person tracks and object detections must refer to the same source frame")
        detections = tracks.objects if detected_objects is None else detected_objects.detections
        timestamp = tracks.frame.timestamp
        persons = deepcopy(tracks.persons)
        holders = self.associator.associate(persons, detections)
        holder_ids = {identifier for identifier in holders if identifier is not None}
        self.marks = {identifier: until for identifier, until in self.marks.items() if until > timestamp}
        for identifier in holder_ids:
            self.marks[identifier] = timestamp + self.threat_memory_seconds
        for person in persons:
            person["holder"] = person["id"] in holder_ids
            person["marked"] = person["holder"] or person["id"] in self.marks
        objects = [dict(label=item.label, bbox=list(item.bbox), confidence=item.confidence, holder_id=holder)
                   for item, holder in zip(detections, holders)]
        result = AnalysisResult(persons, objects, "unknown", timestamp, weapon_detected=bool(objects))
        return FrameAnalysis(tracks.frame, result)

    def close(self):
        self.marks.clear()
