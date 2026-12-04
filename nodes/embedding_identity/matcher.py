"""Bounded, group-local candidate association of model-produced unit embeddings."""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

import numpy as np

from .types import EmbeddingIdentity, LocalIdentity


class EmbeddingIdentityMatcher:
    """Associate features without owning images, models or source-local tracking.

    One instance belongs to one workflow group. The feature-space signature must
    identify the embedding model and preprocessing; different signatures never
    share templates or local bindings. Candidates never transfer alert state.
    """

    def __init__(self, minimum_similarity: float = 0.88, ambiguity_margin: float = 0.05,
                 gallery_ttl_seconds: float = 30.0, local_ttl_seconds: float = 2.0,
                 max_identities: int = 256, max_local_tracks: int = 1024,
                 template_weight: float = 0.2):
        for name, value, lower, upper in (
                ("minimum_similarity", minimum_similarity, -1.0, 1.0),
                ("ambiguity_margin", ambiguity_margin, 0.0, 2.0),
                ("template_weight", template_weight, 0.0, 1.0)):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not lower <= value <= upper):
                raise ValueError(f"{name} must be finite in {lower}..{upper}")
        for name, value in (("gallery_ttl_seconds", gallery_ttl_seconds),
                            ("local_ttl_seconds", local_ttl_seconds)):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                raise ValueError(f"{name} must be finite and positive")
        if local_ttl_seconds > gallery_ttl_seconds:
            raise ValueError("local_ttl_seconds must not exceed gallery_ttl_seconds")
        for name, value in (("max_identities", max_identities), ("max_local_tracks", max_local_tracks)):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.minimum_similarity, self.ambiguity_margin = minimum_similarity, ambiguity_margin
        self.gallery_ttl_seconds, self.local_ttl_seconds = gallery_ttl_seconds, local_ttl_seconds
        self.max_identities, self.max_local_tracks = max_identities, max_local_tracks
        self.template_weight = template_weight
        self._lock = threading.RLock()
        self._gallery: dict[int, EmbeddingIdentity] = {}
        self._locals: dict[tuple[str, str, int], LocalIdentity] = {}
        self._next_id = 1
        self._watermark = -math.inf
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gallery.clear()
            self._locals.clear()

    @staticmethod
    def _vector(value):
        try:
            vector = np.asarray(value)
            if vector.ndim != 1 or not vector.size or vector.dtype.kind not in "fi":
                return None
            vector = vector.astype(np.float64, copy=True)
            norm = float(np.linalg.norm(vector))
            if not np.isfinite(vector).all() or not math.isfinite(norm) or abs(norm - 1.0) > 1e-3:
                return None
            return vector / norm
        except (TypeError, ValueError, OverflowError):
            return None

    def _expire(self, timestamp):
        self._watermark = max(self._watermark, timestamp)
        self._gallery = {identifier: identity for identifier, identity in self._gallery.items()
                         if self._watermark - identity.last_seen <= self.gallery_ttl_seconds}
        self._locals = {key: binding for key, binding in self._locals.items()
                        if binding.global_id in self._gallery
                        and self._watermark - binding.last_seen <= self.local_ttl_seconds}

    def _new_identity(self, feature_space, source_id, timestamp, embedding):
        if len(self._gallery) >= self.max_identities:
            occupied = {binding.global_id for binding in self._locals.values()}
            retired = min((identifier for identifier in self._gallery if identifier not in occupied),
                          key=lambda identifier: (self._gallery[identifier].last_seen, identifier), default=None)
            if retired is None:
                return None
            del self._gallery[retired]
        identifier = self._next_id
        self._next_id += 1
        self._gallery[identifier] = EmbeddingIdentity(embedding.copy(), feature_space, source_id, timestamp)
        return identifier

    def _observe(self, identifier, source_id, timestamp, embedding):
        identity = self._gallery[identifier]
        identity.cross_camera |= identity.origin_source != source_id
        if timestamp >= identity.last_seen:
            blended = (1 - self.template_weight) * identity.embedding + self.template_weight * embedding
            norm = float(np.linalg.norm(blended))
            # Signed embeddings can cancel during a local track's appearance
            # change. Retain a valid unit template rather than divide by zero.
            identity.embedding = blended / norm if norm > 1e-12 else embedding.copy()
            identity.last_seen = timestamp

    def match(self, persons: Sequence[dict[str, Any]], embeddings: Mapping[int, Any],
              source_id: str, timestamp: float, feature_space: str) -> list[dict[str, Any]]:
        """Return detached people enriched with group-local identity candidates.

        ``timestamp`` is the original observation time, shared across cameras;
        callers must validate frame provenance before combining these inputs.
        Missing, non-finite, non-unit or dimensionally inconsistent features
        remain unavailable and never create identities.
        """
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("source_id must be a non-empty string")
        if not isinstance(feature_space, str) or not feature_space.strip():
            raise ValueError("feature_space must identify the model and preprocessing")
        if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
                or not math.isfinite(timestamp) or timestamp < 0):
            raise ValueError("Identity timestamp must be finite and non-negative")
        if not isinstance(embeddings, Mapping) or any(not isinstance(person, dict) for person in persons):
            raise ValueError("Expected people dictionaries and local-ID keyed embeddings")
        output = deepcopy(list(persons))
        for person in output:
            person.update(global_id=None, identity_scope="group", identity_status="unavailable",
                          identity_similarity=None, identity_model_signature=feature_space)
        with self._lock:
            if not self._closed:
                self._match(output, embeddings, source_id, timestamp, feature_space)
        return output

    def _match(self, persons, embeddings, source_id, timestamp, feature_space):
        self._expire(timestamp)
        if self._watermark - timestamp > self.gallery_ttl_seconds:
            return
        vectors, seen = {}, set()
        for index, person in enumerate(persons):
            local_id = person.get("id")
            if type(local_id) is not int or local_id < 0 or local_id in seen:
                continue
            seen.add(local_id)
            vector = self._vector(embeddings.get(local_id))
            if vector is not None:
                vectors[index] = vector
        dimensions = {identity.embedding.size for identity in self._gallery.values()
                      if identity.model_signature == feature_space}
        if not dimensions:
            dimensions = {vector.size for vector in vectors.values()}
        if len(dimensions) != 1:
            return
        dimension = next(iter(dimensions))
        pending, reserved = [], set()
        # Local ID order makes fresh allocation and tie handling independent of
        # the order a detector returned its people within the same observation.
        for index in sorted(vectors, key=lambda index: persons[index]["id"]):
            embedding = vectors[index]
            if embedding.size != dimension:
                continue
            key = (feature_space, source_id, persons[index]["id"])
            binding = self._locals.get(key)
            if binding is not None and binding.last_seen - timestamp > self.local_ttl_seconds:
                continue
            if (binding is not None and binding.global_id not in reserved
                    and abs(timestamp - binding.last_seen) <= self.local_ttl_seconds):
                self._observe(binding.global_id, source_id, timestamp, embedding)
                binding.last_seen = max(binding.last_seen, timestamp)
                reserved.add(binding.global_id)
                self._publish(persons[index], binding)
            else:
                pending.append((index, key, embedding))
        occupied = {binding.global_id for key, binding in self._locals.items()
                    if key[:2] == (feature_space, source_id)}
        candidates = {identifier: identity for identifier, identity in self._gallery.items()
                      if identity.model_signature == feature_space and identifier not in occupied | reserved
                      and (identity.origin_source != source_id or identity.cross_camera)
                      and abs(timestamp - identity.last_seen) <= self.gallery_ttl_seconds}
        scores = {index: {identifier: float(np.clip(embedding @ identity.embedding, -1.0, 1.0))
                          for identifier, identity in candidates.items()}
                  for index, _, embedding in pending}
        matches = {}
        for index, row in scores.items():
            ranked = sorted(row.items(), key=lambda item: (-item[1], item[0]))
            if not ranked or ranked[0][1] < self.minimum_similarity:
                continue
            identifier, score = ranked[0]
            second = ranked[1][1] if len(ranked) > 1 else -math.inf
            competing = max((other[identifier] for other_index, other in scores.items()
                             if other_index != index), default=-math.inf)
            # Both the person's alternatives and an identity's competing people
            # must clear the margin. Exact ties remain rejected at margin zero.
            if score - max(second, competing) <= self.ambiguity_margin:
                continue
            matches[index] = identifier, score
        # Commit matches before allocating IDs, so reclamation cannot evict an
        # accepted gallery entry that another person in this frame will claim.
        for index, key, embedding in sorted(pending, key=lambda item: (item[0] not in matches, item[1][2])):
            if key not in self._locals and len(self._locals) >= self.max_local_tracks:
                continue
            identifier, similarity = matches.get(index, (None, None))
            if identifier is None:
                identifier = self._new_identity(feature_space, source_id, timestamp, embedding)
            if identifier is None or identifier in reserved:
                continue
            self._observe(identifier, source_id, timestamp, embedding)
            binding = LocalIdentity(identifier, timestamp, similarity)
            self._locals[key] = binding
            reserved.add(identifier)
            self._publish(persons[index], binding)

    def _publish(self, person, binding):
        identity = self._gallery[binding.global_id]
        person.update(global_id=binding.global_id,
                      identity_status="candidate" if identity.cross_camera else "new",
                      identity_similarity=binding.similarity, identity_model_signature=identity.model_signature)
