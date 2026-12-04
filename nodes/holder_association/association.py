"""Source-local holder evidence and its configured memory window."""

from copy import deepcopy

from server.types.components import BaseAssociator
from server.types.contracts import AnalysisResult
from server.types.workflow import FrameAnalysis, PersonTracks


class HolderAssociation:
    """Enrich copied tracks using a geometric strategy and retained holder marks."""

    def __init__(self, associator: BaseAssociator, threat_memory_seconds: float):
        self.associator = associator
        self.threat_memory_seconds = threat_memory_seconds
        self.marks = {}

    def analyze(self, tracks: PersonTracks) -> FrameAnalysis:
        timestamp = tracks.frame.timestamp
        persons = deepcopy(tracks.persons)
        holders = self.associator.associate(persons, tracks.objects)
        holder_ids = {identifier for identifier in holders if identifier is not None}
        self.marks = {identifier: until for identifier, until in self.marks.items() if until > timestamp}
        for identifier in holder_ids:
            self.marks[identifier] = timestamp + self.threat_memory_seconds
        for person in persons:
            person["holder"] = person["id"] in holder_ids
            person["marked"] = person["holder"] or person["id"] in self.marks
        objects = [dict(label=item.label, bbox=list(item.bbox), confidence=item.confidence, holder_id=holder)
                   for item, holder in zip(tracks.objects, holders)]
        result = AnalysisResult(persons, objects, "unknown", timestamp,
                                weapon_detected=bool(objects) or any(person["marked"] for person in persons))
        return FrameAnalysis(tracks.frame, result)

    def close(self):
        self.marks.clear()
