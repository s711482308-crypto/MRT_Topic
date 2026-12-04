"""Reusable typed node declarations and graph configuration fixtures."""

import json
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from pydantic import Field
from server.core.config import Settings
from server.nodes import (
    AnalysisResult,
    Detection,
    DetectionBatch,
    FrameAnalysis,
    FrameInput,
    NodeConfig,
    PersonTracks,
    WorkflowNode,
)


class DetectorConfig(NodeConfig):
    confidence: float = Field(default=.5, ge=0, le=1)
    stride: int = Field(default=2, ge=1)
    labels: list[str] = Field(default_factory=lambda: ["person"])


class DetectorNode(WorkflowNode):
    kind = "test_detection"
    config_type = DetectorConfig
    input_ports = {"frame": FrameInput}
    output_ports = {"detections": DetectionBatch}
    capabilities = ("person_detection",)
    created = []

    def __init__(self, config, context):
        super().__init__(config, context)
        self.calls = self.prepared = self.closed = 0
        type(self).created.append(self)

    def prepare(self):
        self.prepared += 1

    def execute(self, inputs):
        self.calls += 1
        return {"detections": DetectionBatch(inputs["frame"], [Detection("person", (1, 1, 20, 30),
                                                                           self.config.confidence)])}

    def close(self):
        self.closed += 1


class TrackNode(DetectorNode):
    kind = "test_tracking"
    input_ports = {"detections": DetectionBatch}
    output_ports = {"tracks": PersonTracks}
    capabilities = ("tracking",)

    def execute(self, inputs):
        self.calls += 1
        batch = inputs["detections"]
        return {"tracks": PersonTracks(batch.frame, [dict(id=self.calls, bbox=list(item.bbox),
                                                         confidence=item.confidence, holder=False, marked=False)
                                                    for item in batch.detections])}


class FinalNode(DetectorNode):
    kind = "test_final"
    input_ports = {"tracks": PersonTracks}
    output_ports = {"analysis": FrameAnalysis}
    capabilities = ()

    def execute(self, inputs):
        self.calls += 1
        tracks = inputs["tracks"]
        return {"analysis": FrameAnalysis(tracks.frame, AnalysisResult(tracks.persons, [], "normal",
                                                                        tracks.frame.timestamp))}


class JoinNode(FinalNode):
    kind = "test_join"
    input_ports = {"left": PersonTracks, "right": PersonTracks}

    def execute(self, inputs):
        self.asserted_same_input = inputs["left"] is inputs["right"]
        return super().execute({"tracks": inputs["left"]})


class OmitNode(DetectorNode):
    kind = "test_omit"
    output_ports = {"tracks": PersonTracks}

    def execute(self, inputs):
        self.calls += 1
        return {}


class OptionalNode(FinalNode):
    kind = "test_optional"
    input_ports = {"frame": FrameInput, "branch": FrameAnalysis}
    required_input_ports = ("frame",)

    def execute(self, inputs):
        self.calls += 1
        self.received = set(inputs)
        frame = inputs["frame"]
        return {"analysis": FrameAnalysis(frame, AnalysisResult([], [], "normal", frame.timestamp))}


class ConnectedOptionalNode(OptionalNode):
    kind = "test_connected_optional"
    required_if_connected_input_ports = ("branch",)


