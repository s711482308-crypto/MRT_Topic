"""Temporal MMAction ONNX inference with an explicit preprocessing contract.

The graph consumes normalized NCTHW images and resized-pixel RoIs. Training
normalization, sampling and activation must be supplied in the model config.
Predictions use the configured reference frame inside a completed clip, then
join back to current people by run-local track ID. ``action_timestamp`` exposes
that temporal delay rather than treating a centered clip as a current frame.
"""

from __future__ import annotations

import json
import math
import re
from collections import deque
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from server.types.components import BaseActionRecognizer

from ..types.actions import ActionClip, ActionPrediction


def load_labels(path: Path) -> dict[int, str]:
    """Read AVA protobuf-text item blocks without a protobuf dependency."""
    labels = {}
    for block in re.findall(r"\bitem\s*\{([^}]*)\}", path.read_text(encoding="utf-8")):
        identifier = re.search(r"\bid\s*:\s*(\d+)", block)
        name = re.search(r'\bname\s*:\s*"([^"\n]+)"', block)
        if not identifier or not name:
            raise ValueError("invalid_action_label_map")
        key = int(identifier.group(1))
        if key <= 0 or key in labels:
            raise ValueError("invalid_action_label_map")
        labels[key] = name.group(1)
    if not labels:
        raise ValueError("invalid_action_label_map")
    return labels


def _finite_number(value, *, positive=False):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and (not positive or value > 0))


