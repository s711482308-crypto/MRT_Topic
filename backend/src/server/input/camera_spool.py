"""Capture camera input into ordered temporary chunks independently of analysis."""

from __future__ import annotations

import errno
import json
import logging
import math
import queue
import threading
import time
from fractions import Fraction
from pathlib import Path
from typing import Callable, Iterator
from uuid import uuid4

import av
import cv2

from ..types.stream import (
    CameraChunk,
    FramePacket,
    InputComplete,
    InputOpened,
    InputSegmentComplete,
)
from .camera_store import CameraInputStore
from .capture import open_capture

logger = logging.getLogger(__name__)
ENCODING_TIME_BASE = Fraction(1, 1_000_000)


def _write_error(exc: Exception) -> str:
    if abs(getattr(exc, "errno", 0) or 0) == errno.ENOSPC or getattr(exc, "winerror", None) in {39, 112}:
        return "spool_disk_full"
    return "spool_write_failed"


class _ChunkWriter:
    def __init__(self, directory: Path, first_index: int, origin_ns: int,
                 shape, fps: float | None, codec: str, threads: int):
        stem = f"{first_index:012d}-{uuid4().hex}"
        self.path = directory / f"{stem}.mkv"
        self.timing_path = directory / f"{stem}.timestamps.jsonl"
        self.partial_path = directory / f"{stem}.mkv.part"
        self.partial_timing_path = directory / f"{stem}.timestamps.jsonl.part"
        self.first_index, self.origin_ns = first_index, origin_ns
        self.shape = tuple(shape[:2])
        self.count = 0
        self.failed = False
        self.container = self.timings = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            self.container = av.open(str(self.partial_path), "w", format="matroska")
            self.stream = self.container.add_stream(codec, rate=Fraction(str(fps or 30)))
            self.stream.width, self.stream.height = shape[1], shape[0]
            self.stream.pix_fmt = "bgr0" if codec == "ffv1" else "yuvj420p"
            self.stream.codec_context.time_base = ENCODING_TIME_BASE
            self.stream.codec_context.thread_count = threads
            self.timings = self.partial_timing_path.open("x", encoding="utf-8")
            self.timings.write(json.dumps(dict(version=1, first_index=first_index, clock_origin_ns=origin_ns,
                                                width=shape[1], height=shape[0], fps=fps, codec=codec)) + "\n")
            self.timings.flush()
        except Exception:
            self.preserve()
            raise

    def write(self, frame, capture_ns: int):
        image = av.VideoFrame.from_ndarray(frame, format="bgr24")
        image.pts = (capture_ns - self.origin_ns) // 1000
        image.time_base = ENCODING_TIME_BASE
        for packet in self.stream.encode(image):
            self.container.mux(packet)
        # These are original-input capture times, not inference output. Keep
        # nanoseconds independently of Matroska's coarser presentation clock.
        self.timings.write(f"{capture_ns}\n")
        self.timings.flush()
        self.count += 1

    def finish(self) -> CameraChunk:
        for packet in self.stream.encode():
            self.container.mux(packet)
        self.container.close()
        self.container = None
        self.timings.write(json.dumps(dict(frame_count=self.count)) + "\n")
        self.timings.close()
        self.timings = None
        self.partial_path.replace(self.path)
        self.partial_timing_path.replace(self.timing_path)
        return CameraChunk(self.path, self.timing_path, self.first_index, self.count)

    def preserve(self):
        """Close best-effort and retain all written input, including partial files."""
        for resource in (self.container, self.timings):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    logger.warning("Could not finish temporary camera input", exc_info=True)
        self.container = self.timings = None


