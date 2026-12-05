"""Meaningful domain tests that run without model weights or ML dependencies."""

import unittest
from unittest.mock import patch

import numpy as np
from node_fixtures import NodeAnalyzer
from server.nodes import DetectionBatch, FrameInput, PersonFeatures, PersonTracks
from server.types.components import (
    BaseActionRecognizer,
    BaseAlertPolicy,
    BaseAssociator,
    BaseDetector,
    BaseTracker,
)
from server.types.contracts import Detection

from nodes.holder_association.config import AssociationConfig
from nodes.holder_association.node import HolderAssociationNode
from nodes.holder_association.overlap import OverlapAssociator, overlap
from nodes.iou_tracking.appearance import AppearanceAnchors
from nodes.iou_tracking.appearance_node import LocalAppearanceNode
from nodes.iou_tracking.config import TrackingConfig
from nodes.iou_tracking.iou import IoUTracker, box_iou
from nodes.iou_tracking.node import IoUTrackingNode
from nodes.iou_tracking.types import GeometricTracks, TrackState
from nodes.threat_events.signals import SignalAlertPolicy

TEST_LEVELS = {"none": "normal", "single": "alert", "combined": "extreme"}


class _Detector(BaseDetector):
    def __init__(self, frames):
        self.frames = iter(frames)

    def detect(self, frame):
        return next(self.frames)


class _NoAssociation(BaseAssociator):
    def associate(self, persons, objects):
        return [None for _ in objects]


class _UnknownActions(BaseActionRecognizer):
    def status(self):
        return {"state": "unconfigured"}

    def process(self, frame, persons, timestamp):
        return [dict(person, violence=None, action_label=None) for person in persons], self.status()


class _SequenceActions(_UnknownActions):
    def __init__(self, values):
        self.values = iter(values)

    def process(self, frame, persons, timestamp):
        violent = next(self.values)
        return [dict(person, violence=violent, action_label="Fight" if violent else "Normal")
                for person in persons], {"state": "ready"}


class _CountingPolicy(BaseAlertPolicy):
    def __init__(self):
        self.signals = []

    def evaluate(self, weapon, violence):
        self.signals.append((weapon, violence))
        return f"decision-{len(self.signals)}"


class _QuietPolicy(BaseAlertPolicy):
    def evaluate(self, weapon, violence):
        return "quiet"


def make_analyzer(detector, *, threat_memory_seconds=3, actions=None, policy=None):
    return NodeAnalyzer(detector=detector, tracker=IoUTracker(),
                         associator=OverlapAssociator(),
                         alert_policy=policy or SignalAlertPolicy(TEST_LEVELS),
                         action_recognizer=actions or _UnknownActions(),
                         person_labels=["person"], threat_labels=["knife", "scissors"],
                         threat_memory_seconds=threat_memory_seconds)


