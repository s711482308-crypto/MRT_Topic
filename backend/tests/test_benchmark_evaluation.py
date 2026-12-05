"""Accuracy metrics and replay entry points for the offline benchmarks."""

import json
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
from pydantic import ValidationError
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.nodes import (
    Detection,
    DetectionModel,
    EmbeddingModel,
    FunctionNode,
    PersonFeatures,
    PersonTracks,
)

from backend.tools.evaluate_reid import (
    Annotation,
    Dataset,
    IdentityScores,
    evaluate,
    matched_ids,
)
from backend.tools.evaluate_tracking import (
    ROOT,
    configure_tracking,
    observations,
    replay,
    score_frames,
    tracking_output,
)


def person(name, box=(0, 0, 1, 1)):
    return Annotation(identity=name, bbox=list(box))


class ReidEvaluationTests(unittest.TestCase):
    def test_distinguishes_merges_splits_and_unmatched_without_counting_within_source_pairs(self):
        scores = IdentityScores()
        shape = (10, 20, 3)

        def see(source, name, identifier):
            scores.observe(source, [person(name)], [dict(global_id=identifier, bbox=[0, 0, 20, 10])], shape)

        see("a", "alice", 1)
        see("b", "bob", 1)
        see("b", "alice", 2)
        see("b", "alice", None)
        see("b", "alice", 1)
        summary = scores.summary()
        self.assertEqual(summary["false_merges"], dict(count=1, denominator=2, rate=.5))
        self.assertEqual(summary["splits"], dict(count=1, denominator=2, rate=.5))
        self.assertEqual(summary["unmatched"], dict(count=1, denominator=5, rate=.2))

    def test_one_prediction_cannot_match_two_labels_and_empty_denominators_are_explicit(self):
        self.assertEqual(matched_ids([person("a"), person("b")], [dict(global_id=12, bbox=[5, 0, 10, 10])],
                                     (10, 10)), [12, None])
        scores = IdentityScores()
        scores.observe("a", [person("alice")], [], (10, 10))
        summary = scores.summary()
        self.assertIsNone(summary["splits"]["rate"])
        self.assertIsNone(summary["false_merges"]["rate"])
        self.assertEqual(summary["unmatched"]["rate"], 1)

    def test_synthetic_labeled_image_sequence_runs_both_sources_in_time_order(self):
        def item(source, timestamp):
            return dict(source=source, timestamp=timestamp, image="input.png",
                        people=[dict(identity="same", bbox=[0, 0, 1, 1])])

        frames = [item("b", 1), item("a", 0), item("b", 0)]
        dataset = Dataset.model_validate_json(json.dumps(dict(frames=frames)))
        analyzer, job, manager = Mock(), Mock(), Mock()
        manager.create_job.return_value = job
        job.create_analyzer.return_value = analyzer
        analyzer.analyze_packet.return_value = SimpleNamespace(persons=[dict(bbox=[0, 0, 16, 8], global_id=7)])
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            image = directory / "input.png"
            cv2.imencode(".png", np.zeros((8, 16, 3), dtype=np.uint8))[1].tofile(image)
            summary = evaluate(dataset, directory, manager)
            self.assertEqual(list(directory.iterdir()), [image])
        self.assertEqual(summary["splits"], dict(count=0, denominator=2, rate=0.))
        self.assertEqual(summary["unmatched"]["denominator"], 3)
        self.assertEqual([(call.args[1], call.args[0].index, call.args[0].timestamp)
                          for call in analyzer.analyze_packet.call_args_list], [("a", 0, 0), ("b", 0, 0), ("b", 1, 1)])
        self.assertEqual([call.args[0] for call in job.source_progress.finish.call_args_list], ["a", "b"])
        job.close.assert_called_once()

    def test_manifest_rejects_ambiguous_ground_truth_and_invalid_boxes(self):
        with self.assertRaises(ValidationError):
            person("a", box=(.9, 0, .7, 1))
        row = dict(source="a", timestamp=0, image="frame.png", people=[dict(identity="same", bbox=[0, 0, 1, 1])])
        for frames in ([row], [row, row, dict(row, source="b")],
                       [dict(row, people=row["people"] * 2), dict(row, source="b")]):
            with self.assertRaises(ValidationError):
                Dataset.model_validate_json(json.dumps(dict(frames=frames)))


class EvaluationLocalIDs(FunctionNode):
    kind = "evaluation_local_ids"
    output_port = "verified"

    def detect(self, tracks: PersonTracks, features: PersonFeatures) -> PersonTracks:
        persons = [dict(person, id=100 + person["id"], observed_at=tracks.frame.timestamp) for person in tracks.persons
                   if person["id"] in features.vectors]
        return PersonTracks(tracks.frame, persons)


