"""Alert and event policy is an independently replaceable dataflow node."""

from server.nodes import FrameAnalysis, WorkflowNode

from .config import ThreatConfig
from .events import ThreatEvents
from .signals import SignalAlertPolicy, assess_threat


class ThreatEventsNode(WorkflowNode[dict, FrameAnalysis]):
    kind = "threat_events"
    title_key = "nodes.threat_events.title"
    category_key = "nodes.threat_events.category"
    category = "policy"
    config_type = ThreatConfig
    input_ports = {"analysis": FrameAnalysis, "actions": FrameAnalysis}
    output_ports = {"analysis": FrameAnalysis}
    required_input_ports = ("analysis",)
    required_if_connected_input_ports = ("actions",)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.policy, self.events = SignalAlertPolicy(config.levels), ThreatEvents()

    def _invoke(self, inputs: dict) -> FrameAnalysis:
        return self.detect(**inputs)

    def detect(self, analysis: FrameAnalysis, actions: FrameAnalysis | None = None) -> FrameAnalysis:
        return assess_threat(analysis, self.policy, self.events, actions)
