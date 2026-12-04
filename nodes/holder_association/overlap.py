"""Geometric candidate-holder association; overlap does not establish intent."""

from typing import Any, Sequence

from server.types.components import BaseAssociator
from server.types.contracts import Detection
from server.utils.geometry import area, intersection


def overlap(object_box: Sequence[float], person_box: Sequence[float]) -> float:
    """Return the fraction of the object's area inside the person's box.

    This intentionally differs from IoU: a small knife inside a large person
    box should retain a score of one rather than a score near zero.
    """
    object_area = area(object_box)
    return intersection(object_box, person_box) / object_area if object_area else 0.0


class OverlapAssociator(BaseAssociator):
    """Select candidate holders using configured object-area coverage."""

    def __init__(self, minimum_overlap: float = 0.15):
        self.minimum_overlap = minimum_overlap

    def associate(self, persons: Sequence[dict[str, Any]],
                  objects: Sequence[Detection]) -> list[int | None]:
        """Prefer highest object coverage, breaking equal overlap by center distance."""
        holders: list[int | None] = []
        for item in objects:
            object_center = ((item.bbox[0] + item.bbox[2]) / 2,
                             (item.bbox[1] + item.bbox[3]) / 2)
            candidates = []
            for person in persons:
                box = person["bbox"]
                score = overlap(item.bbox, box)
                if score >= self.minimum_overlap and score > 0:
                    distance = ((object_center[0] - (box[0] + box[2]) / 2) ** 2
                                + (object_center[1] - (box[1] + box[3]) / 2) ** 2)
                    candidates.append((score, -distance, person["id"]))
            holders.append(max(candidates)[2] if candidates else None)
        return holders