class TrackingEvaluationTests(unittest.TestCase):
    def test_replay_runs_only_ancestors_of_the_connected_tracks_port(self):
        settings = Settings(ROOT)
        for use_features, confidence in ((False, .40), (True, .30)):
            with self.subTest(use_features=use_features), ExitStack() as stack:
                pipeline = deepcopy(settings.pipeline)
                specs = {spec["id"]: spec for spec in pipeline["workflow"]["nodes"]}
                specs["detect"]["config"]["motion"]["enabled"] = False
                track_port = dict(node_id="track", port="tracks")
                specs["reid"]["connections"]["tracks"] = track_port
                pipeline.setdefault("node_providers", []).append(f"{__name__}:EvaluationLocalIDs")
                pipeline["workflow"]["nodes"].append(dict(id="fixture_ids", kind=EvaluationLocalIDs.kind,
                    connections={"tracks": track_port, "features": dict(node_id="reid", port="features")}))
                specs["associate"]["connections"]["tracks"] = (
                    dict(node_id="fixture_ids", port="verified") if use_features else track_port)
                manager = ComponentManager(settings.with_pipeline(pipeline))
                endpoint = tracking_output(manager)
                manager = configure_tracking(manager, endpoint, confidence)
                context = stack.enter_context(patch.object(manager, "node_context", wraps=manager.node_context))
                detection_model = Mock(spec=DetectionModel)
                detection_model.predict.return_value = [Detection("person", (0, 0, 16, 20), .9)]
                model_spec = manager.nodes[specs["detect"]["connections"]["model"]["node_id"]]
                stack.enter_context(patch.object(model_spec.provider, "create_model", return_value=detection_model))
                encoder_model = Mock(spec=EmbeddingModel)
                encoder_model.model_signature = "test"
                encoder_model.status.return_value = {"state": "ready"}
                encoder_model.encode_crops.return_value = [np.ones(1)]
                encoder_spec = manager.nodes[specs["reid"]["connections"]["model"]["node_id"]]
                encoder = stack.enter_context(patch.object(encoder_spec.provider, "create_model", return_value=encoder_model))
                capture = stack.enter_context(patch("backend.tools.evaluate_tracking.open_capture")).return_value
                timestamps = iter([500, 540, 900])
                capture.get.side_effect = lambda prop: 30 if prop == cv2.CAP_PROP_FPS else next(timestamps)
                capture.read.return_value = (True, np.zeros((24, 32, 3), np.uint8))

                result = replay("fixture.mp4", "camera", {0, 2}, [32, 24], manager, endpoint, stride=1,
                                confidence=confidence)

                self.assertEqual({i: [p["id"] for p in ps] for i, ps in result.items()},
                                 {i: [101 if use_features else 1] for i in (0, 2)})
                if use_features:
                    self.assertEqual([result[index][0]["observed_at"] for index in (0, 2)], [0, .4])
                self.assertEqual(detection_model.predict.call_count, 3)
                self.assertEqual(detection_model.predict.call_args.kwargs["confidence"], confidence)
                detection_model.close.assert_called_once()
                capture.release.assert_called_once()
                self.assertEqual(encoder.call_count, int(use_features))
                self.assertEqual(encoder_model.close.call_count, int(use_features))
                upstream = {model_spec.provider, manager.nodes["detect"].provider, manager.nodes["track"].provider}
                if use_features:
                    upstream.update((encoder_spec.provider, manager.nodes["reid"].provider, EvaluationLocalIDs))
                self.assertCountEqual((call.args[0] for call in context.call_args_list), upstream)

    def test_unknown_box_consumes_prediction_before_known_identity(self):
        row = dict(index=0, boxes=[[0, 0, 10, 10], [1, 0, 11, 10]], ids=["a", None], ignore=[])
        persons = [dict(id=1, bbox=[1, 0, 11, 10], confidence=.7)]
        self.assertEqual(observations(row, persons, [0, 0, 15, 15]), ({"a": None}, 0))
        persons.insert(0, dict(id=2, bbox=[1, 0, 11, 10], confidence=.6))
        self.assertEqual(observations(row, persons, [0, 0, 15, 15]), ({"a": 2}, 0))

    def test_false_positives_exclude_roi_boundary_and_only_one_prediction_per_ignore_box(self):
        row = dict(index=0, boxes=[], ids=[], ignore=[[0, 0, 10, 10]])
        boxes = [[0, 0, 10, 10], [0, 0, 10, 10], [5, 0, 15, 10], [8, 8, 10, 10]]
        people = [dict(id=i, bbox=box, confidence=.8) for i, box in enumerate(boxes)]
        self.assertEqual(observations(row, people, [0, 0, 10, 10]), ({}, 2))

    def test_misses_interrupt_visibility_and_owner_histories_differently(self):
        box = [0, 0, 10, 10]
        observations = [("a", 1), ("a", None), ("a", 2), (None, None), ("b", 2), ("a", 1)]
        rows, predictions = [], {}
        for index, (identity, track) in enumerate(observations):
            rows.append(dict(index=index, boxes=[box], ids=[identity], ignore=[]))
            predictions[index] = [] if track is None else [dict(id=track, bbox=box, confidence=.8)]
        self.assertEqual(score_frames(rows, predictions, [0, 0, 10, 10]),
                         dict(frames=6, labels=5, matched=4, switches=1, links=1, wrong_owner=1,
                              owner_links=2, fragments=1, outside_matches=0))
