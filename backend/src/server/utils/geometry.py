"""Axis-aligned box geometry shared by detection, tracking and association."""

from typing import Sequence


def intersection(first: Sequence[float], second: Sequence[float]) -> float:
    width = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
    height = max(0.0, min(first[3], second[3]) - max(first[1], second[1]))
    return width * height


def area(box: Sequence[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def smaller_box_overlap(first: Sequence[float], second: Sequence[float], *, minimum_area: float = 0.0) -> float:
    """Return the fraction of the smaller box covered by the other."""
    smaller_area = max(min(area(first), area(second)), minimum_area)
    return intersection(first, second) / smaller_area if smaller_area else 0.0
