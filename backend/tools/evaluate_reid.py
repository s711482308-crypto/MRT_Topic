"""Evaluate cross-source identity assignments on annotated local image sequences."""

import argparse
import json
import math
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.types.stream import FramePacket
from server.utils.geometry import area, intersection
from server.utils.video import fit_frame


class Annotation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    identity: str = Field(min_length=1)
    bbox: list[float] = Field(min_length=4, max_length=4)

    @field_validator("bbox")
    @classmethod
    def normalized_box(cls, value):
        x1, y1, x2, y2 = value
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise ValueError("bbox must be nonempty normalized xyxy coordinates")
        return value


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    source: str = Field(min_length=1)
    timestamp: float = Field(ge=0)
    image: str = Field(min_length=1)
    people: list[Annotation] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct_people(self):
        if len({person.identity for person in self.people}) != len(self.people):
            raise ValueError("each annotated person can appear once per source frame")
        return self


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    frames: list[Observation] = Field(min_length=1)

    @model_validator(mode="after")
    def check_coverage(self):
        if len({(item.source, item.timestamp) for item in self.frames}) != len(self.frames):
            raise ValueError("each source timestamp must be unique")
        sources = {item.source for item in self.frames if item.people}
        if len(sources) < 2:
            raise ValueError("at least two sources need person annotations")
        return self


def matched_ids(people, predictions, shape):
    """Pair boxes by descending IoU independently of either identity label."""
    height, width = shape[:2]
    candidates = []
    for i, person in enumerate(people):
        x1, y1, x2, y2 = person.bbox
        box = (x1 * width, y1 * height, x2 * width, y2 * height)
        for j, prediction in enumerate(predictions):
            predicted = prediction.get("bbox")
            if not predicted or len(predicted) != 4 or not all(math.isfinite(x) for x in predicted):
                continue
            overlap = intersection(box, predicted)
            if overlap > 0:
                iou = overlap / (area(box) + area(predicted) - overlap)
                if iou >= .5:
                    candidates.append((-iou, i, j))
    matched, used = {}, set()
    for _, i, j in sorted(candidates):
        if i not in matched and j not in used:
            matched[i] = predictions[j].get("global_id")
            used.add(j)
    return [matched.get(i) for i in range(len(people))]


def cross_source_pairs(groups):
    total = 0
    for counts in groups.values():
        # Every unordered pair from different sources is counted once.
        seen = 0
        for count in counts.values():
            total += seen * count
            seen += count
    return total


def rate(count, denominator):
    return dict(count=count, denominator=denominator, rate=count / denominator if denominator else None)


class IdentityScores:
    def __init__(self):
        self.labeled = self.unmatched = 0
        self.truth = defaultdict(Counter)
        self.predicted = defaultdict(Counter)
        self.agreements = defaultdict(Counter)

    def observe(self, source, people, predictions, shape):
        for annotation, identifier in zip(people, matched_ids(people, predictions, shape)):
            self.labeled += 1
            if identifier is None:
                self.unmatched += 1
                continue
            self.truth[annotation.identity][source] += 1
            self.predicted[identifier][source] += 1
            self.agreements[annotation.identity, identifier][source] += 1

    def summary(self):
        same_truth = cross_source_pairs(self.truth)
        same_prediction = cross_source_pairs(self.predicted)
        correct = cross_source_pairs(self.agreements)
        return dict(false_merges=rate(same_prediction - correct, same_prediction),
                    splits=rate(same_truth - correct, same_truth),
                    unmatched=rate(self.unmatched, self.labeled))


def evaluate(dataset, directory, manager):
    occurrences = Counter(item.source for item in dataset.frames)
    scores = IdentityScores()
    indices = Counter()
    with ExitStack() as stack:
        job = manager.create_job(source_ids=tuple(occurrences))
        stack.callback(job.close)
        analyzers = {}
        for source in occurrences:
            analyzer = job.create_analyzer(manager.settings.default_confidence)
            stack.callback(analyzer.close)
            analyzer.prepare()
            analyzers[source] = analyzer
        for item in sorted(dataset.frames, key=lambda frame: (frame.timestamp, frame.source)):
            data = np.fromfile(directory / item.image, dtype=np.uint8)
            image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
            if image is None:
                raise ValueError(f"Cannot decode {item.image}")
            frame = fit_frame(image)
            packet = FramePacket(indices[item.source], item.timestamp, frame)
            result = analyzers[item.source].analyze_packet(packet, item.source, "evaluation")
            scores.observe(item.source, item.people, result.persons, frame.shape)
            indices[item.source] += 1
            if indices[item.source] == occurrences[item.source]:
                job.source_progress.finish(item.source)
    return scores.summary()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="JSON annotations and relative paths to authorized source frames")
    args = parser.parse_args()
    dataset = Dataset.model_validate_json(args.manifest.read_bytes())
    manager = ComponentManager(Settings(Path(__file__).resolve().parents[2]))
    print(json.dumps(evaluate(dataset, args.manifest.parent, manager), allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
