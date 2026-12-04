"""Source-owned model resources exchanged through explicit workflow ports."""

from abc import ABC, abstractmethod


class DetectionModel(ABC):
    @abstractmethod
    def prepare(self): ...

    @abstractmethod
    def predict(self, frame, *, confidence, labels): ...

    @abstractmethod
    def close(self): ...


class ActionModel(ABC):
    @abstractmethod
    def prepare(self): ...

    @abstractmethod
    def configuration(self): ...

    @abstractmethod
    def status(self): ...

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
