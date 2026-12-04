"""Function signatures keep port contracts without custom graph adapters."""

import inspect
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pydantic import Field, ValidationError
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.nodes import (
    AnalysisResult,
    FrameAnalysis,
    FrameInput,
    FunctionNode,
    NodeConfig,
    WorkflowNode,
)


class Options(NodeConfig):
    marker: str = Field(default="ready", min_length=1)
    mode: str = "valid"


class FunctionAnalysis(FunctionNode):
    kind = "function_analysis"
    output_port = "analysis"
    config_type = Options

    def detect(self, frame: FrameInput) -> FrameAnalysis:
        observed = replace(frame, index=frame.index + 1) if self.config.mode == "frame" else frame
        timestamp = frame.timestamp + (1 if self.config.mode == "timestamp" else 0)
        return FrameAnalysis(observed, AnalysisResult([dict(marker=self.config.marker)], [], "normal", timestamp))


class EquivalentLegacy(WorkflowNode[FrameInput, FrameAnalysis]):
    kind = FunctionAnalysis.kind
    config_type = Options
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def detect(self, frame):
        return FrameAnalysis(frame, AnalysisResult([dict(marker=self.config.marker)], [], "normal", frame.timestamp))


class FunctionNodeTests(unittest.TestCase):
    @staticmethod
    def instance(provider):
        return provider(provider.config_type(), None)

    def test_zero_single_and_multiple_inputs_use_shared_routing(self):
        class Constant(FunctionNode):
            kind, output_port = "constant", "text"

            def detect(self) -> str:
                return "ready"

        class Double(FunctionNode):
            kind, output_port = "double", "number"

            def detect(self, value: int) -> int:
                return value * 2

        class Add(FunctionNode):
            kind, output_port = "add", "sum"

            def detect(self, left: int, *, right: int) -> int:
                return left + right

        self.assertTrue(inspect.isabstract(FunctionNode))
        self.assertEqual(Constant.input_ports, {})
        self.assertEqual(self.instance(Constant).execute({}), {"text": "ready"})
        self.assertEqual(Double.input_ports, {"value": int})
        self.assertEqual(self.instance(Double).execute({"value": 3}), {"number": 6})
        self.assertEqual(Add.input_ports, {"left": int, "right": int})
        self.assertEqual(Add.required_inputs(), {"left", "right"})
        self.assertEqual(self.instance(Add).execute({"left": 3, "right": 4}), {"sum": 7})
        self.assertEqual(self.instance(Add)({"left": 4, "right": 5}), 9)

    def test_single_dict_value_and_omitted_default_are_not_confused_with_named_inputs(self):
        class Echo(FunctionNode):
            kind, output_port = "echo", "result"

            def detect(self, value: dict) -> dict:
                return value

        class Optional(FunctionNode):
            kind, output_port = "optional", "text"

            def detect(self, value: object = "default") -> str:
                return repr(value)

        payload = {"value": {"number": 3}}
        self.assertIs(self.instance(Echo).execute({"value": payload})["result"], payload)
        optional = self.instance(Optional)
        self.assertEqual(optional.required_inputs(), set())
        self.assertEqual(optional.execute({}), {"text": "'default'"})
        self.assertEqual(optional.execute({"value": None}), {"text": "None"})

    def test_defaults_keyword_only_and_required_if_connected_keep_existing_contracts(self):
        class Format(FunctionNode):
            kind, output_port = "format", "text"
            required_if_connected_input_ports = ("suffix",)

            def detect(self, number: int, prefix: str = "#", *, suffix: str = "!") -> str:
                return f"{prefix}{number}{suffix}"

        node = self.instance(Format)
        self.assertEqual(Format.required_input_ports, ("number",))
        self.assertEqual(Format.required_inputs({"suffix": None}), {"number", "suffix"})
        self.assertEqual(node.execute({"number": 3}), {"text": "#3!"})
        self.assertEqual(node.execute({"number": 3, "prefix": "n", "suffix": "?"}), {"text": "n3?"})

    def test_all_supported_scalar_defaults_are_used_when_ports_are_omitted(self):
        class Scalars(FunctionNode):
            kind, output_port = "scalars", "values"

            def detect(self, count: int = 2, ratio: float = .5, enabled: bool = True,
                       name: str = "ready", tag: bytes = b"ok", *, empty: None = None) -> tuple:
                return count, ratio, enabled, name, tag, empty

        self.assertEqual(Scalars.required_inputs(), set())
        self.assertEqual(self.instance(Scalars).execute({}), {"values": (2, .5, True, "ready", b"ok", None)})

    def test_shared_container_instance_and_nonfinite_defaults_are_rejected(self):
        for default in ([], {}, (), frozenset(), bytearray(), object()):
            with self.subTest(default_type=type(default).__name__):
                def detect(self, value=default) -> object:
                    return value

                detect.__annotations__["value"] = type(default)
                with self.assertRaisesRegex(ValueError, "immutable scalar.*__init__ or config"):
                    type("SharedDefault", (FunctionNode,), dict(kind="shared_default", output_port="value", detect=detect))
        for default in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(default=default):
                def detect(self, value: float = default) -> float:
                    return value

                with self.assertRaisesRegex(ValueError, "finite"):
                    type("NonfiniteDefault", (FunctionNode,), dict(kind="nonfinite", output_port="value", detect=detect))

    def test_inheritance_and_forward_annotations_produce_independent_declarations(self):
        namespace = {"FunctionNode": FunctionNode, "Payload": FrameInput}
        exec("from __future__ import annotations\n"
             "class Parent(FunctionNode):\n"
             "    kind = 'parent'\n"
             "    output_port = 'frame'\n"
             "    def detect(self, frame: Payload) -> Payload:\n"
             "        return frame\n", namespace)
        parent = namespace["Parent"]

        class Child(parent):
            kind = "child"

        class Changed(parent):
            kind, output_port = "changed", "text"

            def detect(self, count: int = 2) -> str:
                return str(count)

        class Nested(FunctionNode):
            kind, output_port = "nested", "result"

            class Payload:
                pass

            def detect(self, item: "Payload") -> "Payload":
                return item

        self.assertEqual(parent.input_ports, {"frame": FrameInput})
        self.assertEqual(Child.input_ports, parent.input_ports)
        self.assertIsNot(Child.input_ports, parent.input_ports)
        self.assertEqual(Changed.input_ports, {"count": int})
        self.assertEqual(Changed.output_ports, {"text": str})
        self.assertEqual(self.instance(Changed).execute({}), {"text": "2"})
        payload = Nested.Payload()
        self.assertIs(self.instance(Nested).execute({"item": payload})["result"], payload)

    def test_invalid_signatures_and_annotations_fail_during_declaration_without_construction(self):
        cases = [
            "def detect(self, value) -> str: return str(value)",
            "def detect(self, value: int): return str(value)",
            "def detect(self, value: Any) -> str: return str(value)",
            "def detect(self, value: int) -> Any: return value",
            "def detect(self, value: list[int]) -> str: return str(value)",
            "def detect(self, value: int | str) -> str: return str(value)",
            "def detect(self, value: int, /) -> str: return str(value)",
            "def detect(self, *values: int) -> str: return str(values)",
            "def detect(self, **values: int) -> str: return str(values)",
            "async def detect(self, value: int) -> str: return str(value)",
            "async def detect(self, value: int) -> str: yield str(value)",
            "def detect(self, value: int) -> str: yield str(value)",
            "def detect(self, value: int = 'bad') -> str: return str(value)",
            "def detect(self, value: str = None) -> str: return value",
            "def detect(*, value: int) -> str: return str(value)",
            "def detect(self=None, value: int = 1) -> str: return str(value)",
            "def detect(self, value: 'UnknownType') -> str: return str(value)",
            "@staticmethod\n    def detect(value: int) -> str: return str(value)",
            "@classmethod\n    def detect(cls, value: int) -> str: return str(value)",
        ]
        for method in cases:
            with self.subTest(method=method), self.assertRaises(ValueError):
                exec("class Invalid(FunctionNode):\n"
                     "    kind = 'invalid'\n"
                     "    output_port = 'result'\n"
                     "    def __init__(self, *args): raise AssertionError('Must not construct')\n"
                     "    " + method + "\n", {"FunctionNode": FunctionNode, "Any": Any})

    def test_output_name_and_conflicting_declarations_are_rejected(self):
        for output_port in (None, "", " ", 1):
            with self.subTest(output_port=output_port), self.assertRaisesRegex(ValueError, "output_port"):
                type("Invalid", (FunctionAnalysis,), {"output_port": output_port})
        for attribute in ("input_type", "output_type", "input_ports", "output_ports", "required_input_ports"):
            with self.subTest(attribute=attribute), self.assertRaisesRegex(ValueError, "derives"):
                type("Invalid", (FunctionAnalysis,), {attribute: {}})

    def test_input_output_runtime_validation_and_port_copying_are_shared(self):
        class Number(FunctionNode):
            kind, output_port = "number", "text"

            def detect(self, number: int) -> str:
                return str(number)

        class WrongOutput(Number):
            def detect(self, number: int) -> str:
                return number

        node = self.instance(Number)
        with self.assertRaisesRegex(ValueError, "missing required inputs: number"):
            node.execute({})
        with self.assertRaisesRegex(ValueError, "declared named input ports"):
            node.execute({"other": 1})
        with self.assertRaisesRegex(TypeError, "input number has invalid runtime type"):
            node.execute({"number": "1"})
        with self.assertRaisesRegex(TypeError, "requires dict, got int"):
            node(1)
        with self.assertRaisesRegex(TypeError, "must return str, got int"):
            self.instance(WrongOutput).execute({"number": 1})
        Number.named_inputs().clear()
        Number.named_outputs().clear()
        self.assertEqual(Number.input_ports, {"number": int})
        self.assertEqual(Number.output_ports, {"text": str})


class FunctionGraphTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "assets/backend/pipeline.json"
        self.path.parent.mkdir(parents=True)
        self.manifest = dict(input={"queue_capacity": 1}, defaults={"confidence": .35, "device": "cpu"},
                             node_providers=[f"{__name__}:FunctionAnalysis"],
                             workflow=dict(nodes=[dict(id="analyze", kind=FunctionAnalysis.kind, config={},
                                                       connections={"frame": dict(node_id=None, port="frame")})],
                                           outputs={"analysis": dict(node_id="analyze", port="analysis")}))

    def manager(self):
        self.path.write_text(json.dumps(self.manifest), encoding="utf-8")
        return ComponentManager(Settings(root=self.root))

    def test_catalog_config_and_execution_match_legacy_without_constructing_at_discovery(self):
        with patch.object(FunctionAnalysis, "__init__", side_effect=AssertionError("Discovery must stay pure")):
            generated = self.manager().catalog()
        self.manifest["node_providers"] = [f"{__name__}:EquivalentLegacy"]
        self.assertEqual(self.manager().catalog(), generated)
        self.manifest["node_providers"] = [f"{__name__}:FunctionAnalysis"]
        self.manifest["workflow"]["nodes"][0]["config"] = {"marker": "configured"}
        manager = self.manager()
        analyzer = manager.create_analyzer(.35, 1)
        try:
            result = analyzer.analyze(object(), .25)
            self.assertEqual(result.persons, [dict(marker="configured")])
            self.assertEqual(result.timestamp, .25)
        finally:
            analyzer.close()
        self.manifest["workflow"]["nodes"][0]["config"] = {"marker": ""}
        with self.assertRaises(ValidationError):
            self.manager()

    def test_drop_in_discovery_resolves_future_annotations_and_skips_abstract_sdk_import(self):
        plugin = self.root / "custom.py"
        plugin.write_text(
            "from __future__ import annotations\n"
            "from server.nodes import AnalysisResult, FrameAnalysis, FrameInput, FunctionNode\n"
            "class Custom(FunctionNode):\n"
            "    kind = 'drop_in'\n"
            "    output_port = 'analysis'\n"
            "    def detect(self, frame: FrameInput) -> FrameAnalysis:\n"
            "        return FrameAnalysis(frame, AnalysisResult([], [], 'normal', frame.timestamp))\n", encoding="utf-8")
        self.manifest["node_providers"] = []
        self.manifest["node_paths"] = ["custom.py"]
        self.manifest["workflow"]["nodes"][0]["kind"] = "drop_in"
        manager = self.manager()
        self.assertEqual([item["kind"] for item in manager.catalog()], ["drop_in"])
        self.assertEqual(manager.catalog()[0]["input_ports"],
                         [dict(name="frame", type="FrameInput", accepted_types=["FrameInput"], required=True)])
        analyzer = manager.create_analyzer(.35, 1)
        try:
            self.assertEqual(analyzer.analyze(object(), .25).timestamp, .25)
        finally:
            analyzer.close()

    def test_graph_preserves_frame_provenance_timestamp_and_named_connection_checks(self):
        node = self.manifest["workflow"]["nodes"][0]
        for mode, error in (("frame", "different source frame"), ("timestamp", "timestamp")):
            with self.subTest(mode=mode):
                node["config"] = {"mode": mode}
                analyzer = self.manager().create_analyzer(.35, 1)
                try:
                    with self.assertRaisesRegex(ValueError, error):
                        analyzer.analyze(object(), .25)
                finally:
                    analyzer.close()
        node["config"] = {}
        node["connections"] = {"misspelled": dict(node_id=None, port="frame")}
        with self.assertRaisesRegex(ValueError, "undeclared input"):
            self.manager()
        node["connections"] = {"frame": dict(node_id=None, port="frame")}
        self.manifest["workflow"]["outputs"]["analysis"]["port"] = "misspelled"
        with self.assertRaisesRegex(ValueError, "Unknown output port"):
            self.manager()


if __name__ == "__main__":
    unittest.main()
