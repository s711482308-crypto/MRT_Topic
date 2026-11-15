"""Load one pipeline configuration snapshot and resolve its asset paths."""

import json
import math
import os
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path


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
            if not isinstance(data, dict) or not isinstance(data.get("input"), dict):
                raise ValueError("input settings are required")
            if "queue_capacity" not in data["input"]:
                raise ValueError("input.queue_capacity is required")
            playback = data.get("playback", {})
            if not isinstance(playback, dict):
                raise ValueError("playback settings must be a mapping")
            seconds = playback.get("segment_seconds", 2.0)
            if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                    or not math.isfinite(seconds) or seconds <= 0):
                raise ValueError("playback.segment_seconds must be finite and positive")
            for name, default in (("ready_segments", 2), ("prebuffer_segments", 2), ("metadata_limit_mb", 256)):
                value = playback.get(name, default)
                if type(value) is not int or value < 1:
                    raise ValueError(f"playback.{name} must be a positive integer")
            if playback.get("prebuffer_segments", 2) > playback.get("ready_segments", 2):
                raise ValueError("playback.prebuffer_segments must not exceed ready_segments")
            defaults = data.get("defaults")
            if not isinstance(defaults, dict):
                raise ValueError("defaults settings are required")
            confidence = defaults.get("confidence")
            if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                    or not math.isfinite(confidence) or not 0.05 <= confidence <= 0.95):
                raise ValueError("defaults.confidence must be a finite number in 0.05..0.95")
            if not isinstance(defaults.get("device"), str) or not defaults["device"].strip():
                raise ValueError("defaults.device must be a non-empty string")
            return data
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"Invalid pipeline configuration {self.pipeline_config}: {exc}") from exc

    def resolve_asset_path(self, value: str) -> Path:
        """Component paths are relative to the project and remain under assets."""
        if not isinstance(value, str) or not value:
            raise ValueError("Component asset paths must be non-empty strings")
        relative = Path(value)
        resolved = (self.root / relative).resolve()
        if relative.is_absolute() or not resolved.is_relative_to((self.root / "assets").resolve()):
            raise ValueError(f"Component asset path must be relative and inside assets: {value}")
        return resolved

    @property
    def runtime_path(self) -> Path:
        return self.root / "assets" / "backend"

    @property
    def default_confidence(self) -> float:
        return self.pipeline["defaults"]["confidence"]

    @property
    def device(self) -> str:
        return os.environ.get("APP_DEVICE", self.pipeline["defaults"]["device"])