class AnalysisTests(unittest.TestCase):
    def test_appearance_correction_rekeys_features_and_preserves_observations(self):
        node = LocalAppearanceNode(None, None)
        frame = FrameInput(None, 1.0, "entry")
        people = [dict(id=1, bbox=(0, 0, 15, 25), confidence=.9),
                  dict(id=2, bbox=(4, 0, 19, 25), confidence=.35, tracking_continuation=True)]
        tracks = GeometricTracks(frame, people, [])
        features = PersonFeatures(frame, {1: "full"}, "test-model", torso_vectors={1: "torso"})
        with patch.object(node.anchors, "correct", return_value=[2, 1]) as correct:
            output = node.execute({"tracks": tracks, "features": features})
        self.assertEqual(correct.call_args.args[-1], {0: "full"})
        self.assertEqual(output["tracks"].persons, [dict(people[0], id=2), dict(people[1], id=1)])
        self.assertIs(output["tracks"].frame, frame)
        self.assertEqual(output["features"].vectors, {2: "full"})
        self.assertEqual(output["features"].torso_vectors, {2: "torso"})
        self.assertEqual([p["id"] for p in tracks.persons], [1, 2])
        self.assertEqual(features.vectors, {1: "full"})
        wrong_frame = PersonFeatures(FrameInput(None, 1.0, "other"), {}, "test-model")
        with self.assertRaisesRegex(ValueError, "same source frame"):
            node.execute({"tracks": tracks, "features": wrong_frame})

    def test_tracking_strategy_requires_only_local_id_assignment(self):
        class CustomTracker(BaseTracker):
            def update(self, boxes, timestamp):
                return list(range(10, 10 + len(boxes)))

        node = IoUTrackingNode(TrackingConfig(), None)
        node.tracker = CustomTracker()
        frame = FrameInput(None, 1.0, "source")
        output = node.execute({"detections": DetectionBatch(frame, [Detection("person", (0, 0, 20, 40), .9)])})["tracks"]
        self.assertIs(output.frame, frame)
        self.assertEqual(output.persons[0]["id"], 10)
        self.assertFalse(output.persons[0]["marked"])

    def test_small_object_coverage_is_distinct_from_iou(self):
        person = (0, 0, 100, 200)
        knife = (50, 100, 60, 120)
        self.assertEqual(overlap(knife, person), 1)
        self.assertLess(box_iou(knife, person), 0.02)
        self.assertEqual(overlap((0, 0, 0, 0), person), 0)

    def test_holder_assignment_requires_overlap_and_chooses_best_person(self):
        persons = [{"id": 1, "bbox": (0, 0, 100, 200)},
                   {"id": 2, "bbox": (100, 0, 200, 200)}]
        objects = [Detection("knife", (90, 30, 130, 50), 0.9),
                   Detection("knife", (300, 30, 330, 50), 0.9)]
        self.assertEqual(OverlapAssociator().associate(persons, objects), [2, None])
        self.assertEqual(OverlapAssociator(minimum_overlap=0.9).associate(persons, objects), [None, None])

    def test_holder_ties_use_distance_then_id_and_require_positive_coverage(self):
        persons = [{"id": 9, "bbox": (0, 0, 100, 200)},
                   {"id": 2, "bbox": (0, 0, 40, 60)},
                   {"id": 3, "bbox": (0, 0, 40, 60)}]
        objects = [Detection("knife", (10, 20, 30, 40), .9),
                   Detection("knife", (10, 20, 10, 40), .9),
                   Detection("knife", (150, 50, 160, 60), .9)]
        self.assertEqual(OverlapAssociator(minimum_overlap=0).associate(persons, objects), [3, None, None])

    def test_holder_node_accepts_same_frame_object_detections_and_legacy_tracks(self):
        node = HolderAssociationNode(AssociationConfig(threat_memory_seconds=0), None)
        frame = FrameInput(None, 1.0, "source")
        persons = [{"id": 3, "bbox": [0, 0, 20, 40]}]
        tracks = PersonTracks(frame, persons, [Detection("scissors", (8, 12, 12, 17), .8)])
        knife = Detection("knife", (8, 12, 12, 17), .9)

        legacy = node.execute({"tracks": tracks})["analysis"]
        selected = node.execute({"tracks": tracks, "objects": DetectionBatch(frame, [knife])})["analysis"]
        empty = node.execute({"tracks": tracks, "objects": DetectionBatch(frame, [])})["analysis"]

        self.assertEqual(legacy.result.objects[0]["label"], "scissors")
        self.assertIs(selected.frame, frame)
        self.assertEqual([(item["label"], item["holder_id"]) for item in selected.result.objects], [("knife", 3)])
        self.assertFalse(empty.result.weapon_detected)
        self.assertNotIn("holder", persons[0])

    def test_holder_node_rejects_cross_frame_objects_before_marking_people(self):
        node = HolderAssociationNode(AssociationConfig(), None)
        tracks = PersonTracks(FrameInput(None, 1.0, "source", 3), [{"id": 1, "bbox": [0, 0, 20, 40]}])
        knife = Detection("knife", (8, 12, 12, 17), .9)
        previous = DetectionBatch(FrameInput(None, .9, "source", 2), [knife])
        with self.assertRaisesRegex(ValueError, "same source frame"):
            node.execute({"tracks": tracks, "objects": previous})
        self.assertFalse(node.execute({"tracks": tracks})["analysis"].result.weapon_detected)
        self.assertEqual(node.required_inputs({}), {"tracks"})
        self.assertEqual(node.required_inputs({"objects": previous}), {"tracks", "objects"})

    def test_alert_composition(self):
        policy = SignalAlertPolicy({"none": "clear", "single": "review", "combined": "urgent"})
        self.assertEqual(policy.evaluate(False, False), "clear")
        self.assertEqual(policy.evaluate(True, False), "review")
        self.assertEqual(policy.evaluate(False, True), "review")
        self.assertEqual(policy.evaluate(True, True), "urgent")

    def test_tracker_ids_are_stable_one_to_one_and_expire(self):
        tracker = IoUTracker()
        initial = tracker.update([(0, 0, 100, 200), (200, 0, 300, 200)], 0)
        self.assertEqual(initial, [1, 2])
        # Detector output order changes while the people move slightly.
        self.assertEqual(tracker.update([(201, 0, 301, 200), (1, 0, 101, 200)], 0.2), [2, 1])
        # Overlapping duplicates must never receive the same ID.
        ids = tracker.update([(1, 0, 101, 200), (2, 0, 102, 200)], 0.3)
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(tracker.update([(1, 0, 101, 200)], 3), [4])

    def test_tracker_owns_box_snapshot_when_caller_reuses_a_mutable_detection(self):
        tracker = IoUTracker()
        detected_box = [0, 0, 100, 200]
        self.assertEqual(tracker.update([detected_box], 0), [1])
        detected_box[0] = 1000
        self.assertEqual(tracker.update([(1, 0, 101, 200)], 0.1), [1])

    def test_recovered_detection_only_matches_a_recent_unclaimed_track(self):
        tracker = IoUTracker()
        person = (0, 0, 90, 120)
        self.assertEqual(tracker.update([person], 0, recovered={0}), [None])
        self.assertEqual(tracker.update([person], .05), [1])
        self.assertEqual(tracker.update([person, person], .10, recovered={0}), [None, 1])
        self.assertEqual(tracker.update([person], .30, recovered={0}), [1])
        self.assertEqual(tracker.update([person], .51, recovered={0}), [None])
        self.assertEqual(tracker.update([person], .53), [1])

    def test_tracking_node_uses_low_confidence_only_to_continue_recent_people(self):
        node = IoUTrackingNode(TrackingConfig(minimum_new_confidence=.4), None)
        bbox = (0, 0, 40, 80)
        strong = Detection("person", bbox, .4)
        weak = Detection("person", bbox, .35)
        recovered = Detection("person", bbox, .35, recovered=True)

        def observe(timestamp, *items):
            batch = DetectionBatch(FrameInput(None, timestamp, "source"), list(items))
            return node.execute({"detections": batch})["tracks"].persons

        self.assertEqual(observe(0, weak), [])
        self.assertEqual([p["id"] for p in observe(.1, weak, strong)], [1])
        self.assertEqual(observe(.2, Detection("person", (20, 0, 60, 80), .35)), [])
        for timestamp in (.3, .6):
            people = observe(timestamp, weak)
            self.assertEqual([(p["id"], p["tracking_continuation"], p["confidence"]) for p in people],
                             [(1, True, .35)])
            self.assertNotIn("detection_recovered", people[0])
        self.assertEqual(observe(.7, recovered), [])
        self.assertEqual(observe(1.1, weak), [])
        self.assertEqual([p["id"] for p in observe(1.2, strong)], [1])

    def test_continuations_respect_regular_and_recovered_claims_and_user_overlap_gate(self):
        node = IoUTrackingNode(TrackingConfig(minimum_new_confidence=.4, minimum_iou=.7), None)
        box = (0, 0, 40, 80)
        strong = Detection("person", box, .9)
        weak = Detection("person", box, .35)
        recovered = Detection("person", box, .31, recovered=True)

        def observe(timestamp, *items):
            batch = DetectionBatch(FrameInput(None, timestamp, "source"), list(items))
            return node.execute({"detections": batch})["tracks"].persons

        observe(0, strong)
        self.assertEqual(observe(.1, Detection("person", (10, 0, 50, 80), .35)), [])
        persons = observe(.2, weak, recovered)
        self.assertEqual([(p["id"], p["detection_recovered"]) for p in persons], [(1, True)])
        persons = observe(.3, weak, weak)
        self.assertEqual([p["id"] for p in persons], [1])

    def test_tracker_preserves_tie_order_and_matches_zero_overlap_at_zero_threshold(self):
        tracker = IoUTracker(minimum_iou=0)
        self.assertEqual(tracker.update([(0, 0, 20, 40), (0, 0, 20, 40)], 0), [1, 2])
        self.assertEqual(tracker.update([(0, 0, 20, 40), (0, 0, 20, 40)], .1), [1, 2])
        self.assertEqual(tracker.update([(50, 0, 70, 40), (100, 0, 120, 40)], .2), [1, 2])

    def test_tracker_preserves_both_ids_when_overlapping_detections_separate(self):
        tracker = IoUTracker()
        blue, hood = (706, 130, 823, 415), (642, 125, 741, 356)
        self.assertEqual(tracker.update([blue, hood], 12 / 30), [1, 2])
        merged, hood = (631, 130, 830, 417), (654, 132, 739, 356)
        self.assertEqual(tracker.update([merged, hood], 14 / 30), [1, 2])
        hood, blue = (632, 132, 773, 392), (719, 134, 838, 411)
        self.assertEqual(tracker.update([hood, blue], 16 / 30), [2, 1])
        hood, blue = (702, 132, 812, 410), (763, 136, 893, 396)
        self.assertEqual(tracker.update([blue, hood], 20 / 30), [1, 2])

    def test_tracker_preserves_directions_when_two_people_cross_without_a_missing_frame(self):
        tracker = IoUTracker()
        for index, (east, west) in enumerate(((0, 44), (8, 36), (16, 28), (24, 20), (32, 12))):
            boxes = [(east, 0, east + 20, 40), (west, 0, west + 20, 40)]
            # Reverse detector order during the crossing.
            if index == 3:
                self.assertEqual(tracker.update(boxes[::-1], index * .04), [2, 1])
            else:
                self.assertEqual(tracker.update(boxes, index * .04), [1, 2])

    def test_tracker_reconsiders_a_complete_but_lower_scoring_pairing(self):
        tracker = IoUTracker()
        self.assertEqual(tracker.update([(0, 0, 40, 40), (20, 0, 60, 40)], 0), [1, 2])
        self.assertEqual(tracker.update([(10, 0, 60, 40), (25, 0, 55, 40)], .04), [1, 2])

    def test_tracker_does_not_trade_a_strong_link_for_two_weaker_links(self):
        tracker = IoUTracker()
        strongest = (0, 0, 100, 100)
        self.assertEqual(tracker.update([strongest, (50, 0, 150, 100)], 0), [1, 2])
        self.assertEqual(tracker.update([strongest, (-50, 0, 50, 100)], .1), [1, 3])

    def test_tracker_reacquires_short_gap_using_motion_over_stale_box_overlap(self):
        tracker = IoUTracker()
        for index in range(4):
            left = index * 10
            right = 100 - left
            boxes = [(left, 0, left + 40, 80), (right, 0, right + 40, 80)]
            self.assertEqual(tracker.update(boxes, index * .04), [1, 2])

        self.assertEqual(tracker.update([], .16), [])
        self.assertEqual(tracker.update([], .2), [])
        observed = (60, 0, 100, 80)
        self.assertLess(box_iou(observed, tracker._tracks[1].bbox), tracker.minimum_iou)
        self.assertGreater(box_iou(observed, tracker._tracks[2].bbox), tracker.minimum_iou)
        self.assertEqual(tracker.update([observed], .24), [1])
        self.assertEqual(tracker._tracks[1].bbox, observed)

    def test_tracker_motion_does_not_bridge_a_long_gap_or_clock_rewind(self):
        for timestamps in ((.16, .7), (.01, .16, .24)):
            with self.subTest(timestamps=timestamps):
                tracker = IoUTracker()
                for index in range(4):
                    left = index * 10
                    self.assertEqual(tracker.update([(left, 0, left + 40, 80)], index * .04), [1])
                for timestamp in timestamps[:-1]:
                    self.assertEqual(tracker.update([], timestamp), [])
                self.assertEqual(tracker.update([(60, 0, 100, 80)], timestamps[-1]), [2])

    def test_tracker_recent_match_takes_priority_over_retained_stale_overlap(self):
        tracker = IoUTracker()
        stale = (20, 0, 60, 80)
        current = (0, 0, 40, 80)
        self.assertEqual(tracker.update([stale, current], 0), [1, 2])
        self.assertEqual(tracker.update([current], .3), [2])
        self.assertEqual(tracker.update([current], .56), [2])
        self.assertGreater(box_iou(stale, current), tracker.minimum_iou)
        self.assertEqual(tracker.update([stale], .6), [2])

    def test_analyzer_remembers_candidate_then_expires_without_violence(self):
        person = Detection("person", (0, 0, 100, 200), 0.9)
        knife = Detection("knife", (50, 100, 60, 120), 0.8)
        detector = _Detector([[person, knife], [person], [person], [person]])
        analyzer = make_analyzer(detector, threat_memory_seconds=3)
        first = analyzer.analyze(None, 0)
        self.assertTrue(first.persons[0]["holder"])
        self.assertTrue(first.weapon_detected)
        self.assertEqual(first.objects[0]["holder_id"], 1)
        remembered = analyzer.analyze(None, 1)
        self.assertFalse(remembered.persons[0]["holder"])
        self.assertTrue(remembered.persons[0]["marked"])
        self.assertFalse(remembered.weapon_detected)
        self.assertFalse(remembered.events)
        self.assertEqual(remembered.alert_level, "alert")
        analyzer.analyze(None, 2)
        expired = analyzer.analyze(None, 3)
        self.assertFalse(expired.persons[0]["marked"])
        self.assertFalse(expired.weapon_detected)
        self.assertEqual(expired.alert_level, "unknown")

    def test_unassociated_object_still_returns_candidate_alert(self):
        detector = _Detector([[Detection("knife", (10, 10, 20, 20), 0.8)]])
        analyzer = make_analyzer(detector)
        result = analyzer.analyze(None, 0)
        self.assertEqual(result.persons, [])
        self.assertIsNone(result.objects[0]["holder_id"])
        self.assertTrue(result.weapon_detected)
        self.assertEqual(result.alert_level, "alert")

    def test_other_classes_do_not_trigger_candidate_alert(self):
        detector = _Detector([[Detection("bicycle", (10, 10, 20, 20), 0.8)]])
        analyzer = make_analyzer(detector)
        result = analyzer.analyze(None, 0)
        self.assertEqual(result.persons, [])
        self.assertEqual(result.objects, [])
        self.assertFalse(result.weapon_detected)
        self.assertEqual(result.alert_level, "unknown")

    def test_invalid_timestamp_is_rejected_before_model_load(self):
        analyzer = make_analyzer(_Detector([]))
        for timestamp in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                analyzer.analyze(None, timestamp)

    def test_labels_association_and_alert_names_come_from_injected_components(self):
        detector = _Detector([[Detection("traveler", (0, 0, 100, 200), 0.9),
                               Detection("blade", (50, 100, 60, 120), 0.8)]])
        analyzer = NodeAnalyzer(
            detector=detector, tracker=IoUTracker(), associator=_NoAssociation(),
            alert_policy=SignalAlertPolicy({"none": "clear", "single": "review", "combined": "urgent"}),
            action_recognizer=_UnknownActions(),
            person_labels=["traveler"], threat_labels=["blade"], threat_memory_seconds=0,
        )
        result = analyzer.analyze(None, 0)
        self.assertEqual(len(result.persons), 1)
        self.assertFalse(result.persons[0]["holder"])
        self.assertFalse(result.persons[0]["marked"])
        self.assertEqual(result.objects[0]["label"], "blade")
        self.assertIsNone(result.objects[0]["holder_id"])
        self.assertEqual(result.alert_level, "review")
        self.assertTrue(result.weapon_detected)

    def test_one_stateful_policy_decision_per_frame_controls_every_event(self):
        person = Detection("person", (0, 0, 100, 200), 0.9)
        knife = Detection("knife", (50, 100, 60, 120), 0.8)
        policy = _CountingPolicy()
        analyzer = make_analyzer(
            _Detector([[person, knife], [person, knife], [person], [person, knife]]),
            policy=policy, actions=_SequenceActions([True, True, False, True]),
        )
        results = [analyzer.analyze(None, index / 10) for index in range(4)]
        self.assertEqual(len(policy.signals), 4)
        self.assertEqual(policy.signals, [(True, True), (True, True), (True, False), (True, True)])
        self.assertEqual([result.alert_level for result in results],
                         ["decision-1", "decision-2", "decision-3", "decision-4"])
        self.assertEqual([len(result.events) for result in results], [3, 0, 0, 3])
        self.assertEqual([event["id"] for result in results for event in result.events], list(range(1, 7)))
        for result in results:
            self.assertTrue(all(event["level"] == result.alert_level for event in result.events))
        self.assertEqual(results[0].action["state"], "ready")
        self.assertEqual({event["kind"] for event in results[0].events},
                         {"weapon_detected", "holder_marked", "violence_detected"})

    def test_replacing_policy_changes_event_severity_without_changing_signals(self):
        detections = [Detection("person", (0, 0, 100, 200), 0.9),
                      Detection("knife", (50, 100, 60, 120), 0.8)]
        outputs = []
        for policy in (SignalAlertPolicy(TEST_LEVELS), _QuietPolicy()):
            analyzer = make_analyzer(_Detector([detections]), policy=policy,
                                     actions=_SequenceActions([True]))
            outputs.append(analyzer.analyze(None, 0))
        self.assertEqual([result.alert_level for result in outputs], ["extreme", "quiet"])
        self.assertTrue(all(result.weapon_detected and result.persons[0]["violence"] for result in outputs))
        self.assertEqual({event["level"] for event in outputs[0].events}, {"extreme"})
        self.assertEqual({event["level"] for event in outputs[1].events}, {"quiet"})


