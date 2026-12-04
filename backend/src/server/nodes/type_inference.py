"""Infer runtime node types through generic inheritance without constructing nodes."""

from typing import Any, get_args, get_origin


def infer_node_types(node: type, contract: type) -> None:
    """Resolve type variables while respecting explicitly declared type overrides."""
    def resolve(value, bindings):
        visited = set()
        while value in bindings and value not in visited:
            visited.add(value)
            value = bindings[value]
        return value

    def infer(base, bindings, visited):
        origin = get_origin(base) or base
        if not isinstance(origin, type) or origin in visited:
            return None
        arguments = tuple(resolve(value, bindings) for value in get_args(base))
        if origin is contract:
            return arguments if len(arguments) == 2 and all(
                isinstance(value, type) and value is not Any for value in arguments) else None
        if not issubclass(origin, contract):
            return None
        bindings = {**bindings, **dict(zip(getattr(origin, "__parameters__", ()), arguments))}
        for parent in origin.__dict__.get("__orig_bases__", origin.__bases__):
            found = infer(parent, bindings, visited | {origin})
            if found is not None:
                return found
        return None

    inferred = None
    for base in node.__dict__.get("__orig_bases__", node.__bases__):
        inferred = infer(base, {}, set())
        if inferred is not None:
            break
    assigned = set()
    if inferred is not None:
        for attribute, value in zip(("input_type", "output_type"), inferred):
            if attribute in node.__dict__:
                continue
            owner = next((base for base in node.__mro__[1:] if attribute in base.__dict__), None)
            if owner is not None and owner is not contract and attribute not in owner.__dict__.get("_inferred_types", ()):
                continue
            setattr(node, attribute, value)
            assigned.add(attribute)
    node._inferred_types = frozenset(assigned)
