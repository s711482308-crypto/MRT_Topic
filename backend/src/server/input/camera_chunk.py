"""Encode one original camera chunk with its nanosecond capture-time index."""

import json
import logging
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

import av

from ..types.stream import CameraChunk

logger = logging.getLogger(__name__)
ENCODING_TIME_BASE = Fraction(1, 1_000_000)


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
        self.last_capture_ns = origin_ns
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
        self.last_capture_ns = capture_ns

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
        return CameraChunk(self.path, self.timing_path, self.first_index, self.count,
                           (self.last_capture_ns - self.origin_ns) / 1e9,
                           self.path.stat().st_size + self.timing_path.stat().st_size)

    def preserve(self):
        """Close best-effort and retain all written input, including partial files."""
        for resource in (self.container, self.timings):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    logger.warning("Could not finish temporary camera input", exc_info=True)
        self.container = self.timings = None
