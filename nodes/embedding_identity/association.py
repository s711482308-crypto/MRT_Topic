"""Associate source observations and project group identities onto analysis."""

import threading
from copy import deepcopy
from dataclasses import replace

from server.nodes import FrameAnalysis, PersonFeatures

from .matcher import EmbeddingIdentityMatcher


class EmbeddingIdentityAssociation:
    """Own one group's matcher without owning models or source-local tracks."""

    def __init__(self, **matcher_options):
        self._matcher_options = matcher_options
        self.matcher = None
        self._lock = threading.RLock()
        self._closed = False

    @property
    def closed(self):
        with self._lock:
            return self._closed

    def prepare(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("Identity association is closed")
            if self.matcher is None:
                self.matcher = EmbeddingIdentityMatcher(**self._matcher_options)

    def associate(self, analysis: FrameAnalysis, features: PersonFeatures) -> FrameAnalysis:
        frame, result = analysis.frame, analysis.result
        # Reject unrelated observations before lazy allocation, expiry or any
        # template/local-binding update inside the matcher.
        if frame.identity != features.frame.identity or result.timestamp != frame.timestamp:
            raise ValueError("Re-ID analysis and features must refer to the same source frame and timestamp")
        with self._lock:
            self.prepare()
            if features.state == "ready":
                persons = self.matcher.match(result.persons, features.vectors, frame.source_id,
                                             frame.observed_at, features.model_signature,
                                             torso_embeddings=features.torso_vectors)
            else:
                persons = deepcopy(result.persons)
                for person in persons:
                    person.update(global_id=None, identity_scope="group", identity_status="unavailable",
                                  identity_similarity=None, identity_model_signature=features.model_signature)
            mapping = {person["id"]: person["global_id"] for person in persons
                       if type(person.get("id")) is int and person["global_id"] is not None}
            objects, events = deepcopy(result.objects), deepcopy(result.events)
            for item in objects:
                item["holder_global_id"] = mapping.get(item.get("holder_id"))
            for event in events:
                event["global_id"] = mapping.get(event.get("track_id"))
            return FrameAnalysis(frame, replace(result, persons=persons, objects=objects, events=events))

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self.matcher is not None:
                self.matcher.close()