class CameraSpoolProducer(threading.Thread):
    """Capture every read frame while a separate caller drains completed chunks.

    stop_capture() flushes the last chunk and lets packets() drain in order.
    cancel() also stops the reader and preserves unconsumed raw input files.
    The analysis iterator marks a chunk only after the caller resumes past its
    last frame. The shared input store retains it until playback also releases
    it; closing an iterator early preserves the unanalyzed original input.
    """

    def __init__(self, target: Path | str | int, source: dict, directory: Path,
                 capture_stop_event: threading.Event, consumer_cancel_event: threading.Event, *,
                 chunk_seconds: float = 2.0, codec: str = "ffv1", codec_threads: int = 2,
                 store: CameraInputStore | None = None,
                 on_opened: Callable[[InputOpened], None] | None = None):
        super().__init__(name="camera-input-spool", daemon=True)
        if not math.isfinite(chunk_seconds) or chunk_seconds <= 0:
            raise ValueError("Camera chunk duration must be finite and positive")
        if codec not in {"ffv1", "mjpeg"} or type(codec_threads) is not int or codec_threads <= 0:
            raise ValueError("Camera input codec must be ffv1 or mjpeg, with positive thread count")
        self.target = target
        self.source = dict(source)
        self.directory = Path(directory).resolve()
        self.store = store if store is not None else CameraInputStore(self.directory)
        if self.store.directory != self.directory:
            raise ValueError("Camera input producer and store must share a directory")
        self.capture_stop_event = capture_stop_event
        self.consumer_cancel_event = consumer_cancel_event
        self.chunk_seconds = chunk_seconds
        self.codec, self.codec_threads = codec, codec_threads
        self.on_opened = on_opened
        self.done_event = threading.Event()
        self.frame_count = 0
        self.decoded_count = 0
        self.terminal_error = None
        self._chunks = queue.Queue()
        self._reader_started = False

    def stop_capture(self):
        self.capture_stop_event.set()

    def cancel(self):
        self.capture_stop_event.set()
        self.consumer_cancel_event.set()

    def _publish_chunk(self, chunk):
        self.store.register(chunk)
        self._chunks.put_nowait(chunk)

    def run(self):
        capture = writer = None
        origin_ns = chunk_started_ns = None
        try:
            if self.capture_stop_event.is_set() or self.consumer_cancel_event.is_set():
                return
            try:
                capture = open_capture(self.target, live=True)
                if not capture.isOpened():
                    self.terminal_error = "camera_unavailable"
                    return
            except Exception:
                self.terminal_error = "camera_unavailable"
                logger.exception("Could not open camera input")
                return
            try:
                reported_fps = float(capture.get(cv2.CAP_PROP_FPS))
                fps = reported_fps if math.isfinite(reported_fps) and reported_fps > 0 else None
            except (AttributeError, TypeError, ValueError):
                fps = None
            max_frames = max(1, math.ceil((fps or 30) * self.chunk_seconds))
            while not self.capture_stop_event.is_set() and not self.consumer_cancel_event.is_set():
                try:
                    ok, frame = capture.read()
                except Exception:
                    self.terminal_error = "camera_read_failed"
                    logger.exception("Camera input read failed")
                    break
                if not ok or frame is None:
                    if not self.capture_stop_event.is_set() and not self.consumer_cancel_event.is_set():
                        self.terminal_error = "camera_read_failed"
                    break
                captured_ns = time.perf_counter_ns()
                if origin_ns is None:
                    origin_ns = captured_ns
                index = self.frame_count
                self.frame_count += 1
                try:
                    if writer is not None and writer.shape != tuple(frame.shape[:2]):
                        self._publish_chunk(writer.finish())
                        writer = None
                    if writer is None:
                        writer = _ChunkWriter(self.directory, index, origin_ns, frame.shape,
                                              fps, self.codec, self.codec_threads)
                        chunk_started_ns = captured_ns
                    writer.write(frame, captured_ns)
                    if writer.count >= max_frames or (captured_ns - chunk_started_ns) / 1e9 >= self.chunk_seconds:
                        self._publish_chunk(writer.finish())
                        writer = None
                except Exception as exc:
                    if writer is not None:
                        writer.failed = True
                    self.terminal_error = _write_error(exc)
                    logger.exception("Camera input spool write failed")
                    break
        except Exception:
            self.terminal_error = self.terminal_error or "camera_read_failed"
            logger.exception("Camera input capture failed")
        finally:
            if writer is not None:
                try:
                    if not writer.failed and writer.count:
                        self._publish_chunk(writer.finish())
                    else:
                        writer.preserve()
                except Exception as exc:
                    self.terminal_error = _write_error(exc)
                    writer.preserve()
                    logger.exception("Camera input chunk finalization failed")
            if capture is not None:
                try:
                    capture.release()
                except Exception:
                    self.terminal_error = self.terminal_error or "camera_read_failed"
                    logger.exception("Camera input release failed")
            self.store.finish_capture()
            self._chunks.put_nowait(InputComplete(self.frame_count, self.terminal_error))
            self.done_event.set()

    def packets(self) -> Iterator[FramePacket | InputSegmentComplete | InputComplete]:
        if self.ident is None:
            raise RuntimeError("Start camera capture before reading its packets")
        if self._reader_started:
            raise RuntimeError("Camera chunks have one ordered analysis reader")
        self._reader_started = True
        opened = False
        expected_index = 0
        last_timestamp = None
        reader = self.store.reader()
        try:
            while not self.consumer_cancel_event.is_set():
                try:
                    chunk = self._chunks.get(timeout=0.1)
                except queue.Empty:
                    continue
                try:
                    if isinstance(chunk, InputComplete):
                        yield chunk
                        return
                    if chunk.first_index != expected_index:
                        raise ValueError("Camera chunks are out of order")
                    for sequence in range(chunk.first_index + 1, chunk.first_index + chunk.frame_count + 1):
                        if self.consumer_cancel_event.is_set():
                            return
                        packet = reader.packet(sequence)
                        if packet is None:
                            raise ValueError("Camera input chunk is unavailable")
                        if not opened:
                            if self.on_opened:
                                self.on_opened(InputOpened(reader.fps, packet.frame.shape[1], packet.frame.shape[0]))
                            opened = True
                        if last_timestamp is not None and packet.timestamp < last_timestamp:
                            raise ValueError("Camera input source time moved backwards")
                        last_timestamp = packet.timestamp
                        self.decoded_count += 1
                        yield packet
                    if self.consumer_cancel_event.is_set():
                        return
                    expected_index += chunk.frame_count
                    self.store.mark_analyzed(chunk)
                    yield InputSegmentComplete(expected_index)
                except Exception:
                    logger.exception("Camera input spool read failed")
                    self.cancel()
                    self.join()
                    self.terminal_error = "spool_read_failed"
                    yield InputComplete(self.frame_count, self.terminal_error)
                    return
                finally:
                    self._chunks.task_done()
        finally:
            reader.close()