def box(x):
    return (x, 0, x + 20, 50)


class LocalAppearanceTests(unittest.TestCase):
    def setUp(self):
        self.policy = AppearanceAnchors()
        self.ids = [11, 22, 33]
        self.boxes = [box(0), box(20), box(40)]
        self.features = dict(enumerate(np.eye(3, dtype=np.float32)))
        self.tracks = {key: TrackState(bbox, 0.) for key, bbox in zip(self.ids, self.boxes)}

    def step(self, timestamp, raw, boxes, features, secondary=frozenset()):
        for key, bbox in zip(raw, boxes):
            if key is not None:
                self.tracks[key].last_seen = timestamp
                self.tracks[key].bbox = bbox
        return self.policy.correct(raw, boxes, timestamp, self.tracks, secondary, features)

    def train(self):
        for timestamp in (0., .05):
            self.assertEqual(self.step(timestamp, self.ids, self.boxes, self.features), self.ids)

    def test_mutual_swap_preserves_weak_and_unassigned_observations(self):
        self.train()
        raw = [11, 22, None, 33]
        boxes = [box(0), box(20), box(100), box(40)]
        features = {0: self.features[1], 1: self.features[0], 2: self.features[2], 3: self.features[0]}
        expected = [22, 11, None, 33]
        self.assertEqual(self.step(.1, raw, boxes, features, {2, 3}), expected)
        self.assertEqual(self.step(.15, raw, boxes, {}, {2, 3}), expected)
        independent = AppearanceAnchors()
        self.assertEqual(independent.correct(raw, boxes, .15, self.tracks, {2, 3}, {}), raw)

    def test_visible_swap_requires_mature_templates_and_two_matching_directions(self):
        self.step(0., self.ids, self.boxes, self.features)
        swapped = {0: self.features[1], 1: self.features[0]}
        self.assertEqual(self.step(.02, self.ids, self.boxes, swapped), self.ids)
        self.step(.05, self.ids, self.boxes, self.features)
        one_sided = {0: self.features[1], 1: self.features[1]}
        self.assertEqual(self.step(.1, self.ids, self.boxes, one_sided), self.ids)

    def test_absent_label_can_be_claimed_only_once_and_returns_to_the_other_track(self):
        self.train()
        # Both observed people now resemble the absent middle track. The last
        # detection has the stronger preference for it and wins the exchange.
        partial = np.array([.2, .98, 0.], dtype=np.float32)
        partial /= np.linalg.norm(partial)
        observed = {0: partial, 2: self.features[1]}
        self.assertEqual(self.step(.1, [11, None, 33], self.boxes, observed), [11, None, 22])
        self.assertEqual(self.step(.15, self.ids, self.boxes, {}), [11, 33, 22])

    def test_absent_track_needs_a_recent_encounter_and_a_short_local_gap(self):
        self.boxes = [box(0), box(100), box(200)]
        self.train()
        self.assertEqual(self.step(.1, [11], [box(100)], {0: self.features[1]}), [11])
        self.step(.15, self.ids, [box(80), box(100), box(200)], {})
        self.assertEqual(self.step(1., [11], [box(100)], {0: self.features[1]}), [11])

    def test_template_excludes_overlap_secondary_boxes_and_changed_rows(self):
        self.train()
        mixed = np.array([.8, .6, 0.], dtype=np.float32)
        # The small observed secondary box is entirely inside the primary one.
        # Both vectors must be excluded from template updates.
        self.step(.1, [11, 22, None], [box(0), (8, 8, 12, 16), box(40)],
                  {0: mixed, 1: self.features[0], 2: self.features[2]}, {1})
        self.assertEqual(self.policy._templates[11].observations, 2)
        np.testing.assert_array_equal(self.policy._templates[11].vector, self.features[0])
        self.assertEqual(self.policy._templates[22].observations, 2)
        self.assertEqual(self.step(.15, self.ids, self.boxes, {0: self.features[1], 1: self.features[0]}),
                         [22, 11, 33])
        self.assertEqual(self.policy._templates[22].observations, 2)
        self.assertEqual(self.policy._templates[11].observations, 2)

    def test_clock_rewind_and_geometric_expiration_clear_old_state(self):
        self.train()
        self.step(.1, self.ids, self.boxes, {0: self.features[1], 1: self.features[0]})
        self.assertEqual(self.step(0., self.ids, self.boxes, {}), self.ids)
        self.assertFalse(self.policy._templates)
        self.train()
        self.tracks.clear()
        self.assertEqual(self.step(3., [], [], {}), [])
        self.assertFalse(self.policy._templates)
        self.assertFalse(self.policy._labels)
        self.assertFalse(self.policy._encounters)


if __name__ == "__main__":
    unittest.main()
