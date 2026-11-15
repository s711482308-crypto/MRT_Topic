"""Regression checks for resource release and transient, atomic result views."""

import tempfile
import threading
import time
import unittest
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from queue import Queue
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from server.app import create_app
from server.core.config import Settings
from server.core.errors import RunError
from server.services.runs.session import Run
from server.types.contracts import AnalysisResult
from server.types.runs import ACTIVE_STATES
from server.types.stream import (
    FramePacket,
    InputComplete,
    InputOpened,
    InputSegmentComplete,
)


class _Analyzer:
    def __init__(self, **kwargs):
        self.calls = 0

    def needs_frame(self, timestamp):
        return False

    def analyze(self, frame, timestamp):
        self.calls += 1
        person = dict(id=1, bbox=[5, 5, 40, 45], confidence=0.9, holder=True, marked=True)
        item = dict(label="knife", bbox=[15, 20, 20, 30], confidence=0.8, holder_id=1)
        events = [dict(id=1, kind="weapon_detected", label="knife", track_id=1,
                       level="alert", video_seconds=timestamp),
                  dict(id=2, kind="holder_marked", label="person", track_id=1,
                       level="alert", video_seconds=timestamp)] if self.calls == 1 else []
        return AnalysisResult([person], [item], "alert", timestamp, weapon_detected=True,
                              events=events, action={"state": "unconfigured"})


class _Capture:
    def __init__(self, count=6, release_entered=None, release_gate=None):
        self.remaining = count
        self.release_entered = release_entered
        self.release_gate = release_gate
        self.released = False

    def isOpened(self):
        return True

    def read(self):
        if self.remaining:
            self.remaining -= 1
            return True, np.zeros((48, 64, 3), dtype=np.uint8)
        return False, None

    def release(self):
        if self.release_entered is not None:
            self.release_entered.set()
        if self.release_gate is not None and not self.release_gate.wait(timeout=5):
            raise TimeoutError("Test did not release the decoder")
        self.released = True


class RunLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        manifest = self.root / "assets" / "backend" / "pipeline.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes((Path(__file__).resolve().parents[2] / "assets" / "backend" / "pipeline.json").read_bytes())
        self.settings = Settings(root=self.root)
        self.model_path = self.root / "assets" / "model" / "yolo26n.pt"
        self.model_path.parent.mkdir(parents=True)
        self.model_path.write_text("fake model", encoding="utf-8")
        self.app = create_app(self.settings, analyzer_factory=_Analyzer)
        self.client = TestClient(self.app)
        self.client.__enter__()
        video = self.root / "fixture.avi"
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 30, (64, 48))
        self.assertTrue(writer.isOpened())
        try:
            for _ in range(6):
                writer.write(np.zeros((48, 64, 3), dtype=np.uint8))
        finally:
            writer.release()
        response = self.client.post("/api/sources", files={"file": ("fixture.avi", video.read_bytes())})
        self.assertEqual(response.status_code, 201, response.text)
        self.source = self.app.state.sources.get(response.json()["id"])
        self.gates = []

    def tearDown(self):
        for gate in self.gates:
            gate.set()
        self.client.__exit__(None, None, None)
        self.temporary.cleanup()

    def start(self):
        return self.app.state.runs.start(
            self.source, self.app.state.sources.path(self.source), 0.35, 1)

    def wait_terminal(self, run):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            snapshot = run.snapshot()
            if snapshot["state"] not in ACTIVE_STATES:
                return snapshot
            time.sleep(0.01)
        self.fail(f"Worker did not finish: {run.snapshot()}")

    def test_completion_waits_for_decoder_before_allowing_delete_or_next_run(self):
        entered, gate = threading.Event(), threading.Event()
        self.gates.append(gate)
        capture = _Capture(release_entered=entered, release_gate=gate)
        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            run = self.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                self.assertFalse(capture.released)
                self.assertIn(run.snapshot()["state"], ACTIVE_STATES)
                deletion = self.client.delete(f"/api/sources/{self.source['id']}")
                self.assertEqual(deletion.status_code, 409, deletion.text)
                next_run = self.client.post("/api/runs", json={"source_id": self.source["id"]})
                self.assertEqual(next_run.status_code, 409, next_run.text)
            finally:
                gate.set()
            snapshot = self.wait_terminal(run)
            self.assertEqual(snapshot["state"], "completed", snapshot)
            self.assertTrue(capture.released)
            self.assertEqual(self.client.delete(f"/api/sources/{self.source['id']}").status_code, 204)

    def test_stop_during_release_stays_active_until_decoder_is_released(self):
        entered, gate = threading.Event(), threading.Event()
        self.gates.append(gate)
        capture = _Capture(release_entered=entered, release_gate=gate)
        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            run = self.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                stopped = self.client.post(f"/api/runs/{run.data['id']}/stop")
                self.assertEqual(stopped.status_code, 200, stopped.text)
                self.assertEqual(stopped.json()["state"], "stopping")
                deletion = self.client.delete(f"/api/sources/{self.source['id']}")
                self.assertEqual(deletion.status_code, 409, deletion.text)
            finally:
                gate.set()
            self.assertEqual(self.wait_terminal(run)["state"], "stopped")
            self.assertTrue(capture.released)

    def test_close_waits_for_release_and_permanently_blocks_new_work(self):
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        self.gates.append(release)
        capture = _Capture(release_entered=entered, release_gate=release)
        failures = []

        def close_manager():
            try:
                self.app.state.runs.close()
            except BaseException as exc:
                failures.append(exc)
            finally:
                closed.set()

        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            run = self.start()
            self.assertTrue(entered.wait(timeout=2))
            closer = threading.Thread(target=close_manager)
            closer.start()
            try:
                self.assertTrue(run.stop_event.wait(timeout=2))
                self.assertFalse(closed.wait(timeout=0.05))
                self.assertIs(self.app.state.runs.current(), run)
                self.assertTrue(self.app.state.runs.source_is_active(self.source["id"]))
                with self.assertRaisesRegex(RunError, "service_closed"):
                    self.start()
                self.assertEqual(self.client.delete(f"/api/sources/{self.source['id']}").status_code, 409)
            finally:
                release.set()
                closer.join(timeout=3)
            self.assertFalse(closer.is_alive())
            self.assertEqual(failures, [])
            self.assertTrue(capture.released)
            self.assertFalse(run.thread.is_alive())
            self.assertIsNone(self.app.state.runs.current())
            with self.assertRaisesRegex(RunError, "service_closed"):
                self.start()

    def test_explicit_close_timeout_retains_worker_handle_until_retry(self):
        entered, release = threading.Event(), threading.Event()
        self.gates.append(release)
        capture = _Capture(release_entered=entered, release_gate=release)
        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            run = self.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                with self.assertRaisesRegex(TimeoutError, "run handle has been retained"):
                    self.app.state.runs.close(timeout=0)
                self.assertIs(self.app.state.runs.current(), run)
                self.assertIs(self.app.state.runs.get(run.data["id"]), run)
                self.assertTrue(run.thread.is_alive())
                self.assertTrue(self.app.state.runs.source_is_active(self.source["id"]))
                with self.assertRaisesRegex(RunError, "service_closed"):
                    self.start()
            finally:
                release.set()
            self.app.state.runs.close(timeout=3)
            self.assertFalse(run.thread.is_alive())
            self.assertTrue(capture.released)
            self.assertIsNone(self.app.state.runs.current())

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
                responses.append(self.client.get(f"/api/runs/{run.data['id']}"))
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
            self.assertEqual(responses[0].status_code, 200, responses[0].text)
            snapshot = responses[0].json()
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

    def test_prepare_finishes_before_capture_and_stop_during_prepare_never_opens_source(self):
        entered, ready, closed = threading.Event(), threading.Event(), threading.Event()
        self.gates.append(ready)

        class PreparingAnalyzer(_Analyzer):
            def prepare(self):
                entered.set()
                if not ready.wait(timeout=5):
                    raise TimeoutError("Test did not release model preparation")

            def close(self):
                closed.set()

        self.app.state.runs.create_analyzer = PreparingAnalyzer
        with patch("server.input.video.cv2.VideoCapture") as capture:
            run = self.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                self.assertEqual(run.snapshot()["state"], "starting")
                capture.assert_not_called()
                self.app.state.runs.stop(run.data["id"])
            finally:
                ready.set()
            self.assertEqual(self.wait_terminal(run)["state"], "stopped")
            capture.assert_not_called()
        self.assertTrue(closed.is_set())

    def test_terminal_state_waits_for_model_worker_close_after_decoder_release(self):
        closing, release = threading.Event(), threading.Event()
        self.gates.append(release)

        class ClosingAnalyzer(_Analyzer):
            def close(self):
                closing.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Test did not release model close")

        self.app.state.runs.create_analyzer = ClosingAnalyzer
        capture = _Capture()
        with patch("server.input.video.cv2.VideoCapture", return_value=capture):
            run = self.start()
            self.assertTrue(closing.wait(timeout=2))
            try:
                self.assertTrue(capture.released)
                self.assertIn(run.snapshot()["state"], ACTIVE_STATES)
                self.assertEqual(self.client.delete(f"/api/sources/{self.source['id']}").status_code, 409)
                self.app.state.runs.stop(run.data["id"])
                self.assertEqual(run.snapshot()["state"], "stopping")
            finally:
                release.set()
            self.assertEqual(self.wait_terminal(run)["state"], "stopped")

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


