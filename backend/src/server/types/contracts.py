"""Data-only contracts shared by model workers, analysis and result delivery."""

from dataclasses import dataclass, field
from typing import Any, Mapping

Box = tuple[float, float, float, float]


def is_secondary_observation(person: Mapping[str, Any]) -> bool:
    """Identify recovered boxes and boxes used only to continue an existing track."""
    return bool(person.get("detection_recovered") or person.get("tracking_continuation"))


@dataclass(frozen=True)
class Detection:
    label: str
    bbox: Box
    confidence: float
    recovered: bool = False


@dataclass(frozen=True)
class AnalysisResult:
    persons: list[dict[str, Any]]
    objects: list[dict[str, Any]]
    alert_level: str
    timestamp: float
    weapon_detected: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    action: dict[str, Any] | None = None
