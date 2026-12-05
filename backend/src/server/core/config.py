"""Load one pipeline configuration snapshot and resolve its asset paths."""

import json
import math
import os
from copy import copy, deepcopy
from dataclasses import dataclass, fields
from functools import cached_property
from pathlib import Path

DEFAULT_CAMERA_RESERVE_MB = 512
PLAYBACK_PACING_MODES = frozenset({"native", "adaptive"})


@dataclass(frozen=True)
class PlaybackSettings:
    segment_seconds: float = 2.0
    ready_segments: int = 2
    prebuffer_segments: int = 2
    pacing: str = "native"
    metadata_limit_mb: int = 256

    @property
    def metadata_limit_bytes(self) -> int:
        return self.metadata_limit_mb * 1024 * 1024

    @classmethod
    def from_config(cls, playback):
        if not isinstance(playback, dict):
            raise ValueError("playback settings must be a mapping")
        settings = cls(**{field.name: playback[field.name] for field in fields(cls) if field.name in playback})
        if not isinstance(settings.pacing, str) or settings.pacing not in PLAYBACK_PACING_MODES:
            raise ValueError("playback.pacing must be native or adaptive")
        seconds = settings.segment_seconds
        if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                or not math.isfinite(seconds) or seconds <= 0):
            raise ValueError("playback.segment_seconds must be finite and positive")
        for name in ("ready_segments", "prebuffer_segments", "metadata_limit_mb"):
            value = getattr(settings, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"playback.{name} must be a positive integer")
        if settings.prebuffer_segments > settings.ready_segments:
            raise ValueError("playback.prebuffer_segments must not exceed ready_segments")
        return settings


DEFAULT_PLAYBACK = PlaybackSettings()


@dataclass(frozen=True)
class Settings:
    root: Path
    max_upload_mb: int = 1024
    input_queue_capacity: int | None = None

    def __post_init__(self):
        object.__setattr__(self, "root", Path(self.root).resolve())
        capacity = (self.pipeline["input"]["queue_capacity"]
                    if self.input_queue_capacity is None else self.input_queue_capacity)
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
            raise ValueError("input.queue_capacity must be a positive integer")
        object.__setattr__(self, "input_queue_capacity", capacity)

    @property
    def pipeline_config(self) -> Path:
        return self.root / "assets" / "backend" / "pipeline.json"

    @cached_property
    def pipeline(self) -> dict:
        """Read once per Settings instance; edits apply to the next instance."""
        try:
            data = json.loads(self.pipeline_config.read_text(encoding="utf-8"))
            return self._validate_pipeline(data)
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"Invalid pipeline configuration {self.pipeline_config}: {exc}") from exc

    @staticmethod
    def _validate_pipeline(data):
        if not isinstance(data, dict) or not isinstance(data.get("input"), dict):
            raise ValueError("input settings are required")
        capacity = data["input"].get("queue_capacity")
        if type(capacity) is not int or capacity < 1:
            raise ValueError("input.queue_capacity must be a positive integer")
        reserve = data["input"].get("camera_reserve_mb", DEFAULT_CAMERA_RESERVE_MB)
        if type(reserve) is not int or reserve < 1:
            raise ValueError("input.camera_reserve_mb must be a positive integer")
        PlaybackSettings.from_config(data.get("playback", {}))
        defaults = data.get("defaults")
        if not isinstance(defaults, dict):
            raise ValueError("defaults settings are required")
        confidence = defaults.get("confidence")
        if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                or not math.isfinite(confidence) or not 0.05 <= confidence <= 0.95):
            raise ValueError("defaults.confidence must be a finite number in 0.05..0.95")
        if not isinstance(defaults.get("device"), str) or not defaults["device"].strip():
            raise ValueError("defaults.device must be a non-empty string")
        if (not isinstance(data.get("capabilities", {}), dict)
                or any(type(value) is not bool for value in data.get("capabilities", {}).values())):
            raise ValueError("capabilities must map names to booleans")
        if (not isinstance(data.get("limitations", []), list)
                or any(not isinstance(value, str) for value in data.get("limitations", []))):
            raise ValueError("limitations must contain strings")
        return data

    def with_pipeline(self, configuration: dict):
        """Validate an isolated manifest without changing disk or a running job."""
        data = self._validate_pipeline(deepcopy(configuration))
        candidate = copy(self)
        candidate.__dict__["pipeline"] = data
        candidate.__dict__.pop("playback", None)
        object.__setattr__(candidate, "input_queue_capacity", data["input"]["queue_capacity"])
        return candidate

    @property
    def runtime_path(self) -> Path:
        return self.root / "assets" / "backend"

    @property
    def camera_reserve_mb(self) -> int:
        return self.pipeline["input"].get("camera_reserve_mb", DEFAULT_CAMERA_RESERVE_MB)

    @cached_property
    def playback(self) -> PlaybackSettings:
        return PlaybackSettings.from_config(self.pipeline.get("playback", {}))

    @property
    def default_confidence(self) -> float:
        return self.pipeline["defaults"]["confidence"]

    @property
    def device(self) -> str:
        return os.environ.get("APP_DEVICE", self.pipeline["defaults"]["device"])
