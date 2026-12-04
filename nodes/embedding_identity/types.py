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


@dataclass
class LocalIdentity:
    global_id: int
    last_seen: float
    similarity: float | None = None
