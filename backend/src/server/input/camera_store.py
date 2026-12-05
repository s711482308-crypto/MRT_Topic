"""Retain original camera chunks until analysis and all playback release them."""

from __future__ import annotations

import logging
import shutil
import threading
from bisect import bisect_right
from pathlib import Path

from ..core.config import DEFAULT_CAMERA_RESERVE_MB
from ..types.stream import CameraChunk, CameraChunkState
from .camera_reader import CameraInputReader

logger = logging.getLogger(__name__)


class CameraInputStore:
    """Index completed input chunks; construction creates no files or decoders."""

    def __init__(self, directory: Path, *, reserve_mb: int = DEFAULT_CAMERA_RESERVE_MB):
        self.directory = Path(directory).resolve()
        self._reserve_bytes = reserve_mb * 1024 * 1024
        self._free_bytes = None
        self._reserve_reached = False
        self._retained_bytes = 0
        self._sealed_seconds = 0.0
        self._lock = threading.RLock()
        self._chunks = {}
        self._starts = []
        self._registered_frames = 0
        self._released_sequence = 0
        self._capture_finished = False

    def has_capture_space(self) -> bool:
        free = shutil.disk_usage(self.directory).free
        with self._lock:
            self._free_bytes = free
            self._reserve_reached = free <= self._reserve_bytes
            return not self._reserve_reached

    def storage_status(self, analyzed_seconds: float | None) -> dict:
        with self._lock:
            return dict(retained_bytes=self._retained_bytes, free_bytes=self._free_bytes,
                        reserve_reached=self._reserve_reached,
                        backlog_seconds=round(max(0., self._sealed_seconds - (analyzed_seconds or 0.)), 3))

    def register(self, chunk: CameraChunk):
        if (type(chunk.first_index) is not int or chunk.first_index < 0
                or type(chunk.frame_count) is not int or chunk.frame_count <= 0
                or any(path.resolve().parent != self.directory for path in (chunk.path, chunk.timing_path))):
            raise ValueError("Camera input chunk must stay inside its store")
        with self._lock:
            if self._capture_finished:
                raise RuntimeError("Camera input capture is finished")
            if chunk.first_index != self._registered_frames:
                raise ValueError("Camera input chunks must be registered in source order")
            self._chunks[chunk.first_index] = CameraChunkState(chunk)
            self._starts.append(chunk.first_index)
            self._registered_frames += chunk.frame_count
            self._retained_bytes += chunk.size_bytes
            self._sealed_seconds = chunk.end_seconds

    def reader(self) -> CameraInputReader:
        return CameraInputReader(self)

    def _acquire(self, sequence: int) -> CameraChunk | None:
        with self._lock:
            position = bisect_right(self._starts, sequence - 1) - 1
            if position < 0:
                return None
            state = self._chunks[self._starts[position]]
            chunk = state.chunk
            if sequence > chunk.first_index + chunk.frame_count:
                return None
            state.leases += 1
            return chunk

    def _release(self, chunk: CameraChunk):
        with self._lock:
            state = self._chunks.get(chunk.first_index)
            if state is not None and state.chunk == chunk:
                if state.leases <= 0:
                    raise RuntimeError("Camera input lease was released twice")
                state.leases -= 1
            retired = self._retire()
        self._delete(retired)

    def mark_analyzed(self, chunk: CameraChunk):
        with self._lock:
            state = self._chunks.get(chunk.first_index)
            if state is not None:
                if state.chunk != chunk:
                    raise ValueError("Camera input chunk does not belong to this store")
                state.analyzed = True
            retired = self._retire()
        self._delete(retired)

    def release_through(self, sequence: int):
        with self._lock:
            if type(sequence) is not int or not 0 <= sequence <= self._registered_frames:
                raise ValueError("Released camera sequence must refer to captured input")
            if sequence <= self._released_sequence:
                return
            self._released_sequence = sequence
            retired = self._retire()
        self._delete(retired)

    def finish_capture(self):
        with self._lock:
            self._capture_finished = True
        self._cleanup_directory()

    def _retire(self):
        retired = []
        for first in self._starts:
            state = self._chunks[first]
            chunk = state.chunk
            if chunk.first_index + chunk.frame_count > self._released_sequence:
                break
            if state.analyzed and not state.leases:
                self._chunks.pop(first)
                retired.append(chunk)
        for chunk in retired:
            self._starts.remove(chunk.first_index)
        return retired

    def _delete(self, chunks):
        # Retire the index while locked, then perform filesystem work without
        # holding up the capture worker registering another completed chunk.
        for chunk in chunks:
            remaining = 0
            for path in (chunk.path, chunk.timing_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Played camera input was retained: %s", path, exc_info=True)
                    try:
                        remaining += path.stat().st_size
                    except OSError:
                        remaining = chunk.size_bytes
            with self._lock:
                self._retained_bytes -= max(0, chunk.size_bytes - remaining)
        self._cleanup_directory()

    def _cleanup_directory(self):
        # A live writer can be between mkdir and creating its first partial file.
        # Only completed capture can make an empty directory safe to remove.
        with self._lock:
            finished = self._capture_finished and not self._chunks
        if finished:
            try:
                self.directory.rmdir()
            except OSError:
                pass

    def stats(self) -> dict:
        with self._lock:
            return dict(chunks=len(self._chunks), analyzed_chunks=sum(item.analyzed for item in self._chunks.values()),
                        read_leases=sum(item.leases for item in self._chunks.values()),
                        released_sequence=self._released_sequence, captured_frames=self._registered_frames,
                        capture_finished=self._capture_finished)
