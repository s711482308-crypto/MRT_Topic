"""Exercise video import and worker lifecycle through the public HTTP API."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
from app.alerts.signals import SignalAlertPolicy
from app.association.overlap import OverlapAssociator
from app.pipelines.threat import FrameAnalyzer
from app.tracking.iou import IoUTracker
from fastapi.testclient import TestClient
from server.app import create_app
from server.core.config import Settings
from server.services.sources.catalog import SourceStore
from server.types.components import (
    BaseActionRecognizer,
    BaseDetector,
    BaseFrameAnalyzer,
)
from server.types.contracts import Detection


class _UnknownActions(BaseActionRecognizer):
    def __init__(self, **options):
        pass

    def status(self):
        return dict(state="unconfigured", reason="disabled", error=None)

    def needs_frame(self, timestamp):
        return False

    def process(self, frame, persons, timestamp):
        return [dict(person, action_label=None, action_score=None, violence=None,
                     violence_score=None, action_timestamp=None) for person in persons], self.status()


class _ReadyActions(_UnknownActions):
    created = 0

    def __init__(self, **options):
        type(self).created += 1

    def status(self):
        return dict(state="ready", reason=None, error=None, labels={1: "Fight", 2: "Normal"},
                    buffered_frames=16, required_frames=16, missing_fields=[])

    def process(self, frame, persons, timestamp):
        return [dict(person, action_label="Fight", action_score=0.9, violence=True,
                     violence_score=0.9, action_timestamp=timestamp) for person in persons], self.status()


class _FailedActions(_ReadyActions):
    def status(self):
        return dict(super().status(), state="failed", reason="action_inference_failed",
                    error="action model unavailable")

    def process(self, frame, persons, timestamp):
        return [dict(person, action_label=None, action_score=None, violence=None,
                     violence_score=None, action_timestamp=None) for person in persons], self.status()


class _FixtureDetector(BaseDetector):
    def __init__(self, armed):
        self.armed = armed
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        detections = [Detection("person", (5, 5, 40, 45), 0.98)]
        if self.armed and self.calls == 1:
            detections.append(Detection("knife", (15, 20, 20, 30), 0.91))
        return detections


class _FakeAnalyzer(BaseFrameAnalyzer):
    """Real domain composition with deterministic models and actual video I/O."""

    def __init__(self, entered=None, release=None, action_recognizer=None, armed=True, **kwargs):
        self.options = kwargs
        self.timestamps = []
        self.entered = entered
        self.release = release
        self.pipeline = FrameAnalyzer(
            detector=_FixtureDetector(armed), tracker=IoUTracker(), associator=OverlapAssociator(),
            alert_policy=SignalAlertPolicy({"none": "normal", "single": "alert", "combined": "extreme"}),
            action_recognizer=action_recognizer or _UnknownActions(),
            person_labels=["person"], threat_labels=["knife", "scissors"], threat_memory_seconds=3,
        )

    def needs_frame(self, timestamp):
        return self.pipeline.needs_frame(timestamp)

    def analyze(self, frame, timestamp):
        self.timestamps.append(timestamp)
        if self.entered is not None:
            self.entered.set()
        if self.release is not None and not self.release.wait(timeout=5):
            raise TimeoutError("Test did not release the fake analyzer")
        return self.pipeline.analyze(frame, timestamp)


class _UnarmedAnalyzer(_FakeAnalyzer):
    def __init__(self, **kwargs):
        super().__init__(armed=False, **kwargs)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        manifest = self.root / "assets" / "backend" / "pipeline.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes((Path(__file__).resolve().parents[2] / "assets" / "backend" / "pipeline.json").read_bytes())
        self.settings = Settings(root=self.root, max_upload_mb=1)
        self.model_path = self.root / "assets" / "model" / "yolo26n.pt"
        self.model_path.parent.mkdir(parents=True)
        self.model_path.write_text("fake model; never loaded", encoding="utf-8")
        self.entered = None
        self.release = None
        self.instances = []

        def factory(**kwargs):
            analyzer = _FakeAnalyzer(entered=self.entered, release=self.release, **kwargs)
            self.instances.append(analyzer)
            return analyzer

        self.app = create_app(settings=self.settings, analyzer_factory=factory)
        self.client = TestClient(self.app)
        self.client.__enter__()
        video_path = self.root / "fixture.avi"
        writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"),
                                 30.0, (64, 48))
        if not writer.isOpened():
            raise RuntimeError("OpenCV could not create the test video")
        try:
            for value in range(6):
                writer.write(np.full((48, 64, 3), 30 + value * 20, dtype=np.uint8))
        finally:
            writer.release()
        self.video = video_path.read_bytes()

    def tearDown(self):
        if self.release is not None:
            self.release.set()
        self.client.__exit__(None, None, None)
        self.temporary.cleanup()

    def upload(self, name="fixture.avi"):
        response = self.client.post("/api/sources", files={"file": (name, self.video, "video/x-msvideo")})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def start(self, source_id, frame_stride=2):
        response = self.client.post("/api/runs", json={
            "source_id": source_id, "confidence": 0.35, "frame_stride": frame_stride,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def wait_for(self, run_id, states, timeout=4):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            response = self.client.get(f"/api/runs/{run_id}")
            self.assertEqual(response.status_code, 200, response.text)
            last = response.json()
            if last["state"] in states:
                return last
            time.sleep(0.01)
        self.fail(f"Run did not reach {states}: {last}")

    def replace_client(self, analyzer_factory, action_type):
        """Close the prior lifespan and configure action ownership in the pipeline."""
        self.client.__exit__(None, None, None)
        manifest = json.loads(self.settings.pipeline_config.read_text(encoding="utf-8"))
        manifest["action"] = {"class": f"{__name__}:{action_type.__name__}", "options": {}}
        self.settings.pipeline_config.write_text(json.dumps(manifest), encoding="utf-8")
        self.settings = Settings(root=self.root, max_upload_mb=1)

        def build_pipeline(**options):
            return analyzer_factory(action_recognizer=action_type(), **options)

        self.app = create_app(settings=self.settings, analyzer_factory=build_pipeline)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def test_status_reports_unconfigured_capabilities_and_current_run_is_empty(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 200, response.text)
        status = response.json()
        self.assertTrue(status["model"]["available"])
        self.assertEqual(set(status["model"]["classes"]), {"person", "knife", "scissors"})
        self.assertFalse(status["capabilities"]["reid"])
        self.assertFalse(status["capabilities"]["action_detection"])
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
        response = self.client.post("/api/sources/cameras", json={
            "name": "Network", "device": "rtsp://user:password@camera.local/live"})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("device", response.json())
        self.assertNotIn("password", response.text)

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
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}").headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/api/runs/current").headers["cache-control"], "no-store")
        second = self.start(source["id"])
        self.assertNotEqual(second["id"], created["id"])
        repeated = self.wait_for(second["id"], {"completed", "failed"})
        self.assertEqual(repeated["state"], "completed", repeated)
        self.assertEqual(repeated["persons"][0]["id"], 1)
        self.assertEqual(len(self.instances), 2)
        self.assertIsNot(self.instances[0], self.instances[1])
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}").status_code, 404)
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
            conflict = self.client.post("/api/runs", json={"source_id": source["id"]})
            self.assertEqual(conflict.status_code, 409, conflict.text)
            deletion = self.client.delete(f"/api/sources/{source['id']}")
            self.assertEqual(deletion.status_code, 409, deletion.text)
            stopped = self.client.post(f"/api/runs/{run['id']}/stop")
            self.assertEqual(stopped.status_code, 200, stopped.text)
            self.assertEqual(stopped.json()["state"], "stopping")
        finally:
            self.release.set()
        terminal = self.wait_for(run["id"], {"stopped", "failed"})
        self.assertEqual(terminal["state"], "stopped", terminal)
        self.assertLess(terminal["processed_frames"], source["total_frames"])
        self.assertEqual(self.client.delete(f"/api/sources/{source['id']}").status_code, 204)
        self.assertEqual(self.app.state.sources.list(), [])
        self.assertFalse(list(self.app.state.sources.directory.glob("*.avi")))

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

    def test_missing_model_fails_before_starting_worker(self):
        source = self.upload()
        self.model_path.unlink()
        response = self.client.post("/api/runs", json={"source_id": source["id"]})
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
        self.assertFalse(status["capabilities"]["action_detection"])
        source = self.upload()
        created = self.start(source["id"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 6)
        self.assertIsNone(completed["error"])
        self.assertEqual(completed["action"]["state"], "failed")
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
        self.assertEqual(_ReadyActions.created, 1)
        for _ in range(3):
            self.assertEqual(self.client.get("/api/status").json()["action"]["state"], "ready")
        self.assertEqual(_ReadyActions.created, 1)
        source = self.upload()
        created = self.start(source["id"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(_ReadyActions.created, 2)
        self.assertEqual(self.client.get("/api/status").json()["action"], completed["action"])
        self.assertEqual(_ReadyActions.created, 2)


if __name__ == "__main__":
    unittest.main()
