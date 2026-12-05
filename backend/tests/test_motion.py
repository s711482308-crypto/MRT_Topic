"""Asynchronous detector latency and geometric alignment without output files."""

import threading
import unittest
from concurrent.futures import Future
from unittest.mock import patch

import numpy as np
from server.types.components import BaseDetector
from server.types.contracts import Detection

from nodes.object_detection.motion import MotionDetector
from nodes.object_detection.motion_geometry import MotionGeometry

BOX = (40.0, 40.0, 100.0, 100.0)
TEXTURE = np.random.default_rng(7).integers(40, 240, (60, 60, 3), dtype=np.uint8)


def moving_frame(index=0, shape=(180, 320, 3)):
    frame = np.zeros(shape, dtype=np.uint8)
    x, y = 40 + index * 2, 40 + index
    frame[y:y + 60, x:x + 60] = TEXTURE
    return frame


class FixedDetector(BaseDetector):
    def __init__(self):
        self.calls = 0
        self.prepared = False
        self.closed = False

    def detect(self, frame):
        self.calls += 1
        return [Detection("person", BOX, 0.9)]

    def prepare(self):
        self.prepared = True

    def close(self):
        self.closed = True


class ControlledExecutor:
    def __init__(self, immediate=False):
        self.jobs = []
        self.immediate = immediate

    def submit(self, function, *args):
        future = Future()
        self.jobs.append((future, function, args))
        if self.immediate:
            self.complete(len(self.jobs) - 1)
        return future

    def complete(self, index):
        future, function, args = self.jobs[index]
        if future.done():
            return
        try:
            future.set_result(function(*args))
        except Exception as exc:
            future.set_exception(exc)

    def finish(self):
        for index in range(len(self.jobs)):
            self.complete(index)


