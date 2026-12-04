"""Decode camera chunks sequentially while holding their store leases."""

from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING

import av

from ..types.stream import CameraChunk, FramePacket
from ..utils.video import fit_frame

if TYPE_CHECKING:
    from .camera_store import CameraInputStore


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
                                     (self._timestamps[index] - self._header["clock_origin_ns"]) / 1e9,
                                     frame, capture_timestamp=self._timestamps[index] / 1e9)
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
