"""Admit, stop and release the single owned analysis worker."""

import math
import threading
from pathlib import Path

from ...components.manager import ComponentManager
from ...core.errors import RunError
from ...input.camera_store import CameraInputStore
from ...types.runs import ACTIVE_STATES
from .consumer import RunConsumer
from .session import Run


class RunManager:
    """Own one worker and retain only its latest memory-only result view."""

    def __init__(self, settings, analyzer_factory=None, components=None):
        self.settings = settings
        self.components = components or ComponentManager(settings)
        self.create_analyzer = (lambda confidence, frame_stride: analyzer_factory(confidence=confidence)
                                ) if analyzer_factory else self.components.create_analyzer
        self.lock = threading.RLock()
        self.runs = {}
        self.current_id = None
        self._media_sources = {}
        self._closed = False

    def get(self, run_id: str) -> Run:
        with self.lock:
            if run_id not in self.runs:
                raise RunError("run_not_found", 404)
            return self.runs[run_id]

    def current(self):
        with self.lock:
            return self.runs.get(self.current_id)

    def source_is_active(self, source_id: str) -> bool:
        current = self.current()
        return bool(self._media_sources.get(source_id) or (
            current and current.snapshot()["state"] in ACTIVE_STATES
            and current.data["source_id"] == source_id))

    def acquire_media(self, run):
        with self.lock:
            if self.get(run.data["id"]) is not run:
                raise RunError("run_not_found", 404)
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
            if self._closed:
                raise RunError("service_closed", 503)
            current = self.current()
            if current and current.snapshot()["state"] in ACTIVE_STATES:
                raise RunError("run_already_active")
            options = self.components.component_options("detector")
            if "model_path" in options and not options["model_path"].is_file():
                raise RunError("model_not_found", 503)
            confidence = self.settings.default_confidence if confidence is None else confidence
            playback = self.settings.pipeline.get("playback", {})
            run = Run(source, confidence, frame_stride,
                      segment_seconds=playback.get("segment_seconds", 2.0),
                      ready_segments=playback.get("ready_segments", 2),
                      prebuffer_segments=playback.get("prebuffer_segments", 2),
                      metadata_limit_bytes=playback.get("metadata_limit_mb", 256) * 1024 * 1024)
            run.playback_target = path if source.get("kind") != "camera" else None
            if source.get("kind") == "camera":
                run.camera_input = CameraInputStore(self.settings.runtime_path / "input-cache" / run.data["id"])
            run.data["queue_capacity"] = self.settings.input_queue_capacity
            self.runs.clear()
            self.runs[run.data["id"]] = run
            self.current_id = run.data["id"]
            consumer = RunConsumer(self.create_analyzer)
            run.thread = threading.Thread(
                target=consumer.process, args=(run, source, path), daemon=True,
                name=f"mrt-{run.data['id'][:8]}")
            run.thread.start()
            return run

    def stop(self, run_id: str) -> Run:
        run = self.get(run_id)
        with run.lock:
            if run.data["state"] in ACTIVE_STATES:
                run.data["state"] = "stopping"
                if run.data["input"]["kind"] == "camera":
                    run.capture_stop_event.set()
                else:
                    run.stop_event.set()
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
            current = self.current()
            if current:
                self.stop(current.data["id"])
                current.stop_event.set()
        if current and current.thread:
            current.thread.join(timeout=timeout)
            if current.thread.is_alive():
                raise TimeoutError("Analysis worker is still stopping; its run handle has been retained")
        with self.lock:
            self.runs.clear()
            self.current_id = None