class MotionDetectorTests(unittest.TestCase):
    def make_detector(self, *, immediate=False, detector=None, **options):
        heavy = detector or FixedDetector()
        executor = ControlledExecutor(immediate=immediate)
        motion = MotionDetector(heavy, executor=executor, **dict(
            detection_stride=100, execution_mode="latest", **options))
        self.addCleanup(self.close_controlled, motion, executor)
        return motion, heavy, executor

    @staticmethod
    def close_controlled(motion, executor):
        executor.finish()
        motion.close()

    def assert_box(self, detections, index):
        self.assertEqual(len(detections), 1)
        expected = (40 + index * 2, 40 + index, 100 + index * 2, 100 + index)
        np.testing.assert_allclose(detections[0].bbox, expected, atol=0.7)

    def test_immediate_executor_applies_detection_and_tracks_each_source_frame(self):
        motion, heavy, _ = self.make_detector(immediate=True)
        first = motion.detect_at(moving_frame(), 0)
        self.assert_box(first, 0)
        for index in range(1, 9):
            current = motion.detect_at(moving_frame(index), index / 30)
            self.assert_box(current, index)
            self.assertIsNot(first[0], current[0])
        self.assertEqual(heavy.calls, 1)
        self.assertGreater(motion.metrics()["detector_fps"], 0)
        self.assertIsNotNone(motion.metrics()["detector_ms"])

    def test_delayed_detection_replays_history_to_the_actual_current_frame(self):
        motion, _, executor = self.make_detector()
        for index in range(3):
            self.assertEqual(motion.detect_at(moving_frame(index), index / 30), [])
        executor.complete(0)
        self.assertEqual(motion._boxes, [], "Worker completion cannot advance caller-owned frame state")
        result = motion.detect_at(moving_frame(3), 3 / 30)
        self.assert_box(result, 3)
        self.assertGreater(result[0].bbox[0], BOX[0] + 4,
                           "Old boxes must be warped through the intervening images")

    def test_truncated_history_rejects_late_detection(self):
        motion, _, executor = self.make_detector(history_frames=3)
        for index in range(4):
            motion.detect_at(moving_frame(index), index / 30)
        self.assertEqual(len(motion._history), 3)
        executor.complete(0)
        self.assertEqual(motion.detect_at(moving_frame(4), 4 / 30), [])

    def test_resized_working_images_keep_source_pixel_box_coordinates(self):
        motion, _, _ = self.make_detector(immediate=True, working_width=160)
        for index in range(5):
            self.assert_box(motion.detect_at(moving_frame(index), index / 30), index)

    def test_old_completion_is_rejected_even_when_its_history_still_exists(self):
        motion, _, executor = self.make_detector(max_detection_age=0.05)
        motion.detect_at(moving_frame(), 0)
        motion.detect_at(moving_frame(1), 1 / 30)
        executor.complete(0)
        self.assertEqual(motion.detect_at(moving_frame(2), 2 / 30), [])
        self.assertEqual(motion._history[0].timestamp, 0)

    def test_history_time_limit_is_bounded_and_old_detection_age_expires(self):
        motion, _, _ = self.make_detector(immediate=True, history_seconds=0.1, max_detection_age=0.12)
        self.assert_box(motion.detect_at(moving_frame(), 0), 0)
        for index in range(1, 7):
            result = motion.detect_at(moving_frame(index), index / 30)
        self.assertEqual(result, [])
        self.assertLessEqual(len(motion._history), 4)
        self.assertLessEqual(motion._history[-1].timestamp - motion._history[0].timestamp, 0.1)

    def test_scene_geometry_and_timeline_reset_reject_old_inflight_boxes(self):
        for change in ("scene", "geometry", "timeline", "explicit"):
            with self.subTest(change=change):
                motion, _, executor = self.make_detector()
                motion.detect_at(moving_frame(), 1)
                if change == "explicit":
                    motion.reset()
                replacement = np.full((180, 320, 3), 255, dtype=np.uint8) if change == "scene" else moving_frame()
                if change == "geometry":
                    replacement = moving_frame(shape=(200, 360, 3))
                timestamp = 0 if change == "timeline" else 1.03
                motion.detect_at(replacement, timestamp)
                executor.complete(0)
                self.assertEqual(motion.detect_at(replacement, timestamp + 0.03), [])
                self.assertGreater(motion._epoch, 0)

    def test_fresh_low_texture_detection_is_kept_but_unreliable_propagation_is_rejected(self):
        blank, _, _ = self.make_detector(immediate=True)
        image = np.zeros((180, 320, 3), dtype=np.uint8)
        self.assert_box(blank.detect_at(image, 0), 0)
        self.assertEqual(blank.detect_at(image, 1 / 30), [])
        motion, _, _ = self.make_detector(immediate=True)
        self.assert_box(motion.detect_at(moving_frame(), 0), 0)
        self.assertEqual(motion.detect_at(np.zeros((180, 320, 3), dtype=np.uint8), 1 / 30), [])

    def test_delayed_low_texture_detection_cannot_be_reused_on_a_newer_frame(self):
        motion, _, executor = self.make_detector()
        image = np.zeros((180, 320, 3), dtype=np.uint8)
        motion.detect_at(image, 0)
        motion.detect_at(image, 1 / 30)
        executor.complete(0)
        self.assertEqual(motion.detect_at(image, 2 / 30), [])

    def test_prepare_and_close_delegate_once_and_closed_detector_rejects_frames(self):
        motion, heavy, _ = self.make_detector()
        motion.prepare()
        motion.prepare()
        self.assertTrue(heavy.prepared)
        motion.close()
        self.assertTrue(heavy.closed)
        motion.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            motion.detect_at(moving_frame(), 0)

    def test_inference_exception_is_raised_on_the_next_caller_frame(self):
        class FailedDetector(FixedDetector):
            def detect(self, frame):
                raise ValueError("inference test failure")

        motion, _, executor = self.make_detector(detector=FailedDetector())
        motion.detect_at(moving_frame(), 0)
        executor.complete(0)
        with self.assertRaisesRegex(ValueError, "inference test failure"):
            motion.detect_at(moving_frame(1), 1 / 30)

    def test_latest_pending_is_bounded_to_one_frame(self):
        heavy = FixedDetector()
        executor = ControlledExecutor()
        motion = MotionDetector(heavy, detection_stride=1, execution_mode="latest", executor=executor)
        self.addCleanup(self.close_controlled, motion, executor)
        for index in range(20):
            motion.detect_at(moving_frame(index), index / 30)
        self.assertEqual(len(executor.jobs), 1)
        self.assertEqual(motion._pending.source.sequence, 20)
        self.assertEqual(heavy.calls, 0)
        executor.complete(0)
        motion.detect_at(moving_frame(20), 20 / 30)
        self.assertEqual(len(executor.jobs), 2)
        self.assertEqual(executor.jobs[1][2][0].source.sequence, 21)
        self.assertIsNone(motion._pending)


    def test_blocked_model_does_not_block_source_updates_and_close_waits_for_owned_work(self):
        entered, release, updated, closed = (threading.Event() for _ in range(4))

        class BlockingDetector(FixedDetector):
            def detect(self, frame):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Test did not release model")
                return super().detect(frame)

        heavy = BlockingDetector()
        motion = MotionDetector(heavy, detection_stride=1, execution_mode="latest")
        failures = []

        def update():
            try:
                motion.detect_at(moving_frame(1), 1 / 30)
            except Exception as exc:
                failures.append(exc)
            finally:
                updated.set()

        def close():
            try:
                motion.close()
            except Exception as exc:
                failures.append(exc)
            finally:
                closed.set()

        updater = closer = None
        try:
            motion.detect_at(moving_frame(), 0)
            self.assertTrue(entered.wait(timeout=2))
            updater = threading.Thread(target=update)
            updater.start()
            self.assertTrue(updated.wait(timeout=2), "Source updates must finish while inference is still blocked")
            self.assertFalse(release.is_set())
            closer = threading.Thread(target=close)
            closer.start()
            self.assertFalse(closed.wait(timeout=0.03))
        finally:
            release.set()
            if updater is not None:
                updater.join(timeout=2)
            if closer is not None:
                closer.join(timeout=2)
            else:
                motion.close()
        self.assertEqual(failures, [])
        self.assertTrue(closed.is_set())
        self.assertTrue(heavy.closed)
        self.assertEqual(heavy.calls, 1, "Closing drops the pending frame instead of launching another model job")
        self.assertIsNone(motion._pending)

