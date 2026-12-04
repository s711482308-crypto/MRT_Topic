"""Shared ownership for lazily prepared model-resource nodes."""

from abc import abstractmethod
from typing import TypeVar

from .base import WorkflowNode

ModelT = TypeVar("ModelT")


class ModelProviderNode(WorkflowNode[dict, ModelT]):
    """Own one model; package implementations supply its construction and ports."""

    category = "model"

    def __init__(self, config, context):
        super().__init__(config, context)
        self.model: ModelT | None = None
        self._closed = False

    @abstractmethod
    def create_model(self) -> ModelT:
        """Construct the package's resource without preparing it."""

    def prepare(self):
        if self._closed:
            raise RuntimeError("Model provider is closed")
        if self.model is None:
            # Retain a partially prepared model so graph rollback can close it.
            self.model = self.create_model()
            self.model.prepare()

    def detect(self, inputs: dict) -> ModelT:
        self.prepare()
        return self.model

    def close(self):
        if self._closed:
            return
        self._closed = True
        model, self.model = self.model, None
        if model is not None:
            model.close()
