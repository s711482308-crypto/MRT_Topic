"""Person crop validation and batching, independent of model deployment."""

import math
from collections import Counter

import numpy as np
from server.nodes import PersonFeatures, PersonTracks

from .model import OnnxEmbeddingModel


class PersonFeatureEncoder:
    def __init__(self, model, *, batch_size=16, minimum_crop_pixels=64, minimum_crop_width=4, minimum_crop_height=8):
        for name, value in (("batch_size", batch_size), ("minimum_crop_pixels", minimum_crop_pixels),
                            ("minimum_crop_width", minimum_crop_width), ("minimum_crop_height", minimum_crop_height)):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.model = model
        self.batch_size = batch_size
        self.minimum_crop_pixels = minimum_crop_pixels
        self.minimum_crop_width, self.minimum_crop_height = minimum_crop_width, minimum_crop_height
        self._closed = False

    def encode_tracks(self, tracks: PersonTracks) -> PersonFeatures:
        vectors = self.encode(tracks.frame.frame, tracks.persons)
        return PersonFeatures(tracks.frame, vectors, self.model.model_signature, state=self.model.status()["state"])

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
        if (right - left < self.minimum_crop_width or bottom - top < self.minimum_crop_height
                or (right - left) * (bottom - top) < self.minimum_crop_pixels):
            return None
        return frame[top:bottom, left:right]

    def encode(self, frame, persons):
        if self._closed:
            raise RuntimeError("Re-ID encoder is closed")
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
            return {}
        counts = Counter(person.get("id") for person in persons if type(person.get("id")) is int)
        available = []
        for person in persons:
            identifier = person.get("id")
            if type(identifier) is int and counts[identifier] == 1:
                crop = self._crop(frame, person.get("bbox"))
                if crop is not None:
                    available.append((identifier, crop))
        result = {}
        for offset in range(0, len(available), self.batch_size):
            items = available[offset:offset + self.batch_size]
            vectors = self.model.encode_crops([crop for _, crop in items])
            if len(vectors) != len(items):
                raise ValueError("Embedding model returned a different crop batch size")
            result.update((identifier, vector) for (identifier, _), vector in zip(items, vectors) if vector is not None)
        return result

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
