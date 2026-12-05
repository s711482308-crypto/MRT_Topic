"""Data transferred between temporal sampling and the ONNX worker."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ActionRoI:
    track_id: int
    timestamp: float
    bbox: tuple[float, ...]
    transform: tuple[float, float, int, int]


@dataclass(frozen=True)
class ActionClip:
    generation: int
    timestamp: float
    frames: tuple[tuple[float, Any, list[dict], tuple[float, float, int, int]], ...]
    rois: tuple[ActionRoI, ...] | None = None
    edge_padded: bool = False
    recovery_pairs: tuple[tuple[ActionRoI, ActionRoI], ...] = ()
    early_startup: bool = False
    confirmation_pairs: tuple[tuple[ActionRoI, ActionRoI], ...] = ()


@dataclass(frozen=True)
class ActionPrediction:
    reference_timestamp: float
    persons: dict[int, dict]
