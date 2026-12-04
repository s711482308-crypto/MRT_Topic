"""Shared API applications, source bytes and injected analysis fixtures."""

import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from node_fixtures import NodeAnalyzer
from runtime_fixtures import ensure_fixture_assets, runtime_settings
from server.app import create_app
from server.core.config import Settings
from server.types.components import (
    BaseActionRecognizer,
    BaseDetector,
    BaseFrameAnalyzer,
)
from server.types.contracts import Detection

from nodes.holder_association.overlap import OverlapAssociator
from nodes.iou_tracking.iou import IoUTracker
from nodes.threat_events.signals import SignalAlertPolicy


class _UnknownActions(BaseActionRecognizer):
    def __init__(self, **options):
        pass

    def status(self):
        return dict(state="unconfigured", reason="disabled", error=None)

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
        self.pipeline = NodeAnalyzer(
            detector=_FixtureDetector(armed), tracker=IoUTracker(), associator=OverlapAssociator(),
            alert_policy=SignalAlertPolicy({"none": "normal", "single": "alert", "combined": "extreme"}),
            action_recognizer=action_recognizer or _UnknownActions(),
            person_labels=["person"], threat_labels=["knife", "scissors"], threat_memory_seconds=3,
        )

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


class ApiFixture:
    def setUp(self):
        probe = patch("server.services.workbench.probe_camera")
        self.camera_probe = probe.start()
        self.addCleanup(probe.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.settings = runtime_settings(self.root, max_upload_mb=1)
        self.model_path = self.root / "nodes" / "yolo_detection" / "resources" / "yolo26n.pt"
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        self.model_path.write_text("fake model; never loaded", encoding="utf-8")
        self.entered = None
        self.release = None
        self.instances = []

        def factory(**kwargs):
            analyzer = _FakeAnalyzer(entered=self.entered, release=self.release, **kwargs)
            self.instances.append(analyzer)
            return analyzer

        self.app = create_app(settings=self.settings, analyzer_factory=factory)
        ensure_fixture_assets(self.app)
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
        """Close the prior lifespan and inject a complete analysis implementation."""
        self.client.__exit__(None, None, None)
        self.settings = Settings(root=self.root, max_upload_mb=1)

        def build_pipeline(**options):
            return analyzer_factory(action_recognizer=action_type(), **options)

        self.app = create_app(settings=self.settings, analyzer_factory=build_pipeline)
        self.client = TestClient(self.app)
        self.client.__enter__()
