"""Pure migration support for packages separating legacy model settings."""

from copy import deepcopy


def split_model_spec(spec, existing_ids, *, model_kind, model_config, logic_config):
    if "model" in spec.get("connections", {}):
        return [spec]
    identifier = spec.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("Model migration requires a node identifier")
    stem = identifier[:85] + "__model"
    model_id, suffix = stem, 2
    while model_id in existing_ids:
        model_id, suffix = f"{stem}_{suffix}", suffix + 1
    logic = deepcopy(spec)
    logic["config"] = logic_config
    logic.setdefault("connections", {})["model"] = {"node_id": model_id, "port": "model"}
    return [dict(id=model_id, kind=model_kind, config=model_config, connections={}), logic]
