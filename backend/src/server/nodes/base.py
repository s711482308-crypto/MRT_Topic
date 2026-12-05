"""Typed computation, explicit graph ports and one strict configuration schema."""

from abc import ABC
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from typing import Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from .type_inference import infer_node_types

InputT = TypeVar("InputT")
OutputT = TypeVar("OutputT")


class NodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False,
                              validate_default=True, populate_by_name=True)

    @staticmethod
    def group_settings(value, group, aliases):
        """Move legacy fields into a named settings group without silently overwriting values."""
        if not isinstance(value, dict) or not any(name in value for name in aliases):
            return value
        migrated = dict(value)
        nested = migrated.get(group, {})
        if isinstance(nested, BaseModel):
            nested = nested.model_dump(exclude_unset=True, by_alias=True)
        if not isinstance(nested, dict):
            raise ValueError(f"{group} must be an object when legacy settings are supplied")
        nested = dict(nested)
        for previous, current in aliases.items():
            if previous in migrated:
                if current in nested:
                    raise ValueError(f"Both {previous} and {group}.{current} were supplied")
                nested[current] = migrated.pop(previous)
        migrated[group] = nested
        return migrated


class NodeContext:
    """Explicit job resources; source observations are supplied through ports."""

    def __init__(self, settings, confidence=None, frame_stride=2, resource_root=None, *, source_count: int | None = None,
                 source_progress=None):
        self.settings = settings
        self.confidence = settings.default_confidence if confidence is None else confidence
        self.frame_stride = frame_stride
        self.device = settings.device
        self.resource_root = Path(resource_root) if resource_root is not None else None
        self.source_count = source_count
        self.source_progress = source_progress

    def asset_path(self, value: str) -> Path:
        """Resolve one portable resource name inside this node's bound package."""
        if self.resource_root is None:
            raise ValueError("Node resources require a node package")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Node resource paths must be non-empty relative paths")
        relative, windows = Path(value), PureWindowsPath(value)
        if (relative.is_absolute() or windows.root or windows.drive or not relative.parts
                or ".." in relative.parts or ".." in windows.parts):
            raise ValueError(f"Node resource path must stay inside its package resources: {value}")
        root = self.resource_root.absolute()
        project = Path(self.settings.root).resolve()
        if not root.is_relative_to(project):
            raise ValueError("Node resources must stay inside the project")
        # Retain the lexical root to detect a resources directory redirected by
        # a symlink/junction, instead of adopting its target as a trusted root.
        resolved_root = root.resolve()
        if resolved_root != root:
            raise ValueError("Node resources directory must not be redirected")
        resolved = (root / relative).resolve()
        if not resolved.is_relative_to(root):
            raise ValueError(f"Node resource path must stay inside its package resources: {value}")
        return resolved


