"""Label maps and deployment validation for the temporal action model."""

import math
import re
from pathlib import Path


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


def finite_number(value, *, positive=False):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and (not positive or value > 0))


def check_size(value):
    if (not isinstance(value, list) or len(value) != 2
            or not all(type(x) is int and x > 0 for x in value)):
        raise ValueError("invalid_spatial_size")


def validate_model_configuration(config: dict, labels: dict[int, str]) -> list[str]:
    """Validate deployment options without loading a model or advancing state."""
    contract = config["model_contract"]
    if type(contract["clip_frames"]) is not int or contract["clip_frames"] < 2:
        raise ValueError("invalid_clip_frames")
    if contract.get("roi_coordinate_space") != "resized_pixels":
        raise ValueError("unsupported_roi_coordinate_space")
    if contract.get("output_kind") != "logits":
        raise ValueError("unsupported_output_kind")
    if type(contract.get("temporal_roi_pool", False)) is not bool:
        raise ValueError("invalid_temporal_roi_pool")
    classes = contract["output_classes"]
    if type(classes) is not int or classes <= max(labels):
        raise ValueError("action_label_out_of_range")
    prep = config["preprocessing"]
    required = ["color_order", "input_scale", "mean", "std", "resize_mode",
                "resize_size", "sample_interval_seconds", "roi_frame_index"]
    missing_fields = [f"preprocessing.{key}" for key in required
                      if prep.get(key) is None]
    inference = config["inference"]
    if inference.get("activation") is None:
        missing_fields.append("inference.activation")
    if not config.get("verified", False):
        missing_fields.append("verified")
    if missing_fields:
        return missing_fields
    if prep["color_order"] not in {"RGB", "BGR"}:
        raise ValueError("invalid_color_order")
    if not finite_number(prep["input_scale"], positive=True):
        raise ValueError("invalid_input_scale")
    for key in ("mean", "std"):
        values = prep[key]
        if not isinstance(values, list) or len(values) != 3 or not all(
                finite_number(x, positive=key == "std") for x in values):
            raise ValueError(f"invalid_{key}")
    if prep["resize_mode"] == "short_side":
        if type(prep["resize_size"]) is not int or prep["resize_size"] <= 0:
            raise ValueError("invalid_resize_size")
    elif prep["resize_mode"] == "stretch":
        check_size(prep["resize_size"])
    else:
        raise ValueError("invalid_resize_mode")
    if prep.get("center_crop_size") is not None:
        check_size(prep["center_crop_size"])
    if not finite_number(prep["sample_interval_seconds"], positive=True):
        raise ValueError("invalid_sample_interval")
    if (type(prep["roi_frame_index"]) is not int
            or not 0 <= prep["roi_frame_index"] < contract["clip_frames"]):
        raise ValueError("invalid_roi_frame_index")
    if type(prep.get("startup_edge_padding", False)) is not bool:
        raise ValueError("invalid_startup_edge_padding")
    if type(prep.get("startup_midpoint_recovery", False)) is not bool:
        raise ValueError("invalid_startup_midpoint_recovery")
    startup_samples = prep.get("startup_interaction_samples", 0)
    if type(startup_samples) is not int or (startup_samples and not 4 <= startup_samples < contract["clip_frames"] // 2):
        raise ValueError("invalid_startup_interaction_samples")
    if inference["activation"] not in {"sigmoid", "softmax"}:
        raise ValueError("invalid_output_activation")
    if type(inference.get("recent_roi_support", False)) is not bool:
        raise ValueError("invalid_recent_roi_support")
    if type(inference.get("early_interaction_recheck", False)) is not bool:
        raise ValueError("invalid_early_interaction_recheck")
    if type(inference.get("recovered_fall_recheck", False)) is not bool:
        raise ValueError("invalid_recovered_fall_recheck")
    execution = config.get("execution", {})
    if not isinstance(execution, dict):
        raise ValueError("invalid_execution_options")
    for key in ("intra_op_num_threads", "inter_op_num_threads"):
        value = execution.get(key, 1)
        if type(value) is not int or value <= 0:
            raise ValueError(f"invalid_{key}")
    block_base = execution.get("dynamic_block_base", 0)
    if type(block_base) is not int or block_base < 0:
        raise ValueError("invalid_dynamic_block_base")
    if type(execution.get("allow_spinning", False)) is not bool:
        raise ValueError("invalid_allow_spinning")
    return missing_fields


def validate_action_policy(config: dict, labels: dict[int, str]) -> None:
    """Validate the worker's analysis policy after applying configuration fallbacks."""
    inference = config["inference"]
    if not finite_number(inference["threshold"]) or not 0 < inference["threshold"] < 1:
        raise ValueError("invalid_action_threshold")
    for key in ("prediction_interval_seconds", "result_ttl_seconds"):
        if not finite_number(inference[key], positive=True):
            raise ValueError(f"invalid_{key}")
    if config.get("execution", {}).get("mode", "complete") not in {"complete", "latest"}:
        raise ValueError("invalid_execution_mode")
    violence_ids = config["violence_label_ids"]
    if not isinstance(violence_ids, list) or not violence_ids or any(
            type(key) is not int or key not in labels for key in violence_ids):
        raise ValueError("invalid_violence_label_ids")
