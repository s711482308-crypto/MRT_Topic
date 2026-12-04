"""Pure migration of earlier action declarations into explicit model wiring."""

from pydantic import Field, model_validator
from server.nodes import NodeConfig, split_model_spec

from .config import ActionModelConfig


class LegacyActionConfig(NodeConfig):
    model: ActionModelConfig = Field(default_factory=ActionModelConfig,
                                    json_schema_extra={"title_key": "nodes.onnx_action.model"})

    @model_validator(mode="before")
    @classmethod
    def migrate_model_settings(cls, value):
        return cls.group_settings(value, "model", {"model_path": "path", "label_path": "label_path", "config_path": "config_path"})


def normalize_legacy(spec, existing_ids):
    if "model" in spec.get("connections", {}):
        return [spec]
    if not any(key in spec.get("config", {}) for key in ("model", "model_path", "label_path", "config_path")):
        return [spec]
    legacy = LegacyActionConfig.model_validate(spec.get("config", {}))
    return split_model_spec(spec, existing_ids, model_kind="action_model",
                            model_config=legacy.model.model_dump(), logic_config={})
