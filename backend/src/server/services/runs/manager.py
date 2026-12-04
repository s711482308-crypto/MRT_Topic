"""Admit one analysis batch with independently analyzed sources."""

import math
import threading
import time
from pathlib import Path

from ...components.manager import ComponentManager
from ...core.errors import RunError
from ...input.camera_store import CameraInputStore
from ...types.runs import ACTIVE_STATES
from .batch import AnalysisBatch, check_camera_devices, check_selection
from .consumer import RunConsumer
from .session import Run


class RunManager:
    """Own batch admission and retain its latest memory-only result views."""

    def __init__(self, settings, analyzer_factory=None, components=None):
        self.settings = settings
        self.components = components or ComponentManager(settings)
        self._analyzer_factory = analyzer_factory
        self.create_analyzer = (lambda confidence, frame_stride: analyzer_factory(confidence=confidence)
                                ) if analyzer_factory else self.components.create_analyzer
        self.lock = threading.RLock()
        self.runs = {}
        self.current_id = None
        self.batch_id = None
        self._media_sources = {}
        self._closed = False

    def replace_configuration(self, settings, components):
        """Select the next job's graph while retaining existing playback leases."""
        with self.lock:
            self.check_configuration_change()
            self.settings = settings
            self.components = components
            if self._analyzer_factory is None:
                self.create_analyzer = components.create_analyzer

    def check_configuration_change(self):
        with self.lock:
            if self._closed:
                raise RunError("service_closed", 503)
            if any(run.snapshot()["state"] in ACTIVE_STATES for run in self.runs.values()):
                raise RunError("pipeline_in_use", 409)

    def get(self, run_id: str) -> Run:
        with self.lock:
            if run_id not in self.runs:
                raise RunError("run_not_found", 404)
            return self.runs[run_id]

    def current(self):
        with self.lock:
            return self.runs.get(self.current_id)

    def source_is_active(self, source_id: str) -> bool:
        with self.lock:
            return bool(self._media_sources.get(source_id) or any(
                run.data["source_id"] == source_id and run.snapshot()["state"] in ACTIVE_STATES
                for run in self.runs.values()))

    def batch_snapshot(self):
        with self.lock:
            if self.batch_id is None:
                return None
            return dict(id=self.batch_id, runs=[run.snapshot() for run in self.runs.values()])

    def acquire_media(self, run):
        with self.lock:
            if self.get(run.data["id"]) is not run:
                raise RunError("run_not_found", 404)
            if run.playback_cancel_event.is_set():
                raise RunError("media_unavailable", 503)
            source_id = run.data["source_id"]
            self._media_sources[source_id] = self._media_sources.get(source_id, 0) + 1

    def release_media(self, run):
        with self.lock:
            source_id = run.data["source_id"]
            remaining = self._media_sources.get(source_id, 0) - 1
            if remaining > 0:
                self._media_sources[source_id] = remaining
            else:
                self._media_sources.pop(source_id, None)

    def start(self, source: dict, path: Path | int | str, confidence: float | None, frame_stride: int) -> Run:
        with self.lock:
            self._check_admission()
            run = self._create_run(source, path, confidence, frame_stride)
            self.runs.clear()
            self.runs[run.data["id"]] = run
            self.current_id = run.data["id"]
            self.batch_id = None
            consumer = RunConsumer(self.create_analyzer)
            run.thread = threading.Thread(
                target=consumer.process, args=(run, source, path), daemon=True,
                name=f"mrt-{run.data['id'][:8]}")
            try:
                run.thread.start()
            except Exception as exc:
                run.capture_stop_event.set()
                run.stop_event.set()
                with run.lock:
                    run.data.update(state="failed", error=dict(code="run_start_failed", detail="run_start_failed"))
                raise RunError("run_start_failed", 503) from exc
            return run

    def _check_admission(self):
        if self._closed:
            raise RunError("service_closed", 503)
        if any(run.snapshot()["state"] in ACTIVE_STATES for run in self.runs.values()):
            raise RunError("run_already_active")
        if any(not path.is_file() for path in self.components.required_assets()):
            raise RunError("model_not_found", 503)

    def _create_run(self, source, path, confidence, frame_stride, group_id=None):
        playback = self.settings.pipeline.get("playback", {})
        run = Run(source, self.settings.default_confidence if confidence is None else confidence, frame_stride,
                  segment_seconds=playback.get("segment_seconds", 2.0),
                  ready_segments=playback.get("ready_segments", 2),
                  prebuffer_segments=playback.get("prebuffer_segments", 2),
                  pacing=playback.get("pacing", "native"),
                  metadata_limit_bytes=playback.get("metadata_limit_mb", 256) * 1024 * 1024,
                  tracking_group_id=group_id)
        run.playback_target = path if source.get("kind") != "camera" else None
        if source.get("kind") == "camera":
            run.camera_input = CameraInputStore(self.settings.runtime_path / "input-cache" / run.data["id"])
        run.data["queue_capacity"] = self.settings.input_queue_capacity
        return run

    def check_group_selection(self, source_ids):
        """Validate selection before resolution and at direct manager admission."""
        maximum = self.settings.pipeline.get("tracking", {}).get("max_sources", 4)
        check_selection(source_ids, minimum=2, maximum=maximum, code="invalid_tracking_sources")

    def check_group_sources(self, sources):
        """Validate resolved source kinds and physical camera uniqueness."""
        self.check_group_selection([source["id"] for source, _ in sources])
        if len({source.get("kind", "video") for source, _ in sources}) != 1:
            raise RunError("invalid_tracking_sources", 422)
        check_camera_devices(sources)

    def check_batch_selection(self, source_ids):
        check_selection(source_ids)

    def check_batch_sources(self, sources):
        self.check_batch_selection([source["id"] for source, _ in sources])
        check_camera_devices(sources)

    def start_batch(self, sources, confidence: float | None, frame_stride: int):
        with self.lock:
            self._check_admission()
            self.check_batch_sources(sources)
            return self._start_batch(sources, confidence, frame_stride)

    def start_group(self, sources, confidence: float | None, frame_stride: int):
        """Admit all sources before launching workers; share only group-scoped nodes."""
        with self.lock:
            self._check_admission()
            self.check_group_sources(sources)
            if "multicamera_tracking" not in self.components.status_metadata()["capabilities"]:
                raise RunError("multicamera_unavailable", 503)
            return self._start_batch(sources, confidence, frame_stride)

    def _start_batch(self, sources, confidence, frame_stride):
        batch = AnalysisBatch(sources, self.components, self._create_run, confidence, frame_stride,
                              self.create_analyzer if self._analyzer_factory else None)
        self.runs = {run.data["id"]: run for run in batch.runs}
        self.current_id = batch.runs[0].data["id"]
        self.batch_id = batch.id
        batch.start()
        return self.batch_snapshot()

    def stop_batch(self):
        """Cancel analysis and playback without draining captured camera input."""
        return self._stop_current(cancel=True)

    def stop_group(self):
        """Retain the legacy camera finish operation for the group endpoint."""
        return self._stop_current(cancel=False)

    def _stop_current(self, *, cancel):
        with self.lock:
            if self.batch_id is None:
                raise RunError("tracking_group_not_found", 404)
            for run in self.runs.values():
                self.stop(run.data["id"], cancel=cancel)
            return self.batch_snapshot()

    def stop(self, run_id: str, *, cancel=False) -> Run:
        run = self.get(run_id)
        with run.lock:
            if run.data["state"] in ACTIVE_STATES:
                run.data["state"] = "stopping"
                if run.data["input"]["kind"] == "camera":
                    run.capture_stop_event.set()
                if cancel or run.data["input"]["kind"] != "camera":
                    run.stop_event.set()
            if cancel:
                run.playback_cancel_event.set()
        return run

    def close(self, timeout: float | None = None):
        """Permanently close admission and wait for owned workers to release.

        A caller-selected timeout raises while retaining the active run handle;
        it never detaches a live worker. Calling close again can finish cleanup.
        Shutdown cancels waiting analysis because playback peers are closed;
        original camera chunks remain available on disk rather than deadlocking.
        """
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError("close timeout must be finite and non-negative")
        with self.lock:
            self._closed = True
            owned = list(self.runs.values())
            for run in owned:
                self.stop(run.data["id"])
                run.stop_event.set()
        deadline = None if timeout is None else time.monotonic() + timeout
        for run in owned:
            if run.thread and run.thread.ident is not None:
                run.thread.join(timeout=None if deadline is None else max(0, deadline - time.monotonic()))
        if any(run.thread and run.thread.is_alive() for run in owned):
            raise TimeoutError("Analysis worker is still stopping; its run handle has been retained")
        with self.lock:
            self.runs.clear()
            self.current_id = None
            self.batch_id = None
