"""Run-local data for detection scheduling and optical flow."""

from dataclasses import dataclass
from typing import Any

from server.types.contracts import Box, Detection


@dataclass(frozen=True)
class MotionFrame:
    sequence: int
    epoch: int
    timestamp: float
    source_shape: tuple[int, int]
    gray: Any


@dataclass(frozen=True)
class DetectionJob:
    source: MotionFrame
    frame: Any


@dataclass(frozen=True)
class DetectionCompletion:
    source: MotionFrame
    detections: tuple[Detection, ...]
    milliseconds: float


@dataclass(frozen=True)
class MotionBox:
    label: str
    confidence: float
    bbox: Box
    detected_at: float
    points: Any
    recovered: bool = False
