"""Own one logic processor while borrowing an explicitly connected model."""

import threading
from typing import Generic, TypeVar

WorkerT = TypeVar("WorkerT")


class ModelWorker(Generic[WorkerT]):
    """Bind a processor lazily; the model provider retains model ownership."""

    def __init__(self, factory, *, prepare=None):
        if not callable(factory) or prepare is not None and not callable(prepare):
            raise TypeError("ModelWorker requires a callable factory and optional prepare callback")
        self._factory = factory
        self._prepare = prepare
        self._value: WorkerT | None = None
        self._model = None
        self._failed = False
        self._closed = False
        self._worker_closed = False
        self._lock = threading.RLock()

    @property
    def value(self) -> WorkerT | None:
        """Observe the existing processor, including after close, without constructing it."""
        with self._lock:
            return self._value

    def get(self, model) -> WorkerT:
        with self._lock:
            if self._closed:
                raise RuntimeError("Model worker is closed")
            if self._failed:
                raise RuntimeError("Model worker initialization previously failed")
            if self._value is not None:
                if model is not self._model:
                    raise ValueError("A source model connection cannot change during a job")
                return self._value
            self._failed = True
            self._model = model
            prepare = self._prepare
            worker = self._factory(model)
            if worker is model:
                raise ValueError("ModelWorker factory must return an owned processor, not the borrowed model")
            if worker is None or not callable(getattr(worker, "close", None)):
                raise TypeError("ModelWorker processor must implement close()")
            # Retain partial initialization for rollback before calling package
            # preparation. Invalid values must not mask this error during close.
            self._value = worker
            if self._closed:
                # A callback can re-enter close() under the RLock while its
                # factory is running. Finish ownership without reopening it.
                self.close()
                raise RuntimeError("Model worker is closed")
            if prepare is not None:
                prepare(worker)
            if self._closed:
                raise RuntimeError("Model worker is closed")
            self._failed = False
            return worker

    def close(self):
        with self._lock:
            self._closed = True
            self._model = None
            self._factory = self._prepare = None
            if self._value is not None and not self._worker_closed:
                # Claim cleanup before invoking package code, including when
                # close raises or re-enters this helper.
                self._worker_closed = True
                self._value.close()
