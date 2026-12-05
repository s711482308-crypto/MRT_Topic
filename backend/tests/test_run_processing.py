"""Verify analysis input processing, cleanup, and terminal results."""

import queue
import threading
import unittest
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from queue import Queue
from unittest.mock import patch

import numpy as np
from run_fixtures import RunFixture, _Analyzer, _Capture
from server.input.video import VideoProducer
from server.services.runs.consumer import RunConsumer
from server.services.runs.session import Run
from server.types.contracts import AnalysisResult
from server.types.stream import (
    FramePacket,
    InputComplete,
    InputOpened,
    InputSegmentComplete,
)


class RunProcessingTests(RunFixture, unittest.TestCase):
    def test_substantial_early_eof_fails_and_keeps_partial_results(self):
        capture = _Capture(count=1)
        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            with self.assertLogs("server.services.runs", level="ERROR"):
                run = self.start()
                snapshot = self.wait_terminal(run)
        self.assertEqual(snapshot["state"], "failed")
        self.assertEqual(snapshot["error"]["code"], "video_decode_failed")
        self.assertEqual(snapshot["processed_frames"], 1)
        self.assertEqual(snapshot["total_frames"], 6)
        self.assertTrue(capture.released)
        self.assertFalse(snapshot["playback_ready"])
        self.assertIsNone(run.metadata_for(1))

    def test_small_frame_count_discrepancy_is_tolerated(self):
        capture = _Capture(count=4)
        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            run = self.start()
            snapshot = self.wait_terminal(run)
        self.assertEqual(snapshot["state"], "completed", snapshot)
        self.assertEqual(snapshot["processed_frames"], 4)
        self.assertTrue(capture.released)

    def test_live_snapshot_waits_for_complete_frame_event_batch_without_output_files(self):
        entered, gate = threading.Event(), threading.Event()
        self.gates.append(gate)
        class GatedEvents(deque):
            def extend(self, rows):
                if rows:
                    # Pause a frame publication after its first event. A live
                    # reader must wait for the entire event batch and metrics.
                    super().extend(rows[:1])
                    entered.set()
                    if not gate.wait(timeout=5):
                        raise TimeoutError("Test did not release the frame publication")
                    super().extend(rows[1:])

        capture = _Capture()
        downloaded, started = threading.Event(), threading.Event()
        responses = []
        failures = []

        def read_snapshot():
            started.set()
            try:
                responses.append(run.snapshot())
            except BaseException as exc:
                failures.append(exc)
            finally:
                downloaded.set()

        with patch("server.input.video.cv2.VideoCapture", return_value=capture), \
                patch("server.services.runs.session.deque", GatedEvents):
            run = self.start()
            self.assertTrue(entered.wait(timeout=2))
            locked = not run.lock.acquire(blocking=False)
            if not locked:
                run.lock.release()
            self.assertTrue(locked, "Frame publication must hold the live snapshot lock")
            reader = threading.Thread(target=read_snapshot)
            reader.start()
            try:
                self.assertTrue(started.wait(timeout=1))
                self.assertFalse(downloaded.wait(timeout=0.05))
            finally:
                gate.set()
                reader.join(timeout=2)
            self.assertFalse(reader.is_alive())
            self.assertEqual(failures, [])
            snapshot = responses[0]
            self.assertGreaterEqual(snapshot["processed_frames"], 1)
            self.assertEqual(len(snapshot["events"]), 2)
            self.assertEqual({row["kind"] for row in snapshot["events"]},
                             {"weapon_detected", "holder_marked"})
            self.assertEqual(snapshot["persons"][0]["id"], 1)
            self.assertEqual({row["video_seconds"] for row in snapshot["events"]}, {0})
            self.assertEqual(self.wait_terminal(run)["state"], "completed")
            self.assertFalse((self.settings.runtime_path / "runs").exists())
            for extension in ("*.csv", "*.jpg", "*.jpeg", "*.png"):
                self.assertEqual(list(self.settings.runtime_path.rglob(extension)), [])

    def test_file_waits_for_complete_analysis_and_fifo_preserves_every_input(self):
        entered, release, full = threading.Event(), threading.Event(), threading.Event()
        self.gates.append(release)
        observed = []

        class BlockingAnalyzer(_Analyzer):
            def analyze(self, frame, timestamp):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Test did not release the analyzer")
                observed.append(timestamp)
                return super().analyze(frame, timestamp)

        class ObservedQueue(Queue):
            def put(self, item, *args, **kwargs):
                super().put(item, *args, **kwargs)
                if self.full():
                    full.set()

        capture = _Capture(count=20)
        source = dict(self.source, total_frames=20)
        self.app.state.runs.create_analyzer = BlockingAnalyzer
        with patch("server.input.video.cv2.VideoCapture", return_value=capture), \
                patch("server.services.runs.consumer.Queue", ObservedQueue):
            run = self.app.state.runs.start(source, self.app.state.sources.path(source), 0.35, 1)
            self.assertTrue(entered.wait(timeout=2))
            self.assertTrue(full.wait(timeout=2))
            try:
                snapshot = run.snapshot()
                self.assertEqual(snapshot["processed_frames"], 0)
                self.assertFalse(snapshot["playback_ready"])
                self.assertIsNone(run.metadata_for(1))
                self.assertGreater(capture.remaining, 0, "FIFO must apply backpressure rather than discard input")
                self.assertEqual(snapshot["queue_capacity"], self.settings.input_queue_capacity)
            finally:
                release.set()
            completed = self.wait_terminal(run)
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 20)
        np.testing.assert_allclose(observed, np.arange(20) / 30)
        self.assertTrue(completed["playback_ready"])
        self.assertIsNotNone(run.metadata_for(20))
        self.assertTrue(capture.released)

    def test_camera_stop_drains_all_spooled_input_without_showing_unanalyzed_frames(self):
        captured, entered, inference = threading.Event(), threading.Event(), threading.Event()
        self.gates.append(inference)
        observed = []
        producers = []

        class BlockingAnalyzer(_Analyzer):
            def analyze(self, frame, timestamp):
                entered.set()
                if not inference.wait(timeout=5):
                    raise TimeoutError("Test did not release camera inference")
                observed.append(timestamp)
                return super().analyze(frame, timestamp)

        class CameraSpool(threading.Thread):
            def __init__(self, target, source, directory, capture_stop, consumer_cancel, *, on_opened=None, **kwargs):
                super().__init__(daemon=True)
                self.capture_stop, self.consumer_cancel = capture_stop, consumer_cancel
                self.on_opened = on_opened
                self.done_event = threading.Event()
                self.frames = [FramePacket(index, index / 30,
                                           np.full((48, 64, 3), index, dtype=np.uint8)) for index in range(90)]
                producers.append(self)

            def run(self):
                if self.on_opened:
                    self.on_opened(InputOpened(30, 64, 48))
                captured.set()
                self.capture_stop.wait(timeout=5)
                self.done_event.set()

            def packets(self):
                if not captured.wait(timeout=2):
                    raise TimeoutError("Capture did not spool source input")
                for packet in self.frames:
                    if self.consumer_cancel.is_set():
                        return
                    # The first chunk is complete; the final partial chunk
                    # becomes available when normal capture stop flushes it.
                    if packet.index == 60 and not self.done_event.wait(timeout=2):
                        raise TimeoutError("Capture did not flush its final input chunk")
                    yield packet
                    if packet.index in (59, 89):
                        yield InputSegmentComplete(packet.index + 1)
                if not self.done_event.wait(timeout=2):
                    raise TimeoutError("Capture did not stop")
                yield InputComplete(len(self.frames))

            def cancel(self):
                self.capture_stop.set()
                self.consumer_cancel.set()

        self.app.state.runs.create_analyzer = BlockingAnalyzer
        response = self.client.post("/api/sources/cameras", json={"name": "Camera", "device": 0})
        self.assertEqual(response.status_code, 201)
        source = self.app.state.sources.get(response.json()["id"])
        with patch("server.services.runs.consumer.CameraSpoolProducer", CameraSpool):
            run = self.app.state.runs.start(source, self.app.state.sources.target(source), 0.35, 1)
            self.assertTrue(entered.wait(timeout=2))
            try:
                self.assertTrue(captured.is_set())
                self.assertEqual(len(producers[0].frames), 90)
                self.assertEqual(run.snapshot()["processed_frames"], 0)
                self.assertIsNone(run.metadata_for(1))
                stopped = self.app.state.runs.stop(run.data["id"])
                self.assertEqual(stopped.snapshot()["state"], "stopping")
                self.assertTrue(run.capture_stop_event.is_set())
                self.assertFalse(run.stop_event.is_set(), "Normal camera stop must drain rather than cancel analysis")
            finally:
                inference.set()
            completed = self.wait_terminal(run)
        self.assertEqual(completed["state"], "stopped", completed)
        self.assertEqual(completed["processed_frames"], 90)
        np.testing.assert_allclose(observed, np.arange(90) / 30)
        self.assertIsNotNone(run.metadata_for(90))
        self.assertFalse(producers[0].is_alive())

    def test_first_complete_segment_waits_for_prebuffer_while_later_analysis_is_blocked(self):
        later, release = threading.Event(), threading.Event()
        self.gates.append(release)
        configuration = dict(self.settings.pipeline, playback=dict(
            segment_seconds=2, ready_segments=2, prebuffer_segments=2, pacing="native"))
        self.app.state.runs.settings = self.settings.with_pipeline(configuration)

        class SegmentedAnalyzer(_Analyzer):
            def analyze(self, frame, timestamp):
                if timestamp == 2:
                    later.set()
                    if not release.wait(timeout=5):
                        raise TimeoutError("Test did not release later analysis")
                return super().analyze(frame, timestamp)

        self.app.state.runs.create_analyzer = SegmentedAnalyzer
        source = dict(self.source, fps=1, total_frames=4)
        with patch("server.input.video.cv2.VideoCapture", return_value=_Capture(count=4)):
            run = self.app.state.runs.start(source, self.app.state.sources.path(source), 0.35, 1)
            self.assertTrue(later.wait(timeout=2))
            try:
                snapshot = run.snapshot()
                self.assertEqual(snapshot["state"], "running")
                self.assertEqual(snapshot["processed_frames"], 2)
                self.assertFalse(snapshot["playback_ready"])
                self.assertFalse(run.playback_buffer_ready(1))
                self.assertIsNotNone(run.metadata_for(1))
                self.assertIsNotNone(run.metadata_for(2))
                self.assertIsNone(run.metadata_for(3), "Unfinished later analysis must remain unavailable")
            finally:
                release.set()
            completed = self.wait_terminal(run)
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 4)
        self.assertTrue(completed["playback_ready"])
        self.assertIsNotNone(run.metadata_for(4))

    def test_terminal_publishes_action_failure_drained_during_close_without_rewriting_frames(self):
        closing, release = threading.Event(), threading.Event()
        self.gates.append(release)

        class ClosingStateAnalyzer(_Analyzer):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.action = dict(state="warming_up", error=None)
                self.executor = ThreadPoolExecutor(max_workers=1)
                self.future = self.executor.submit(self.infer)

            def infer(self):
                if not release.wait(timeout=5):
                    raise TimeoutError("Test did not release final inference")
                raise RuntimeError("late worker failure")

            def analyze(self, frame, timestamp):
                result = super().analyze(frame, timestamp)
                return replace(result, action=self.action_status())

            def action_status(self):
                return dict(self.action)

            def close(self):
                closing.set()
                try:
                    self.future.result()
                except RuntimeError as exc:
                    self.action = dict(state="failed", error=str(exc))
                finally:
                    self.executor.shutdown(wait=True)

        self.app.state.runs.create_analyzer = ClosingStateAnalyzer
        with patch("server.input.video.cv2.VideoCapture", return_value=_Capture()):
            run = self.start()
            self.assertTrue(closing.wait(timeout=2))
            before = run.snapshot()
            self.assertEqual(before["action"]["state"], "warming_up")
            release.set()
            after = self.wait_terminal(run)
        self.assertEqual(after["state"], "completed")
        self.assertEqual(after["action"], {"state": "failed", "error": "late worker failure"})
        for key in ("persons", "objects", "events", "processed_frames", "analysis_timestamp"):
            self.assertEqual(after[key], before[key], key)


