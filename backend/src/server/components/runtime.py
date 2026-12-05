"""Execute compiled graphs and own source/group node lifetimes for one job."""

import logging
import math
import threading

from ..types.components import BaseFrameAnalyzer
from ..types.contracts import AnalysisResult
from ..types.workflow import (
    DetectionBatch,
    FrameAnalysis,
    FrameInput,
    PersonFeatures,
    PersonTracks,
)

FRAME_VALUES = (DetectionBatch, PersonTracks, PersonFeatures, FrameAnalysis)
logger = logging.getLogger(__name__)


class SourceProgress:
    """Track original observation time for the finite set of active group members."""

    def __init__(self, source_ids):
        self._times = dict.fromkeys(source_ids, -math.inf)
        self._lock = threading.Lock()

    def observe(self, source_id, timestamp):
        with self._lock:
            self._times[source_id] = max(self._times[source_id], timestamp)
            return self._times.copy()

    def finish(self, source_id):
        with self._lock:
            self._times.pop(source_id, None)


class WorkflowJob:
    """Only nodes declaring group scope share state between the source graphs."""

    def __init__(self, manager, *, source_count: int | None = None, source_ids=None, output=None):
        self.manager = manager
        self.output = manager.definition.outputs["analysis"] if output is None else output
        self.node_order = manager.active_order if output is None else manager.order_for_output(output)
        self.source_count = source_count if source_ids is None else len(source_ids)
        self.source_progress = None if source_ids is None else SourceProgress(source_ids)
        self._lock = threading.RLock()
        self.shared = {}
        self.prepared = set()
        self._closed = False

    def create_analyzer(self, confidence, frame_stride=2, *, owns_job=False):
        with self._lock:
            if self._closed:
                raise RuntimeError("Workflow job is closed")
            nodes = {}
            try:
                for identifier in self.node_order:
                    spec = self.manager.nodes[identifier]
                    if identifier in self.shared:
                        nodes[identifier] = self.shared[identifier]
                        continue
                    config = spec.config.model_copy(deep=True)
                    context = self.manager.node_context(spec.provider, confidence, frame_stride,
                                                        source_count=self.source_count,
                                                        source_progress=self.source_progress)
                    node = spec.provider(config, context)
                    if spec.provider.scope == "group":
                        self.shared[identifier] = node
                    nodes[identifier] = node
            except Exception:
                for identifier, node in reversed(list(nodes.items())):
                    if identifier not in self.shared:
                        try:
                            node.close()
                        except Exception:
                            logger.exception("Workflow node failed to roll back after construction failed")
                raise
        return GraphAnalyzer(self, nodes, owns_job)

    def prepare_shared(self, identifier):
        with self._lock:
            if self._closed:
                raise RuntimeError("Workflow job is closed")
            if identifier not in self.prepared:
                self.shared[identifier].prepare()
                self.prepared.add(identifier)

    def execute_shared(self, identifier, inputs):
        with self._lock:
            if self._closed:
                raise RuntimeError("Workflow job is closed")
            return self.shared[identifier].execute(inputs)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            failure = None
            for node in reversed(list(self.shared.values())):
                try:
                    node.close()
                except Exception as exc:
                    failure = failure or exc
            self.shared.clear()
            if failure is not None:
                raise failure


class GraphAnalyzer(BaseFrameAnalyzer):
    def __init__(self, job, nodes, owns_job):
        self.job, self.nodes, self.owns_job = job, nodes, owns_job
        self._closed = False
        self._sequence = 0

    def prepare(self):
        for identifier, node in self.nodes.items():
            if node.scope == "group":
                self.job.prepare_shared(identifier)
            else:
                node.prepare()

    def analyze_packet(self, packet, source_id, group_id=None):
        return self._analysis_result(self.execute_packet(packet, source_id, group_id), packet.timestamp)

    def execute_packet(self, packet, source_id, group_id=None):
        """Run the job's selected output with the normal per-frame validation."""
        frame = FrameInput(packet.frame, packet.timestamp, source_id, packet.index,
                           packet.capture_timestamp, group_id)
        return self._execute(frame)

    def analyze(self, frame, timestamp):
        self._sequence += 1
        value = self._execute(FrameInput(frame, timestamp, "source", self._sequence))
        return self._analysis_result(value, timestamp)

    @staticmethod
    def _analysis_result(value, timestamp):
        if value is None:
            return AnalysisResult([], [], "unknown", timestamp)
        if not isinstance(value, FrameAnalysis):
            raise ValueError("Workflow analysis requires a FrameAnalysis output")
        return value.result

    @staticmethod
    def _validate_frame(value, frame):
        if isinstance(value, FrameAnalysis) and value.result.timestamp != value.frame.timestamp:
            raise ValueError("Workflow analysis timestamp does not match its source frame")
        if isinstance(value, FrameInput):
            observed = value
        elif isinstance(value, FRAME_VALUES):
            observed = value.frame
        else:
            return
        if observed.identity != frame.identity:
            raise ValueError("Workflow node returned data belonging to a different source frame")

    def _execute(self, frame):
        if self._closed:
            raise RuntimeError("Workflow analyzer is closed")
        if not math.isfinite(frame.timestamp) or frame.timestamp < 0:
            raise ValueError("Source timestamp must be finite and non-negative")
        values = {(None, "frame"): frame}
        for identifier, node in self.nodes.items():
            spec = self.job.manager.nodes[identifier]
            inputs = {name: values[(connection.node_id, connection.port)]
                      for name, connection in spec.connections.items()
                      if (connection.node_id, connection.port) in values}
            if not node.required_inputs(spec.connections) <= set(inputs):
                continue
            for name, value in inputs.items():
                declaration = node.named_inputs()[name]
                if not isinstance(value, declaration):
                    raise ValueError(f"Node {identifier} input {name} has invalid runtime type")
                self._validate_frame(value, frame)
            outputs = (self.job.execute_shared(identifier, inputs) if node.scope == "group"
                       else node.execute(inputs))
            if not isinstance(outputs, dict) or not set(outputs) <= set(node.named_outputs()):
                raise ValueError(f"Node {identifier} returned undeclared output ports")
            for name, value in outputs.items():
                if not isinstance(value, node.named_outputs()[name]):
                    raise ValueError(f"Node {identifier} output {name} has invalid runtime type")
                self._validate_frame(value, frame)
                values[(identifier, name)] = value
        return values.get((self.job.output.node_id, self.job.output.port))

    def metrics(self):
        result = {}
        for node in self.nodes.values():
            result.update(node.metrics())
        return result

    def action_status(self):
        return next((status for node in self.nodes.values() if (status := node.action_status()) is not None), None)

    def close(self):
        if self._closed:
            return
        self._closed = True
        failure = None
        for node in reversed(list(self.nodes.values())):
            if node.scope == "source":
                try:
                    node.close()
                except Exception as exc:
                    failure = failure or exc
        if self.owns_job:
            try:
                self.job.close()
            except Exception as exc:
                failure = failure or exc
        if failure is not None:
            raise failure
