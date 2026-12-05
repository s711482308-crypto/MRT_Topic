"""Temporal MMAction ONNX inference with an explicit preprocessing contract.

The graph consumes normalized NCTHW images and resized-pixel RoIs. Training
normalization, sampling and activation must be supplied in the model config.
Predictions join back to visible people by run-local track ID. Each
``action_timestamp`` identifies the observation that supplied its RoI.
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
from .deployment import validate_action_policy
from .inference import (
    early_startup_contact_pairs,
    early_startup_pairs,
    fall_recovery_pairs,
    infer_clip,
    interaction_fall_pairs,
    prepare_frame,
    reappeared_low_partner,
    reference_rois,
)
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
        self._midpoints = deque()
        self._last_midpoint_slot = None
        self._fall_attempts = {}
        self._fall_confirmations = {}
        self._startup_recovery_attempted = False
        self._early_startup_attempted = False
        self._startup_regular_recovery_attempted = False
        self.predictions = {}
        self.last_timestamp = None
        self.last_prediction_at = None
        self._last_bootstrap_at = None
        self._early_prediction_at = None
        self._start_of_source = True
        self._awaiting_rois = False
        self._last_roi_window = None
        self.prediction_timestamp = None
        self.frame_shape = None
        self._sample_anchor = None
        self._sample_index = 0
        self.state = "unconfigured"
        self.reason = "needs_configuration"
        self.error = None
        self.missing_fields = []
        try:
            model_status = self.model.status()
            self.missing_fields = list(model_status.get("missing_fields", ()))
            if model_status["state"] in {"unconfigured", "failed"}:
                self.state, self.reason, self.error = model_status["state"], model_status["reason"], model_status["error"]
                return
            policy = options or {}
            inference = self.config.setdefault("inference", {})
            for name, default in (("threshold", .5), ("prediction_interval_seconds", .5), ("result_ttl_seconds", 2.0)):
                inference[name] = policy.get(name, inference.get(name, default))
            execution = self.config.setdefault("execution", {})
            execution["mode"] = policy.get("execution_mode", execution.get("mode", "complete"))
            self.config["violence_label_ids"] = policy.get("violence_label_ids", self.config.get("violence_label_ids", [1]))
            validate_action_policy(self.config, self.labels)
            required = self.config["model_contract"]["clip_frames"]
            self.frames = deque(maxlen=required)
            self._midpoints = deque(maxlen=required)
            self.state, self.reason = "warming_up", "buffering"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.state, self.reason = "failed", "configuration_invalid"
            self.error = str(exc)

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
        self._midpoints.clear()
        self._last_midpoint_slot = None
        self._fall_attempts.clear()
        self._fall_confirmations.clear()
        self.predictions.clear()
        self.last_prediction_at = None
        self._early_prediction_at = None
        self._start_of_source = False
        self._awaiting_rois = False
        self._last_roi_window = None
        self.prediction_timestamp = None
        self._sample_anchor = None
        self._sample_index = 0
        self.state, self.reason = "warming_up", reason

    def _prepare_frame(self, frame):
        return prepare_frame(frame, self.config["preprocessing"])

    def _sample(self, frame, persons, timestamp):
        image, transform = self._prepare_frame(frame)
        image.setflags(write=False)
        people = [dict(person, bbox=list(person["bbox"])) for person in persons]
        return timestamp, image, people, transform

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

    def _negative_coverage(self, rois, through, *, newer_than=None):
        ttl = self.config["inference"]["result_ttl_seconds"]
        for roi in rois:
            score = self.predictions.get(roi.track_id)
            if (score is None or score["violence"] is not False
                    or through - score["action_updated_at"] > ttl
                    or newer_than is not None and score["action_updated_at"] <= newer_than):
                return False
        return True

    def _can_recheck_interaction(self, frames, reference, rois, visible_ids):
        threshold = self.config["inference"]["threshold"]
        previous = {track_id: self.predictions.get(track_id, {}) for track_id in visible_ids}
        if any(score.get("violence") for score in previous.values()):
            return False
        for roi in rois:
            score = previous[roi.track_id]
            if (roi.timestamp > frames[reference][0]
                    and score.get("action_updated_at", -1) >= self.last_prediction_at
                    and .85 * threshold <= score.get("violence_score", 0) < threshold
                    and reappeared_low_partner(frames, roi)):
                return True
        return False

    def _early_startup_available(self, sample_count):
        prep = self.config["preprocessing"]
        minimum = prep.get("startup_interaction_samples", 0)
        padding_limit = min(prep["roi_frame_index"], self.frames.maxlen // 2)
        return (minimum and minimum <= sample_count < self.frames.maxlen - padding_limit
                and not self._early_startup_attempted and self.config["execution"]["mode"] == "complete"
                and self.config["model_contract"].get("temporal_roi_pool"))

    def _schedule_early_startup(self, samples, timestamp, pairs):
        pairs = tuple(pairs)
        if not pairs:
            return
        missing = self.frames.maxlen - len(samples)
        frames = (self.frames[0],) * missing + tuple(samples)
        self._early_startup_attempted = True
        self._pending = ActionClip(self._generation, timestamp, frames, edge_padded=True,
                                   recovery_pairs=pairs, early_startup=True)

    def _schedule_prediction(self, timestamp, persons, sampled):
        if not self.frames:
            return
        step = self.config["inference"]["prediction_interval_seconds"]
        prep = self.config["preprocessing"]
        reference = prep["roi_frame_index"]
        recover_rois = self.config["model_contract"].get("temporal_roi_pool", False)
        missing = self.frames.maxlen - len(self.frames)
        previous_tick = self.last_prediction_at
        retry = False
        early = False
        advanced_tick = None
        if missing:
            if not (self._start_of_source and prep.get("startup_edge_padding", False) and sampled):
                return
            if missing > min(reference, self.frames.maxlen // 2):
                if self._early_startup_available(len(self.frames)):
                    self._schedule_early_startup(self.frames, timestamp, early_startup_pairs(self.frames))
                return
            full_at = self._sample_anchor + (self.frames.maxlen - 1) * prep["sample_interval_seconds"]
            if (timestamp + step > full_at + 1e-9
                    or self._last_bootstrap_at is not None and timestamp - self._last_bootstrap_at + 1e-9 < step):
                return
        elif previous_tick is None or timestamp - previous_tick + 1e-9 >= step:
            self.last_prediction_at = timestamp
            self._awaiting_rois = recover_rois
            advanced_tick, self._early_prediction_at = self._early_prediction_at, None
        elif self._awaiting_rois and sampled:
            retry = True
        elif (sampled and recover_rois and self._early_prediction_at is None
              and self.config["inference"].get("early_interaction_recheck")
              and self.config["execution"]["mode"] == "complete"):
            early = True
        else:
            return

        frames = (self.frames[0],) * missing + tuple(self.frames)
        rois = None
        if missing or recover_rois:
            visible_ids = {person["id"] for person in persons}
            rois = reference_rois(frames, reference, visible_ids, recover_missing=recover_rois)
            if not rois:
                return
            if early and not self._can_recheck_interaction(frames, reference, rois, visible_ids):
                return
            if (advanced_tick is not None
                    and timestamp - advanced_tick <= self.config["inference"]["result_ttl_seconds"]
                    and all(self.predictions.get(roi.track_id, {}).get("action_updated_at") == advanced_tick
                            for roi in rois)):
                # The same tracks already used this interval's evaluation.
                self._awaiting_rois = any(track_id not in self.predictions for track_id in visible_ids)
                return
            if not missing and self._inflight is None and self._pending is None:
                next_tick = self.last_prediction_at + step
                if retry and self._negative_coverage(rois, next_tick):
                    # Leave the recovery attempt available for a newly eligible ID.
                    return
                if not retry and previous_tick is not None and self._negative_coverage(
                        rois, next_tick, newer_than=max(previous_tick, timestamp - step)):
                    # The preceding interval's retry already scored these RoIs.
                    self._awaiting_rois = False
                    return
        if missing:
            self._last_bootstrap_at = timestamp
        else:
            self._awaiting_rois = False
        if rois is not None:
            # A regular tick can share the same samples and boxes as a retry.
            window = (frames[-1][0], rois)
            if window == self._last_roi_window:
                return
            self._last_roi_window = window
        if early:
            self._early_prediction_at = timestamp
        self._pending = ActionClip(self._generation, timestamp, frames, rois=rois, edge_padded=bool(missing))

    def _startup_recovery_enabled(self):
        prep = self.config["preprocessing"]
        return (self._start_of_source and not self._startup_recovery_attempted and self.state == "warming_up"
                and prep.get("startup_midpoint_recovery") and prep.get("startup_edge_padding")
                and self.config["execution"]["mode"] == "complete"
                and self.config["model_contract"].get("temporal_roi_pool") and bool(self.frames))

    def _schedule_startup_recovery(self, samples, candidate_ids, timestamp):
        prep = self.config["preprocessing"]
        sample_count = len(samples)
        missing = self.frames.maxlen - sample_count
        if (sample_count != len(self.frames) or sample_count < 3
                or missing > min(prep["roi_frame_index"], self.frames.maxlen // 2)):
            return False
        threshold = self.config["inference"]["threshold"]
        returning_ids = {track_id for track_id in candidate_ids
                         if .75 * threshold <= self.predictions.get(track_id, {}).get("violence_score", 0) < threshold}
        pairs = tuple(fall_recovery_pairs(samples, returning_ids))
        if not pairs:
            return False
        frames = (self.frames[0],) * missing + tuple(samples)
        self._pending = ActionClip(self._generation, timestamp, frames, edge_padded=True, recovery_pairs=pairs)
        return True

    def _sample_midpoint(self, frame, persons, timestamp, previous_timestamp, interval):
        midpoint = self.next_sample_at - interval / 2
        if previous_timestamp is None or not previous_timestamp + 1e-9 < midpoint <= timestamp + 1e-9:
            return False
        if (self._last_midpoint_slot != self._sample_index - 1
                or self._midpoints and timestamp - self._midpoints[-1][0] > interval * 1.5 + 1e-9):
            self._midpoints.clear()
        self._last_midpoint_slot = self._sample_index
        self._midpoints.append(self._sample(frame, persons, timestamp))
        return True

    def _consider_startup_midpoint(self, persons, timestamp):
        midpoint_count = len(self._midpoints)
        if midpoint_count >= 5 and midpoint_count == len(self.frames) and self._early_startup_available(midpoint_count):
            self._schedule_early_startup(self._midpoints, timestamp,
                                         early_startup_contact_pairs(self._midpoints))
            if self._pending is not None:
                return
        if len(self.frames) < 2:
            return
        visible = {person["id"] for person in persons}
        previous_ids = {person["id"] for person in self.frames[-2][2]}
        observed_ids = {person["id"] for person in self.frames[-1][2] if not person.get("detection_recovered")}
        if self._schedule_startup_recovery(self._midpoints, (visible & previous_ids) - observed_ids, timestamp):
            self._startup_recovery_attempted = True

    def _consider_recovered_fall(self, samples, recovered, timestamp):
        if len(samples) != self.frames.maxlen or len(samples) < 3:
            return
        candidates = {key for key in recovered if key not in self._fall_attempts
                      and not self.predictions.get(key, {}).get("violence")}
        if not candidates:
            return
        pairs = tuple(interaction_fall_pairs(samples, candidates))
        if pairs:
            self._fall_attempts.update({actor.track_id: timestamp for actor, _ in pairs})
            self._pending = ActionClip(self._generation, timestamp, tuple(samples), recovery_pairs=pairs)
            self._dispatch_prediction(timestamp)
            self._collect_prediction(timestamp, wait=True)

    def _attach_fall_confirmations(self, persons, timestamp):
        """Offer a positive fall's boxes once to the next regular model clip."""
        if not self._fall_attempts:
            return
        visible = {p["id"] for p in persons}
        step = self.config["inference"]["prediction_interval_seconds"]
        self._fall_attempts = {key: at for key, at in self._fall_attempts.items() if timestamp - at <= step}
        self._fall_confirmations = {key: pair for key, pair in self._fall_confirmations.items()
                                    if key in visible and key in self._fall_attempts}
        clip = self._pending
        if clip is None or not self._fall_confirmations:
            return
        recovered = {p["id"] for p in persons if p.get("detection_recovered")}
        # A regular tick can precede the next fresh image on its sampling phase.
        rois, pairs = [], []
        for roi in clip.rois or ():
            pair = self._fall_confirmations.get(roi.track_id)
            if pair is not None:
                if clip.frames[-1][0] <= pair[1].timestamp:
                    continue
                del self._fall_confirmations[roi.track_id]
                if roi.track_id in recovered and pair[0].timestamp >= clip.frames[0][0]:
                    pairs.append(pair)
            rois.append(roi)
        self._pending = replace(clip, rois=tuple(rois), confirmation_pairs=tuple(pairs)) if rois else None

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
        if (timestamp - clip.timestamp <= ttl and not (clip.edge_padded and self.state == "ready")
                and (not clip.recovery_pairs or prediction.persons)):
            if clip.recovery_pairs and not clip.edge_padded:
                self._fall_confirmations.update({actor.track_id: (actor, swept) for actor, swept in clip.recovery_pairs
                                                 if actor.track_id in prediction.persons})
            elif clip.recovery_pairs and not clip.early_startup:
                self._startup_recovery_attempted = True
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
            self._midpoints.clear()
            self._fall_attempts.clear()
            self._fall_confirmations.clear()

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
            previous_timestamp = self.last_timestamp
            self.last_timestamp, self.frame_shape = timestamp, shape
            self._collect_prediction(timestamp)
            interval = self.config["preprocessing"]["sample_interval_seconds"]
            sampled = self.needs_frame(timestamp)
            if sampled:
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
                self.frames.append(self._sample(frame, persons, timestamp))
                # Use anchor + index * interval rather than last sample +
                # interval, so source FPS rounding never accumulates drift.
                while self.next_sample_at <= timestamp + 1e-9:
                    self._sample_index += 1
            if len(self.frames) == self.frames.maxlen:
                if self.state == "warming_up" and (self._last_bootstrap_at is not None
                                                   or self._startup_recovery_attempted or self._early_startup_attempted):
                    self.predictions.clear()
                    self.prediction_timestamp = None
                    if self._pending is not None and self._pending.edge_padded:
                        self._pending = None
                self.state, self.reason = "ready", None
            else:
                self.state = "warming_up"
            self._schedule_prediction(timestamp, persons, sampled)
            complete = self.config["execution"]["mode"] == "complete"
            fall_recheck = (complete and self.config["inference"].get("recovered_fall_recheck")
                            and self.config["model_contract"].get("temporal_roi_pool"))
            startup = self._startup_recovery_enabled() and self._pending is None
            midpoint = (not sampled and (fall_recheck or startup)
                        and self._sample_midpoint(frame, persons, timestamp, previous_timestamp, interval))
            if startup:
                if sampled and not self._startup_regular_recovery_attempted:
                    recovered = {person["id"] for person in persons if person.get("detection_recovered")}
                    if recovered:
                        self._startup_regular_recovery_attempted = self._schedule_startup_recovery(
                            list(self.frames), recovered, timestamp)
                if midpoint:
                    self._consider_startup_midpoint(persons, timestamp)
            if fall_recheck and self.state == "ready":
                self._attach_fall_confirmations(persons, timestamp)
            elif self.state == "ready":
                self._midpoints.clear()
            self._dispatch_prediction(timestamp)
            self._collect_prediction(timestamp, wait=complete)
            if fall_recheck and self.state == "ready" and (sampled or midpoint):
                recovered = {p["id"] for p in persons if p.get("detection_recovered")}
                if recovered:
                    self._consider_recovered_fall(self.frames if sampled else self._midpoints, recovered, timestamp)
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