class SharedNode(DetectorNode):
    kind = "test_shared"
    scope = "group"
    input_ports = {"analysis": FrameAnalysis}
    output_ports = {"analysis": FrameAnalysis}
    capabilities = ("multicamera_tracking",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.lock = threading.Lock()

    def execute(self, inputs):
        with self.lock:
            self.calls += 1
            return {"analysis": inputs["analysis"]}


class RelayNode(DetectorNode):
    kind = "test_relay"
    output_ports = {"frame": FrameInput}

    def execute(self, inputs):
        self.calls += 1
        return {"frame": inputs["frame"]}


class BadConfig(NodeConfig):
    mode: str = "type"


class BadOutputNode(WorkflowNode):
    kind = "test_bad_output"
    config_type = BadConfig
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def execute(self, inputs):
        frame = inputs["frame"]
        if self.config.mode == "type":
            return {"analysis": 1}
        if self.config.mode == "port":
            return {"undeclared": frame}
        observed = replace(frame, capture_timestamp=123) if self.config.mode == "stamp" else frame
        timestamp = frame.timestamp + 1 if self.config.mode == "time" else frame.timestamp
        return {"analysis": FrameAnalysis(observed, AnalysisResult([], [], "normal", timestamp))}


class ResourceConfig(NodeConfig):
    model_path: str = "unused.onnx"


class UnusedNode(BadOutputNode):
    kind = "test_unused"
    config_type = ResourceConfig
    resource_fields = ("model_path",)

    def __init__(self, config, context):
        raise AssertionError("Unconnected nodes must not be constructed")


class BareResultNode(BadOutputNode):
    kind = "test_bare_result"
    output_ports = {"analysis": AnalysisResult}

    def execute(self, inputs):
        return {"analysis": AnalysisResult([], [], "normal", inputs["frame"].timestamp)}


class TypoOptionalNode(OptionalNode):
    kind = "test_typo_optional"
    required_if_connected_input_ports = ("misspelled_branch",)


class RequiredNestedConfig(NodeConfig):
    model_path: str
    motion: DetectorConfig = Field(default_factory=DetectorConfig)


class RequiredNestedNode(UnusedNode):
    kind = "test_required_nested"
    config_type = RequiredNestedConfig


class RollbackConfig(NodeConfig):
    name: str
    close_fails: bool = False
    constructor_fails: bool = False


class RollbackNode(RelayNode):
    kind = "test_rollback_source"
    config_type = RollbackConfig

    def __init__(self, config, context):
        super().__init__(config, context)
        if config.constructor_fails:
            raise RuntimeError("original constructor failure")

    def close(self):
        self.closed += 1
        if self.config.close_fails:
            raise RuntimeError("cleanup failure")


class RollbackSharedNode(RollbackNode):
    kind = "test_rollback_group"
    scope = "group"


PROVIDERS = [DetectorNode, TrackNode, FinalNode, JoinNode, OmitNode, OptionalNode,
             ConnectedOptionalNode, SharedNode, RelayNode, BadOutputNode, UnusedNode]


def connection(node_id, port):
    return dict(node_id=node_id, port=port)


def specification(identifier, kind, connections, config=None):
    return dict(id=identifier, kind=kind, config=config or {}, connections=connections)


def configuration():
    return dict(input={"queue_capacity": 3}, defaults={"confidence": .35, "device": "cpu"},
                metadata={"classes": ["person"]},
                node_providers=[f"{__name__}:{provider.__name__}" for provider in PROVIDERS],
                workflow=dict(nodes=[
                    specification("detect", DetectorNode.kind, {"frame": connection(None, "frame")}),
                    specification("track", TrackNode.kind, {"detections": connection("detect", "detections")}),
                    specification("final", FinalNode.kind, {"tracks": connection("track", "tracks")})],
                    outputs={"analysis": connection("final", "analysis")}))


EXTERNAL_NODE = '''from server.nodes import AnalysisResult, FrameAnalysis, FrameInput, WorkflowNode

class ExternalNode(WorkflowNode):
    kind = "external_one"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}
    marker = "first"

    def execute(self, inputs):
        frame = inputs["frame"]
        return {"analysis": FrameAnalysis(frame, AnalysisResult([{"id": 1, "marker": self.marker}], [], "normal", frame.timestamp))}
'''


class ComponentFixture:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.path = self.root / "assets" / "backend" / "pipeline.json"
        self.path.parent.mkdir(parents=True)
        self.manifest = configuration()
        DetectorNode.created.clear()

    def tearDown(self):
        self.temporary.cleanup()

    def settings(self):
        self.path.write_text(json.dumps(self.manifest), encoding="utf-8")
        return Settings(root=self.root)
