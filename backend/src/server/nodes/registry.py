"""Discover node declarations without constructing algorithms or models."""

import importlib
import inspect
from copy import deepcopy
from pathlib import Path
from typing import Any

from .base import NodeConfig, WorkflowNode
from .configuration import validate_config_aliases
from .loader import load_node_module
from .package import NodePackage


class NodeRegistry:
    def __init__(self, settings):
        self.providers = {}
        self._locale_files = {}
        self._packages = {}
        for reference in settings.pipeline.get("node_providers", []):
            if not isinstance(reference, str):
                raise ValueError("node_providers must contain module:Class strings")
            module, separator, name = reference.partition(":")
            if not separator:
                raise ValueError(f"Invalid node provider: {reference}")
            try:
                provider = getattr(importlib.import_module(module), name)
            except (ImportError, AttributeError) as exc:
                raise ValueError(f"Cannot load workflow node: {reference}") from exc
            self.register(provider)
        paths = settings.pipeline.get("node_paths", [])
        if not isinstance(paths, list):
            raise ValueError("node_paths must be a list of local node collections")
        for value in paths:
            if not isinstance(value, str) or not value:
                raise ValueError("node_paths entries must be paths")
            path = (settings.root / value).resolve()
            if not path.is_relative_to(settings.root):
                raise ValueError("External node paths must stay inside the project")
            if not path.exists():
                raise ValueError(f"Node collection does not exist: {value}")
            files = ([path] if path.is_file() else [path / "__init__.py"]
                     if (path / "__init__.py").is_file() else sorted(path.glob("*.py")) +
                     sorted(path.glob("*/__init__.py")))
            for file in files:
                if file.name.startswith("_") and file.name != "__init__.py":
                    continue
                self._load_file(file)
        if not self.providers:
            raise ValueError("No workflow node providers were configured")

    def register(self, provider):
        if (not inspect.isclass(provider) or not issubclass(provider, WorkflowNode)
                or inspect.isabstract(provider)):
            raise ValueError("Node providers must implement WorkflowNode")
        if provider.detect is WorkflowNode.detect and provider.execute is WorkflowNode.execute:
            raise ValueError("Node providers must implement detect or execute")
        if not callable(provider.execute) or provider.execute is WorkflowNode.execute and not callable(provider.detect):
            raise ValueError("Node execution must be callable")
        if provider.execute is WorkflowNode.execute and any(
                not isinstance(getattr(provider, name, None), type) or getattr(provider, name) is Any
                for name in ("input_type", "output_type")):
            raise ValueError("Typed nodes require concrete input_type and output_type")
        kind = getattr(provider, "kind", None)
        if not isinstance(kind, str) or not kind or provider.scope not in {"source", "group"}:
            raise ValueError("Node kind and source/group scope must be declared")
        if kind in self.providers and self.providers[kind] is not provider:
            raise ValueError(f"Duplicate node kind: {kind}")
        if not isinstance(provider.config_type, type) or not issubclass(provider.config_type, NodeConfig):
            raise ValueError(f"Node {kind} config_type must inherit NodeConfig")
        validate_config_aliases(provider.config_type)
        if not isinstance(provider.input_ports, dict) or not isinstance(provider.output_ports, dict):
            raise ValueError(f"Invalid port declarations: {kind}")
        inputs, outputs = provider.named_inputs(), provider.named_outputs()
        if not outputs:
            raise ValueError(f"Node {kind} must declare output ports")
        for ports in (inputs, outputs):
            if not isinstance(ports, dict) or any(not isinstance(name, str) or not name for name in ports):
                raise ValueError(f"Invalid port declarations: {kind}")
        for declaration in inputs.values():
            accepted = declaration if isinstance(declaration, tuple) else (declaration,)
            if not accepted or any(not isinstance(kind, type) or kind is Any for kind in accepted):
                raise ValueError("Input ports must declare Python data types")
        if any(not isinstance(kind, type) or kind is Any for kind in outputs.values()):
            raise ValueError("Output ports must declare Python data types")
        if not provider.required_inputs(inputs) <= set(inputs):
            raise ValueError(f"Unknown required input port: {kind}")
        if not set(provider.required_if_connected_input_ports) <= set(inputs):
            raise ValueError(f"Unknown required-if-connected input port: {kind}")
        self._packages[kind] = NodePackage.for_provider(provider, self._locale_files)
        self.providers[kind] = provider

    def resource_root(self, kind):
        """Return the discovered package's resource boundary without creating it."""
        if kind not in self.providers:
            raise ValueError(f"Unknown node kind: {kind}")
        package = self._packages[kind].root
        return package / "resources" if package is not None else None

    def _load_file(self, path: Path):
        module = load_node_module(path)
        exports = getattr(module, "__all__", None)
        if exports is not None and (not isinstance(exports, (list, tuple))
                                    or any(not isinstance(export, str) for export in exports)):
            raise ValueError(f"Node package __all__ must contain export names: {path}")
        names = exports if exports is not None else [key for key in vars(module) if not key.startswith("_")]
        for export in names:
            if not hasattr(module, export):
                raise ValueError(f"Node package declares a missing export {export}: {path}")
            provider = getattr(module, export)
            if (inspect.isclass(provider) and provider is not WorkflowNode
                    and issubclass(provider, WorkflowNode) and not inspect.isabstract(provider)):
                self.register(provider)

    def catalog(self):
        all_types = {kind for provider in self.providers.values() for kind in provider.named_outputs().values()}
        from ..types.workflow import FrameAnalysis, FrameInput
        all_types.add(FrameInput)
        result = []
        for kind, provider in self.providers.items():
            inputs = []
            required = provider.required_inputs({})
            for name, declaration in provider.named_inputs().items():
                accepted = declaration if isinstance(declaration, tuple) else (declaration,)
                inputs.append(dict(name=name, type=" | ".join(item.__name__ for item in accepted),
                                   accepted_types=sorted(item.__name__ for item in all_types
                                                         if issubclass(item, accepted)), required=name in required))
            result.append(dict(kind=kind, title=provider.title or kind, title_key=provider.title_key,
                               category=provider.category, category_key=provider.category_key,
                               locales=deepcopy(self._packages[kind].locales), scope=provider.scope,
                               input_ports=inputs,
                               output_ports=[dict(name=name, type=kind.__name__, is_analysis=issubclass(kind, FrameAnalysis))
                                             for name, kind in provider.named_outputs().items()],
                               config_schema=provider.config_type.model_json_schema(by_alias=True),
                               default_config=provider.default_config(), capabilities=list(provider.capabilities)))
        return result
