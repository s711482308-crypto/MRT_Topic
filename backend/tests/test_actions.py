import json
import tempfile
import unittest
from concurrent.futures import Executor, Future
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from nodes.onnx_action.deployment import load_labels
from nodes.onnx_action.inference import fall_recovery_pairs, infer_clip
from nodes.onnx_action.recognizer import ActionAnalyzer
from nodes.onnx_action.types import ActionClip, ActionRoI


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

    def drive_source_frames(self, analyzer, fps, seconds):
        """Feed every source frame; temporal sampling belongs to the recognizer."""
        sampled = []
        first_prediction = None
        for index in range(int(fps * seconds) + 1):
            timestamp = index / fps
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

    def test_full_source_frames_preserve_training_sampling_and_roi_reference_time(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"]["sample_interval_seconds"] = 4 / 30
        self.config["preprocessing"]["roi_frame_index"] = 8
        expected = [index / 30 for index in range(0, 121, 4)]
        session = FakeSession(clip_frames=16)
        analyzer = self.analyzer(session)
        sampled, first_prediction, status = self.drive_source_frames(analyzer, 30, 4)
        np.testing.assert_allclose(sampled, expected)
        self.assertEqual(status["state"], "ready", status)
        self.assertAlmostEqual(first_prediction, 32 / 30)
        self.assertTrue(session.feeds)
        self.assertEqual(session.feeds[0]["input_tensor"].shape, (1, 3, 16, 4, 4))

    def test_startup_padding_waits_for_half_a_clip_and_keeps_real_timestamps(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"].update(sample_interval_seconds=4 / 30, roi_frame_index=8,
                                            startup_edge_padding=True)
        session = FakeSession(clip_frames=16)
        analyzer = self.analyzer(session)
        for index in range(28):
            frame = np.full_like(self.frame, index)
            people, _ = analyzer.process(frame, [self.person], index / 30)
            self.assertIsNone(people[0]["violence"])
        self.assertEqual(session.feeds, [])
        people, status = analyzer.process(np.full_like(self.frame, 28), [self.person], 28 / 30)
        self.assertEqual(status["state"], "warming_up")
        self.assertEqual(status["buffered_frames"], 8)
        self.assertEqual(people[0]["action_timestamp"], 0.0)
        samples = session.feeds[0]["input_tensor"][0, 0, :, 0, 0]
        np.testing.assert_array_equal(samples, [value / 2 - 1 for value in [0] * 8 + list(range(0, 29, 4))])

        for index in range(30, 38):
            people, status = analyzer.process(self.frame, [self.person], index * 4 / 30)
        self.assertEqual(len(session.feeds), 1)
        self.assertIsNone(people[0]["violence"])
        self.assertEqual(status["state"], "warming_up")

    def test_startup_prediction_does_not_survive_the_first_full_window_without_a_roi(self):
        self.config["model_contract"].update(clip_frames=16, temporal_roi_pool=True)
        self.config["preprocessing"].update(sample_interval_seconds=4 / 30, roi_frame_index=8,
                                            startup_edge_padding=True)
        self.config["inference"]["result_ttl_seconds"] = 2.0
        session = FakeSession(clip_frames=16)
        analyzer = self.analyzer(session)
        for index in range(8):
            people, _ = analyzer.process(self.frame, [self.person], index * 4 / 30)
        self.assertTrue(people[0]["violence"])

        for index in range(8, 15):
            analyzer.process(self.frame, [], index * 4 / 30)
        people, status = analyzer.process(self.frame, [self.person], 2.0)
        self.assertEqual(status["state"], "ready")
        self.assertIsNone(status["prediction_timestamp"])
        self.assertIsNone(people[0]["violence"])
        self.assertEqual(len(session.feeds), 1)

    def test_non_30fps_sampling_rounds_each_target_without_cumulative_drift(self):
        self.config["model_contract"]["clip_frames"] = 16
        self.config["preprocessing"]["sample_interval_seconds"] = interval = 4 / 30
        self.config["preprocessing"]["roi_frame_index"] = 8
        for fps in (25, 24000 / 1001):
            with self.subTest(fps=fps):
                analyzer = self.analyzer(FakeSession(clip_frames=16))
                sampled, _, status = self.drive_source_frames(analyzer, fps, 20)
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
        _, first_prediction, status = self.drive_source_frames(analyzer, 6, 5)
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
        sampled, first_prediction, status = self.drive_source_frames(analyzer, 7.5, 4)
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

    def test_action_clip_preserves_channel_time_and_pixel_order(self):
        self.config["preprocessing"].update(resize_size=[4, 4], center_crop_size=None)
        first = np.arange(48, dtype=np.uint8).reshape(4, 4, 3)
        second = 60 - first
        for color_order in ("RGB", "BGR"):
            with self.subTest(color_order=color_order):
                self.config["preprocessing"]["color_order"] = color_order
                session = FakeSession()
                analyzer = self.analyzer(session)
                analyzer.process(first, [self.person], 0.0)
                analyzer.process(second, [self.person], 0.1)

                images = session.feeds[0]["input_tensor"]
                self.assertEqual(images.shape, (1, 3, 2, 4, 4))
                self.assertEqual(images.dtype, np.float32)
                self.assertTrue(images.flags.c_contiguous)
                for index, frame in enumerate((first, second)):
                    pixels = frame[:, :, ::-1] if color_order == "RGB" else frame
                    expected = (pixels * 0.5 - [1, 2, 3]) / [1, 2, 4]
                    np.testing.assert_array_equal(images[0, :, index].transpose(1, 2, 0), expected)
                np.testing.assert_array_equal(first, np.arange(48, dtype=np.uint8).reshape(4, 4, 3))
                np.testing.assert_array_equal(second, 60 - first)

    def test_center_frame_results_join_by_track_id(self):
        analyzer = self.analyzer()
        analyzer.process(self.frame, [self.person], 0.0)
        new_person = dict(self.person, id=8)
        people, _ = analyzer.process(self.frame, [new_person, self.person], 0.1)
        self.assertIsNone(people[0]["violence"])
        self.assertTrue(people[1]["violence"])

    def test_missing_reference_roi_uses_two_real_recent_samples_and_actual_roi_time(self):
        self.config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        self.config["preprocessing"]["roi_frame_index"] = 1
        session = FakeSession(clip_frames=4)
        analyzer = self.analyzer(session)
        analyzer.process(self.frame, [], 0.0)
        analyzer.process(self.frame, [dict(self.person, id=8)], 0.1)
        analyzer.process(self.frame, [dict(self.person, bbox=[1.5, 0, 2.5, 2])], 0.2)
        people, _ = analyzer.process(self.frame, [self.person], 0.3)
        self.assertEqual(people[0]["action_timestamp"], 0.2)
        np.testing.assert_array_equal(session.feeds[0]["rois"], [[0, 1, 0, 3, 4]])

    def test_empty_reference_attempt_retries_when_the_current_id_has_two_observations(self):
        self.config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        self.config["preprocessing"]["roi_frame_index"] = 1
        session = FakeSession(clip_frames=4)
        analyzer = self.analyzer(session)
        analyzer.process(self.frame, [self.person], 0.0)
        analyzer.process(self.frame, [], 0.1)
        analyzer.process(self.frame, [], 0.2)
        people, _ = analyzer.process(self.frame, [self.person], 0.3)
        self.assertEqual(session.feeds, [])
        self.assertIsNone(people[0]["action_timestamp"])
        people, _ = analyzer.process(self.frame, [self.person], 0.4)
        self.assertEqual(len(session.feeds), 1)
        self.assertEqual(people[0]["action_timestamp"], 0.3)

    def test_regular_prediction_reuses_the_same_roi_window_after_a_retry(self):
        self.config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        self.config["preprocessing"]["roi_frame_index"] = 1
        self.config["inference"]["prediction_interval_seconds"] = .41
        session = FakeSession(clip_frames=4)
        analyzer = self.analyzer(session)
        for frame in range(6):
            analyzer.process(self.frame, [], frame / 10)
        analyzer.process(self.frame, [self.person], .6)
        analyzer.process(self.frame, [self.person], .7)
        people, _ = analyzer.process(self.frame, [self.person], .71)
        self.assertEqual(len(session.feeds), 1)
        self.assertEqual(people[0]["action_timestamp"], .6)

    def test_negative_retry_covers_the_next_tick_even_after_another_sample(self):
        self.config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        self.config["preprocessing"]["roi_frame_index"] = 1
        self.config["inference"].update(prediction_interval_seconds=.51, result_ttl_seconds=2.0)
        session = FakeSession(logits=[[0, -2, 2]], clip_frames=4)
        analyzer = self.analyzer(session)
        for index in range(6):
            analyzer.process(self.frame, [], index / 10)
        for timestamp in (.6, .7, .8, .81):
            people, _ = analyzer.process(self.frame, [self.person], timestamp)
        self.assertFalse(people[0]["violence"])
        self.assertEqual(people[0]["action_timestamp"], .6)
        self.assertEqual(len(session.feeds), 1)
        for timestamp in (.9, 1.0, 1.1, 1.2, 1.3, 1.32):
            analyzer.process(self.frame, [self.person], timestamp)
        self.assertEqual(len(session.feeds), 2)

    def test_coalescing_a_covered_tick_does_not_open_an_extra_retry(self):
        self.config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        self.config["preprocessing"]["roi_frame_index"] = 1
        self.config["inference"].update(prediction_interval_seconds=.51, result_ttl_seconds=2.0)
        session = FakeSession(logits=[[0, -2, 2]], clip_frames=4)
        analyzer = self.analyzer(session)
        for index in range(6):
            analyzer.process(self.frame, [], index / 10)
        for timestamp in (.6, .7):
            analyzer.process(self.frame, [self.person], timestamp)
        current = [self.person, dict(self.person, id=8)]
        for timestamp in (.8, .81, .9):
            people, _ = analyzer.process(self.frame, current, timestamp)
        self.assertEqual(len(session.feeds), 1)
        self.assertFalse(people[0]["violence"])
        self.assertIsNone(people[1]["violence"])

    def test_new_low_neighbor_advances_one_full_clip_after_a_near_threshold_result(self):
        self.config["model_contract"].update(clip_frames=6, temporal_roi_pool=True)
        self.config["preprocessing"].update(roi_frame_index=1, resize_size=[8, 8], center_crop_size=None)
        self.config["inference"].update(early_interaction_recheck=True, result_ttl_seconds=2.0)
        frame = np.zeros((8, 8, 3), dtype=np.uint8)
        original = [dict(id=7, bbox=[1, 0, 3, 6])]
        moved = [dict(id=7, bbox=[4, 0, 6, 6])]
        low_partner = dict(id=8, bbox=[6, 3, 7, 5])
        session = FakeSession(logits=[[0, -.2, 2]], clip_frames=6)
        analyzer = self.analyzer(session)
        for index, people in enumerate(([], [], [], original, moved, moved)):
            result, _ = analyzer.process(frame, people, index / 10)
        self.assertFalse(result[0]["violence"])
        session.logits = np.array([[0, 2, 1]], dtype=np.float32)
        result, _ = analyzer.process(frame, [*moved, low_partner], .6)
        self.assertTrue(result[0]["violence"])
        self.assertIsNone(result[1]["violence"])
        self.assertEqual(len(session.feeds), 2)
        for index in range(7, 11):
            analyzer.process(frame, moved, index / 10)
        self.assertEqual(len(session.feeds), 2)

    def test_retry_waits_for_next_tick_only_for_live_negative_results(self):
        self.config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        self.config["preprocessing"]["roi_frame_index"] = 1
        for logit, ttl, track_id, expected_calls in ((-2, 2., 7, 1), (2, 2., 7, 2),
                                                     (-2, .25, 7, 2), (-2, 2., 8, 2)):
            with self.subTest(logit=logit, ttl=ttl, track_id=track_id):
                self.config["inference"]["result_ttl_seconds"] = ttl
                session = FakeSession(logits=[[0, logit, 2]], clip_frames=4)
                analyzer = self.analyzer(session)
                for index in range(9):
                    people = [self.person] if index < 4 else []
                    analyzer.process(self.frame, people, index / 10)
                reappeared = dict(self.person, id=track_id)
                analyzer.process(self.frame, [reappeared], .9)
                analyzer.process(self.frame, [reappeared], 1.0)
                self.assertEqual(len(session.feeds), expected_calls)

    def test_triggered_fight_label_matches_alert_when_normal_scores_higher(self):
        analyzer = self.analyzer(FakeSession(logits=[[0, 1, 2]]))
        analyzer.process(self.frame, [self.person], 0.0)
        people, _ = analyzer.process(self.frame, [self.person], 0.1)
        self.assertTrue(people[0]["violence"])
        self.assertEqual(people[0]["action_label"], "Fight")
        self.assertEqual(people[0]["action_score"], people[0]["violence_score"])

    def test_recent_rois_need_two_positive_observations_and_keep_their_time(self):
        config = self.config
        config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        config["inference"]["recent_roi_support"] = True
        image = np.zeros((3, 8, 8), dtype=np.float32)
        transform = (1., 1., 0, 0)
        reference = (0., image, [dict(id=7, bbox=[0, 0, 2, 2])], transform)
        frames = (reference, *((index / 10, image, [dict(id=7, bbox=[index + 3, 0, index + 5, 2]),
                                                    dict(id=8, bbox=[index + 2, 0, index + 4, 2])], transform)
                               for index in range(1, 4)))
        clip = ActionClip(0, .3, frames, (ActionRoI(7, 0., (0., 0., 2., 2.), transform),))
        for logits, expected in (([-1, 2, -1, 2], .3), ([-1, 2, -1, -1], 0.), ([2, 2, 2, 2], 0.)):
            with self.subTest(logits=logits):
                session = FakeSession(logits=[[0, score, 0] for score in logits], clip_frames=4)
                prediction = infer_clip(clip, config, {1: "Fight", 2: "Normal"}, session.run)
                self.assertEqual(len(session.feeds), 1)
                self.assertEqual(session.feeds[0]["rois"].shape, (4, 5))
                self.assertEqual(prediction.persons[7]["action_timestamp"], expected)
                self.assertEqual(prediction.persons[7]["violence"], logits.count(2) >= 2)

        unaccompanied = tuple((timestamp, frame, people[:1], transform)
                              for timestamp, frame, people, transform in frames)
        session = FakeSession(logits=[[0, -1, 0]], clip_frames=4)
        prediction = infer_clip(ActionClip(0, .3, unaccompanied, clip.rois),
                                config, {1: "Fight", 2: "Normal"}, session.run)
        self.assertFalse(prediction.persons[7]["violence"])
        self.assertEqual(session.feeds[0]["rois"].shape, (1, 5))

    def test_contact_rois_keep_actor_identity_and_require_both_scores(self):
        config = self.config
        config["model_contract"].update(clip_frames=4, temporal_roi_pool=True)
        config["inference"]["recent_roi_support"] = True
        image = np.zeros((3, 8, 8), dtype=np.float32)
        transform = (1., 1., 0, 0)
        original = [dict(id=7, bbox=[0, 0, 3, 3]), dict(id=8, bbox=[1, 0, 4, 3])]
        current = [dict(id=7, bbox=[4, 0, 7, 3]), dict(id=8, bbox=[5, 1, 8, 4])]
        frames = ((0., image, original, transform), (.1, image, [], transform),
                  (.2, image, [], transform), (.3, image, current, transform))
        rois = (ActionRoI(7, 0., (0., 0., 3., 3.), transform),)
        labels = {1: "Fight", 2: "Normal"}
        for logits, expected, violent in (([-1, 2, 1], .3, True), ([-1, 2, -1], 0., False),
                                          ([-1, -1, 2], 0., False), ([1, 2, 2], 0., True)):
            with self.subTest(logits=logits):
                session = FakeSession(logits=[[0, score, 0] for score in logits], clip_frames=4)
                prediction = infer_clip(ActionClip(0, .3, frames, rois), config, labels, session.run)
                self.assertEqual(len(session.feeds), 1)
                np.testing.assert_array_equal(session.feeds[0]["rois"],
                                              [[0, 0, 0, 3, 3], [0, 4, 0, 7, 3], [0, 4, 0, 8, 4]])
                self.assertEqual(set(prediction.persons), {7})
                self.assertEqual(prediction.persons[7]["action_timestamp"], expected)
                self.assertEqual(prediction.persons[7]["violence"], violent)

        different_peer = [current[0], dict(current[1], id=9)]
        frames = (*frames[:-1], (.3, image, different_peer, transform))
        session = FakeSession(logits=[[0, -1, 0]], clip_frames=4)
        prediction = infer_clip(ActionClip(0, .3, frames, rois), config, labels, session.run)
        self.assertFalse(prediction.persons[7]["violence"])
        self.assertEqual(session.feeds[0]["rois"].shape, (1, 5))

    def test_bootstrap_contact_uses_two_real_observations_after_a_stale_first_box(self):
        config = self.config
        config["model_contract"].update(clip_frames=5, temporal_roi_pool=True)
        config["inference"]["recent_roi_support"] = True
        image = np.zeros((3, 8, 8), dtype=np.float32)
        transform = (1., 1., 0, 0)
        first = (0., image, [dict(id=7, bbox=[0, 0, 2, 3])], transform)
        frames = (first, first, *((timestamp, image, [dict(id=7, bbox=[x, 0, x + 2, 4]),
                                                       dict(id=8, bbox=[x + 1, 0, x + 3, 4])], transform)
                                 for timestamp, x in ((.1, 1), (.2, 2), (.3, 5))))
        clip = ActionClip(0, .3, frames, (ActionRoI(7, 0., (0., 0., 2., 3.), transform),), edge_padded=True)
        session = FakeSession(logits=[[0, -1, 0], [0, 2, 0], [0, 1, 0]], clip_frames=5)
        prediction = infer_clip(clip, config, {1: "Fight", 2: "Normal"}, session.run)
        self.assertEqual(len(session.feeds), 1)
        self.assertTrue(prediction.persons[7]["violence"])
        self.assertEqual(prediction.persons[7]["action_timestamp"], .2)
        np.testing.assert_allclose(session.feeds[0]["rois"],
                                   [[0, 0, 0, 2, 3], [0, 2.2, .2, 3.8, 2.88], [0, 1, 0, 4, 4]])

    def test_startup_midpoint_recovers_a_fall_between_regular_samples(self):
        self.config["model_contract"].update(clip_frames=8, temporal_roi_pool=True)
        self.config["preprocessing"].update(sample_interval_seconds=.2, roi_frame_index=4,
                                            resize_size=[8, 8], center_crop_size=None,
                                            startup_edge_padding=True, startup_midpoint_recovery=True)
        self.config["inference"]["result_ttl_seconds"] = 1.0
        standing = [dict(id=7, bbox=[1, 1, 3, 6])]
        dropping = [dict(id=7, bbox=[2, 2, 4, 6])]
        low = [dict(id=7, bbox=[2, 3, 7, 6])]
        for support_score in (1., -1.):
            with self.subTest(support_score=support_score):
                session = FakeSession(logits=[[0, -.2, 2]], clip_frames=8)
                analyzer = self.analyzer(session)
                for index in range(10):
                    frame = np.full((8, 8, 3), index, dtype=np.uint8)
                    analyzer.process(frame, standing if index != 9 else dropping, index / 10)
                frame = np.zeros((8, 8, 3), dtype=np.uint8)
                analyzer.process(frame, [], 1.0)
                session.logits = np.array([[0, 2, 3], [0, support_score, 3]], dtype=np.float32)
                result, status = analyzer.process(np.full_like(frame, 11), low, 1.1)
                self.assertEqual(len(session.feeds), 2)
                self.assertEqual(status["state"], "warming_up")
                self.assertEqual(result[0]["violence"], support_score > 0)
                self.assertEqual(result[0]["action_timestamp"], .7 if support_score > 0 else 0.)
                self.assertEqual([sample[0] for sample in analyzer.frames], [0., .2, .4, .6, .8, 1.])
                np.testing.assert_array_equal(session.feeds[-1]["rois"], [[0, 1, 1, 3, 6], [0, 1, 1, 7, 6]])
                values = session.feeds[-1]["input_tensor"][0, 0, :, 0, 0]
                np.testing.assert_allclose(values, np.array([0, 0, 1, 3, 5, 7, 9, 11]) * .5 - 1)
                result, _ = analyzer.process(frame, low, 1.15)
                self.assertEqual(result[0]["violence"], support_score > 0)
                self.assertEqual(len(session.feeds), 2)

    def test_early_startup_uses_real_boxes_and_preserves_the_regular_tick(self):
        self.config["model_contract"].update(clip_frames=12, temporal_roi_pool=True)
        self.config["preprocessing"].update(roi_frame_index=6, resize_size=[8, 8], center_crop_size=None,
                                            startup_edge_padding=True, startup_interaction_samples=4)
        self.config["inference"]["result_ttl_seconds"] = 2.0
        frame = np.zeros((8, 8, 3), dtype=np.uint8)
        partner = dict(id=8, bbox=[3, 3, 5, 7])
        for support_score in (2., -1.):
            with self.subTest(support_score=support_score):
                session = FakeSession(logits=[[0, 2, -1], [0, support_score, -1]], clip_frames=12)
                analyzer = self.analyzer(session)
                for index in range(4):
                    box = [1 + index / 10, 0, 5 + index / 10, 7]
                    person = dict(id=7, bbox=box)
                    result, status = analyzer.process(frame, [person, partner] if index == 3 else [person], index / 10)
                self.assertEqual(len(session.feeds), 1)
                np.testing.assert_allclose(session.feeds[0]["rois"], [[0, 1.3, 0, 5.3, 7], [0, 1.2, 0, 5.2, 7]])
                if support_score > 0:
                    self.assertTrue(result[0]["violence"])
                    self.assertEqual(status["prediction_timestamp"], .3)
                    self.assertEqual(result[0]["action_timestamp"], .3)
                else:
                    self.assertIsNone(result[0]["violence"])
                    self.assertIsNone(status["prediction_timestamp"])
                self.assertIsNone(result[1]["violence"])
                session.logits = np.array([[0, 2, -1]], dtype=np.float32)
                analyzer.process(frame, [person], .4)
                self.assertEqual(len(session.feeds), 1)
                analyzer.process(frame, [person], .5)
                self.assertEqual(len(session.feeds), 2)

    def recovered_fall_sequence(self, *, onset=34, fps=20, prediction_frames=10,
                                partner_ids=(8, 8), violence_ids=(1,)):
        self.config["model_contract"].update(clip_frames=8, temporal_roi_pool=True)
        self.config["preprocessing"].update(roi_frame_index=4, resize_size=[8, 8], center_crop_size=None,
                                            sample_interval_seconds=4 / fps)
        self.config["inference"].update(recovered_fall_recheck=True, prediction_interval_seconds=prediction_frames / fps,
                                        result_ttl_seconds=1.0)
        self.config["violence_label_ids"] = list(violence_ids)
        session = FakeSession(logits=[[0, -2, -2], [0, -2, -2]], clip_frames=8)
        analyzer = self.analyzer(session)
        partners = dict(zip((onset - 16, onset - 12), partner_ids))

        def observe(index):
            actor = dict(id=7, bbox=[1, 1, 3, 6])
            if onset - 4 <= index < onset:
                actor["bbox"] = [2, 2, 4, 6]
            elif onset <= index:
                actor.update(bbox=[2, 3, 7, 6], detection_recovered=True)
            people = [actor, dict(id=9, bbox=[6, 0, 8, 3])]
            if index in partners:
                people.append(dict(id=partners[index], bbox=[2, 1, 4, 6]))
            frame = np.full((8, 8, 3), index, dtype=np.uint8)
            return analyzer.process(frame, people, index / fps)

        return analyzer, session, observe

    def test_recovered_fall_uses_its_source_phase_and_confirms_once_in_the_regular_clip(self):
        for onset, fps, support in ((34, 20, 2), (32, 30, 2), (34, 20, -2)):
            with self.subTest(onset=onset, fps=fps, support=support):
                analyzer, session, observe = self.recovered_fall_sequence(onset=onset, fps=fps)
                for index in range(onset):
                    people, status = observe(index)
                self.assertEqual(status["state"], "ready")
                self.assertFalse(people[0]["violence"])
                self.assertEqual(len(session.feeds), 1)
                self.assertAlmostEqual(analyzer.last_prediction_at, 28 / fps)

                session.logits = np.array([[0, 2, -2], [0, 2, -2]], dtype=np.float32)
                people, status = observe(onset)
                self.assertEqual(len(session.feeds), 2)
                self.assertTrue(people[0]["violence"])
                self.assertFalse(people[1]["violence"])
                self.assertAlmostEqual(people[0]["action_timestamp"], (onset - 8) / fps)
                self.assertAlmostEqual(status["prediction_timestamp"], (onset - 8) / fps)
                self.assertAlmostEqual(analyzer.last_prediction_at, 28 / fps)
                fall_feed = session.feeds[-1]
                expected = np.arange(onset - 28, onset + 1, 4) * .5 - 1
                np.testing.assert_array_equal(fall_feed["input_tensor"][0, 0, :, 0, 0], expected)
                np.testing.assert_array_equal(fall_feed["rois"], [[0, 1, 1, 3, 6], [0, 1, 1, 7, 6]])
                for index in range(onset, 38):
                    observe(index)
                self.assertEqual(len(session.feeds), 2)

                session.logits = np.array([[0, -2, -2], [0, -2, -2], [0, 2, -2], [0, support, -2]], dtype=np.float32)
                people, _ = observe(38)
                self.assertEqual(len(session.feeds), 3)
                self.assertEqual(people[0]["violence"], support > 0)
                self.assertFalse(people[1]["violence"])
                selected = onset - 8 if support > 0 else 24
                self.assertAlmostEqual(people[0]["action_timestamp"], selected / fps)
                confirm_feed = session.feeds[-1]
                np.testing.assert_array_equal(confirm_feed["rois"][-2:], fall_feed["rois"])
                expected = np.arange(8, 37, 4) * .5 - 1
                np.testing.assert_array_equal(confirm_feed["input_tensor"][0, 0, :, 0, 0], expected)

                session.logits = np.array([[0, -2, -2], [0, -2, -2]], dtype=np.float32)
                for index in range(39, 49):
                    people, status = observe(index)
                self.assertEqual(status["state"], "ready")
                self.assertEqual(len(session.feeds), 4)
                self.assertEqual(len(session.feeds[-1]["rois"]), 2)
                self.assertFalse(people[0]["violence"])

    def test_recovered_fall_waits_for_newer_images_before_rescoring_the_actor(self):
        for onset, prediction_frames in ((36, 10), (34, 7)):
            with self.subTest(onset=onset, prediction_frames=prediction_frames):
                fps = 20
                prior_tick = 28
                old_tick = prior_tick + prediction_frames
                new_tick = old_tick + prediction_frames
                _, session, observe = self.recovered_fall_sequence(
                    onset=onset, fps=fps, prediction_frames=prediction_frames,
                )
                for index in range(onset):
                    observe(index)
                session.logits = np.array([[0, 2, -2], [0, 2, -2]], dtype=np.float32)
                for index in range(onset, old_tick):
                    people, _ = observe(index)
                self.assertEqual(len(session.feeds), 2)
                self.assertTrue(people[0]["violence"])

                session.logits = np.array([[0, 2, -2]], dtype=np.float32)
                people, status = observe(old_tick)
                self.assertEqual(status["state"], "ready")
                self.assertEqual(len(session.feeds), 3)
                np.testing.assert_array_equal(session.feeds[-1]["rois"], [[0, 6, 0, 8, 3]])
                self.assertTrue(people[0]["violence"])
                self.assertAlmostEqual(people[0]["action_timestamp"], (onset - 8) / fps)
                self.assertTrue(people[1]["violence"])
                self.assertAlmostEqual(people[1]["action_timestamp"], (old_tick // 4 * 4 - 12) / fps)

                session.logits = np.array([[0, -2, -2], [0, -2, -2]], dtype=np.float32)
                for index in range(old_tick + 1, new_tick + 1):
                    people, status = observe(index)
                self.assertEqual(status["state"], "ready")
                self.assertEqual(len(session.feeds), 4)
                self.assertEqual(len(session.feeds[-1]["rois"]), 2)
                self.assertFalse(people[0]["violence"])
                self.assertFalse(people[1]["violence"])

    def test_recovered_fall_requires_the_same_partner_and_two_scores_for_the_same_label(self):
        cases = (
            ((8, 10), [[0, 2, -2], [0, 2, -2]], 1),
            ((8, 8), [[0, 2, -2], [0, -2, -2]], 2),
            ((8, 8), [[0, 2, -2], [0, -2, 2]], 2),
            ((8, 8), [[0, -2, -2], [0, -2, -2]], 2),
        )
        for partner_ids, logits, calls in cases:
            with self.subTest(partner_ids=partner_ids, logits=logits):
                _, session, observe = self.recovered_fall_sequence(partner_ids=partner_ids, violence_ids=(1, 2))
                for index in range(34):
                    observe(index)
                session.logits = np.asarray(logits, dtype=np.float32)
                people, status = observe(34)
                self.assertEqual(status["state"], "ready")
                self.assertEqual(len(session.feeds), calls)
                self.assertFalse(people[0]["violence"])
                self.assertFalse(people[1]["violence"])
                self.assertAlmostEqual(people[0]["action_timestamp"], .8)

                session.logits = np.array([[0, -2, -2], [0, -2, -2]], dtype=np.float32)
                for index in range(35, 39):
                    people, status = observe(index)
                self.assertEqual(status["state"], "ready")
                self.assertEqual(len(session.feeds), calls + 1)
                self.assertEqual(len(session.feeds[-1]["rois"]), 2)
                self.assertFalse(people[0]["violence"])

    def test_recovered_fall_drops_attempt_and_confirmation_history_on_seek(self):
        _, session, observe = self.recovered_fall_sequence()
        for index in range(34):
            observe(index)
        session.logits = np.array([[0, 2, -2], [0, 2, -2]], dtype=np.float32)
        people, _ = observe(34)
        self.assertTrue(people[0]["violence"])
        self.assertEqual(len(session.feeds), 2)

        people, status = observe(0)
        self.assertEqual(status["state"], "warming_up")
        self.assertEqual(status["buffered_frames"], 1)
        self.assertIsNone(status["prediction_timestamp"])
        self.assertIsNone(people[0]["violence"])
        self.assertEqual(len(session.feeds), 2)

        session.logits = np.array([[0, -2, -2], [0, -2, -2]], dtype=np.float32)
        for index in range(1, 34):
            people, status = observe(index)
        self.assertEqual(status["state"], "ready")
        self.assertEqual(len(session.feeds), 3)
        self.assertEqual(len(session.feeds[-1]["rois"]), 2)
        self.assertFalse(people[0]["violence"])
        session.logits = np.array([[0, 2, -2], [0, 2, -2]], dtype=np.float32)
        people, _ = observe(34)
        self.assertEqual(len(session.feeds), 4)
        self.assertTrue(people[0]["violence"])

    def test_recovered_fall_skips_a_swept_box_equal_to_the_earlier_box(self):
        image = np.zeros((3, 8, 8), dtype=np.float32)
        transform = (1., 1., 0, 0)
        boxes = ([1, 0, 6, 8], [1, 3, 6, 7], [1, 5, 6, 8])
        samples = [(index / 10, image, [dict(id=7, bbox=box)], transform) for index, box in enumerate(boxes)]
        self.assertEqual(tuple(fall_recovery_pairs(samples, {7})), ())

    def test_recovered_fall_rejects_boxes_that_collapse_to_one_clipped_roi(self):
        image = np.zeros((3, 4, 4), dtype=np.float32)
        transform = (1., 1., 0, 0)
        frames = ((0., image, [], transform), (.1, image, [], transform))
        ordinary = ActionRoI(7, 0., (1., 1., 3., 3.), transform)
        earlier = ActionRoI(7, 0., (0., 0., 6., 4.), transform)
        swept = ActionRoI(7, .1, (0., 0., 8., 6.), transform)
        pairs = ((earlier, swept),)
        labels = {1: "Fight", 2: "Normal"}

        def score_rois(outputs, feed):
            rois = feed["rois"]
            logits = np.full((len(rois), 3), -2, dtype=np.float32)
            logits[np.all(rois == [0, 0, 0, 4, 4], axis=1), 1] = 2
            return [logits]

        recovered = ActionClip(0, .1, frames, recovery_pairs=pairs)
        self.assertEqual(infer_clip(recovered, self.config, labels, score_rois).persons, {})

        regular = ActionClip(0, .1, frames, rois=(ordinary,), confirmation_pairs=pairs)
        result = infer_clip(regular, self.config, labels, score_rois)
        self.assertFalse(result.persons[7]["violence"])
        self.assertEqual(result.persons[7]["action_timestamp"], 0.)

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
