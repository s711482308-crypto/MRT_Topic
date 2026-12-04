"""Temporal MMAction ONNX inference with an explicit preprocessing contract.

The graph consumes normalized NCTHW images and resized-pixel RoIs. Training
normalization, sampling and activation must be supplied in the model config.
Predictions use the configured reference frame inside a completed clip, then
join back to current people by run-local track ID. ``action_timestamp`` exposes
that temporal delay rather than treating a centered clip as a current frame.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Callable

from server.nodes import FrameAnalysis
from server.types.components import BaseActionRecognizer

from .deployment import finite_number as _finite_number
from .deployment import validate_configuration
from .inference import infer_clip, prepare_frame
from .model import OnnxActionModel
from .types import ActionClip, ActionPrediction


def analyze_actions(analysis: FrameAnalysis, recognizer: BaseActionRecognizer) -> FrameAnalysis:
    persons, status = recognizer.process(analysis.frame.frame, analysis.result.persons, analysis.frame.timestamp)
    return FrameAnalysis(analysis.frame, replace(analysis.result, persons=persons, action=status))


class ActionAnalyzer(BaseActionRecognizer):
    """One instance per run; ``process`` accepts video timestamps in seconds.

    ``process`` accepts every source frame; ``needs_frame`` checks whether its
    temporal window is due for a sample without advancing that window. Sample
    targets stay anchored to the video timeline, so a late source frame cannot
    shift all future targets.
    Large gaps discard the incomplete window. Complete mode waits for each
    scheduled clip; latest mode retains at most one newer pending clip.
    Instances are not thread-safe; callers close them after stopping sampling.
    """

    def __init__(self, model_path: Path | None = None, label_path: Path | None = None, config_path: Path | None = None,
                 *, session_factory: Callable | None = None, executor: Executor | None = None, model=None, options=None):
        self._owns_model = model is None
        self.model = model if model is not None else OnnxActionModel(model_path, label_path, config_path, session_factory)
        self.config, self.labels = self.model.configuration()
        self._executor = executor
        self._owns_executor = executor is None
        self._inflight: tuple[ActionClip, Future] | None = None
        self._pending: ActionClip | None = None
        self._generation = 0
        self._closed = False
        self.frames = deque()
        self.predictions = {}
        self.last_timestamp = None
        self.last_prediction_at = None
        self.prediction_timestamp = None
        self.frame_shape = None
        self._sample_anchor = None
        self._sample_index = 0
        self.state = "unconfigured"
        self.reason = "needs_configuration"
        self.error = None
        self.missing_fields = []
        try:
            policy = options or {}
            inference = self.config.setdefault("inference", {})
            for name, default in (("threshold", .5), ("prediction_interval_seconds", .5), ("result_ttl_seconds", 2.0)):
                inference[name] = policy.get(name, inference.get(name, default))
            execution = self.config.setdefault("execution", {})
            execution["mode"] = policy.get("execution_mode", execution.get("mode", "complete"))
            self.config["violence_label_ids"] = policy.get("violence_label_ids", self.config.get("violence_label_ids", [1]))
            self._validate()
            required = self.config["model_contract"]["clip_frames"]
            self.frames = deque(maxlen=required)
            if not self.config.get("enabled", False):
                self.reason = "disabled"
            elif self.model.status()["state"] in {"unconfigured", "failed"}:
                details = self.model.status()
                self.state, self.reason, self.error = details["state"], details["reason"], details["error"]
            elif not self.config.get("verified", False) or self.missing_fields:
                self.reason = "needs_configuration"
            else:
                self.state, self.reason = "warming_up", "buffering"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.state, self.reason = "failed", "configuration_invalid"
            self.error = str(exc)

    def _validate(self):
        self.missing_fields = validate_configuration(self.config, self.labels)

    def status(self) -> dict:
        return dict(state=self.state, reason=self.reason, labels=dict(self.labels),
                    missing_fields=list(self.missing_fields), error=self.error,
                    buffered_frames=len(self.frames),
                    required_frames=self.config.get("model_contract", {}).get("clip_frames", 16),
                    prediction_timestamp=self.prediction_timestamp,
                    inference_pending=self._inflight is not None,
                    pending_clips=int(self._pending is not None))

    @property
    def next_sample_at(self) -> float | None:
        """Next target on the anchored video timeline, before frame quantization."""
        if self._sample_anchor is None:
            return None
        interval = self.config["preprocessing"]["sample_interval_seconds"]
        return self._sample_anchor + self._sample_index * interval

    def needs_frame(self, timestamp: float) -> bool:
        """Check whether this source frame is due without changing any state."""
        if self._closed or self.state not in {"warming_up", "ready"}:
            return False
        if not _finite_number(timestamp) or timestamp < 0:
            return False
        if self.last_timestamp is not None and timestamp < self.last_timestamp:
            return True
        target = self.next_sample_at
        return target is None or timestamp + 1e-9 >= target

    def _reset_window(self, reason: str) -> None:
        self._generation += 1
        self._pending = None
        self.frames.clear()
        self.predictions.clear()
        self.last_prediction_at = None
        self.prediction_timestamp = None
        self._sample_anchor = None
        self._sample_index = 0
        self.state, self.reason = "warming_up", reason

    def _prepare_frame(self, frame):
        return prepare_frame(frame, self.config["preprocessing"])

    @property
    def session(self):
        return None if self._closed else getattr(self.model, "session", None)

    def prepare(self):
        """Prepare a borrowed model without advancing the source sampling clock."""
        if self._closed or self.state not in {"warming_up", "ready"}:
            return
        try:
            self.model.prepare()
            details = self.model.status()
            if details["state"] == "failed":
                self._fail(RuntimeError(details["error"]))
        except Exception as exc:
            self._fail(exc)

    def _infer(self, clip: ActionClip) -> ActionPrediction:
        return infer_clip(clip, self.config, self.labels, self.model.run)

    def _collect_prediction(self, timestamp: float, *, closing=False, wait=False):
        if self._inflight is None or (not wait and not self._inflight[1].done()):
            return
        clip, future = self._inflight
        if clip.generation != self._generation or (self._closed and not closing):
            self._inflight = None
            return
        try:
            prediction = future.result()
        finally:
            self._inflight = None
        # Completion time is not a new observation. An old result keeps its
        # original source timestamp and cannot revive an expired action.
        ttl = self.config["inference"]["result_ttl_seconds"]
        if timestamp - clip.timestamp <= ttl:
            self.predictions.update(prediction.persons)
            self.prediction_timestamp = prediction.reference_timestamp

    def _dispatch_prediction(self, timestamp: float):
        if self._inflight is not None or self._pending is None or self._closed:
            return
        clip, self._pending = self._pending, None
        ttl = self.config["inference"]["result_ttl_seconds"]
        if clip.generation != self._generation or timestamp - clip.timestamp > ttl:
            return
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mrt-action")
        self._inflight = (clip, self._executor.submit(self._infer, clip))

    def close(self):
        """Drain inference and sampled images, then close only an owned model."""
        self._closed = True
        self._pending = None
        try:
            if self._inflight is not None:
                future = self._inflight[1]
                if future.cancel():
                    self._inflight = None
                else:
                    try:
                        future.result()
                    except Exception:
                        pass
                    try:
                        self._collect_prediction(self.last_timestamp or 0, closing=True)
                    except Exception as exc:
                        self._fail(exc)
            if self._executor is not None and self._owns_executor:
                self._executor.shutdown(wait=True, cancel_futures=True)
        finally:
            self._executor = None
            if self._owns_model:
                self.model.close()
            self.frames.clear()

    def _fail(self, error):
        self.state, self.reason, self.error = "failed", "action_inference_failed", str(error)
        self.predictions.clear()
        self._pending = None

    def process(self, frame, persons: list[dict], timestamp: float) -> tuple[list[dict], dict]:
        """Return copied people with nullable action fields plus module status."""
        people = [dict(person, action_label=None, action_score=None, violence=None,
                       violence_score=None, action_timestamp=None) for person in persons]
        if self._closed or self.state in {"unconfigured", "failed"}:
            return people, self.status()
        try:
            if not _finite_number(timestamp) or timestamp < 0:
                raise ValueError("invalid_video_timestamp")
            shape = frame.shape[:2]
            if ((self.last_timestamp is not None and timestamp < self.last_timestamp)
                    or (self.frame_shape is not None and shape != self.frame_shape)):
                self._reset_window("buffering")
            self.last_timestamp, self.frame_shape = timestamp, shape
            self._collect_prediction(timestamp)
            interval = self.config["preprocessing"]["sample_interval_seconds"]
            if self.needs_frame(timestamp):
                target = self.next_sample_at
                missed_slot = target is not None and timestamp + 1e-9 >= target + interval
                if self.frames and (missed_slot or timestamp - self.frames[-1][0] > interval * 1.5 + 1e-9):
                    # A native source slower than the sampling contract can
                    # cross several targets before one new frame is available.
                    # Restart rather than silently stretching the clip or
                    # duplicating a frame to fill the missing temporal slot.
                    self._reset_window("sampling_gap")
                if self._sample_anchor is None:
                    self._sample_anchor = timestamp
                image, transform = self._prepare_frame(frame)
                image.setflags(write=False)
                samples = [dict(person, bbox=list(person["bbox"])) for person in persons]
                self.frames.append((timestamp, image, samples, transform))
                # Use anchor + index * interval rather than last sample +
                # interval, so source FPS rounding never accumulates drift.
                while self.next_sample_at <= timestamp + 1e-9:
                    self._sample_index += 1
            if len(self.frames) == self.frames.maxlen:
                step = self.config["inference"]["prediction_interval_seconds"]
                if self.last_prediction_at is None or timestamp - self.last_prediction_at + 1e-9 >= step:
                    self.last_prediction_at = timestamp
                    self._pending = ActionClip(self._generation, timestamp, tuple(self.frames))
                self.state, self.reason = "ready", None
            else:
                self.state = "warming_up"
            self._dispatch_prediction(timestamp)
            complete = self.config.get("execution", {}).get("mode", "complete") == "complete"
            self._collect_prediction(timestamp, wait=complete)
            ttl = self.config["inference"]["result_ttl_seconds"]
            self.predictions = {key: value for key, value in self.predictions.items()
                                if timestamp - value["action_updated_at"] <= ttl}
            for person in people:
                cached = self.predictions.get(person["id"])
                if cached:
                    person.update({key: value for key, value in cached.items() if key != "action_updated_at"})
        except Exception as exc:
            self._fail(exc)
        return people, self.status()