class ActionAnalyzer(BaseActionRecognizer):
    """One instance per run; ``process`` accepts video timestamps in seconds.

    ``needs_frame`` lets the caller request detection on each due source frame,
    independently of the ordinary YOLO stride. Sample targets stay anchored to
    the video timeline; a late source frame cannot shift all future targets.
    Large gaps discard the incomplete window. Complete mode waits for each
    scheduled clip; latest mode retains at most one newer pending clip.
    Instances are not thread-safe; callers close them after stopping sampling.
    """

    def __init__(self, model_path: Path, label_path: Path, config_path: Path,
                 *, session_factory: Callable | None = None, executor: Executor | None = None):
        self.model_path = Path(model_path)
        self.labels = {}
        self.config = {}
        self.session = None
        self.session_factory = session_factory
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
            self.labels = load_labels(Path(label_path))
            self.config = json.loads(Path(config_path).read_text(encoding="utf-8"))
            self._validate()
            required = self.config["model_contract"]["clip_frames"]
            self.frames = deque(maxlen=required)
            if not self.config.get("enabled", False):
                self.reason = "disabled"
            elif not self.model_path.is_file():
                self.reason = "model_not_found"
            elif not self.config.get("verified", False) or self.missing_fields:
                self.reason = "needs_configuration"
            else:
                self.state, self.reason = "warming_up", "buffering"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.state, self.reason = "failed", "configuration_invalid"
            self.error = str(exc)

    def _validate(self):
        contract = self.config["model_contract"]
        if type(contract["clip_frames"]) is not int or contract["clip_frames"] < 2:
            raise ValueError("invalid_clip_frames")
        if contract.get("roi_coordinate_space") != "resized_pixels":
            raise ValueError("unsupported_roi_coordinate_space")
        if contract.get("output_kind") != "logits":
            raise ValueError("unsupported_output_kind")
        classes = contract["output_classes"]
        if type(classes) is not int or classes <= max(self.labels):
            raise ValueError("action_label_out_of_range")
        prep = self.config["preprocessing"]
        required = ["color_order", "input_scale", "mean", "std", "resize_mode",
                    "resize_size", "sample_interval_seconds", "roi_frame_index"]
        self.missing_fields = [f"preprocessing.{key}" for key in required
                               if prep.get(key) is None]
        inference = self.config["inference"]
        if inference.get("activation") is None:
            self.missing_fields.append("inference.activation")
        if not self.config.get("verified", False):
            self.missing_fields.append("verified")
        if self.missing_fields:
            return
        if prep["color_order"] not in {"RGB", "BGR"}:
            raise ValueError("invalid_color_order")
        if not _finite_number(prep["input_scale"], positive=True):
            raise ValueError("invalid_input_scale")
        for key in ("mean", "std"):
            values = prep[key]
            if not isinstance(values, list) or len(values) != 3 or not all(
                    _finite_number(x, positive=key == "std") for x in values):
                raise ValueError(f"invalid_{key}")
        if prep["resize_mode"] == "short_side":
            if type(prep["resize_size"]) is not int or prep["resize_size"] <= 0:
                raise ValueError("invalid_resize_size")
        elif prep["resize_mode"] == "stretch":
            self._check_size(prep["resize_size"])
        else:
            raise ValueError("invalid_resize_mode")
        if prep.get("center_crop_size") is not None:
            self._check_size(prep["center_crop_size"])
        if not _finite_number(prep["sample_interval_seconds"], positive=True):
            raise ValueError("invalid_sample_interval")
        if (type(prep["roi_frame_index"]) is not int
                or not 0 <= prep["roi_frame_index"] < contract["clip_frames"]):
            raise ValueError("invalid_roi_frame_index")
        if inference["activation"] not in {"sigmoid", "softmax"}:
            raise ValueError("invalid_output_activation")
        if not _finite_number(inference["threshold"]) or not 0 < inference["threshold"] < 1:
            raise ValueError("invalid_action_threshold")
        for key in ("prediction_interval_seconds", "result_ttl_seconds"):
            if not _finite_number(inference[key], positive=True):
                raise ValueError(f"invalid_{key}")
        execution = self.config.get("execution", {})
        if not isinstance(execution, dict):
            raise ValueError("invalid_execution_options")
        if execution.get("mode", "complete") not in {"complete", "latest"}:
            raise ValueError("invalid_execution_mode")
        for key in ("intra_op_num_threads", "inter_op_num_threads"):
            value = execution.get(key, 1)
            if type(value) is not int or value <= 0:
                raise ValueError(f"invalid_{key}")
        if type(execution.get("allow_spinning", False)) is not bool:
            raise ValueError("invalid_allow_spinning")
        violence_ids = self.config["violence_label_ids"]
        if not isinstance(violence_ids, list) or not violence_ids or any(
                type(key) is not int or key not in self.labels for key in violence_ids):
            raise ValueError("invalid_violence_label_ids")

    @staticmethod
    def _check_size(value):
        if (not isinstance(value, list) or len(value) != 2
                or not all(type(x) is int and x > 0 for x in value)):
            raise ValueError("invalid_spatial_size")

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
        prep = self.config["preprocessing"]
        height, width = frame.shape[:2]
        if prep["resize_mode"] == "short_side":
            ratio = prep["resize_size"] / min(width, height)
            new_width, new_height = round(width * ratio), round(height * ratio)
        else:
            new_width, new_height = prep["resize_size"]
        image = cv2.resize(frame, (new_width, new_height), interpolation=cv2.INTER_LINEAR)
        left = top = 0
        crop = prep.get("center_crop_size")
        if crop:
            crop_width, crop_height = crop
            if crop_width > new_width or crop_height > new_height:
                raise ValueError("crop_exceeds_resized_frame")
            left, top = (new_width - crop_width) // 2, (new_height - crop_height) // 2
            image = image[top:top + crop_height, left:left + crop_width]
        if prep["color_order"] == "RGB":
            image = image[:, :, ::-1]
        image = image.astype(np.float32) * prep["input_scale"]
        image = (image - np.asarray(prep["mean"], dtype=np.float32)) / np.asarray(prep["std"], dtype=np.float32)
        return image, (new_width / width, new_height / height, left, top)

    def _ensure_session(self):
        if self.session is None:
            if self.session_factory:
                self.session = self.session_factory(str(self.model_path))
            else:
                import onnxruntime as ort
                options = ort.SessionOptions()
                execution = self.config.get("execution", {})
                options.intra_op_num_threads = execution.get("intra_op_num_threads", 1)
                options.inter_op_num_threads = execution.get("inter_op_num_threads", 1)
                spinning = "1" if execution.get("allow_spinning", False) else "0"
                options.add_session_config_entry("session.intra_op.allow_spinning", spinning)
                options.add_session_config_entry("session.inter_op.allow_spinning", spinning)
                self.session = ort.InferenceSession(str(self.model_path), options,
                                                   providers=["CPUExecutionProvider"])
            contract = self.config["model_contract"]
            inputs = {x.name: x for x in self.session.get_inputs()}
            image = inputs[contract["input_name"]]
            rois = inputs[contract["roi_input_name"]]
            output = next(x for x in self.session.get_outputs() if x.name == contract["output_name"])
            if (image.type != "tensor(float)" or len(image.shape) != 5
                    or image.shape[1:3] != [3, contract["clip_frames"]]
                    or rois.type != "tensor(float)" or len(rois.shape) != 2 or rois.shape[1] != 5
                    or len(output.shape) != 2 or output.shape[1] != contract["output_classes"]):
                raise ValueError("action_model_signature_mismatch")

    def prepare(self):
        """Load the session before playback without advancing the sample timeline."""
        if self._closed or self.state not in {"warming_up", "ready"}:
            return
        try:
            self._ensure_session()
        except Exception as exc:
            self._fail(exc)

    def _infer(self, clip: ActionClip) -> ActionPrediction:
        contract, prep = self.config["model_contract"], self.config["preprocessing"]
        reference_time, image, people, transform = clip.frames[prep["roi_frame_index"]]
        height, width = image.shape[:2]
        patch = contract.get("spatial_patch_size")
        tokens = contract.get("spatial_tokens")
        if patch and tokens and (height // patch) * (width // patch) != tokens:
            raise ValueError("action_spatial_tokens_mismatch")
        sx, sy, left, top = transform
        rois, identifiers = [], []
        for person in people:
            box = np.asarray(person["bbox"], dtype=np.float32)
            box = box * np.array([sx, sy, sx, sy], dtype=np.float32)
            box -= np.array([left, top, left, top], dtype=np.float32)
            box[0::2] = np.clip(box[0::2], 0, width)
            box[1::2] = np.clip(box[1::2], 0, height)
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            identifiers.append(person["id"])
            rois.append([0, *box.tolist()])
        if not rois:
            return ActionPrediction(reference_time, {})
        self._ensure_session()
        images = np.stack([row[1] for row in clip.frames]).transpose(3, 0, 1, 2)[None]
        logits = np.asarray(self.session.run([contract["output_name"]], {
            contract["input_name"]: np.ascontiguousarray(images, dtype=np.float32),
            contract["roi_input_name"]: np.asarray(rois, dtype=np.float32),
        })[0], dtype=np.float32)
        if logits.shape != (len(identifiers), contract["output_classes"]) or not np.isfinite(logits).all():
            raise ValueError("invalid_action_model_output")
        inference = self.config["inference"]
        if inference["activation"] == "sigmoid":
            scores = 1 / (1 + np.exp(-np.clip(logits, -80, 80)))
        else:
            values = np.exp(logits - logits.max(axis=1, keepdims=True))
            scores = values / values.sum(axis=1, keepdims=True)
        predictions = {}
        for index, identifier in enumerate(identifiers):
            violence_id = max(self.config["violence_label_ids"],
                              key=lambda key: float(scores[index, key]))
            violence_score = float(scores[index, violence_id])
            violent = violence_score >= inference["threshold"]
            # Multilabel heads may score Normal above a triggered Fight. The
            # displayed/event label must still describe the alert we emit.
            selected = violence_id if violent else max(
                self.labels, key=lambda key: float(scores[index, key]))
            score = float(scores[index, selected])
            predictions[identifier] = dict(
                action_label=self.labels[selected] if score >= inference["threshold"] else None,
                action_score=score, violence=violent,
                violence_score=violence_score, action_timestamp=reference_time,
                action_updated_at=clip.timestamp,
            )
        return ActionPrediction(reference_time, predictions)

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
        """Discard queued clips and drain the owned inference at its source age."""
        self._closed = True
        self._pending = None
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
        self._executor = None
        self.session = None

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
