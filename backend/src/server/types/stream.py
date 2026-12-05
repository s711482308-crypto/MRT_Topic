"""Data-only packets exchanged by the input producer and model consumer."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FramePacket:
    index: int
    timestamp: float
    frame: Any
    capture_timestamp: float | None = None


@dataclass(frozen=True)
class InputOpened:
    fps: float | None
    width: int
    height: int


@dataclass(frozen=True)
class InputComplete:
    frame_count: int
    error_code: str | None = None


@dataclass(frozen=True)
class InputSegmentComplete:
    frame_count: int


@dataclass(frozen=True)
class CameraChunk:
    path: Path
    timing_path: Path
    first_index: int
    frame_count: int
    end_seconds: float
    size_bytes: int


@dataclass
class CameraChunkState:
    chunk: CameraChunk
    analyzed: bool = False
    leases: int = 0