class FrameMetadataTests(unittest.TestCase):
    def test_camera_chunk_metadata_is_immutable_and_hidden_until_its_boundary(self):
        run = Run(dict(id="source", kind="camera", fps=None, total_frames=None), .35, 1)
        first = FramePacket(0, 0, np.zeros((4, 8, 3), dtype=np.uint8))
        newer = FramePacket(1, .5, np.ones((8, 16, 3), dtype=np.uint8))
        person = dict(id=7, bbox=[1, 1, 4, 3], confidence=.9)
        result = AnalysisResult([person], [], "normal", 0, action={"labels": {1: "Fight"}})
        run.publish_analysis(first, result)
        self.assertIsNone(run.metadata_for(1))
        run.finish_segment(1)
        saved = run.metadata_for(1)
        self.assertEqual((saved["width"], saved["height"]), (8, 4))
        self.assertFalse(run.snapshot()["playback_ready"])
        person["bbox"][0] = 99
        result.action["labels"][1] = "Changed"
        saved["persons"][0]["bbox"][0] = 88
        self.assertEqual(run.metadata_for(1)["persons"][0]["bbox"][0], 1)
        self.assertEqual(run.metadata_for(1)["action"]["labels"]["1"], "Fight")
        run.publish_analysis(newer, AnalysisResult([], [], "normal", .5))
        self.assertIsNone(run.metadata_for(2))
        run.finish_segment(2)
        self.assertTrue(run.snapshot()["playback_ready"])
        self.assertEqual(run.metadata_for(2)["source_timestamp"], .5)
        self.assertEqual(run.metadata_for(2)["width"], 16)

    def test_camera_segments_use_capture_boundaries_even_with_unknown_or_variable_fps(self):
        run = Run(dict(id="source", kind="camera", fps=None, total_frames=None), .35, 1)
        frame = np.zeros((4, 8, 3), dtype=np.uint8)
        for index, timestamp in enumerate((0, .04, .5)):
            run.publish_analysis(FramePacket(index, timestamp, frame), AnalysisResult([], [], "normal", timestamp))
        self.assertIsNone(run.metadata_for(1))
        run.finish_segment(3)
        self.assertEqual(run.metadata_for(3)["source_timestamp"], .5)
        run.publish_analysis(FramePacket(3, .9, frame), AnalysisResult([], [], "normal", .9))
        run.finish_segment(4)
        run.finish_analysis(4)
        self.assertTrue(run.snapshot()["playback_ready"])
        run.register_playback("viewer")
        run.advance_playback("viewer", 3)
        self.assertIsNone(run.metadata_for(1))
        self.assertEqual(run.metadata_for(4)["source_timestamp"], .9)
        run.advance_playback("viewer", 4)
        self.assertEqual(run.timeline.stats()["metadata_bytes"], 0)
        self.assertTrue(run.timeline_complete(4))


if __name__ == "__main__":
    unittest.main()
