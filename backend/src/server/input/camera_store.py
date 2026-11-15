"""Retain original camera chunks until analysis and all playback release them."""

from __future__ import annotations

import json
import logging
import threading
from bisect import bisect_right
from pathlib import Path

import av

from ..types.stream import CameraChunk, CameraChunkState, FramePacket
from ..utils.video import fit_frame

logger = logging.getLogger(__name__)


class CameraInputStore:
    """Index completed input chunks; construction creates no files or decoders."""

    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()
        self._lock = threading.RLock()
        self._chunks = {}
        self._starts = []
        self._registered_frames = 0
        self._released_sequence = 0
        self._capture_finished = False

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
            for path in (chunk.path, chunk.timing_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Played camera input was retained: %s", path, exc_info=True)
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


class CameraInputReader:
    """Reuse one sequential decoder, with a lease only while its chunk is open."""

    def __init__(self, store: CameraInputStore):
        self._store = store
        self._lock = threading.RLock()
        self._chunk = self._container = self._frames = None
        self._header = None
        self._timestamps = ()
        self._next_sequence = 0
        self._closed = False
        self.fps = None

    @staticmethod
    def _timing(chunk: CameraChunk):
        with chunk.timing_path.open(encoding="utf-8") as source:
            header = json.loads(next(source))
            rows = [json.loads(line) for line in source if line.strip()]
        if (not rows or not isinstance(rows[-1], dict)
                or rows[-1].get("frame_count") != chunk.frame_count
                or header.get("first_index") != chunk.first_index):
            raise ValueError("Incomplete camera input time index")
        timestamps = rows[:-1]
        if (len(timestamps) != chunk.frame_count or type(header.get("clock_origin_ns")) is not int
                or any(type(value) is not int for value in timestamps)
                or any(value < header["clock_origin_ns"] for value in timestamps)
                or any(first > following for first, following in zip(timestamps, timestamps[1:]))):
            raise ValueError("Invalid camera input capture times")
        return header, timestamps

    def _open(self, sequence):
        self._release_current()
        chunk = self._store._acquire(sequence)
        if chunk is None:
            return False
        self._chunk = chunk
        try:
            self._header, self._timestamps = self._timing(chunk)
            self.fps = self._header.get("fps")
            self._container = av.open(str(chunk.path), "r")
            self._frames = iter(self._container.decode(video=0))
            self._next_sequence = chunk.first_index + 1
            return True
        except Exception:
            self._release_current()
            raise

    def packet(self, sequence: int) -> FramePacket | None:
        if type(sequence) is not int or sequence <= 0:
            raise ValueError("Camera frame sequence must be a positive integer")
        with self._lock:
            if self._closed:
                raise RuntimeError("Camera input reader is closed")
            if (self._chunk is None or sequence < self._next_sequence
                    or sequence > self._chunk.first_index + self._chunk.frame_count):
                if not self._open(sequence):
                    return None
            try:
                while self._next_sequence <= sequence:
                    try:
                        image = next(self._frames)
                    except StopIteration as exc:
                        raise ValueError("Camera input ended before its time index") from exc
                    current = self._next_sequence
                    self._next_sequence += 1
                index = current - self._chunk.first_index - 1
                if (image.width != self._header["width"] or image.height != self._header["height"]):
                    raise ValueError("Camera input geometry does not match its time index")
                frame = fit_frame(image.to_ndarray(format="bgr24"))
                packet = FramePacket(current - 1,
                                     (self._timestamps[index] - self._header["clock_origin_ns"]) / 1e9, frame)
                if current == self._chunk.first_index + self._chunk.frame_count:
                    try:
                        next(self._frames)
                    except StopIteration:
                        pass
                    else:
                        raise ValueError("Camera input frame count exceeds its time index")
                    self._release_current()
                return packet
            except Exception:
                self._release_current()
                raise

    def read(self, sequence: int):
        packet = self.packet(sequence)
        return packet.frame if packet is not None else None

    def _release_current(self):
        container, self._container = self._container, None
        chunk, self._chunk = self._chunk, None
        self._frames = self._header = None
        self._timestamps = ()
        try:
            if container is not None:
                container.close()
        finally:
            if chunk is not None:
                self._store._release(chunk)

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._release_current()
