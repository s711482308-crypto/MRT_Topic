"""Compile immutable graph settings without constructing runtime nodes or models."""

import logging
from copy import deepcopy

from ..nodes.base import NodeContext
from ..nodes.configuration import asset_values, config_value, normalize_configuration
from ..nodes.registry import NodeRegistry
from ..types.workflow import (
    CompiledNode,
    FrameAnalysis,
    FrameInput,
    PortConnection,
    WorkflowDefinition,
)
from .runtime import WorkflowJob

ROOT_PORTS = {"frame": FrameInput}
logger = logging.getLogger(__name__)


class ComponentManager:
    """One immutable graph snapshot; configuration never creates node instances."""

    def __init__(self, settings):
        self.settings = settings
        self.registry = NodeRegistry(settings)
        configuration = normalize_configuration(settings.pipeline, self.registry.providers, validate=True)
        self.settings = settings.with_pipeline(configuration)
        self.definition = WorkflowDefinition.model_validate(configuration.get("workflow"))
        self.nodes = {}
        for spec in self.definition.nodes:
            if spec.id in self.nodes:
                raise ValueError(f"Duplicate workflow node ID: {spec.id}")
            provider = self.registry.providers.get(spec.kind)
            if provider is None:
                raise ValueError(f"Unknown node kind: {spec.kind}; reload the node collection")
            config = provider.config_type.model_validate(deepcopy(spec.config))
            context = self.node_context(provider)
            for value in asset_values(config):
                context.asset_path(value)
            for field in provider.resource_fields:
                context.asset_path(config_value(config, field))
            self.nodes[spec.id] = CompiledNode(spec.id, provider, config, dict(spec.connections))
        self.order = self._compile()
        endpoint = self.definition.outputs.get("analysis")
        if endpoint is None or endpoint.node_id is None:
            raise ValueError("Workflow outputs.analysis must select a node output")
        final_type = self._output_type(endpoint)
        if not issubclass(final_type, FrameAnalysis):
            raise ValueError("Workflow outputs.analysis must produce FrameAnalysis with source identity")
        self.active_order = self.order_for_output(endpoint)
        self.status_metadata()

    def order_for_output(self, endpoint: PortConnection) -> tuple[str, ...]:
        """Resolve the frame-dependent portion of the compiled graph for one output."""
        self._output_type(endpoint)
        if endpoint.node_id is None:
            raise ValueError("Workflow output must select a node output")
        active = set()

        def ancestors(identifier):
            if identifier in active:
                return
            active.add(identifier)
            for connection in self.nodes[identifier].connections.values():
                if connection.node_id is not None:
                    ancestors(connection.node_id)

        ancestors(endpoint.node_id)
        if not any(edge.node_id is None and ROOT_PORTS[edge.port] is FrameInput
                   for node_id in active for edge in self.nodes[node_id].connections.values()):
            raise ValueError("Workflow output must depend on the frame source")
        return tuple(identifier for identifier in self.order if identifier in active)

    def _output_type(self, connection):
        if connection.node_id is None:
            declaration = ROOT_PORTS.get(connection.port)
        else:
            source = self.nodes.get(connection.node_id)
            declaration = source.provider.named_outputs().get(connection.port) if source else None
        if declaration is None:
            raise ValueError(f"Unknown output port: {connection.node_id or 'source'}.{connection.port}")
        return declaration

    def _compile(self):
        for node in self.nodes.values():
            inputs = node.provider.named_inputs()
            if not set(node.connections) <= set(inputs):
                raise ValueError(f"Node {node.id} has undeclared input connections")
            missing = node.provider.required_inputs(node.connections) - set(node.connections)
            if missing:
                raise ValueError(f"Node {node.id} is missing required inputs: {', '.join(sorted(missing))}")
            for name, connection in node.connections.items():
                declaration = inputs[name]
                accepted = declaration if isinstance(declaration, tuple) else (declaration,)
                actual = self._output_type(connection)
                if not issubclass(actual, accepted):
                    raise ValueError(f"Node {node.id} input {name} rejects {actual.__name__}")
        order, visiting, complete = [], set(), set()

        def visit(identifier):
            if identifier in visiting:
                raise ValueError(f"Workflow dependency cycle at {identifier}")
            if identifier in complete:
                return
            visiting.add(identifier)
            for connection in self.nodes[identifier].connections.values():
                if connection.node_id is not None:
                    visit(connection.node_id)
            visiting.remove(identifier)
            complete.add(identifier)
            order.append(identifier)

        for identifier in self.nodes:
            visit(identifier)
        return tuple(order)

    def catalog(self):
        return self.registry.catalog()

    def node_context(self, provider, confidence=None, frame_stride=2, *, source_count: int | None = None,
                     source_progress=None):
        return NodeContext(self.settings, confidence, frame_stride,
                           resource_root=self.registry.resource_root(provider.kind), source_count=source_count,
                           source_progress=source_progress)

    def required_assets(self):
        return [self.node_context(self.nodes[identifier].provider).asset_path(config_value(self.nodes[identifier].config, field))
                for identifier in self.active_order for field in self.nodes[identifier].provider.resource_fields]

    def status_metadata(self):
        labels = self.settings.pipeline.get("metadata", {}).get("classes", [])
        if not isinstance(labels, list) or any(not isinstance(label, str) for label in labels):
            raise ValueError("metadata.classes must contain strings")
        active = [self.nodes[identifier] for identifier in self.active_order]
        capabilities = {capability for node in active for capability in node.provider.capabilities_for(node.config)}
        assets = self.required_assets()
        return dict(providers={node.id: f"{node.provider.__module__}:{node.provider.__name__}" for node in active},
                    labels=list(dict.fromkeys(labels)), capabilities=capabilities,
                    model_name=assets[0].name if assets else self.definition.outputs["analysis"].node_id,
                    model_available=all(path.is_file() for path in assets))

    def create_job(self, *, source_count: int | None = None, source_ids=None,
                   output: PortConnection | None = None):
        return WorkflowJob(self, source_count=source_count, source_ids=source_ids, output=output)

    def create_analyzer(self, confidence: float, frame_stride: int = 2):
        job = self.create_job(source_count=1)
        try:
            return job.create_analyzer(confidence, frame_stride, owns_job=True)
        except Exception:
            try:
                job.close()
            except Exception:
                logger.exception("Workflow job failed to close after analyzer construction failed")
            raise
