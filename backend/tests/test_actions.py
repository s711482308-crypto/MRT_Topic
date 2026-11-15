import json
import tempfile
import unittest
from concurrent.futures import Executor, Future
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from app.actions.onnx import ActionAnalyzer, load_labels


class FakeSession:
    def __init__(self, logits=None, fail=False, clip_frames=2):
        self.logits = np.asarray(logits if logits is not None else [[50, 2, -2]], dtype=np.float32)
        self.fail = fail
        self.feeds = []
        self.clip_frames = clip_frames

    def get_inputs(self):
        return [SimpleNamespace(name="input_tensor", type="tensor(float)", shape=[1, 3, self.clip_frames, 4, 4]),
                SimpleNamespace(name="rois", type="tensor(float)", shape=["N", 5])]

    def get_outputs(self):
        return [SimpleNamespace(name="cls_score", shape=["N", 3])]

    def run(self, outputs, feed):
        self.feeds.append(feed)
        if self.fail:
            raise RuntimeError("inference stopped")
        return [self.logits]


class ImmediateExecutor(Executor):
    def submit(self, fn, /, *args, **kwargs):
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            future.set_exception(exc)
        return future


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.model = self.directory / "model.onnx"
        self.model.touch()
        self.labels = self.directory / "labels.pbtxt"
        self.labels.write_text('item { name: "Fight" id: 1 }\nitem { id: 2 name: "Normal" }', encoding="utf-8")
        self.config_path = self.directory / "config.json"
        self.config = {
            "enabled": True, "verified": True,
            "model_contract": {"input_name": "input_tensor", "roi_input_name": "rois",
                               "output_name": "cls_score", "clip_frames": 2,
                               "output_classes": 3, "roi_coordinate_space": "resized_pixels",
                               "output_kind": "logits"},
            "preprocessing": {"color_order": "RGB", "input_scale": 0.5,
                              "mean": [1, 2, 3], "std": [1, 2, 4],
                              "resize_mode": "stretch", "resize_size": [8, 4],
                              "center_crop_size": [4, 4], "sample_interval_seconds": 0.1,
                              "roi_frame_index": 0},
            "inference": {"activation": "sigmoid", "threshold": 0.5,
                          "prediction_interval_seconds": 0.5, "result_ttl_seconds": 0.2},
            "violence_label_ids": [1],
        }
        self.frame = np.full((2, 4, 3), [10, 20, 30], dtype=np.uint8)
        self.person = {"id": 7, "bbox": [0, 0, 4, 2], "confidence": 0.9}

    def tearDown(self):
        self.temp.cleanup()

    def analyzer(self, session=None):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        analyzer = ActionAnalyzer(self.model, self.labels, self.config_path,
                                  session_factory=lambda _: session or FakeSession(), executor=ImmediateExecutor())
        self.addCleanup(analyzer.close)
        return analyzer

    def drive_source_frames(self, analyzer, fps, stride, seconds):
        """Model the service's native-frame scheduler, including stride skips."""
        sampled = []
        first_prediction = None
        for index in range(int(fps * seconds) + 1):
            timestamp = index / fps
            if index % stride and not analyzer.needs_frame(timestamp):
                continue
            previous = analyzer.frames[-1][0] if analyzer.frames else None
            people, status = analyzer.process(self.frame, [self.person], timestamp)
            if analyzer.frames and analyzer.frames[-1][0] != previous:
                sampled.append(analyzer.frames[-1][0])
            if first_prediction is None and people[0]["action_timestamp"] is not None:
                first_prediction = people[0]["action_timestamp"]
        return sampled, first_prediction, status

    def test_unverified_configuration_cannot_trigger_violence(self):
        self.config["verified"] = False
        self.config["preprocessing"]["mean"] = None
        session = FakeSession()
        analyzer = self.analyzer(session)
        for index in range(5):
            people, status = analyzer.process(self.frame, [self.person], index / 10)
        self.assertEqual(status["state"], "unconfigured")
        self.assertEqual(status["labels"], {1: "Fight", 2: "Normal"})
        self.assertIn("preprocessing.mean", status["missing_fields"])
        self.assertIn("verified", status["missing_fields"])
        self.assertIsNone(people[0]["violence"])
        self.assertEqual(session.feeds, [])
        self.assertFalse(analyzer.needs_frame(10))

    def test_needs_frame_is_a_pure_due_check(self):
        analyzer = self.analyzer()
        initial = analyzer.status()
        self.assertTrue(analyzer.needs_frame(0))
        self.assertTrue(analyzer.needs_frame(0))
        self.assertEqual(analyzer.status(), initial)
        analyzer.process(self.frame, [self.person], 0)
        buffered = analyzer.status()
        self.assertFalse(analyzer.needs_frame(0.05))
        self.assertTrue(analyzer.needs_frame(0.1))
        self.assertTrue(analyzer.needs_frame(0.1))
        self.assertEqual(analyzer.status(), buffered)
        # Ordinary YOLO frames before the target do not enter the clip.
        analyzer.process(self.frame, [self.person], 0.05)
        self.assertEqual([row[0] for row in analyzer.frames], [0])
        self.assertAlmostEqual(analyzer.next_sample_at, 0.1)

    def test_native_frame_requests_preserve_action_sampling_across_yolo_strides(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"]["sample_interval_seconds"] = 4 / 30
        self.config["preprocessing"]["roi_frame_index"] = 8
        expected = [index / 30 for index in range(0, 121, 4)]
        for stride in (1, 3, 5):
            with self.subTest(stride=stride):
                session = FakeSession(clip_frames=16)
                analyzer = self.analyzer(session)
                sampled, first_prediction, status = self.drive_source_frames(analyzer, 30, stride, 4)
                np.testing.assert_allclose(sampled, expected)
                self.assertEqual(status["state"], "ready", status)
                self.assertAlmostEqual(first_prediction, 32 / 30)
                self.assertTrue(session.feeds)
                self.assertEqual(session.feeds[0]["input_tensor"].shape, (1, 3, 16, 4, 4))

    def test_non_30fps_sampling_rounds_each_target_without_cumulative_drift(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"]["sample_interval_seconds"] = interval = 4 / 30
        self.config["preprocessing"]["roi_frame_index"] = 8
        for fps in (25, 24000 / 1001):
            with self.subTest(fps=fps):
                analyzer = self.analyzer(FakeSession(clip_frames=16))
                sampled, _, status = self.drive_source_frames(analyzer, fps, 5, 20)
                last_source_time = int(fps * 20) / fps
                targets = np.arange(int((last_source_time + 1e-9) / interval) + 1) * interval
                expected = np.ceil(targets * fps - 1e-9) / fps
                np.testing.assert_allclose(sampled, expected)
                delays = np.asarray(sampled) - targets
                self.assertGreaterEqual(float(delays.min()), -1e-9)
                self.assertLess(float(delays.max()), 1 / fps + 1e-9)
                self.assertEqual(status["state"], "ready", status)
                self.assertAlmostEqual(analyzer.next_sample_at, len(targets) * interval)

    def test_source_that_misses_sampling_slots_stays_unknown_without_stretching_clip(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"]["sample_interval_seconds"] = 4 / 30
        self.config["preprocessing"]["roi_frame_index"] = 8
        session = FakeSession(clip_frames=16)
        analyzer = self.analyzer(session)
        _, first_prediction, status = self.drive_source_frames(analyzer, 6, 1, 5)
        self.assertEqual(status["state"], "warming_up")
        self.assertEqual(status["reason"], "sampling_gap")
        self.assertLess(status["buffered_frames"], 16)
        self.assertIsNone(first_prediction)
        self.assertEqual(session.feeds, [])

    def test_source_at_required_sampling_frequency_can_complete_the_clip(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"]["sample_interval_seconds"] = interval = 4 / 30
        self.config["preprocessing"]["roi_frame_index"] = 8
        session = FakeSession(clip_frames=16)
        analyzer = self.analyzer(session)
        sampled, first_prediction, status = self.drive_source_frames(analyzer, 7.5, 1, 4)
        self.assertEqual(status["state"], "ready", status)
        self.assertAlmostEqual(first_prediction, 8 * interval)
        self.assertAlmostEqual(analyzer.frames[-1][0] - analyzer.frames[0][0], 15 * interval)
        np.testing.assert_allclose(sampled, np.arange(len(sampled)) * interval)
        self.assertTrue(session.feeds)

    def test_normalization_and_rois_follow_same_spatial_transform(self):
        session = FakeSession()
        analyzer = self.analyzer(session)
        analyzer.process(self.frame, [self.person], 0.0)
        people, status = analyzer.process(self.frame, [self.person], 0.1)
        self.assertEqual(status["state"], "ready")
        feed = session.feeds[0]
        self.assertEqual(feed["input_tensor"].shape, (1, 3, 2, 4, 4))
        np.testing.assert_allclose(feed["input_tensor"][0, :, 0, 0, 0], [14, 4, 0.5])
        np.testing.assert_allclose(feed["rois"], [[0, 0, 0, 4, 4]])
        self.assertTrue(people[0]["violence"])
        self.assertEqual(people[0]["action_label"], "Fight")
        self.assertAlmostEqual(people[0]["action_score"], 0.880797, places=5)
        self.assertEqual(people[0]["action_timestamp"], 0.0)
        self.assertNotIn("action_label", self.person)

    def test_center_frame_results_join_by_track_id(self):
        analyzer = self.analyzer()
        analyzer.process(self.frame, [self.person], 0.0)
        new_person = dict(self.person, id=8)
        people, _ = analyzer.process(self.frame, [new_person, self.person], 0.1)
        self.assertIsNone(people[0]["violence"])
        self.assertTrue(people[1]["violence"])

    def test_triggered_fight_label_matches_alert_when_normal_scores_higher(self):
        analyzer = self.analyzer(FakeSession(logits=[[0, 1, 2]]))
        analyzer.process(self.frame, [self.person], 0.0)
        people, _ = analyzer.process(self.frame, [self.person], 0.1)
        self.assertTrue(people[0]["violence"])
        self.assertEqual(people[0]["action_label"], "Fight")
        self.assertEqual(people[0]["action_score"], people[0]["violence_score"])

    def test_expired_prediction_does_not_remain_normal_or_violent(self):
        analyzer = self.analyzer()
        analyzer.process(self.frame, [self.person], 0.0)
        analyzer.process(self.frame, [self.person], 0.1)
        analyzer.process(self.frame, [self.person], 0.2)
        analyzer.process(self.frame, [self.person], 0.3)
        people, _ = analyzer.process(self.frame, [self.person], 0.4)
        self.assertIsNone(people[0]["violence"])
        self.assertIsNone(people[0]["action_label"])

    def test_large_sampling_gap_discards_window_and_cached_prediction(self):
        analyzer = self.analyzer()
        analyzer.process(self.frame, [self.person], 0.0)
        analyzer.process(self.frame, [self.person], 0.1)
        people, status = analyzer.process(self.frame, [self.person], 0.4)
        self.assertEqual(status["state"], "warming_up")
        self.assertEqual(status["reason"], "sampling_gap")
        self.assertEqual(status["buffered_frames"], 1)
        self.assertIsNone(status["prediction_timestamp"])
        self.assertIsNone(people[0]["violence"])

    def test_timestamp_or_geometry_reset_clears_previous_prediction_metadata(self):
        cases = [(self.frame, 0.05), (np.zeros((4, 8, 3), dtype=np.uint8), 0.2)]
        for frame, timestamp in cases:
            with self.subTest(timestamp=timestamp, shape=frame.shape):
                analyzer = self.analyzer()
                analyzer.process(self.frame, [self.person], 0.0)
                _, status = analyzer.process(self.frame, [self.person], 0.1)
                self.assertEqual(status["prediction_timestamp"], 0.0)
                people, status = analyzer.process(frame, [self.person], timestamp)
                self.assertEqual(status["state"], "warming_up")
                self.assertEqual(status["reason"], "buffering")
                self.assertIsNone(status["prediction_timestamp"])
                self.assertIsNone(people[0]["action_label"])
                self.assertIsNone(people[0]["violence"])

    def test_inference_failure_is_visible_and_discards_predictions(self):
        analyzer = self.analyzer(FakeSession(fail=True))
        analyzer.process(self.frame, [self.person], 0.0)
        people, status = analyzer.process(self.frame, [self.person], 0.1)
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["reason"], "action_inference_failed")
        self.assertIn("inference stopped", status["error"])
        self.assertIsNone(people[0]["violence"])
        self.assertFalse(analyzer.needs_frame(10))

    def test_softmax_background_is_not_an_action_class(self):
        self.config["inference"]["activation"] = "softmax"
        analyzer = self.analyzer(FakeSession(logits=[[10, -2, 2]]))
        analyzer.process(self.frame, [self.person], 0.0)
        people, _ = analyzer.process(self.frame, [self.person], 0.1)
        self.assertFalse(people[0]["violence"])
        self.assertIsNone(people[0]["action_label"])

    def test_invalid_normalization_and_duplicate_labels_fail_clearly(self):
        self.config["preprocessing"]["std"] = [0, 1, 1]
        self.assertEqual(self.analyzer().status()["state"], "failed")
        self.labels.write_text('item { name: "Fight" id: 1 } item { name: "Normal" id: 1 }', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid_action_label_map"):
            load_labels(self.labels)

    def test_boolean_model_dimensions_indices_and_class_ids_are_invalid_configuration(self):
        original = json.loads(json.dumps(self.config))
        for section, key, value in [
            ("preprocessing", "resize_size", [True, 4]),
            ("preprocessing", "center_crop_size", [4, True]),
            ("preprocessing", "roi_frame_index", True),
            (None, "violence_label_ids", [True]),
        ]:
            with self.subTest(section=section, key=key):
                self.config = json.loads(json.dumps(original))
                target = self.config if section is None else self.config[section]
                target[key] = value
                session = FakeSession()
                analyzer = self.analyzer(session)
                self.assertEqual(analyzer.status()["state"], "failed")
                self.assertEqual(analyzer.status()["reason"], "configuration_invalid")
                self.assertEqual(session.feeds, [])


if __name__ == "__main__":
    unittest.main()