class CompleteMotionDetectorTests(unittest.TestCase):
    def test_fresh_detection_replaces_old_boxes_without_warping_them(self):
        heavy = FixedDetector()
        motion = MotionDetector(heavy, detection_stride=2, executor=ControlledExecutor(immediate=True))
        self.addCleanup(motion.close)
        with patch.object(MotionGeometry, "warp", autospec=True, side_effect=MotionGeometry.warp) as warp:
            first = motion.detect_at(moving_frame(), 0)
            propagated = motion.detect_at(moving_frame(1), 1 / 30)
            refreshed = motion.detect_at(moving_frame(2), 2 / 30)
        self.assertEqual(first, refreshed)
        self.assertGreater(propagated[0].bbox[0], BOX[0] + 1)
        self.assertEqual(heavy.calls, 2)
        warp.assert_called_once()

    def test_default_mode_waits_and_executes_every_due_stride(self):
        entered, release, finished = (threading.Event() for _ in range(3))

        class BlockingDetector(FixedDetector):
            def detect(self, frame):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Test did not release complete detection")
                return super().detect(frame)

        heavy = BlockingDetector()
        motion = MotionDetector(heavy, detection_stride=2)
        self.addCleanup(motion.close)
        self.addCleanup(release.set)
        outputs, failures = [], []

        def process_frames():
            try:
                for index in range(6):
                    outputs.append(motion.detect_at(moving_frame(index), index / 30))
            except Exception as exc:
                failures.append(exc)
            finally:
                finished.set()

        caller = threading.Thread(target=process_frames)
        caller.start()
        try:
            self.assertTrue(entered.wait(timeout=1))
            self.assertFalse(finished.wait(timeout=0.05), "Complete mode must finish its selected detector call")
        finally:
            release.set()
            caller.join(timeout=2)
        self.assertTrue(finished.is_set())
        self.assertEqual(failures, [])
        self.assertEqual(heavy.calls, 3)
        self.assertEqual(len(outputs), 6)
        self.assertEqual(len(outputs[0]), 1)
        self.assertIsNone(motion._future)
        self.assertIsNone(motion._pending)

    def test_invalid_execution_mode_is_rejected_before_starting_work(self):
        with self.assertRaisesRegex(ValueError, "execution mode"):
            MotionDetector(FixedDetector(), execution_mode="discard")
