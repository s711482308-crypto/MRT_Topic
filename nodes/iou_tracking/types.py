"""Data-only state retained by a run-local tracker."""

from collections import deque
from dataclasses import dataclass, field

from server.types.contracts import Box
from server.types.workflow import PersonTracks


@dataclass(frozen=True)
class TrackObservation:
    bbox: Box
    last_seen: float


@dataclass(frozen=True)
class GeometricTracks(PersonTracks):
    """Current observations plus the boxes retained for short occlusions."""

    retained: dict[int, TrackObservation] = field(default_factory=dict)


@dataclass
class TrackState:
    bbox: Box
    last_seen: float
    last_regular_seen: float | None = None
    centers: deque[tuple[float, float, float]] = field(default_factory=lambda: deque(maxlen=4))
