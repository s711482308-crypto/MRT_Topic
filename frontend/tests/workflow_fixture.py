"""Serve the same throwaway workflow to the editor contract test and its save step."""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend" / "src"))

from server.components.manager import ComponentManager
from server.core.config import Settings
from server.nodes import FrameAnalysis, FrameInput, WorkflowNode
from server.services.pipeline import PipelineService


class CustomAnalysis(FrameAnalysis):
    pass


class First(WorkflowNode):
    kind = "first"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": CustomAnalysis}

    def execute(self, inputs):
        raise AssertionError("Editing must not execute nodes")


class Tail(First):
    kind = "tail"
    input_ports = {"first": FrameAnalysis}


class Detached(First):
    kind = "detached"
    input_ports = {}


def main():
    payload = json.loads(sys.stdin.read() or "{}")
    workflow = dict(nodes=[
        dict(id="first", kind="first", connections={"frame": dict(node_id=None, port="frame")}),
        dict(id="tail", kind="tail", connections={"first": dict(node_id="first", port="analysis")}),
        dict(id="detached", kind="detached"),
    ], outputs={"analysis": dict(node_id="first", port="analysis")})
    config = dict(input={"queue_capacity": 1}, defaults={"confidence": .35, "device": "cpu"},
                  node_paths=[], node_providers=[f"__main__:{node.__name__}" for node in (First, Tail, Detached)],
                  workflow=payload.get("originalWorkflow", workflow))
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / "assets" / "backend" / "pipeline.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(config), encoding="utf-8")
        settings = Settings(root)
        service = PipelineService(settings)
        if sys.argv[1] == "load":
            document = service.snapshot(allow_unavailable_catalog=True)
            active = None if "originalWorkflow" in payload else ComponentManager(settings).active_order
            print(json.dumps(dict(document=document, active=active)))
        else:
            _, components = service.replace(payload["configuration"], payload["revision"])
            print(json.dumps(dict(active=components.active_order, document=service.snapshot())))


if __name__ == "__main__":
    main()
