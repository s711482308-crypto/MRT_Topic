"""Image transforms, ONNX session compatibility and action clip computation."""

from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .types import ActionClip, ActionPrediction


def prepare_frame(frame, prep: dict):
    """Apply the configured image transform and return matching RoI geometry."""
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


def create_session(model_path: Path, execution: dict, factory: Callable | None):
    """Create the CPU session only when the owning analyzer requests it."""
    if factory:
        return factory(str(model_path))
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = execution.get("intra_op_num_threads", 1)
    options.inter_op_num_threads = execution.get("inter_op_num_threads", 1)
    spinning = "1" if execution.get("allow_spinning", False) else "0"
    options.add_session_config_entry("session.intra_op.allow_spinning", spinning)
    options.add_session_config_entry("session.inter_op.allow_spinning", spinning)
    return ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])


def validate_session(session, contract: dict) -> None:
    """Reject incompatible model tensors before exposing an initialized analyzer."""
    inputs = {item.name: item for item in session.get_inputs()}
    image = inputs[contract["input_name"]]
    rois = inputs[contract["roi_input_name"]]
    output = next(item for item in session.get_outputs() if item.name == contract["output_name"])
    if (image.type != "tensor(float)" or len(image.shape) != 5
            or image.shape[1:3] != [3, contract["clip_frames"]]
            or rois.type != "tensor(float)" or len(rois.shape) != 2 or rois.shape[1] != 5
            or len(output.shape) != 2 or output.shape[1] != contract["output_classes"]):
        raise ValueError("action_model_signature_mismatch")


def infer_clip(clip: ActionClip, config: dict, labels: dict[int, str], run_model: Callable) -> ActionPrediction:
    """Join one immutable clip to model scores through a lazily supplied runner."""
    contract, prep = config["model_contract"], config["preprocessing"]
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
    images = np.stack([row[1] for row in clip.frames]).transpose(3, 0, 1, 2)[None]
    logits = np.asarray(run_model([contract["output_name"]], {
        contract["input_name"]: np.ascontiguousarray(images, dtype=np.float32),
        contract["roi_input_name"]: np.asarray(rois, dtype=np.float32),
    })[0], dtype=np.float32)
    if logits.shape != (len(identifiers), contract["output_classes"]) or not np.isfinite(logits).all():
        raise ValueError("invalid_action_model_output")
    inference = config["inference"]
    if inference["activation"] == "sigmoid":
        scores = 1 / (1 + np.exp(-np.clip(logits, -80, 80)))
    else:
        values = np.exp(logits - logits.max(axis=1, keepdims=True))
        scores = values / values.sum(axis=1, keepdims=True)
    predictions = {}
    for index, identifier in enumerate(identifiers):
        violence_id = max(config["violence_label_ids"],
                          key=lambda key: float(scores[index, key]))
        violence_score = float(scores[index, violence_id])
        violent = violence_score >= inference["threshold"]
        # Multilabel heads may score Normal above a triggered Fight. The
        # displayed/event label must still describe the alert we emit.
        selected = violence_id if violent else max(
            labels, key=lambda key: float(scores[index, key]))
        score = float(scores[index, selected])
        predictions[identifier] = dict(
            action_label=labels[selected] if score >= inference["threshold"] else None,
            action_score=score, violence=violent,
            violence_score=violence_score, action_timestamp=reference_time,
            action_updated_at=clip.timestamp,
        )
    return ActionPrediction(reference_time, predictions)
