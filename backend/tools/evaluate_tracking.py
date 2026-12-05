"""Score source-local person tracking on the annotated workbench videos."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path

import cv2
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.input.capture import open_capture
from server.input.video import FileFrameDecoder
from server.types.workflow import PersonTracks
from server.utils.geometry import area, intersection

ROOT = Path(__file__).resolve().parents[2]
METRICS = ("frames", "labels", "matched", "outside_matches", "switches", "links", "wrong_owner", "owner_links", "fragments")


def box_matches(persons, boxes):
    """Match higher-confidence predictions first, independently of their local IDs."""
    available = set(range(len(boxes)))
    matches = {}
    for prediction in sorted(range(len(persons)), key=lambda i: -persons[i]["confidence"]):
        box = persons[prediction]["bbox"]
        best = (0.0, -1)
        for index in available:
            overlap = intersection(box, boxes[index])
            if overlap:
                iou = overlap / (area(box) + area(boxes[index]) - overlap)
                best = max(best, (iou, index))
        iou, index = best
        if iou >= .5:
            available.remove(index)
            matches[prediction] = index
    return matches


def observations(row, persons, roi):
    boxes, identities = row["boxes"], row["ids"]
    if len(boxes) != len(identities):
        raise ValueError(f"Box and identity counts differ at frame {row['index']}")
    matches = box_matches(persons, boxes)
    current = dict.fromkeys(identity for identity in identities if identity is not None)
    unmatched = []
    for i, person in enumerate(persons):
        if i in matches:
            identity = identities[matches[i]]
            if identity is not None:
                current[identity] = person["id"]
        else:
            x1, y1, x2, y2 = person["bbox"]
            if roi[0] <= (x1 + x2) / 2 < roi[2] and roi[1] <= (y1 + y2) / 2 < roi[3]:
                unmatched.append(person)
    ignored = box_matches(unmatched, row["ignore"])
    return current, len(unmatched) - len(ignored)


def score_frames(rows, predictions, roi):
    counts = Counter(dict.fromkeys(METRICS, 0))
    previous, owners, missed = {}, {}, set()
    for row in sorted(rows, key=lambda row: row["index"]):
        current, outside_matches = observations(row, predictions[row["index"]], roi)
        counts.update(frames=1, labels=len(current), outside_matches=outside_matches)
        for identity in previous.keys() - current.keys():
            del previous[identity]
            missed.discard(identity)
        for identity, person_id in current.items():
            if person_id is None:
                if identity in previous:
                    missed.add(identity)
                continue
            counts["matched"] += 1
            if identity in previous:
                counts["links"] += 1
                counts["switches"] += previous[identity] != person_id
                counts["fragments"] += identity in missed
            if person_id in owners:
                counts["owner_links"] += 1
                counts["wrong_owner"] += owners[person_id] != identity
            previous[identity] = person_id
            owners[person_id] = identity
            missed.discard(identity)
    return counts


def source_paths(directory, digests):
    paths = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".mp4":
            continue
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() in digests:
            paths[digest.hexdigest()] = path
        if paths.keys() == digests:
            break
    if missing := digests - paths.keys():
        raise ValueError(f"Missing annotated source SHA-256 in {directory}: {sorted(missing)}")
    return paths


def tracking_output(manager):
    endpoints = []
    for identifier in manager.active_order:
        spec = manager.nodes[identifier]
        if "holder_association" in spec.provider.capabilities_for(spec.config) and "tracks" in spec.connections:
            endpoint = spec.connections["tracks"]
            if endpoint not in endpoints:
                endpoints.append(endpoint)
    if len(endpoints) != 1:
        raise ValueError("Expected one tracks output feeding the active holder association")
    return endpoints[0]


def configure_tracking(manager, endpoint, confidence):
    if confidence is None:
        return manager
    identifiers = set(manager.order_for_output(endpoint))
    configuration = manager.settings.pipeline
    overrides = {
        identifier for identifier in identifiers
        if "person_detection" in manager.nodes[identifier].provider.capabilities_for(manager.nodes[identifier].config)
    }
    return ComponentManager(manager.settings.with_pipeline({
        **configuration,
        "workflow": {**configuration["workflow"], "nodes": [
            {**spec, "config": {**spec.get("config", {}), "confidence": confidence}}
            if spec["id"] in overrides else spec
            for spec in configuration["workflow"]["nodes"]
        ]},
    }))


def replay(path, source_id, indices, size, manager, endpoint, stride, *, confidence=None):
    with ExitStack() as stack:
        capture = open_capture(path, live=False)
        stack.callback(capture.release)
        if not capture.isOpened():
            raise ValueError(f"Cannot open {path}")
        decoder = FileFrameDecoder(round(capture.get(cv2.CAP_PROP_FPS), 4))
        job = manager.create_job(source_ids=(source_id,), output=endpoint)
        stack.callback(job.close)
        analyzer = job.create_analyzer(confidence, stride)
        stack.callback(analyzer.close)
        analyzer.prepare()
        sampled = {}
        for index in range(max(indices) + 1):
            packet = decoder.read(capture)
            if packet is None or decoder.original_size != tuple(size):
                raise ValueError(f"Missing frame or unexpected dimensions at {path}:{index}")
            tracks = analyzer.execute_packet(packet, source_id)
            if not isinstance(tracks, PersonTracks):
                raise ValueError(f"Expected PersonTracks for {source_id} frame {index} at {endpoint.node_id}.{endpoint.port}")
            if index in indices:
                height, width = packet.frame.shape[:2]
                scale = (size[0] / width, size[1] / height) * 2
                sampled[index] = [dict(person, bbox=[position * factor for position, factor in zip(person["bbox"], scale)])
                                  for person in tracks.persons]
    return sampled


def evaluate(manifest, directory, manager, confidence, stride):
    annotations = json.loads(manifest.read_text(encoding="utf-8-sig"))
    detection = json.loads((manifest.parent / annotations["detection_manifest"]).read_text(encoding="utf-8-sig"))
    base = {video["sha256"]: video for video in detection["videos"]}
    paths = source_paths(directory, {v["sha256"] for v in annotations["videos"]})
    endpoint = tracking_output(manager)
    manager = configure_tracking(manager, endpoint, confidence)
    totals, sources = defaultdict(Counter), {}
    for video in annotations["videos"]:
        digest = video["sha256"]
        frames = {row["index"]: row for row in base[digest]["frames"]}
        rows = [dict(frames[row["index"]], ids=row["ids"]) for row in video["sparse_frames"]]
        rows.extend({"split": "dense", **row} for row in video["dense_frames"])
        samples = replay(paths[digest], digest, {row["index"] for row in rows}, detection["image_size"],
                         manager, endpoint, stride, confidence=confidence)
        groups = defaultdict(list)
        for row in rows:
            groups[row["split"], row.get("sequence", "main")].append(row)
        sources[digest] = defaultdict(Counter)
        for (split, _), group in groups.items():
            counts = score_frames(group, samples, base[digest]["roi"])
            sources[digest][split].update(counts)
            totals[split].update(counts)
    return {"splits": totals, "sources": sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", nargs="?", type=Path,
                        default=ROOT / "docs/benchmarks/person-tracking-2026-12-05.json")
    parser.add_argument("--sources", type=Path, default=ROOT / "assets/backend/sources")
    parser.add_argument("--confidence", type=float, help="Override the person detection node's confidence")
    parser.add_argument("--frame-stride", type=int, choices=range(1, 13), default=2,
                        help="Job stride; the detection node's configured motion.detection_stride takes precedence")
    args = parser.parse_args()
    cv2.setNumThreads(1)
    print(json.dumps(evaluate(args.manifest, args.sources, ComponentManager(Settings(ROOT)),
                              args.confidence, args.frame_stride), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
