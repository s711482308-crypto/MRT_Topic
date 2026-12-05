"""Bounded, group-local candidate association of model-produced unit embeddings."""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

import numpy as np
from server.nodes import is_secondary_observation

from .types import EmbeddingIdentity, LocalIdentity

TRACK_TEMPLATE_SAMPLES = 48


class EmbeddingIdentityMatcher:
    """Associate features without owning images, models or source-local tracking.

    One instance belongs to one workflow group. The feature-space signature must
    identify the embedding model and preprocessing; different signatures never
    share templates or local bindings. Candidates never transfer alert state.
    """

    def __init__(self, minimum_similarity: float = 0.88, ambiguity_margin: float = 0.05,
                 gallery_ttl_seconds: float = 30.0, local_ttl_seconds: float = 2.0,
                 max_identities: int = 256, max_local_tracks: int = 1024,
                 template_weight: float = 0.2, *, reactivate_same_source: bool = False, source_progress=None):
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
        self.reactivate_same_source = reactivate_same_source
        self._source_progress = source_progress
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

    def _expire(self, source_id, timestamp):
        if self._source_progress is None:
            # Standalone callers have no group membership or EOF notifications.
            self._watermark = max(self._watermark, timestamp)
            source_time = gallery_time = self._watermark
            times = None
        else:
            times = self._source_progress.observe(source_id, timestamp)
            source_time = times[source_id]
            gallery_time = min(times.values())
        self._gallery = {identifier: identity for identifier, identity in self._gallery.items()
                         if gallery_time - identity.last_seen <= self.gallery_ttl_seconds}
        self._locals = {key: binding for key, binding in self._locals.items()
                        if binding.global_id in self._gallery
                        and (source_time if times is None else times.get(key[1], math.inf))
                        - binding.last_seen <= self.local_ttl_seconds}
        return source_time

    def _new_identity(self, feature_space, source_id, timestamp, embedding, torso):
        if len(self._gallery) >= self.max_identities:
            occupied = {binding.global_id for binding in self._locals.values()}
            retired = min((identifier for identifier in self._gallery if identifier not in occupied),
                          key=lambda identifier: (self._gallery[identifier].last_seen, identifier), default=None)
            if retired is None:
                return None
            del self._gallery[retired]
        identifier = self._next_id
        self._next_id += 1
        self._gallery[identifier] = EmbeddingIdentity(embedding.copy(), feature_space, source_id, timestamp,
                                                     track_mean=embedding.copy(),
                                                     torso_mean=torso.copy() if torso is not None else None,
                                                     torso_samples=int(torso is not None))
        return identifier

    @staticmethod
    def _unit_or(vector, fallback):
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm > 1e-12 else fallback

    @staticmethod
    def _similarity(first, second):
        return max(-1., min(1., float(first @ second)))

    def _observe(self, identifier, source_id, timestamp, embedding, torso):
        identity = self._gallery[identifier]
        if identity.origin_source != source_id:
            identity.cross_camera = True
            identity.track_mean = None
            identity.torso_mean = None
            identity.torso_samples = 0
        if identity.track_mean is not None and timestamp > identity.last_seen:
            # Accumulate a source-local appearance before comparing across
            # views. Cap the effective history so long tracks still adapt.
            identity.track_samples = min(identity.track_samples + 1, TRACK_TEMPLATE_SAMPLES)
            identity.track_mean += (embedding - identity.track_mean) / identity.track_samples
            if torso is not None:
                identity.torso_samples = min(identity.torso_samples + 1, TRACK_TEMPLATE_SAMPLES)
                if identity.torso_mean is None:
                    identity.torso_mean = torso.copy()
                else:
                    identity.torso_mean += (torso - identity.torso_mean) / identity.torso_samples
        if timestamp >= identity.last_seen:
            blended = (1 - self.template_weight) * identity.embedding + self.template_weight * embedding
            # Signed embeddings can cancel during a local track's appearance
            # change. Retain a valid unit template rather than divide by zero.
            identity.embedding = self._unit_or(blended, embedding)
            identity.last_seen = timestamp

    def match(self, persons: Sequence[dict[str, Any]], embeddings: Mapping[int, Any],
              source_id: str, timestamp: float, feature_space: str, *,
              torso_embeddings: Mapping[int, Any] | None = None) -> list[dict[str, Any]]:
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
        if torso_embeddings is not None and not isinstance(torso_embeddings, Mapping):
            raise ValueError("Expected local-ID keyed torso embeddings")
        output = deepcopy(list(persons))
        regular, continued = [], []
        for person in output:
            person.update(global_id=None, identity_scope="group", identity_status="unavailable",
                          identity_similarity=None, identity_model_signature=feature_space)
            if is_secondary_observation(person):
                continued.append(person)
            else:
                regular.append(person)
        with self._lock:
            if not self._closed:
                self._match(regular, embeddings, torso_embeddings or {}, source_id, timestamp, feature_space)
                reserved = {person["global_id"] for person in regular if person["global_id"] is not None}
                self._publish_continued(continued, reserved, source_id, timestamp, feature_space)
        return output

    def _publish_continued(self, persons, reserved, source_id, timestamp, feature_space):
        for person in persons:
            local_id = person.get("id")
            if type(local_id) is not int:
                continue
            binding = self._locals.get((feature_space, source_id, local_id))
            if (binding is not None and binding.global_id not in reserved
                    and 0 <= timestamp - binding.last_seen <= self.local_ttl_seconds):
                self._publish(person, binding)
                reserved.add(binding.global_id)

    def _match(self, persons, embeddings, torso_embeddings, source_id, timestamp, feature_space):
        if self._expire(source_id, timestamp) - timestamp > self.gallery_ttl_seconds:
            return
        vectors, torso_vectors, seen = {}, {}, set()
        for index, person in enumerate(persons):
            local_id = person.get("id")
            if type(local_id) is not int or local_id < 0 or local_id in seen:
                continue
            seen.add(local_id)
            vector = self._vector(embeddings.get(local_id))
            if vector is not None:
                vectors[index] = vector
                if local_id in torso_embeddings:
                    torso = self._vector(torso_embeddings[local_id])
                    if torso is not None and torso.shape == vector.shape:
                        torso_vectors[index] = torso
        dimensions = {identity.embedding.size for identity in self._gallery.values()
                      if identity.model_signature == feature_space}
        if not dimensions:
            dimensions = {vector.size for vector in vectors.values()}
        if len(dimensions) != 1:
            return
        dimension = next(iter(dimensions))
        vectors = {index: vector for index, vector in vectors.items() if vector.size == dimension}
        pending, retrying, reserved = [], {}, set()
        # Local ID order makes fresh allocation and tie handling independent of
        # the order a detector returned its people within the same observation.
        for index in sorted(vectors, key=lambda index: persons[index]["id"]):
            embedding = vectors[index]
            key = (feature_space, source_id, persons[index]["id"])
            binding = self._locals.get(key)
            if binding is not None and binding.last_seen - timestamp > self.local_ttl_seconds:
                continue
            if (binding is not None and binding.global_id not in reserved
                    and abs(timestamp - binding.last_seen) <= self.local_ttl_seconds):
                newer = timestamp > binding.last_seen
                self._observe(binding.global_id, source_id, timestamp, embedding, torso_vectors.get(index))
                binding.last_seen = max(binding.last_seen, timestamp)
                reserved.add(binding.global_id)
                if not newer or binding.reactivated or self._gallery[binding.global_id].cross_camera:
                    self._publish(persons[index], binding)
                    continue
                retrying[index] = binding
            pending.append((index, key, embedding))
        if not pending:
            return
        matches = self._cross_camera_matches(pending, retrying, reserved, source_id, timestamp, feature_space,
                                             torso_vectors, vectors)
        # Commit matches before allocating IDs, so reclamation cannot evict an
        # accepted gallery entry that another person in this frame will claim.
        for index, key, embedding in sorted(pending, key=lambda item: (item[0] not in matches, item[1][2])):
            if key not in self._locals and len(self._locals) >= self.max_local_tracks:
                continue
            identifier, similarity = matches.get(index, (None, None))
            previous = retrying.get(index)
            if previous is not None and (identifier is None or previous.proposed_id != identifier):
                previous.proposed_id = identifier
                self._publish(persons[index], previous)
                continue
            torso = torso_vectors.get(index)
            reactivated = (identifier is not None and self.reactivate_same_source
                           and self._gallery[identifier].origin_source == source_id
                           and not self._gallery[identifier].cross_camera)
            if identifier is None:
                identifier = self._new_identity(feature_space, source_id, timestamp, embedding, torso)
            if identifier is None or identifier in reserved:
                continue
            self._observe(identifier, source_id, timestamp, embedding, torso)
            binding = LocalIdentity(identifier, timestamp, similarity,
                                    first_seen=previous.first_seen if previous is not None else timestamp,
                                    reactivated=reactivated)
            self._locals[key] = binding
            if previous is not None and all(other.global_id != previous.global_id for other in self._locals.values()):
                del self._gallery[previous.global_id]
            reserved.add(identifier)
            self._publish(persons[index], binding)

    def _cross_camera_matches(self, pending, retrying, reserved, source_id, timestamp, feature_space, torso_vectors,
                              vectors):
        occupied = reserved | {binding.global_id for key, binding in self._locals.items()
                               if key[:2] == (feature_space, source_id)}
        candidates = {identifier: identity for identifier, identity in self._gallery.items()
                      if identity.model_signature == feature_space and identifier not in occupied
                      and (identity.origin_source != source_id or identity.cross_camera or self.reactivate_same_source)
                      and abs(timestamp - identity.last_seen) <= self.gallery_ttl_seconds}
        dormant = {identifier for identifier, identity in candidates.items()
                   if identity.origin_source == source_id and not identity.cross_camera}
        references = {identifier: identity.embedding for identifier, identity in candidates.items()}
        pooled = {}
        eligible_for_retry = set()
        if retrying:
            # Fresh tracks still count as competing explanations while their
            # source has too few observations to accept a reassignment.
            pooled.update(references)
            for identifier, identity in candidates.items():
                if identity.cross_camera:
                    eligible_for_retry.add(identifier)
                elif identity.track_samples >= 2:
                    pooled[identifier] = self._unit_or(identity.track_mean, identity.embedding)
                    eligible_for_retry.add(identifier)
        observations = {}
        for index, _, embedding in pending:
            if index in retrying:
                identity = self._gallery[retrying[index].global_id]
                embedding = self._unit_or(identity.track_mean, embedding)
            observations[index] = embedding
        matches, corroborate = {}, {}
        competition = {**vectors, **observations} if dormant else observations
        for index in observations:
            bank = pooled if index in retrying else references
            winner = self._winner(index, bank, competition)
            if winner is None:
                continue
            identifier, score = winner
            if identifier in dormant:
                prior = retrying.get(index)
                if (prior is not None and prior.first_seen is not None
                        and candidates[identifier].last_seen < prior.first_seen
                        and identifier in eligible_for_retry and score >= self.minimum_similarity):
                    matches[index] = winner
                continue
            if index in retrying and identifier not in eligible_for_retry:
                continue
            if score >= self.minimum_similarity:
                matches[index] = winner
            elif (index in retrying and index in torso_vectors
                  and score > 0 and score >= self.minimum_similarity - self.ambiguity_margin):
                corroborate[index] = identifier
        if corroborate:
            matches.update(self._torso_matches(candidates, retrying, observations, torso_vectors, corroborate,
                                               {identifier for identifier, _ in matches.values()}))
        return matches

    def _winner(self, index, bank, observations, *, margin=None):
        embedding = observations[index]
        ranked = sorted(((identifier, self._similarity(embedding, template)) for identifier, template in bank.items()),
                        key=lambda item: (-item[1], item[0]))
        if not ranked:
            return None
        identifier, score = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -math.inf
        competing = max((self._similarity(other, bank[identifier]) for other_index, other in observations.items()
                         if other_index != index), default=-math.inf)
        # Compare both ambiguity margins against the winning reference view.
        margin = self.ambiguity_margin if margin is None else margin
        return (identifier, score) if score - max(second, competing) > margin else None

    def _torso_matches(self, candidates, retrying, observations, torso_vectors, corroborate, primary_targets):
        bank = {}
        for identifier, identity in candidates.items():
            if identity.torso_mean is not None:
                template = self._unit_or(identity.torso_mean, None)
                if template is not None:
                    bank[identifier] = template
        people = {index: vector for index, vector in torso_vectors.items() if index in observations}
        for index, binding in retrying.items():
            identity = self._gallery[binding.global_id]
            if identity.torso_mean is not None:
                # Retained evidence can still veto a rival when this frame's
                # torso crop is unavailable. A new proposal needs a live crop.
                template = self._unit_or(identity.torso_mean, people.get(index))
                if template is not None:
                    people[index] = template
        result = {}
        # Require clearer torso separation when the full body falls short.
        torso_margin = self.ambiguity_margin * 1.3
        for index, identifier in corroborate.items():
            local = self._gallery[retrying[index].global_id]
            target = candidates[identifier]
            if (identifier in primary_targets or local.torso_samples < 2 or target.torso_mean is None
                    or target.torso_samples < 2):
                continue
            winner = self._winner(index, bank, people, margin=torso_margin)
            if winner is not None and winner[0] == identifier and winner[1] >= self.minimum_similarity:
                result[index] = winner
        return result

    def _publish(self, person, binding):
        identity = self._gallery[binding.global_id]
        person.update(global_id=binding.global_id,
                      identity_status="candidate" if identity.cross_camera else "new",
                      identity_similarity=binding.similarity, identity_model_signature=identity.model_signature)
