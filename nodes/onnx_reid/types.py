"""Validated deployment contract for a person Re-ID embedding model."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ReIDContract:
    input_name: str
    output_name: str
    height: int
    width: int
    dimensions: int
    mean: tuple[float, float, float]
    std: tuple[float, float, float]
    sha256: str
