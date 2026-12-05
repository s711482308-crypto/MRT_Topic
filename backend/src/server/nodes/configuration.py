"""Node configuration schema helpers shared by compilation and asset services."""

import re
from copy import deepcopy
from typing import get_args

from pydantic import BaseModel, ValidationError

from ..types.node_assets import AssetField


def validate_config_aliases(config_type, seen=None):
    """Require wire field names to be accepted on both input and output."""
    seen = set() if seen is None else seen
    if config_type in seen:
        return
    seen.add(config_type)
    for name, field in config_type.model_fields.items():
        alias = field.alias or name
        validation = field.validation_alias or alias
        serialization = field.serialization_alias or alias
        if not isinstance(validation, str) or validation != serialization:
            raise ValueError(f"Configuration field {config_type.__name__}.{name} must use the same simple alias "
                             "for validation and serialization")
        pending = [field.annotation]
        while pending:
            annotation = pending.pop()
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                validate_config_aliases(annotation, seen)
            else:
                pending.extend(get_args(annotation))


def resolve_schema(schema, root, references=()):
    """Resolve local references and unambiguous nullable schemas without losing unions."""
    if not isinstance(schema, dict):
        raise ValueError("Asset fields require a JSON Schema declaration")
    result = dict(schema)
    reference = result.pop("$ref", None)
    if reference is not None:
        if not isinstance(reference, str) or not reference.startswith("#/") or reference in references:
            raise ValueError("Only acyclic local schema references are supported")
        target = root
        try:
            for part in reference[2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError) as exc:
            raise ValueError("The asset field has an unresolved schema reference") from exc
        result = dict(resolve_schema(target, root, (*references, reference)), **result)
    for keyword in ("anyOf", "oneOf", "allOf"):
        variants = result.get(keyword)
        if variants is None:
            continue
        if not isinstance(variants, list):
            raise ValueError("The asset field has invalid schema alternatives")
        alternatives = [value for value in variants if isinstance(value, dict) and value.get("type") != "null"]
        if len(alternatives) == 1:
            result.pop(keyword)
            result = dict(resolve_schema(alternatives[0], root, references), **result)
    return result


def asset_metadata(schema):
    """Interpret one concrete asset path declaration for both readers and uploaders."""
    if any(keyword in schema for keyword in ("anyOf", "oneOf", "allOf")):
        raise ValueError("The asset field must have one non-null schema alternative")
    widget = schema.get("widget")
    if widget not in {"asset", "model"} or schema.get("type") != "string":
        raise ValueError("The selected field is not a schema-declared asset path")
    kind = schema.get("asset_kind", "model" if widget == "model" else None)
    if kind not in {"model", "config", "labels"}:
        raise ValueError("The asset field must declare model, config or labels as asset_kind")
    extensions = schema.get("extensions", [])
    if (not isinstance(extensions, list)
            or any(not isinstance(value, str) or not re.fullmatch(r"\.[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value)
                   for value in extensions)):
        raise ValueError("Asset extensions must be suffixes such as .onnx or .json")
    return AssetField(kind, tuple(sorted({value.lower() for value in extensions})))


def asset_field(root, field_path):
    """Look up one schema-declared asset path, independent of catalogs and HTTP."""
    if (not isinstance(field_path, (list, tuple)) or not 1 <= len(field_path) <= 32
            or any(not isinstance(part, str) or not part for part in field_path)):
        raise ValueError("Select a declared node configuration field")
    schema = root
    for part in field_path:
        schema = resolve_schema(schema, root)
        properties = schema.get("properties", {})
        if not isinstance(properties, dict) or part not in properties:
            raise ValueError("The selected configuration field does not exist")
        schema = properties[part]
    return asset_metadata(resolve_schema(schema, root))


def asset_values(config):
    """Walk concrete configuration models, including nested models in collections."""
    root = type(config).model_json_schema(by_alias=False)
    properties = resolve_schema(root, root).get("properties", {})
    for name in type(config).model_fields:
        value = getattr(config, name)
        schema = resolve_schema(properties[name], root)
        if (schema.get("widget") in {"asset", "model"} and schema.get("type") != "object"
                and not isinstance(value, BaseModel)):
            asset_metadata(schema)
            if value is not None:
                yield value
        elif isinstance(value, BaseModel):
            yield from asset_values(value)
        elif isinstance(value, (dict, list, tuple)):
            for item in value.values() if isinstance(value, dict) else value:
                if isinstance(item, BaseModel):
                    yield from asset_values(item)


def config_value(config, path):
    """Read a dotted required-resource path through validated configuration models."""
    if not isinstance(path, str) or not path or any(not part for part in path.split(".")):
        raise ValueError("Resource fields must name a configuration path")
    for part in path.split("."):
        config = getattr(config, part)
    return config


def normalize_configuration(configuration, providers, *, validate=False):
    """Expose canonical node settings while keeping incomplete editor drafts repairable."""
    result = deepcopy(configuration)
    workflow = result.get("workflow")
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if not isinstance(nodes, list):
        return result
    existing_ids = {node.get("id") for node in nodes if isinstance(node, dict) and isinstance(node.get("id"), str)}
    expanded = []
    for node in nodes:
        kind = node.get("kind") if isinstance(node, dict) else None
        provider = providers.get(kind) if isinstance(kind, str) else None
        if provider is None:
            expanded.append(node)
            continue
        try:
            replacements = provider.normalize_spec(deepcopy(node), existing_ids)
        except (ValueError, TypeError):
            if validate:
                raise
            expanded.append(node)
            continue
        if not isinstance(replacements, list) or any(not isinstance(item, dict) for item in replacements):
            raise ValueError("Node normalization must return a list of declarations")
        expanded.extend(replacements)
        existing_ids.update(item.get("id") for item in replacements if isinstance(item.get("id"), str))
    nodes = workflow["nodes"] = expanded
    for node in nodes:
        if not isinstance(node, dict) or "config" not in node:
            continue
        kind = node.get("kind")
        provider = providers.get(kind) if isinstance(kind, str) else None
        if provider is None:
            continue
        try:
            config = provider.config_type.model_validate(deepcopy(node["config"]))
        except ValidationError:
            if validate:
                raise
            continue
        node["config"] = config.model_dump(mode="json", exclude_unset=True, by_alias=True)
    return result
