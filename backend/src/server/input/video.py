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
from ..utils.video import fit_frame
from .capture import open_capture

logger = logging.getLogger(__name__)


class FileFrameReader:
    """Read original file frames by one-based sequence, without inference."""

    def __init__(self, path: Path):
        self._capture = open_capture(path, live=False)
        self._sequence = 0
        if not self._capture.isOpened():
            self.close()
            raise RunError("video_decode_failed", 422)

    def read(self, sequence: int):
        if type(sequence) is not int or sequence <= 0:
            raise ValueError("File frame sequence must be a positive integer")
        if self._capture is None:
            return None
        if sequence != self._sequence + 1 and not self._capture.set(cv2.CAP_PROP_POS_FRAMES, sequence - 1):
            raise RunError("video_decode_failed", 422)
        ok, frame = self._capture.read()
        if not ok or frame is None:
            return None
        self._sequence = sequence
        return fit_frame(frame)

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
            return "video_decode_failed"
        return None

    def run(self):
        capture = None
        try:
            if self.stop_event.is_set():
                return
            fps = float(self.source["fps"])
            expected = int(self.source.get("total_frames") or 0)
            if not math.isfinite(fps) or fps <= 0 or expected < 0:
                raise ValueError("invalid_video_metadata")
            capture = open_capture(self.path, live=False)
            if not capture.isOpened():
                self.terminal_error = "invalid_video"
            else:
                while not self.stop_event.is_set():
                    ok, frame = capture.read()
                    if not ok or frame is None:
                        self.terminal_error = self._eof_error(expected)
                        break
                    frame = fit_frame(frame)
                    index = self.frame_count
                    packet = FramePacket(index=index, timestamp=index / fps, frame=frame)
                    if index == 0 and self.on_opened:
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
