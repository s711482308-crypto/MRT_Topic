"""Camera registration probes own one frame and release bounded native input."""

import io
import json
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from server.core.errors import ServiceError
from server.input import camera_probe


class CameraProbeTests(unittest.TestCase):
    def capture(self, *, opened=True, ok=True, frame=None):
        return Mock(isOpened=Mock(return_value=opened),
                    read=Mock(return_value=(ok, np.zeros((4, 6, 3), dtype=np.uint8) if frame is None else frame)))

    def test_probe_reads_only_one_frame_and_releases_capture(self):
        capture = self.capture()
        with patch.object(camera_probe, "open_capture", return_value=capture) as opened:
            camera_probe.read_camera_frame(2)
        opened.assert_called_once_with(2, live=True)
        capture.read.assert_called_once_with()
        capture.release.assert_called_once_with()

    def test_unavailable_and_unreadable_input_release_capture(self):
        cases = [(self.capture(opened=False), "camera_unavailable"),
                 (self.capture(ok=False), "camera_read_failed"),
                 (self.capture(frame=np.zeros((0, 0, 3), dtype=np.uint8)), "camera_read_failed")]
        raising = self.capture()
        raising.read.side_effect = RuntimeError("driver read failed")
        cases.append((raising, "camera_read_failed"))
        missing = self.capture()
        missing.read.return_value = (True, None)
        cases.append((missing, "camera_read_failed"))
        for capture, code in cases:
            with self.subTest(code=code), patch.object(camera_probe, "open_capture", return_value=capture):
                with self.assertRaises(ServiceError) as error:
                    camera_probe.read_camera_frame(0)
                self.assertEqual((error.exception.code, error.exception.status), (code, 422))
                capture.release.assert_called_once_with()
        with patch.object(camera_probe, "open_capture", side_effect=RuntimeError("driver open failed")):
            with self.assertRaises(ServiceError) as error:
                camera_probe.read_camera_frame(0)
            self.assertEqual(error.exception.code, "camera_unavailable")

    def test_release_failure_does_not_hide_the_input_failure(self):
        capture = self.capture(ok=False)
        capture.release.side_effect = RuntimeError("release failed")
        with patch.object(camera_probe, "open_capture", return_value=capture):
            with self.assertRaises(ServiceError) as error:
                camera_probe.read_camera_frame(0)
            self.assertEqual(error.exception.code, "camera_read_failed")

    def test_supervisor_uses_project_interpreter_isolation_hidden_window_and_deadline(self):
        result = SimpleNamespace(returncode=0, stdout='{"ok": true}')
        with patch.object(camera_probe.subprocess, "run", return_value=result) as spawn:
            camera_probe.probe_camera("rtsp://user:secret@camera.local/live")
        args, kwargs = spawn.call_args
        self.assertEqual(args[0], [sys.executable, "-I", "-m", "server.input.camera_probe"])
        self.assertEqual(json.loads(kwargs["input"]), {"target": "rtsp://user:secret@camera.local/live"})
        self.assertEqual(kwargs["timeout"], camera_probe.PROBE_TIMEOUT_SECONDS)
        self.assertTrue(kwargs["capture_output"])
        if sys.platform == "win32":
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_supervisor_returns_only_known_errors_and_times_out_stalled_driver(self):
        results = [(SimpleNamespace(returncode=0, stdout='{"error": "camera_read_failed"}'), "camera_read_failed"),
                   (SimpleNamespace(returncode=1, stdout=""), "camera_unavailable"),
                   (SimpleNamespace(returncode=0, stdout="invalid"), "camera_unavailable"),
                   (SimpleNamespace(returncode=0, stdout='{"error": []}'), "camera_unavailable")]
        for result, code in results:
            with self.subTest(result=result), patch.object(camera_probe.subprocess, "run", return_value=result):
                with self.assertRaises(ServiceError) as error:
                    camera_probe.probe_camera(0)
                self.assertEqual(error.exception.code, code)
        with patch.object(camera_probe.subprocess, "run", side_effect=subprocess.TimeoutExpired("probe", 8)):
            with self.assertRaises(ServiceError) as error:
                camera_probe.probe_camera(0)
            self.assertEqual(error.exception.code, "camera_unavailable")

    def test_worker_arms_watchdog_before_native_input_and_cancels_it_afterwards(self):
        timer = Mock()
        with patch.object(camera_probe.threading, "Timer", return_value=timer) as watchdog, \
                patch.object(camera_probe.sys, "stdin", io.StringIO('{"target": 0}')), \
                patch.object(camera_probe.sys, "stdout", io.StringIO()) as output, \
                patch.object(camera_probe, "read_camera_frame") as read:
            read.side_effect = lambda target: timer.start.assert_called_once_with()
            camera_probe.main()
        watchdog.assert_called_once_with(camera_probe.PROBE_TIMEOUT_SECONDS, camera_probe._terminate_stalled_probe)
        self.assertTrue(timer.daemon)
        timer.cancel.assert_called_once_with()
        self.assertEqual(json.loads(output.getvalue()), {"ok": True})


if __name__ == "__main__":
    unittest.main()
