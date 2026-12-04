"""Alert and event policy is an independently replaceable dataflow node."""

from server.nodes import FrameAnalysis, FunctionNode

from .config import ThreatConfig
from .events import ThreatEvents
from .signals import SignalAlertPolicy, assess_threat


class ThreatEventsNode(FunctionNode):
    kind = "threat_events"
    title_key = "nodes.threat_events.title"
    category_key = "nodes.threat_events.category"
    category = "policy"
    config_type = ThreatConfig
    output_port = "analysis"

    def __init__(self, config, context):
        super().__init__(config, context)
        self.policy, self.events = SignalAlertPolicy(config.levels), ThreatEvents()

    def detect(self, analysis: FrameAnalysis) -> FrameAnalysis:
        return assess_threat(analysis, self.policy, self.events)
