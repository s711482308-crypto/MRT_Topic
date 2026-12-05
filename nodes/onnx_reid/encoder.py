"""Person crop validation and batching, independent of model deployment."""

import math
from collections import Counter

import numpy as np
from server.nodes import PersonFeatures, PersonTracks, is_secondary_observation

from .model import OnnxEmbeddingModel

TORSO_FEATURE_SIGNATURE = ":torso-rgb-v1"


class PersonFeatureEncoder:
    def __init__(self, model, *, batch_size=16, minimum_crop_pixels=64, minimum_crop_width=4, minimum_crop_height=8,
                 torso_features=False):
        for name, value in (("batch_size", batch_size), ("minimum_crop_pixels", minimum_crop_pixels),
                            ("minimum_crop_width", minimum_crop_width), ("minimum_crop_height", minimum_crop_height)):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if type(torso_features) is not bool:
            raise ValueError("torso_features must be a boolean")
        self.model = model
        self.batch_size = batch_size
        self.minimum_crop_pixels = minimum_crop_pixels
        self.minimum_crop_width, self.minimum_crop_height = minimum_crop_width, minimum_crop_height
        self.torso_features = torso_features
        self._closed = False

    def encode_tracks(self, tracks: PersonTracks, *, include_torso: bool = True) -> PersonFeatures:
        crops = self._available_crops(tracks.frame.frame, tracks.persons)
        vectors = self._encode_crops(crops)
        signature = self.model.model_signature
        if self.torso_features:
            signature += TORSO_FEATURE_SIGNATURE
        if not self.torso_features or not include_torso:
            return PersonFeatures(tracks.frame, vectors, signature, state=self.model.status()["state"])

        torso_crops = []
        for identifier, crop in crops:
            if identifier not in vectors:
                continue
            height, width = crop.shape[:2]
            inset = round(width * .05)
            torso = crop[round(height * .10):round(height * .70), inset:width - inset]
            if self._valid_size(torso.shape[1], torso.shape[0]):
                torso_crops.append((identifier, torso))
        torso_vectors = self._encode_crops(torso_crops)
        return PersonFeatures(tracks.frame, vectors, signature,
                              state=self.model.status()["state"], torso_vectors=torso_vectors)

    def _valid_size(self, width, height):
        return (width >= self.minimum_crop_width and height >= self.minimum_crop_height
                and width * height >= self.minimum_crop_pixels)

    def _crop(self, frame, bbox):
        try:
            if len(bbox) != 4 or not all(math.isfinite(float(value)) for value in bbox):
                return None
            left, top, right, bottom = map(float, bbox)
        except (TypeError, ValueError, OverflowError):
            return None
        height, width = frame.shape[:2]
        left, right = max(0, math.floor(left)), min(width, math.ceil(right))
        top, bottom = max(0, math.floor(top)), min(height, math.ceil(bottom))
        if not self._valid_size(right - left, bottom - top):
            return None
        return frame[top:bottom, left:right]

    def _available_crops(self, frame, persons):
        if self._closed:
            raise RuntimeError("Re-ID encoder is closed")
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
            return []
        regular = [person for person in persons if not is_secondary_observation(person)]
        counts = Counter(person.get("id") for person in regular if type(person.get("id")) is int)
        available = []
        for person in regular:
            identifier = person.get("id")
            if type(identifier) is int and counts[identifier] == 1:
                crop = self._crop(frame, person.get("bbox"))
                if crop is not None:
                    available.append((identifier, crop))
        return available

    def _encode_crops(self, available):
        result = {}
        for offset in range(0, len(available), self.batch_size):
            items = available[offset:offset + self.batch_size]
            vectors = self.model.encode_crops([crop for _, crop in items])
            if len(vectors) != len(items):
                raise ValueError("Embedding model returned a different crop batch size")
            result.update((identifier, vector) for (identifier, _), vector in zip(items, vectors) if vector is not None)
        return result

    def encode(self, frame, persons):
        return self._encode_crops(self._available_crops(frame, persons))

    def close(self):
        self._closed = True


class OnnxReIDEncoder(OnnxEmbeddingModel):
    """Standalone compatibility adapter with a single owned model and crop policy."""
    def __init__(self, model_path, config_path, *, batch_size=16, intra_op_threads=2,
                 minimum_crop_pixels=64, minimum_crop_width=4, minimum_crop_height=8, session_factory=None):
        super().__init__(model_path, config_path, intra_op_threads=intra_op_threads, session_factory=session_factory)
        self._policy = PersonFeatureEncoder(self, batch_size=batch_size, minimum_crop_pixels=minimum_crop_pixels,
                                           minimum_crop_width=minimum_crop_width, minimum_crop_height=minimum_crop_height)

    def encode(self, frame, persons):
        return self._policy.encode(frame, persons)

    def close(self):
        self._policy.close()
        super().close()
