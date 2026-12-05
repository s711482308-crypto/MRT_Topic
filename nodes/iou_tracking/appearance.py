"""Source-local corrections to geometric IDs using clean whole-body embeddings."""

from dataclasses import dataclass
from itertools import combinations
from math import hypot

import numpy as np
from server.utils.geometry import smaller_box_overlap

MINIMUM_SIMILARITY = .68
MINIMUM_GAIN = .065
ENCOUNTER_SECONDS = 1.
REACQUISITION_SECONDS = .8


@dataclass
class _Template:
    vector: np.ndarray
    observations: int = 1


def _center_distance(first, second):
    """Distance in units of the average width and height of the two boxes."""
    width = max(1., (first[2] - first[0] + second[2] - second[0]) / 2)
    height = max(1., (first[3] - first[1] + second[3] - second[1]) / 2)
    return hypot((first[0] + first[2] - second[0] - second[2]) / (2 * width),
                 (first[1] + first[3] - second[1] - second[3]) / (2 * height))


def _unit_vector(value):
    try:
        vector = np.asarray(value)
    except (ValueError, TypeError):
        return False
    return (vector.ndim == 1 and vector.size > 0 and vector.dtype.kind == "f"
            and abs(float(np.linalg.norm(vector)) - 1.) <= 1e-3)


class AppearanceAnchors:
    """Keep one template per local ID while its geometric track is retained."""

    def __init__(self):
        self._labels: dict[int, int] = {}
        self._templates: dict[int, _Template] = {}
        self._encounters: dict[tuple[int, int], float] = {}
        self._previous_time: float | None = None

    def clear(self):
        self._labels.clear()
        self.clear_features()
        self._previous_time = None

    def clear_features(self):
        self._templates.clear()
        self._encounters.clear()

    def _retain(self, raw, timestamp, tracks):
        if self._previous_time is not None and timestamp < self._previous_time:
            self.clear()
        self._previous_time = timestamp
        self._labels = {key: label for key, label in self._labels.items() if key in tracks}
        for key in raw:
            if key is not None:
                self._labels.setdefault(key, key)
        active = set(self._labels.values())
        self._templates = {label: anchor for label, anchor in self._templates.items() if label in active}
        self._encounters = {pair: last for pair, last in self._encounters.items()
                            if 0 <= timestamp - last < ENCOUNTER_SECONDS and pair[0] in tracks and pair[1] in tracks}

    def _similarity(self, feature, key):
        anchor = self._templates.get(self._labels[key])
        if feature is None or anchor is None or anchor.observations < 2 or feature.shape != anchor.vector.shape:
            return None
        return float(feature @ anchor.vector)

    def _visible_swaps(self, regular, raw, boxes, features, timestamp):
        for i, j in combinations(regular, 2):
            first, second = raw[i], raw[j]
            pair = tuple(sorted((first, second)))
            if _center_distance(boxes[i], boxes[j]) <= 1.05:
                self._encounters[pair] = timestamp
            if pair not in self._encounters:
                continue
            own_i, swap_i = self._similarity(features.get(i), first), self._similarity(features.get(i), second)
            own_j, swap_j = self._similarity(features.get(j), second), self._similarity(features.get(j), first)
            if None in (own_i, swap_i, own_j, swap_j):
                continue
            gain_i, gain_j = swap_i - own_i, swap_j - own_j
            if min(swap_i, swap_j) >= MINIMUM_SIMILARITY and min(gain_i, gain_j) >= .025:
                if gain_i + gain_j >= 2 * MINIMUM_GAIN:
                    yield gain_i + gain_j, first, second

    def _absent_swaps(self, regular, raw, boxes, features, timestamp, tracks):
        # An overlapping pair can briefly produce only one detection.
        absent = self._labels.keys() - set(raw)
        for i in regular:
            visible = raw[i]
            own = self._similarity(features.get(i), visible)
            if own is None:
                continue
            for missing in absent:
                track = tracks[missing]
                if (tuple(sorted((visible, missing))) not in self._encounters
                        or not 0 < timestamp - track.last_seen <= REACQUISITION_SECONDS
                        or _center_distance(boxes[i], track.bbox) > 1.1):
                    continue
                other = self._similarity(features.get(i), missing)
                if other is not None and other >= MINIMUM_SIMILARITY and other - own >= MINIMUM_GAIN:
                    yield other - own, visible, missing

    def correct(self, raw, boxes, timestamp, tracks, secondary, features):
        """Return one ID per input box, keeping unassigned and secondary observations intact."""
        self._retain(raw, timestamp, tracks)
        regular = [i for i, key in enumerate(raw) if key is not None and i not in secondary]
        features = {i: np.asarray(vector) for i, vector in features.items() if _unit_vector(vector)}
        swaps = list(self._visible_swaps(regular, raw, boxes, features, timestamp))
        swaps.extend(self._absent_swaps(regular, raw, boxes, features, timestamp, tracks))
        changed = set()
        for _, first, second in sorted(swaps, reverse=True):
            if first not in changed and second not in changed:
                self._labels[first], self._labels[second] = self._labels[second], self._labels[first]
                changed.update((first, second))

        for i in regular:
            feature = features.get(i)
            if feature is None or raw[i] in changed:
                continue
            if any(smaller_box_overlap(boxes[i], box, minimum_area=1.0) >= .28 for j, box in enumerate(boxes)
                   if i != j and raw[j] is not None):
                continue
            label = self._labels[raw[i]]
            anchor = self._templates.get(label)
            if anchor is None:
                self._templates[label] = _Template(feature.copy())
            elif feature.shape == anchor.vector.shape and feature @ anchor.vector >= .58:
                mean = .88 * anchor.vector + .12 * feature
                anchor.vector = mean / np.linalg.norm(mean)
                anchor.observations += 1
        return [self._labels[key] if key is not None else None for key in raw]
