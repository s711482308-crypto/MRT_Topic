"""Exercise the workbench HTTP API and application shutdown."""

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
from api_fixtures import (
    ApiFixture,
    _FailedActions,
    _FakeAnalyzer,
    _ReadyActions,
    _UnarmedAnalyzer,
)
from fastapi import WebSocketDisconnect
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
        self.assertEqual(set(status["model"]["classes"]), {"person", "gun", "heavy-weapon", "knife"})
        self.assertTrue(status["capabilities"]["reid"])
        self.assertTrue(status["capabilities"]["action_detection"])
        self.assertIsNone(status["action"])
        self.assertEqual(status["max_upload_mb"], 1)
        self.assertEqual(status["video_extensions"], sorted(SourceStore.EXTENSIONS))
        self.assertIsNone(self.client.get("/api/runs/batch/current").json())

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


class RunApiTests(ApiFixture, unittest.TestCase):
    def test_removed_control_endpoints_are_unavailable(self):
        for method, path in (
            ("POST", "/api/runs"),
            ("GET", "/api/runs/current"),
            ("POST", "/api/runs/group"),
            ("GET", "/api/runs/group/current"),
            ("POST", "/api/runs/group/stop"),
            ("GET", "/api/runs/example-id"),
            ("POST", "/api/runs/example-id/stop"),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, path).status_code, 404)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/runs/example-id/updates"):
                self.fail("Per-run control WebSocket is still accessible")

    def test_run_analyzes_every_frame_and_retains_only_memory_metadata(self):
        source = self.upload()
        input_files = {path.relative_to(self.settings.runtime_path)
                       for path in self.settings.runtime_path.rglob("*") if path.is_file()}
        created = self.start(source["id"])
        self.assertEqual(created["queue_capacity"], self.settings.input_queue_capacity)
        self.assertGreaterEqual(created["queue_depth"], 0)
        self.assertLessEqual(created["queue_depth"], created["queue_capacity"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 6)
        self.assertAlmostEqual(completed["analysis_timestamp"], 5 / 30)
        self.assertEqual(completed["analysis_size"], {"width": 64, "height": 48})
        self.assertEqual(completed["source_id"], source["id"])
        self.assertEqual(completed["queue_depth"], 0)
        self.assertEqual(completed["queue_capacity"], self.settings.input_queue_capacity)
        self.assertEqual(completed["persons"][0]["id"], 1)
        self.assertFalse(completed["persons"][0]["holder"])
        self.assertTrue(completed["persons"][0]["marked"])
        self.assertEqual(completed["alert_level"], "alert")
        self.assertEqual(len(self.instances), 1)
        np.testing.assert_allclose(self.instances[0].timestamps, [index / 30 for index in range(6)])
        self.assertEqual(self.instances[0].options, {"confidence": 0.35})

        run = self.app.state.runs.get(created["id"])
        self.assertTrue(completed["playback_ready"])
        metadata = run.metadata_for(6)
        self.assertEqual(metadata["sequence"], 6)
        self.assertAlmostEqual(metadata["source_timestamp"], 5 / 30)
        self.assertEqual((metadata["width"], metadata["height"]), (64, 48))
        self.assertEqual(metadata["persons"], completed["persons"])
        record = self.app.state.sources.get(source["id"])
        self.assertEqual(self.app.state.sources.path(record).read_bytes(), self.video)

        self.assertEqual({event["kind"] for event in completed["events"]},
                         {"weapon_detected", "holder_marked"})
        self.assertTrue(all(event["track_id"] == 1 for event in completed["events"]))
        self.assertEqual(len(completed["events"]), 2)
        self.assertFalse((self.settings.runtime_path / "runs").exists())
        self.assertEqual({path.relative_to(self.settings.runtime_path)
                          for path in self.settings.runtime_path.rglob("*") if path.is_file()}, input_files)
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}/events.csv").status_code, 404)
        self.assertEqual(self.client.get("/api/runs/batch/current").headers["cache-control"], "no-store")
        second = self.start(source["id"])
        self.assertNotEqual(second["id"], created["id"])
        repeated = self.wait_for(second["id"], {"completed", "failed"})
        self.assertEqual(repeated["state"], "completed", repeated)
        self.assertEqual(repeated["persons"][0]["id"], 1)
        self.assertEqual(len(self.instances), 2)
        self.assertIsNot(self.instances[0], self.instances[1])
        current = self.client.get("/api/runs/batch/current").json()
        self.assertEqual([run["id"] for run in current["runs"]], [second["id"]])
        offer = self.client.post(f"/api/runs/{created['id']}/offer", json=dict(sdp="unused", type="offer"))
        self.assertEqual(offer.status_code, 404)
        self.assertEqual(offer.json()["detail"]["code"], "run_not_found")
        self.assertEqual(set(self.app.state.runs.runs), {second["id"]})
        self.app.state.service.close()
        self.assertIsNone(self.app.state.runs.current())
        self.assertEqual(self.app.state.runs.runs, {})

    def test_stop_blocks_concurrent_run_and_active_source_deletion(self):
        source = self.upload()
        self.entered = threading.Event()
        self.release = threading.Event()
        run = self.start(source["id"], frame_stride=1)
        self.assertTrue(self.entered.wait(timeout=2), "Worker did not enter inference")
        try:
            conflict = self.client.post("/api/runs/batch", json={"source_ids": [source["id"]]})
            self.assertEqual(conflict.status_code, 409, conflict.text)
            deletion = self.client.delete(f"/api/sources/{source['id']}")
            self.assertEqual(deletion.status_code, 409, deletion.text)
            stopped = self.client.post("/api/runs/batch/stop")
            self.assertEqual(stopped.status_code, 200, stopped.text)
            self.assertEqual(stopped.json()["runs"][0]["state"], "stopping")
        finally:
            self.release.set()
        terminal = self.wait_for(run["id"], {"stopped", "failed"})
        self.assertEqual(terminal["state"], "stopped", terminal)
        self.assertLess(terminal["processed_frames"], source["total_frames"])
        self.assertEqual(self.client.delete(f"/api/sources/{source['id']}").status_code, 204)
        self.assertEqual(self.app.state.sources.list(), [])
        self.assertFalse(list(self.app.state.sources.directory.glob("*.avi")))

    def test_missing_model_fails_before_starting_worker(self):
        source = self.upload()
        self.app.state.service.components.required_assets()[0].unlink()
        response = self.client.post("/api/runs/batch", json={"source_ids": [source["id"]]})
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(len(self.instances), 0)
        self.assertIsNone(self.app.state.runs.current())

    def test_action_predictions_join_people_and_emit_combined_alert_events(self):
        for analyzer, expected_level in [(_FakeAnalyzer, "extreme"), (_UnarmedAnalyzer, "alert")]:
            with self.subTest(level=expected_level):
                self.replace_client(analyzer, _ReadyActions)
                status = self.client.get("/api/status").json()
                self.assertTrue(status["capabilities"]["action_detection"])
                source = self.upload()
                created = self.start(source["id"])
                completed = self.wait_for(created["id"], {"completed", "failed"})
                self.assertEqual(completed["state"], "completed", completed)
                self.assertEqual(completed["processed_frames"], 6)
                self.assertEqual(completed["action"]["state"], "ready")
                self.assertEqual(completed["alert_level"], expected_level)
                person = completed["persons"][0]
                self.assertEqual(person["id"], 1)
                self.assertTrue(person["violence"])
                self.assertEqual(person["action_label"], "Fight")
                self.assertAlmostEqual(person["action_score"], 0.9)
                self.assertAlmostEqual(person["action_timestamp"], 5 / 30)
                violence = [event for event in completed["events"]
                            if event["kind"] == "violence_detected"]
                self.assertEqual(len(violence), 1, "A continuous detection must not emit every frame")
                self.assertEqual(violence[0]["track_id"], 1)
                self.assertEqual(violence[0]["label"], "Fight")
                self.assertEqual(violence[0]["level"], expected_level)
                self.assertFalse((self.settings.runtime_path / "runs").exists())
                self.assertEqual(list(self.settings.runtime_path.rglob("*.csv")), [])
                self.assertEqual(list(self.settings.runtime_path.rglob("*.jpg")), [])

    def test_failed_action_module_keeps_detection_run_available_with_unknown_violence(self):
        self.replace_client(_FakeAnalyzer, _FailedActions)
        status = self.client.get("/api/status").json()
        self.assertTrue(status["capabilities"]["action_detection"])
        source = self.upload()
        created = self.start(source["id"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 6)
        self.assertIsNone(completed["error"])
        self.assertEqual(completed["action"]["state"], "failed")
        self.assertFalse(self.client.get("/api/status").json()["capabilities"]["action_detection"])
        self.assertEqual(completed["action"]["reason"], "action_inference_failed")
        self.assertEqual(completed["action"]["error"], "action model unavailable")
        self.assertEqual(completed["alert_level"], "alert")
        self.assertEqual(completed["persons"][0]["id"], 1)
        self.assertIsNone(completed["persons"][0]["violence"])
        self.assertIsNone(completed["persons"][0]["action_label"])
        self.assertIsNone(completed["persons"][0]["action_score"])
        self.assertEqual({event["kind"] for event in completed["events"]},
                         {"weapon_detected", "holder_marked"})
        self.assertIsNotNone(self.app.state.runs.get(created["id"]).metadata_for(6))

    def test_status_polling_reuses_action_metadata_and_prefers_current_pipeline_state(self):
        _ReadyActions.created = 0
        self.replace_client(_FakeAnalyzer, _ReadyActions)
        self.assertEqual(_ReadyActions.created, 0)
        for _ in range(3):
            self.assertIsNone(self.client.get("/api/status").json()["action"])
        self.assertEqual(_ReadyActions.created, 0)
        source = self.upload()
        created = self.start(source["id"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(_ReadyActions.created, 1)
        self.assertEqual(self.client.get("/api/status").json()["action"], completed["action"])
        self.assertEqual(_ReadyActions.created, 1)

if __name__ == "__main__":
    unittest.main()
