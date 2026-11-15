"""Data-only contracts shared by model workers, analysis and result delivery."""

from dataclasses import dataclass, field
from typing import Any

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Detection:
    label: str
    bbox: Box
    confidence: float


@dataclass(frozen=True)
class AnalysisResult:
    persons: list[dict[str, Any]]
    objects: list[dict[str, Any]]
    alert_level: str
    timestamp: float
    weapon_detected: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    action: dict[str, Any] | None = None
