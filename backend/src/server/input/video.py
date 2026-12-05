"""Read source video files for complete analysis and buffered playback."""

from __future__ import annotations

import logging
import math
import queue
import threading
from pathlib import Path
from typing import Callable

import cv2

from ..core.errors import RunError
from ..types.stream import FramePacket, InputComplete, InputOpened
from ..utils.video import file_timing, fit_frame
from .capture import open_capture

logger = logging.getLogger(__name__)


class _FileClock:
    """Normalize decoded presentation times and bridge gaps at the nominal FPS."""

    def __init__(self, fps):
        self.fps = fps
        self.origin_ms = None
        self.previous = None
        self.anchor_time = 0.0
        self.anchor_index = 0

    def observe(self, index, position_ms):
        timestamp = self.anchor_time + (index - self.anchor_index) / self.fps
        if math.isfinite(position_ms) and position_ms >= 0:
            if self.origin_ms is None:
                self.origin_ms = position_ms - timestamp * 1000
            native = (position_ms - self.origin_ms) / 1000
            if self.previous is None or native > self.previous:
                timestamp = self.anchor_time = native
                self.anchor_index = index
        self.previous = timestamp
        return timestamp


class FileFrameDecoder:
    """Read packets in source order using decoded PTS and the shared frame size limit."""

    def __init__(self, fps: float):
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("invalid_video_metadata")
        self._clock = _FileClock(fps)
        self._index = 0
        self.original_size: tuple[int, int] | None = None

    def read(self, capture) -> FramePacket | None:
        ok, frame = capture.read()
        if not ok or frame is None:
            return None
        self.original_size = (frame.shape[1], frame.shape[0])
        index = self._index
        timestamp = self._clock.observe(index, capture.get(cv2.CAP_PROP_POS_MSEC))
        self._index += 1
        return FramePacket(index, timestamp, fit_frame(frame))


class FileFrameReader:
    """Read original file frames by one-based sequence, without inference."""

    def __init__(self, path: Path):
        self._capture = open_capture(path, live=False)
        self._sequence = 0
        self._seek_cancelled = threading.Event()
        if not self._capture.isOpened():
            self.close()
            raise RunError("video_decode_failed", 422)

    def read(self, sequence: int):
        if type(sequence) is not int or sequence <= 0:
            raise ValueError("File frame sequence must be a positive integer")
        if self._capture is None:
            return None
        # Seeking to a frame number uses average FPS in OpenCV's file backend.
        # Count decoded frames instead. Two distinct frames can share a PTS.
        if sequence <= self._sequence:
            if not self._capture.set(cv2.CAP_PROP_POS_FRAMES, 0):
                raise RunError("video_decode_failed", 422)
            self._sequence = 0
        while self._sequence < sequence - 1:
            if self._seek_cancelled.is_set():
                raise RuntimeError("File playback seek was cancelled")
            if not self._capture.grab():
                return None
            self._sequence += 1
        ok, frame = self._capture.read()
        if not ok or frame is None:
            return None
        self._sequence = sequence
        return fit_frame(frame)

    def cancel_seek(self):
        """Signal a sequential scan without touching its worker-owned decoder."""
        self._seek_cancelled.set()

    def close(self):
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.release()


class VideoProducer(threading.Thread):
    """Decode file frames in order into a caller-owned bounded queue.

    Queue backpressure bounds memory without skipping accepted source frames.
    Native source timestamps remain independent of analysis or playback speed.
    ``InputComplete`` is published only after releasing the capture; cancelled
    producers may omit it. ``done_event`` always follows release and terminal
    publication or cancellation. No video, frame or result files are written.
    """

    def __init__(self, path: Path | str, source: dict,
                 output: queue.Queue[FramePacket | InputComplete],
                 stop_event: threading.Event, *,
                 on_opened: Callable[[InputOpened], None] | None = None):
        super().__init__(name="mrt-video-input", daemon=True)
        self.path = path
        self.source = dict(source)
        self.on_opened = on_opened
        self.output = output
        self.stop_event = stop_event
        self.done_event = threading.Event()
        self.frame_count = 0
        self.terminal_error: str | None = None

    def _publish(self, item: FramePacket | InputComplete) -> bool:
        while not self.stop_event.is_set():
            try:
                self.output.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _eof_error(self, expected: int) -> str | None:
        if self.frame_count == 0:
            return "invalid_video"
        # Container metadata may differ slightly from the number decoded.
        tolerance = max(2, expected * 0.01)
        if expected > 0 and self.frame_count + tolerance < expected:
            # Older source catalogs include FPS-derived counts for containers
            # without a declared count (e.g. VFR Matroska). Check the original
            # stream before reporting truncation of a previously uploaded file.
            try:
                declared, _ = file_timing(self.path)
            except (OSError, ValueError):
                return "video_decode_failed"
            if declared is not None and self.frame_count + max(2, declared * 0.01) < declared:
                return "video_decode_failed"
        return None

    def run(self):
        capture = None
        try:
            if self.stop_event.is_set():
                return
            fps = float(self.source["fps"])
            expected = int(self.source.get("total_frames") or 0)
            if expected < 0:
                raise ValueError("invalid_video_metadata")
            decoder = FileFrameDecoder(fps)
            capture = open_capture(self.path, live=False)
            if not capture.isOpened():
                self.terminal_error = "invalid_video"
            else:
                while not self.stop_event.is_set():
                    packet = decoder.read(capture)
                    if packet is None:
                        self.terminal_error = self._eof_error(expected)
                        break
                    if packet.index == 0 and self.on_opened:
                        frame = packet.frame
                        self.on_opened(InputOpened(fps, frame.shape[1], frame.shape[0]))
                    self.frame_count += 1
                    if not self._publish(packet):
                        break
        except Exception:
            self.terminal_error = "invalid_video" if self.frame_count == 0 else "video_decode_failed"
            logger.exception("Video input producer failed")
        finally:
            try:
                if capture is not None:
                    capture.release()
            except Exception:
                self.terminal_error = self.terminal_error or (
                    "invalid_video" if self.frame_count == 0 else "video_decode_failed")
                logger.exception("Video input capture release failed")
            try:
                if not self.stop_event.is_set():
                    self._publish(InputComplete(self.frame_count, self.terminal_error))
            finally:
                self.done_event.set()
