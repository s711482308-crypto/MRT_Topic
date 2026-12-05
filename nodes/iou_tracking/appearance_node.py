"""Apply source-local ID corrections to tracks and their existing Re-ID features."""

from dataclasses import dataclass, replace
from math import ceil, floor

from server.nodes import (
    PersonFeatures,
    PersonTracks,
    WorkflowNode,
    is_secondary_observation,
)

from .appearance import AppearanceAnchors
from .types import GeometricTracks


@dataclass(frozen=True)
class CorrectedTracks:
    tracks: PersonTracks
    features: PersonFeatures | None


class LocalAppearanceNode(WorkflowNode[dict, CorrectedTracks]):
    kind = "local_appearance_tracking"
    title_key = "nodes.local_appearance.title"
    category_key = "nodes.iou_tracking.category"
    category = "tracking"
    input_ports = {"tracks": GeometricTracks, "features": PersonFeatures}
    required_input_ports = ("tracks",)
    output_ports = {"tracks": PersonTracks, "features": PersonFeatures}
    capabilities = ("tracking",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.anchors = AppearanceAnchors()
        self.source = None
        self.signature = None

    def _invoke(self, inputs: dict) -> CorrectedTracks:
        return self.detect(**inputs)

    @classmethod
    def output_values(cls, output):
        ports = {"tracks": output.tracks}
        if output.features is not None:
            ports["features"] = output.features
        return ports

    def detect(self, tracks: GeometricTracks, features: PersonFeatures | None = None) -> CorrectedTracks:
        frame = tracks.frame
        if features is not None and features.frame.identity != frame.identity:
            raise ValueError("Tracks and embeddings must belong to the same source frame")
        if self.source != frame.source_id:
            self.close()
            self.source = frame.source_id
        if features is not None and features.model_signature != self.signature:
            self.anchors.clear_features()
            self.signature = features.model_signature

        persons = tracks.persons
        raw = [p["id"] for p in persons]
        boxes = [p["bbox"] for p in persons]
        secondary = {index for index, person in enumerate(persons) if is_secondary_observation(person)}
        vectors = {}
        if features is not None and features.state == "ready":
            shape = getattr(frame.frame, "shape", ())
            for i, (identifier, box) in enumerate(zip(raw, boxes)):
                if i in secondary or identifier not in features.vectors:
                    continue
                x1, y1, x2, y2 = box
                if len(shape) >= 2:
                    x1, y1 = max(0, x1), max(0, y1)
                    x2, y2 = min(shape[1], x2), min(shape[0], y2)
                if ceil(x2) - floor(x1) >= 8 and ceil(y2) - floor(y1) >= 12:
                    vectors[i] = features.vectors[identifier]
        labels = self.anchors.correct(raw, boxes, frame.timestamp, tracks.retained, secondary, vectors)
        if labels != raw:
            mapping = dict(zip(raw, labels))
            persons = [dict(person, id=label) for person, label in zip(persons, labels)]
            if features is not None:
                features = replace(features,
                                   vectors={mapping[k]: v for k, v in features.vectors.items() if k in mapping},
                                   torso_vectors={mapping[k]: v for k, v in features.torso_vectors.items() if k in mapping})
        return CorrectedTracks(PersonTracks(frame, persons, tracks.objects), features)

    def close(self):
        self.anchors.clear()
        self.source = self.signature = None
