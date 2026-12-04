"""Shared isolated services, capture doubles and gated run workers."""

import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from runtime_fixtures import ensure_fixture_assets, runtime_settings
from server.app import create_app
from server.types.contracts import AnalysisResult
from server.types.runs import ACTIVE_STATES


class _Analyzer:
    def __init__(self, **kwargs):
        self.calls = 0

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


class RunFixture:
    def setUp(self):
        probe = patch("server.services.workbench.probe_camera")
        probe.start()
        self.addCleanup(probe.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.settings = runtime_settings(self.root)
        self.model_path = self.root / "nodes" / "yolo_detection" / "resources" / "yolo26n.pt"
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        self.model_path.write_text("fake model", encoding="utf-8")
        self.app = create_app(self.settings, analyzer_factory=_Analyzer)
        ensure_fixture_assets(self.app)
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