class ConsumerBoundaryTests(unittest.TestCase):
    def test_reader_close_error_still_closes_model_and_publishes_terminal_failure(self):
        run = Run(dict(id="source", kind="video", fps=30, total_frames=1), .35, 1)
        run.data["queue_capacity"] = 1
        closed = threading.Event()

        class Producer:
            ident = None

            def start(self):
                pass

        class Stream:
            def __iter__(self):
                yield FramePacket(0, 0, np.zeros((8, 16, 3), dtype=np.uint8))

            def close(self):
                raise RuntimeError("decoder close failure")

        class Analyzer:
            def analyze(self, frame, timestamp):
                return AnalysisResult([], [], "normal", timestamp)

            def close(self):
                closed.set()

        with patch("server.services.runs.consumer.VideoProducer", return_value=Producer()), \
                patch("server.services.runs.consumer.file_packets", return_value=Stream()), \
                self.assertLogs("server.services.runs.consumer", level="ERROR"):
            RunConsumer(lambda **kwargs: Analyzer()).process(
                run, dict(id="source", kind="video", fps=30, total_frames=1), "input")
        self.assertTrue(closed.is_set())
        self.assertEqual(run.snapshot()["state"], "failed")
        self.assertEqual(run.snapshot()["error"]["code"], "video_decode_failed")

    def test_completion_published_after_get_timeout_is_consumed_before_failure(self):
        timed_out = threading.Event()
        source = dict(id="source", kind="video", fps=30, total_frames=1, width=16, height=8)
        run = Run(source, 0.35, 1)
        run.data["queue_capacity"] = 1
        producer = None

        class Capture:
            frames = 0
            released = False

            def isOpened(self):
                return True

            def get(self, property_id):
                return 0.0

            def read(self):
                if self.frames == 0:
                    self.frames += 1
                    return True, np.zeros((8, 16, 3), dtype=np.uint8)
                if not timed_out.wait(timeout=2):
                    raise TimeoutError("Consumer did not reach its empty queue boundary")
                return False, None

            def release(self):
                self.released = True

        class Analyzer:
            def analyze(self, frame, timestamp):
                return AnalysisResult([], [], "normal", timestamp)

        class BoundaryQueue(queue.Queue):
            calls = 0

            def get(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 2:
                    try:
                        return super().get(timeout=0.01)
                    except queue.Empty:
                        timed_out.set()
                        if not producer.done_event.wait(timeout=2):
                            raise TimeoutError("Producer did not publish completion after timeout")
                        # Preserve the timeout already observed by the consumer;
                        # the producer has now released capture and queued EOF.
                        raise
                return super().get(*args, **kwargs)

        def create_producer(*args, **kwargs):
            nonlocal producer
            producer = VideoProducer(*args, **kwargs)
            return producer

        capture = Capture()
        with patch("server.input.video.open_capture", return_value=capture), \
                patch("server.services.runs.consumer.VideoProducer", side_effect=create_producer), \
                patch("server.services.runs.consumer.Queue", BoundaryQueue):
            RunConsumer(lambda **kwargs: Analyzer()).process(run, source, "memory-input")
        self.assertTrue(timed_out.is_set())
        self.assertTrue(capture.released)
        self.assertTrue(producer.done_event.is_set())
        self.assertFalse(producer.is_alive())
        self.assertEqual(run.data["state"], "completed", run.data["error"])
        self.assertEqual(run.data["processed_frames"], 1)
        self.assertIsNone(run.data["error"])

if __name__ == "__main__":
    unittest.main()
