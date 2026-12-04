"""Reusable real-graph sources and observable resource fixtures for batch tests."""

import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from server.app import create_app
from server.core.config import Settings
from server.nodes import FrameAnalysis, FrameInput, PersonFeatures, WorkflowNode
from server.types.contracts import AnalysisResult
from server.types.runs import ACTIVE_STATES
from server.types.stream import (
    FramePacket,
    InputComplete,
    InputOpened,
    InputSegmentComplete,
)

from nodes.embedding_identity import EmbeddingIdentityNode


class FixtureSceneNode(WorkflowNode):
    """Deterministic source model outputs exercised through the actual graph."""

    kind = "fixture_scene"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis, "features": PersonFeatures}
    capabilities = ("tracking", "reid")
    controller = None

    def __init__(self, config, context):
        super().__init__(config, context)
        self.entered, self.closing = threading.Event(), threading.Event()
        self.release, self.close_release = self.controller.release, self.controller.close_release
        self.timestamps = []
        with self.controller.factory_condition:
            self.controller.instances.append(self)
            self.controller.factory_condition.notify_all()

    def execute(self, inputs):
        frame = inputs["frame"]
        self.entered.set()
        if self.release is not None and not self.release.wait(timeout=5):
            raise TimeoutError("Test did not release analysis")
        self.timestamps.append(frame.timestamp)
        person = dict(id=1, bbox=[0, 0, frame.frame.shape[1], frame.frame.shape[0]], confidence=.9,
                      holder=False, marked=False)
        return {"analysis": FrameAnalysis(frame, AnalysisResult([person], [], "normal", frame.timestamp)),
                "features": PersonFeatures(frame, {1: np.array([1., 0.], dtype=np.float32)}, "fixture-model")}

    def close(self):
        self.closing.set()
        if self.close_release is not None and not self.close_release.wait(timeout=5):
            raise TimeoutError("Test did not release analyzer cleanup")


class RecordingIdentityNode(EmbeddingIdentityNode):
    kind = "recording_identity"

    def __init__(self, config, context):
        super().__init__(config, context)
        self.observations = []
        self.close_calls = 0
        self._recording_lock = threading.RLock()
        FixtureSceneNode.controller.identities.append(self)

    def execute(self, inputs):
        frame = inputs["analysis"].frame
        with self._recording_lock:
            self.observations.append((frame.source_id, frame.observed_at))
        return super().execute(inputs)

    def close(self):
        with self._recording_lock:
            self.close_calls += 1
        super().close()


def camera_producer(capture_timestamp):
    class CameraProducer(threading.Thread):
        def __init__(self, target, source, directory, capture_stop_event, consumer_cancel_event,
                     *, on_opened=None, **kwargs):
            super().__init__(daemon=True)
            self.capture_stop_event, self.consumer_cancel_event = capture_stop_event, consumer_cancel_event
            self.done_event = threading.Event()
            self.on_opened = on_opened

        def run(self):
            if self.on_opened:
                self.on_opened(InputOpened(30, 64, 48))
            self.done_event.set()

        def packets(self):
            yield FramePacket(0, .125, np.full((48, 64, 3), (0, 0, 255), dtype=np.uint8),
                              capture_timestamp=capture_timestamp)
            yield InputSegmentComplete(1)
            yield InputComplete(1)

        def cancel(self):
            self.capture_stop_event.set()
            self.consumer_cancel_event.set()

    return CameraProducer


class SourceBatchFixture:
    """Shared setup and helpers without discoverable unittest cases."""

    def setUp(self):
        probe = patch("server.services.workbench.probe_camera")
        probe.start()
        self.addCleanup(probe.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        manifest_path = self.root / "assets" / "backend" / "pipeline.json"
        manifest_path.parent.mkdir(parents=True)
        manifest = {
            "input": {"queue_capacity": 8}, "defaults": {"confidence": .35, "device": "cpu"},
            "tracking": {"max_sources": 4},
            "playback": {"segment_seconds": 2, "ready_segments": 2, "prebuffer_segments": 2},
            "metadata": {"classes": ["person"]},
            "node_providers": [f"{__name__}:FixtureSceneNode", f"{__name__}:RecordingIdentityNode"],
            "workflow": {"nodes": [
                {"id": "scene", "kind": "fixture_scene", "connections": {"frame": {"node_id": None, "port": "frame"}}},
                {"id": "identity", "kind": "recording_identity", "connections": {
                    "analysis": {"node_id": "scene", "port": "analysis"},
                    "features": {"node_id": "scene", "port": "features"}}},
            ], "outputs": {"analysis": {"node_id": "identity", "port": "analysis"}}},
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.settings = Settings(root=self.root)
        self.release = self.close_release = None
        self.gates, self.instances, self.identities = [], [], []
        self.factory_condition = threading.Condition()
        FixtureSceneNode.controller = self
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        video = self.root / "fixture.avi"
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 30, (64, 48))
        self.assertTrue(writer.isOpened())
        try:
            for _ in range(6):
                writer.write(np.full((48, 64, 3), (0, 0, 255), dtype=np.uint8))
        finally:
            writer.release()
        self.video = video.read_bytes()
        self.sources = [self.upload(f"camera-{index}.avi") for index in range(2)]

    def tearDown(self):
        for gate in self.gates:
            gate.set()
        self.client.__exit__(None, None, None)
        self.temporary.cleanup()

    def gate(self):
        gate = threading.Event()
        self.gates.append(gate)
        return gate

    def upload(self, name):
        response = self.client.post("/api/sources", files={"file": (name, self.video)})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def start_batch(self, sources=None):
        response = self.client.post("/api/runs/batch", json={
            "source_ids": [source["id"] for source in (self.sources if sources is None else sources)],
            "frame_stride": 1,
        })
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def camera(self, name, device):
        response = self.client.post("/api/sources/cameras", json={"name": name, "device": device})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def resolved(self, sources):
        store = self.app.state.sources
        return [(store.get(source["id"]), store.target(store.get(source["id"]))) for source in sources]

    def recording_jobs(self):
        components = self.app.state.service.components
        create_job = components.create_job
        jobs = []

        def create():
            job = create_job()
            job.close = Mock(wraps=job.close)
            jobs.append(job)
            return job

        return jobs, patch.object(components, "create_job", side_effect=create)

    def wait_instances(self, count=2):
        with self.factory_condition:
            self.assertTrue(self.factory_condition.wait_for(lambda: len(self.instances) >= count, timeout=2))
            return list(self.instances)

    def finish(self, group):
        runs = [self.app.state.runs.get(item["id"]) for item in group["runs"]]
        for run in runs:
            if run.thread.ident is not None:
                run.thread.join(timeout=3)
            self.assertFalse(run.thread.is_alive(), run.snapshot())
            self.assertNotIn(run.snapshot()["state"], ACTIVE_STATES)
        return runs
