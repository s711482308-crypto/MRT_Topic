"""Meaningful domain tests that run without model weights or ML dependencies."""

import unittest

from node_fixtures import NodeAnalyzer
from server.nodes import DetectionBatch, FrameInput
from server.types.components import (
    BaseActionRecognizer,
    BaseAlertPolicy,
    BaseAssociator,
    BaseDetector,
    BaseTracker,
)
from server.types.contracts import Detection

from nodes.holder_association.overlap import OverlapAssociator, overlap
from nodes.iou_tracking.config import TrackingConfig
from nodes.iou_tracking.iou import IoUTracker, box_iou
from nodes.iou_tracking.node import IoUTrackingNode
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
        self.assertTrue(remembered.weapon_detected)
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


if __name__ == "__main__":
    unittest.main()
