"""Pure migration of earlier detection declarations into explicit model wiring."""

from pydantic import Field, field_validator, model_validator
from server.nodes import NodeConfig, split_model_spec

from .config import MotionConfig, YoloConfig, YoloModelConfig


class LegacyYoloModelConfig(YoloModelConfig):
    confidence: float | None = YoloConfig.model_fields["confidence"]
    labels: list[str] = YoloConfig.model_fields["labels"]

    @field_validator("labels")
    @classmethod
    def nonempty_labels(cls, labels):
        return YoloConfig.nonempty_labels(labels)


class LegacyYoloConfig(NodeConfig):
    model: LegacyYoloModelConfig = Field(default_factory=LegacyYoloModelConfig,
                                        json_schema_extra={"title_key": "nodes.yolo_detection.model"})
    motion: MotionConfig = YoloConfig.model_fields["motion"]

    @model_validator(mode="before")
    @classmethod
    def migrate_model_settings(cls, value):
        return cls.group_settings(value, "model", {"model_path": "path", **{name: name for name in
                       ("confidence", "image_size", "device", "labels", "torch_threads")}})


def normalize_legacy(spec, existing_ids):
    if "model" in spec.get("connections", {}):
        return [spec]
    if not any(key in spec.get("config", {}) for key in ("model", "model_path", "device", "image_size", "torch_threads")):
        return [spec]
    legacy = LegacyYoloConfig.model_validate(spec.get("config", {}))
    model = legacy.model.model_dump()
    logic = dict(motion=legacy.motion.model_dump(), confidence=model.pop("confidence"), labels=model.pop("labels"))
    return split_model_spec(spec, existing_ids, model_kind="yolo_model", model_config=model, logic_config=logic)