class WorkflowNode(ABC, Generic[InputT, OutputT]):
    kind: ClassVar[str]
    title: ClassVar[str] = ""
    title_key: ClassVar[str | None] = None
    category: ClassVar[str] = "analysis"
    category_key: ClassVar[str | None] = None
    scope: ClassVar[str] = "source"
    config_type: ClassVar[type[NodeConfig]] = NodeConfig
    input_ports: ClassVar[dict[str, type | tuple[type, ...]]] = {}
    output_ports: ClassVar[dict[str, type]] = {}
    required_input_ports: ClassVar[tuple[str, ...] | None] = None
    required_if_connected_input_ports: ClassVar[tuple[str, ...]] = ()
    capabilities: ClassVar[tuple[str, ...]] = ()
    resource_fields: ClassVar[tuple[str, ...]] = ()
    input_type: ClassVar[type | None] = None
    output_type: ClassVar[type | None] = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        infer_node_types(cls, WorkflowNode)

    def __init__(self, config: NodeConfig, context: NodeContext):
        self.config, self.context = config, context

    @classmethod
    def named_inputs(cls) -> dict[str, tuple[type, ...]]:
        """Return declarations without sharing mutable per-graph data."""
        return {name: value if isinstance(value, tuple) else (value,)
                for name, value in cls.input_ports.items()}

    @classmethod
    def named_outputs(cls) -> dict[str, type]:
        return dict(cls.output_ports)

    @classmethod
    def required_inputs(cls, connections=None):
        nominal = tuple(cls.input_ports) if cls.required_input_ports is None else cls.required_input_ports
        return set(nominal) | (set(cls.required_if_connected_input_ports) & set(connections or ()))

    @classmethod
    def capabilities_for(cls, config: NodeConfig) -> tuple[str, ...]:
        """Return runtime capabilities for this validated configuration."""
        return cls.capabilities

    def __call__(self, data: InputT) -> OutputT:
        """Run typed computation independently of graph routing and resource ownership."""
        if (not isinstance(self.input_type, type) or not isinstance(self.output_type, type)
                or self.input_type is Any or self.output_type is Any):
            raise TypeError(f"Node {self.kind} must declare concrete input_type and output_type")
        if not isinstance(data, self.input_type):
            raise TypeError(f"Node {self.kind} requires {self.input_type.__name__}, got {type(data).__name__}")
        output = self._invoke(data)
        if not isinstance(output, self.output_type):
            raise TypeError(f"Node {self.kind} must return {self.output_type.__name__}, got {type(output).__name__}")
        return output

    def _invoke(self, data: InputT) -> OutputT:
        """Call the computation without coupling typed validation to its signature."""
        return self.detect(data)

    def detect(self, data: InputT) -> OutputT:
        """Compute a typed result; legacy nodes may continue overriding execute."""
        raise NotImplementedError(f"Node {self.kind} must implement detect or execute")

    def adapt_input(self, data: Any) -> InputT:
        """Adapt one port value or a named input dictionary before typed computation."""
        return data

    def _adapt_inputs(self, inputs: dict[str, Any]) -> InputT:
        """Preserve the existing single-value adapter for typed data nodes."""
        ports = self.named_inputs()
        data = inputs.get(next(iter(ports))) if len(ports) == 1 else inputs
        return self.adapt_input(data)

    @classmethod
    def output_values(cls, output: OutputT) -> Mapping[str, Any]:
        """Route a single typed output; multiple outputs require an explicit projection."""
        outputs = cls.named_outputs()
        if len(outputs) == 1 and isinstance(next(iter(outputs.values())), type):
            return {next(iter(outputs)): output}
        raise NotImplementedError(f"Node {cls.kind} must implement output_values for multiple output ports")

    @classmethod
    def default_config(cls):
        try:
            return cls.config_type().model_dump(mode="json", by_alias=True)
        except ValidationError as exc:
            if any(item["type"] != "missing" for item in exc.errors()):
                raise
            defaults = {name: field.get_default(call_default_factory=True)
                        for name, field in cls.config_type.model_fields.items() if not field.is_required()}
            return cls.config_type.model_construct(**defaults).model_dump(mode="json", exclude_unset=True, by_alias=True)

    @classmethod
    def normalize_spec(cls, spec, existing_ids):
        """Upgrade an owned legacy declaration without constructing runtime resources."""
        return [spec]

    def prepare(self):
        """Lazily load resources after the job has been admitted."""

    def close(self):
        """Release owned workers and model sessions."""

    def metrics(self):
        return {}

    def action_status(self):
        return None

    def execute(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Adapt graph inputs, compute once, then route available named outputs."""
        ports = self.named_inputs()
        if not isinstance(inputs, dict) or not set(inputs) <= set(ports):
            raise ValueError(f"Node {self.kind} requires its declared named input ports")
        missing = self.required_inputs(inputs) - set(inputs)
        if missing:
            raise ValueError(f"Node {self.kind} is missing required inputs: {', '.join(sorted(missing))}")
        for name, value in inputs.items():
            if not isinstance(value, ports[name]):
                raise TypeError(f"Node {self.kind} input {name} has invalid runtime type")
        return dict(self.output_values(self(self._adapt_inputs(inputs))))
