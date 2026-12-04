"""Pure migration of earlier embedding declarations into explicit model wiring."""

from pydantic import Field, model_validator
from server.nodes import split_model_spec

from .config import OnnxReIDConfig, ReIDModelConfig


class LegacyOnnxReIDConfig(OnnxReIDConfig):
    model: ReIDModelConfig = Field(default_factory=ReIDModelConfig,
                                  json_schema_extra={"title_key": "nodes.onnx_reid.model"})

    @model_validator(mode="before")
    @classmethod
    def migrate_model_settings(cls, value):
        return cls.group_settings(value, "model", {"model_path": "path", "config_path": "config_path", "intra_op_threads": "intra_op_threads"})


def normalize_legacy(spec, existing_ids):
    if "model" in spec.get("connections", {}):
        return [spec]
    if not any(key in spec.get("config", {}) for key in ("model", "model_path", "config_path", "intra_op_threads")):
        return [spec]
    legacy = LegacyOnnxReIDConfig.model_validate(spec.get("config", {}))
    return split_model_spec(spec, existing_ids, model_kind="reid_model",
        model_config=legacy.model.model_dump(), logic_config=legacy.model_dump(exclude={"model"}))
