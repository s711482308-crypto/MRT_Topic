"""Abstract component contracts; implementation and construction live elsewhere."""

from abc import ABC, abstractmethod
from typing import Any, Sequence

from .contracts import AnalysisResult, Box, Detection


class BaseDetector(ABC):
    def prepare(self) -> None:
        """Load or warm up resources before source playback begins."""

    def close(self) -> None:
        """Release owned model workers before a run becomes terminal."""

    def needs_frame(self, timestamp: float) -> bool:
        return False

    def detect_at(self, frame: Any, timestamp: float) -> list[Detection]:
        return self.detect(frame)

    def metrics(self) -> dict[str, float | None]:
        return {}

    @abstractmethod
    def detect(self, frame: Any) -> list[Detection]:
        """Return detections in the input frame's pixel coordinates."""
        ...


class BaseTracker(ABC):
    @abstractmethod
    def update(self, boxes: Sequence[Box], timestamp: float) -> list[int]:
        """Return run-local IDs in the same order as the supplied boxes."""
        ...

    @abstractmethod
    def mark(self, identifier: int, timestamp: float, memory_seconds: float) -> None:
        """Remember a candidate mark on the video timeline."""
        ...

    @abstractmethod
    def is_marked(self, identifier: int, timestamp: float) -> bool:
        """Report whether a run-local mark remains valid."""
        ...


class BaseAssociator(ABC):
    @abstractmethod
    def associate(self, persons: Sequence[dict[str, Any]],
                  objects: Sequence[Detection]) -> list[int | None]:
        """Return candidate person IDs in the supplied objects' order."""
        ...


class BaseAlertPolicy(ABC):
    @abstractmethod
    def evaluate(self, weapon: bool, violence: bool) -> str:
        """Map independently produced signals to the configured alert level."""
        ...


class BaseActionRecognizer(ABC):
    def prepare(self) -> None:
        """Prepare inference resources without advancing the source timeline."""

    def close(self) -> None:
        """Wait for owned inference work and discard pending work."""

    @abstractmethod
    def status(self) -> dict[str, Any]:
        """Return the recognizer's observable readiness or failure state."""
        ...

    @abstractmethod
    def needs_frame(self, timestamp: float) -> bool:
        """Report whether a source frame is due for temporal sampling."""
        ...

    @abstractmethod
    def process(self, frame: Any, persons: list[dict],
                timestamp: float) -> tuple[list[dict], dict]:
        """Return people with action results and the recognizer status."""
        ...


class BaseFrameAnalyzer(ABC):
    def prepare(self) -> None:
        """Prepare configured resources before capture starts."""

    def close(self) -> None:
        """Release owned component workers before the next run."""

    def metrics(self) -> dict[str, float | None]:
        return {}

    def action_status(self) -> dict[str, Any] | None:
        """Read current action readiness, including work drained during close."""
        return None

    @abstractmethod
    def needs_frame(self, timestamp: float) -> bool:
        """Report whether this pipeline requires the native source frame."""
        ...

    @abstractmethod
    def analyze(self, frame: Any, timestamp: float) -> AnalysisResult:
        """Return structured results; treat the shared source frame as read-only."""
        ...
