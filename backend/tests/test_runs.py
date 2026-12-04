"""Run admission and shutdown wait for owned workers and decoders."""

import threading
import unittest
from unittest.mock import patch

from run_fixtures import RunFixture, _Analyzer, _Capture
from server.core.errors import RunError
from server.types.runs import ACTIVE_STATES


class RunLifecycleTests(RunFixture, unittest.TestCase):
    def test_failed_worker_start_is_terminal_and_releases_admission_for_retry(self):
        manager = self.app.state.runs
        with patch("server.services.runs.manager.threading.Thread.start",
                   side_effect=RuntimeError("can't start new thread")):
            with self.assertRaises(RunError) as failure:
                self.start()
        self.assertEqual(failure.exception.code, "run_start_failed")
        self.assertEqual(failure.exception.status, 503)
        failed = manager.current()
        self.assertIsNotNone(failed)
        self.assertIsNone(failed.thread.ident)
        self.assertEqual(failed.snapshot()["state"], "failed")
        self.assertEqual(failed.snapshot()["error"]["code"], "run_start_failed")
        self.assertTrue(failed.stop_event.is_set())
        self.assertTrue(failed.capture_stop_event.is_set())
        self.assertFalse(manager.source_is_active(self.source["id"]))
        self.assertEqual(manager.stop(failed.data["id"]).snapshot()["state"], "failed")
        retry = self.start()
        snapshot = self.wait_terminal(retry)
        self.assertNotEqual(retry.data["id"], failed.data["id"])
        self.assertEqual(snapshot["state"], "completed", snapshot)
        self.assertEqual(snapshot["processed_frames"], 6)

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


if __name__ == "__main__":
    unittest.main()
