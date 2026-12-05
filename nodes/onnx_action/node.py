"""Temporal sampling and action enrichment consuming an explicit model."""

from server.nodes import (
    ActionModel,
    AnalysisResult,
    FrameAnalysis,
    ModelWorker,
    PersonTracks,
    WorkflowNode,
)

from .compat import normalize_legacy
from .config import ActionConfig
from .recognizer import ActionAnalyzer, analyze_actions


class OnnxActionNode(WorkflowNode[dict, FrameAnalysis]):
    kind = "onnx_action"
    title_key = "nodes.onnx_action.title"
    category_key = "nodes.onnx_action.category"
    category = "action"
    config_type = ActionConfig
    input_ports = {"analysis": (FrameAnalysis, PersonTracks), "model": ActionModel}
    output_ports = {"analysis": FrameAnalysis}
    capabilities = ("action_detection",)
    normalize_spec = staticmethod(normalize_legacy)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.worker = ModelWorker(
            lambda model: ActionAnalyzer(model=model, options=config.model_dump(exclude_none=True)),
            prepare=lambda recognizer: recognizer.prepare())

    def _invoke(self, inputs: dict) -> FrameAnalysis:
        return self.detect(**inputs)

    def detect(self, analysis: FrameAnalysis | PersonTracks, model: ActionModel) -> FrameAnalysis:
        if isinstance(analysis, PersonTracks):
            frame = analysis.frame
            analysis = FrameAnalysis(frame, AnalysisResult(analysis.persons, [], "unknown", frame.timestamp))
        return analyze_actions(analysis, self.worker.get(model))

    def action_status(self):
        return self.worker.value.status() if self.worker.value is not None else None

    def close(self):
        self.worker.close()
