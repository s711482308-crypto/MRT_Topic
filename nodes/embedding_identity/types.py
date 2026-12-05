"""Memory-only identity state for unit embeddings within one workflow group."""

from dataclasses import dataclass
from typing import Any


@dataclass
class EmbeddingIdentity:
    embedding: Any
    model_signature: str
    origin_source: str
    last_seen: float
    cross_camera: bool = False
    track_mean: Any | None = None
    track_samples: int = 1
    torso_mean: Any | None = None
    torso_samples: int = 0


@dataclass
class LocalIdentity:
    global_id: int
    last_seen: float
    similarity: float | None = None
    proposed_id: int | None = None
    first_seen: float | None = None
    reactivated: bool = False
