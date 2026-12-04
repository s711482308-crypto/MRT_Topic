"""Typed node computation stays separate from graph input and output routing."""

import unittest
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from server.nodes import NodeConfig, WorkflowNode

T = TypeVar("T")
U = TypeVar("U")


class GenericNode(WorkflowNode[T, U], Generic[T, U]):
    pass


class NumberToText(GenericNode[int, str]):
    kind = "number_to_text"
    input_ports = {"number": int}
    output_ports = {"text": str}

    def detect(self, data):
        return str(data)


class LegacyNode(WorkflowNode):
    kind = "legacy_node"
    input_ports = {"number": int}
    output_ports = {"text": str}

    def execute(self, inputs):
        return {"text": str(inputs["number"])}


class NodeSDKTests(unittest.TestCase):
    @staticmethod
    def instance(node_type):
        # Context is intentionally unused: pure computation must not need an app.
        return node_type(NodeConfig(), None)

    def test_generic_types_resolve_through_indirect_and_concrete_inheritance(self):
        class Child(NumberToText):
            pass

        self.assertIs(NumberToText.input_type, int)
        self.assertIs(NumberToText.output_type, str)
        self.assertIs(Child.input_type, int)
        self.assertIs(Child.output_type, str)
        node = self.instance(Child)
        self.assertEqual(node(7), "7")
        self.assertEqual(node.execute({"number": 8}), {"text": "8"})

    def test_explicit_type_overrides_are_preserved_by_descendants(self):
        class Explicit(WorkflowNode[T, str], Generic[T]):
            input_type = object

        class Concrete(Explicit[int]):
            pass

        class OwnOverride(NumberToText):
            input_type = float

        self.assertIs(Concrete.input_type, object)
        self.assertIs(Concrete.output_type, str)
        self.assertIs(OwnOverride.input_type, float)
        self.assertIs(OwnOverride.output_type, str)

    def test_unspecialized_and_any_generics_do_not_invent_runtime_types(self):
        class Untyped(WorkflowNode[Any, str]):
            kind = "untyped"

        self.assertIsNone(GenericNode.input_type)
        self.assertIsNone(Untyped.input_type)
        with self.assertRaisesRegex(TypeError, "concrete input_type and output_type"):
            self.instance(Untyped)(1)

    def test_direct_computation_rejects_wrong_input_and_output(self):
        node = self.instance(NumberToText)
        with self.assertRaisesRegex(TypeError, "requires int, got str"):
            node("7")

        class WrongOutput(NumberToText):
            def detect(self, data):
                return data

        with self.assertRaisesRegex(TypeError, "must return str, got int"):
            self.instance(WrongOutput)(7)

    def test_adaptation_precedes_typed_computation(self):
        @dataclass
        class Pair:
            left: int
            right: int

        class AddPair(WorkflowNode[Pair, int]):
            kind = "add_pair"
            input_ports = {"left": int, "right": int}
            output_ports = {"sum": int}

            def adapt_input(self, data):
                return Pair(data["left"], data["right"])

            def detect(self, data):
                return data.left + data.right

        node = self.instance(AddPair)
        self.assertEqual(node(Pair(3, 4)), 7)
        self.assertEqual(node.execute({"left": 3, "right": 4}), {"sum": 7})
        with self.assertRaisesRegex(ValueError, "missing required inputs: right"):
            node.execute({"left": 3})
        with self.assertRaisesRegex(TypeError, "input right has invalid runtime type"):
            node.execute({"left": 3, "right": "4"})
        with self.assertRaisesRegex(ValueError, "declared named input ports"):
            node.execute({"left": 3, "right": 4, "other": 5})

    def test_multiple_output_projection_can_omit_a_branch_without_recomputing(self):
        class Branch(WorkflowNode[int, bool]):
            kind = "branch"
            input_ports = {"number": int}
            output_ports = {"positive": bool, "other": bool}

            def __init__(self, config, context):
                super().__init__(config, context)
                self.calls = 0

            def detect(self, data):
                self.calls += 1
                return data > 0

            @classmethod
            def output_values(cls, output):
                return {"positive" if output else "other": output}

        node = self.instance(Branch)
        self.assertEqual(node.execute({"number": 2}), {"positive": True})
        self.assertEqual(node.calls, 1)
        self.assertEqual(node.execute({"number": -2}), {"other": False})
        self.assertEqual(node.calls, 2)

        class Unrouted(NumberToText):
            output_ports = {"first": str, "second": str}

        with self.assertRaisesRegex(NotImplementedError, "implement output_values"):
            self.instance(Unrouted).execute({"number": 1})

    def test_named_declarations_are_copies_and_conditional_requirements_stay_sets(self):
        class OptionalPair(WorkflowNode[dict, int]):
            input_ports = {"left": int, "right": (int, float)}
            output_ports = {"sum": int}
            required_input_ports = ("left",)
            required_if_connected_input_ports = ("right",)

        inputs = OptionalPair.named_inputs()
        self.assertEqual(inputs, {"left": (int,), "right": (int, float)})
        inputs.pop("left")
        self.assertIn("left", OptionalPair.input_ports)
        outputs = OptionalPair.named_outputs()
        outputs.clear()
        self.assertEqual(OptionalPair.output_ports, {"sum": int})
        self.assertEqual(OptionalPair.required_inputs(), {"left"})
        self.assertEqual(OptionalPair.required_inputs({"right": None}), {"left", "right"})

    def test_legacy_execute_only_nodes_keep_working(self):
        node = self.instance(LegacyNode)
        self.assertEqual(node.execute({"number": 9}), {"text": "9"})
        with self.assertRaisesRegex(TypeError, "concrete input_type and output_type"):
            node(9)


if __name__ == "__main__":
    unittest.main()
