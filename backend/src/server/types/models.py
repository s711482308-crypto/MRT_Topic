"""Source-owned model resources exchanged through explicit workflow ports."""

from abc import ABC, abstractmethod


class DetectionModel(ABC):
    @abstractmethod
    def prepare(self): ...

    @abstractmethod
    def predict(self, frame, *, confidence, labels): ...

    def predict_batch(self, frames, *, confidence, labels):
        """Return one detection list per input frame, in input order."""
        return [self.predict(frame, confidence=confidence, labels=labels) for frame in frames]

    @abstractmethod
    def close(self): ...


class ActionModel(ABC):
    @abstractmethod
    def prepare(self): ...

    @abstractmethod
    def configuration(self):
        """Return a copy of the deployment configuration and labels."""
        ...

    @abstractmethod
    def status(self):
        """Report readiness, validation errors and missing deployment fields."""
        ...

    @abstractmethod
    def run(self, outputs, feed): ...

    @abstractmethod
    def close(self): ...


class EmbeddingModel(ABC):
    @abstractmethod
    def prepare(self): ...

    @abstractmethod
    def encode_crops(self, crops): ...

    @property
    @abstractmethod
    def model_signature(self): ...

    @abstractmethod
    def status(self): ...

    @abstractmethod
    def close(self): ...
