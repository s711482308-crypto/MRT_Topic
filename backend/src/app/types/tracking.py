"""Data-only state retained by a run-local tracker."""

from dataclasses import dataclass

from server.types.contracts import Box


@dataclass
class TrackState:
    bbox: Box
    last_seen: float
    marked_until: float = -1.0
