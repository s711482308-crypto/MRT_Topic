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
            object_area = area(item.bbox)
            if not object_area:
                holders.append(None)
                continue
            object_center = ((item.bbox[0] + item.bbox[2]) / 2,
                             (item.bbox[1] + item.bbox[3]) / 2)
            best: tuple[float, float, int] | None = None
            for person in persons:
                box = person["bbox"]
                score = intersection(item.bbox, box) / object_area
                if score >= self.minimum_overlap and score > 0:
                    distance = ((object_center[0] - (box[0] + box[2]) / 2) ** 2
                                + (object_center[1] - (box[1] + box[3]) / 2) ** 2)
                    candidate = (score, -distance, person["id"])
                    if best is None or candidate > best:
                        best = candidate
            holders.append(best[2] if best else None)
        return holders
