"""Build independent inherited component graphs from one manifest snapshot."""

import importlib
import inspect
from copy import deepcopy

from ..types.components import (
    BaseActionRecognizer,
    BaseAlertPolicy,
    BaseAssociator,
    BaseDetector,
    BaseFrameAnalyzer,
    BaseTracker,
)


class ComponentManager:
    """Validate contracts and construct each dependency once per object graph.

    ``options`` are constructor data. ``dependencies`` maps constructor names to
    component roles. Bindings refer to manifest data or explicit runtime values;
    the library never infers model-specific labels or constructor arguments.
    """

    CONTRACTS = {
        "detector": BaseDetector, "tracker": BaseTracker,
        "association": BaseAssociator, "alerts": BaseAlertPolicy,
        "action": BaseActionRecognizer, "pipeline": BaseFrameAnalyzer,
    }

    def __init__(self, settings):
        self.settings = settings
        self._specs = {role: settings.pipeline.get(role) for role in self.CONTRACTS}
        contracts = dict(self.CONTRACTS)
        additional = settings.pipeline.get("components", {})
        if not isinstance(additional, dict):
            raise ValueError("components must be a mapping of named inherited providers")
        for role, spec in additional.items():
            contract = spec.get("contract") if isinstance(spec, dict) else None
            if (not isinstance(role, str) or not role or role in contracts
                    or not isinstance(contract, str) or contract not in self.CONTRACTS):
                raise ValueError(f"Invalid additional component: {role}")
            contracts[role] = self.CONTRACTS[contract]
            self._specs[role] = spec
        self._providers = {}
        for role, base in contracts.items():
            self._providers[role] = self._provider(role, base)
            self._options(role, self._context())
        for role in contracts:
            self._validate_dependencies(role, ())
        self.status_metadata()

    def _provider(self, role, base):
        spec = self._specs[role]
        if (not isinstance(spec, dict) or not isinstance(spec.get("class"), str)
                or not isinstance(spec.get("options"), dict)):
            raise ValueError(f"Component {role} requires class and options")
        reference = spec["class"]
        module_name, separator, name = reference.partition(":")
        if not separator or not module_name or not name:
            raise ValueError(f"Component {role} class must use module:Class: {reference}")
        try:
            provider = getattr(importlib.import_module(module_name), name)
        except (ImportError, AttributeError) as exc:
            raise ValueError(f"Cannot load component {role}: {reference}") from exc
        if not inspect.isclass(provider) or not issubclass(provider, base):
            raise ValueError(f"Component {role} must inherit {base.__name__}: {reference}")
        if inspect.isabstract(provider):
            raise ValueError(f"Component {role} must implement every abstract method: {reference}")
        return provider

    def _dependencies(self, role):
        dependencies = self._specs[role].get("dependencies", {})
        if (not isinstance(dependencies, dict)
                or any(not isinstance(key, str) or not isinstance(value, str)
                       or value not in self._specs
                       for key, value in dependencies.items())):
            raise ValueError(f"Component {role} has invalid dependencies")
        if set(dependencies) & set(self._specs[role]["options"]):
            raise ValueError(f"Component {role} options overlap dependency arguments")
        return dependencies

    def _validate_dependencies(self, role, ancestors):
        if role in ancestors:
            raise ValueError(f"Component dependency cycle: {' -> '.join((*ancestors, role))}")
        for child in self._dependencies(role).values():
            self._validate_dependencies(child, (*ancestors, role))

    def _context(self, confidence=None, frame_stride=2):
        return {"confidence": self.settings.default_confidence if confidence is None else confidence,
                "device": self.settings.device, "frame_stride": frame_stride}

    def _resolve(self, value, context):
        if isinstance(value, dict):
            if set(value) == {"$ref"}:
                reference = value["$ref"]
                if not isinstance(reference, str):
                    raise ValueError("Manifest reference must be a dotted string")
                resolved = self.settings.pipeline
                try:
                    for name in reference.split("."):
                        resolved = resolved[name]
                except (KeyError, TypeError) as exc:
                    raise ValueError(f"Unknown manifest reference: {reference}") from exc
                # Referenced values are data, not executable or recursively expanded bindings.
                return deepcopy(resolved)
            if set(value) == {"$runtime"}:
                key = value["$runtime"]
                if not isinstance(key, str) or key not in context:
                    raise ValueError(f"Unknown runtime binding: {key}")
                return context[key]
            if set(value) == {"$concat"}:
                if not isinstance(value["$concat"], list):
                    raise ValueError("$concat requires a list")
                merged = []
                for item in value["$concat"]:
                    resolved = self._resolve(item, context)
                    if not isinstance(resolved, list):
                        raise ValueError("$concat entries must resolve to lists")
                    for item in resolved:
                        if item not in merged:
                            merged.append(item)
                return merged
            return {key: self._resolve(item, context) for key, item in value.items()}
        if isinstance(value, list):
            return [self._resolve(item, context) for item in value]
        return value

    def _options(self, role, context):
        options = self._resolve(deepcopy(self._specs[role]["options"]), context)
        for key, value in options.items():
            if key.endswith("_path"):
                options[key] = self.settings.resolve_asset_path(value)
        return options

    def _create(self, role, context, instances):
        if role in instances:
            return instances[role]
        children = {name: self._create(child, context, instances)
                    for name, child in self._dependencies(role).items()}
        options = self._options(role, context)
        try:
            instance = self._providers[role](**options, **children)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Cannot construct component {role}: {exc}") from exc
        instances[role] = instance
        return instance

    def create_analyzer(self, confidence: float, frame_stride: int = 2) -> BaseFrameAnalyzer:
        return self._create("pipeline", self._context(confidence, frame_stride), {})

    def create_actions(self) -> BaseActionRecognizer:
        return self._create("action", self._context(), {})

    def component_options(self, role: str) -> dict:
        """Return resolved constructor data without creating a component.

        Metadata and resource checks use the same bindings as construction.
        Callers receive an independent dictionary and cannot mutate the manifest.
        """
        if role not in self._providers:
            raise ValueError(f"Unknown component role: {role}")
        return self._options(role, self._context())

    def status_metadata(self) -> dict:
        labels = self._resolve(self.settings.pipeline.get("metadata", {}).get("classes", []), self._context())
        if (not isinstance(labels, list)
                or any(not isinstance(label, str) or not label for label in labels)):
            raise ValueError("metadata.classes must resolve to a list of non-empty strings")
        return {"providers": {role: spec["class"] for role, spec in self._specs.items()},
                "labels": list(dict.fromkeys(labels))}
