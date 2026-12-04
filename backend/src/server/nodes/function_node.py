"""Declare typed graph inputs with the parameters of one ordinary method."""

import inspect
import math
from abc import abstractmethod
from typing import Any, ClassVar, get_origin, get_type_hints

from .base import OutputT, WorkflowNode


class FunctionNode(WorkflowNode[dict, OutputT]):
    """Infer named ports once, keeping computation and graph validation separate."""

    input_type = dict
    output_port: ClassVar[str]

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        method = inspect.getattr_static(cls, "detect")
        if method is FunctionNode.detect or getattr(method, "__isabstractmethod__", False):
            return
        if (not inspect.isfunction(method) or inspect.iscoroutinefunction(method)
                or inspect.isasyncgenfunction(method) or inspect.isgeneratorfunction(method)):
            raise ValueError("FunctionNode detect must be a synchronous instance method")
        parameters = list(inspect.signature(method).parameters.values())
        if (not parameters or parameters[0].kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD
                or parameters[0].default is not inspect.Parameter.empty):
            raise ValueError("FunctionNode detect must begin with its instance parameter")
        parameters = parameters[1:]
        if any(item.kind not in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
               for item in parameters):
            raise ValueError("FunctionNode inputs must be named parameters without positional-only or variadic arguments")
        output_port = getattr(cls, "output_port", None)
        if not isinstance(output_port, str) or not output_port.strip():
            raise ValueError("FunctionNode must declare a non-empty output_port")
        declarations = {"input_type", "output_type", "input_ports", "output_ports", "required_input_ports"}
        if declarations & cls.__dict__.keys():
            raise ValueError("FunctionNode derives input/output declarations from detect; use output_port for its name")
        namespace = {name: value for base in reversed(cls.__mro__) for name, value in vars(base).items()}
        namespace[cls.__name__] = cls
        try:
            hints = get_type_hints(method, globalns=method.__globals__, localns=namespace, include_extras=True)
        except (NameError, TypeError, SyntaxError) as exc:
            raise ValueError(f"FunctionNode cannot resolve detect annotations: {exc}") from exc
        ports, required = {}, []
        for parameter in parameters:
            declaration = hints.get(parameter.name)
            cls._require_type(declaration, parameter.name)
            if parameter.default is inspect.Parameter.empty:
                required.append(parameter.name)
            elif not isinstance(parameter.default, declaration):
                raise ValueError(f"FunctionNode default for {parameter.name} must be {declaration.__name__}")
            elif type(parameter.default) not in (str, bytes, int, float, bool, type(None)):
                raise ValueError(f"FunctionNode default for {parameter.name} must be an immutable scalar; "
                                 "keep mutable state in __init__ or config")
            elif type(parameter.default) is float and not math.isfinite(parameter.default):
                raise ValueError(f"FunctionNode default for {parameter.name} must be finite")
            ports[parameter.name] = declaration
        output_type = hints.get("return")
        cls._require_type(output_type, "return")
        cls.input_type, cls.output_type = dict, output_type
        cls.input_ports, cls.output_ports = ports, {output_port: output_type}
        cls.required_input_ports = tuple(required)

    @staticmethod
    def _require_type(declaration, name):
        if not isinstance(declaration, type) or declaration is Any or get_origin(declaration) is not None:
            raise ValueError(f"FunctionNode {name} requires a concrete Python type annotation")

    @abstractmethod
    def detect(self, **inputs):
        """Compute one result from typed named inputs; subclasses declare its signature."""
        raise NotImplementedError

    def _adapt_inputs(self, inputs):
        # Keep omitted defaults distinct from explicit values, including dicts
        # and None, even when the node declares only one input port.
        return inputs

    def _invoke(self, data):
        return self.detect(**data)
