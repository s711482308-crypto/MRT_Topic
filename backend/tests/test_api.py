"""Source operations, camera probes and application shutdown contracts."""

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from api_fixtures import ApiFixture
from fastapi.testclient import TestClient
from server.app import create_app
from server.core.errors import ServiceError
from server.services.sources.catalog import SourceError, SourceStore


class SourceApiTests(ApiFixture, unittest.TestCase):
    def test_status_reports_configured_graph_without_loading_models(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 200, response.text)
        status = response.json()
        self.assertTrue(status["model"]["available"])
        self.assertEqual(set(status["model"]["classes"]), {"person", "knife", "scissors"})
        self.assertTrue(status["capabilities"]["reid"])
        self.assertTrue(status["capabilities"]["action_detection"])
        self.assertIsNone(status["action"])
        self.assertEqual(status["max_upload_mb"], 1)
        self.assertIsNone(self.client.get("/api/runs/current").json())

    def test_upload_preserves_metadata_and_catalog_reloads(self):
        source = self.upload()
        self.assertRegex(source["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(source["name"], "fixture.avi")
        self.assertEqual((source["width"], source["height"]), (64, 48))
        self.assertEqual(source["total_frames"], 6)
        self.assertAlmostEqual(source["fps"], 30)
        self.assertAlmostEqual(source["duration_seconds"], 0.2)
        self.assertEqual(source["size_bytes"], len(self.video))
        self.assertNotIn("filename", source)
        reloaded = SourceStore(self.app.state.sources.directory)
        self.assertEqual(reloaded.list(), [source])
        self.assertEqual(reloaded.path(reloaded.get(source["id"])).parent,
                         self.app.state.sources.directory)

    def test_camera_registration_reloads_and_deletes_without_a_video_file(self):
        response = self.client.post("/api/sources/cameras", json={"name": "Entrance", "device": 0})
        self.assertEqual(response.status_code, 201, response.text)
        self.camera_probe.assert_called_once_with(0)
        source = response.json()
        self.assertEqual(source["kind"], "camera")
        self.assertIsNone(source["duration_seconds"])
        self.assertIsNone(source["total_frames"])
        self.assertNotIn("device", source)
        reloaded = SourceStore(self.app.state.sources.directory)
        self.assertEqual(reloaded.target(reloaded.get(source["id"])), 0)
        self.assertEqual(reloaded.list(), [source])
        self.assertEqual(self.client.delete(f"/api/sources/{source['id']}").status_code, 204)
        self.assertEqual(list(self.app.state.sources.directory.iterdir()), [])

    def test_camera_registration_rejects_invalid_device_and_local_file_paths(self):
        for device in (-1, True, 1.5, "file:///outside/video.avi", "../video.avi", "rtsp://", "rtsp://["):
            with self.subTest(device=device):
                response = self.client.post("/api/sources/cameras", json={"name": "Camera", "device": device})
                self.assertEqual(response.status_code, 422, response.text)
        self.camera_probe.assert_not_called()
        response = self.client.post("/api/sources/cameras", json={
            "name": "Network", "device": "rtsp://user:password@camera.local/live"})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("device", response.json())
        self.assertNotIn("password", response.text)

    def test_camera_probe_failure_returns_error_without_catalog_or_analysis_side_effects(self):
        for code in ("camera_unavailable", "camera_read_failed"):
            with self.subTest(code=code):
                self.camera_probe.side_effect = ServiceError(code, 422)
                response = self.client.post("/api/sources/cameras", json={"name": "Camera", "device": 0})
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["detail"]["code"], code)
                self.assertEqual(self.app.state.sources.list(), [])
                self.assertEqual(list(self.app.state.sources.directory.iterdir()), [])
                self.assertIsNone(self.app.state.runs.current())
                self.assertEqual(self.instances, [])

    def test_camera_is_not_saved_while_availability_probe_is_pending(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def probe(target):
            entered.set()
            if not release.wait(timeout=3):
                raise TimeoutError("Test did not release camera probe")

        self.camera_probe.side_effect = probe
        responses = []
        request = threading.Thread(target=lambda: responses.append(self.client.post(
            "/api/sources/cameras", json={"name": "Camera", "device": 0})))
        request.start()
        try:
            self.assertTrue(entered.wait(timeout=2))
            self.assertEqual(self.app.state.sources.list(), [])
            self.assertEqual(list(self.app.state.sources.directory.iterdir()), [])
            self.assertIsNone(self.app.state.runs.current())
        finally:
            release.set()
            request.join(timeout=3)
        self.assertFalse(request.is_alive())
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0].status_code, 201)
        self.assertEqual(len(self.app.state.sources.list()), 1)

    def test_upload_errors_leave_catalog_and_files_clean(self):
        cases = [("payload.txt", b"text", 415),
                 ("invalid.avi", b"not a video", 422),
                 ("large.avi", b"x" * (1024 * 1024 + 1), 413)]
        for name, payload, expected in cases:
            with self.subTest(name=name):
                response = self.client.post("/api/sources", files={"file": (name, payload)})
                self.assertEqual(response.status_code, expected, response.text)
                self.assertEqual(self.app.state.sources.list(), [])
                self.assertEqual(list(self.app.state.sources.directory.iterdir()), [])

    def test_rejected_upload_closes_stream_without_reading_or_creating_files(self):
        upload = SimpleNamespace(filename="payload.txt", read=AsyncMock(), close=AsyncMock())
        with self.assertRaises(SourceError) as raised:
            asyncio.run(self.app.state.sources.upload(upload, 1024))
        self.assertEqual((raised.exception.code, raised.exception.status), ("unsupported_video", 415))
        upload.read.assert_not_awaited()
        upload.close.assert_awaited_once()
        self.assertEqual(self.app.state.sources.list(), [])
        self.assertEqual(list(self.app.state.sources.directory.iterdir()), [])

    def test_untrusted_filename_cannot_escape_source_directory(self):
        source = self.upload("../../escape.avi")
        self.assertEqual(source["name"], "escape.avi")
        record = self.app.state.sources.get(source["id"])
        path = self.app.state.sources.path(record)
        self.assertEqual(path.parent, self.app.state.sources.directory)
        self.assertEqual(path.stem, source["id"])
        self.assertFalse((self.root / "escape.avi").exists())

        # Reload also rejects malicious persisted metadata instead of trusting it.
        malicious_id = "a" * 32
        directory = self.app.state.sources.directory
        (directory / f"{malicious_id}.json").write_text(json.dumps({
            "id": malicious_id, "filename": "../../fixture.avi",
        }), encoding="utf-8")
        reloaded = SourceStore(directory)
        self.assertEqual(reloaded.list(), [source])


class ApplicationLifecycleTests(unittest.TestCase):
    def test_media_close_failure_still_closes_and_joins_the_service_worker(self):
        cancelled, exited = threading.Event(), threading.Event()

        def work():
            cancelled.wait()
            exited.set()

        worker = threading.Thread(target=work)
        worker.start()

        def close_service():
            cancelled.set()
            worker.join(timeout=1)
            if worker.is_alive():
                raise TimeoutError("Service worker was not joined")

        service = SimpleNamespace(sources=object(), runs=object(), close=Mock(side_effect=close_service))
        peers = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("decoder cleanup failed")))
        try:
            with tempfile.TemporaryDirectory() as temporary, \
                    patch("server.app.WorkbenchService", return_value=service), \
                    patch("server.app.PeerManager", return_value=peers):
                app = create_app(SimpleNamespace(root=Path(temporary)))
                with self.assertRaisesRegex(RuntimeError, "decoder cleanup failed"):
                    with TestClient(app):
                        pass
            peers.close.assert_awaited_once()
            service.close.assert_called_once()
            self.assertTrue(exited.is_set())
            self.assertFalse(worker.is_alive())
        finally:
            cancelled.set()
            worker.join(timeout=1)


if __name__ == "__main__":
    unittest.main()
