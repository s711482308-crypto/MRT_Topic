"""Drop-in packages, immutable source snapshots and public workflow API coverage."""

import json
import shutil
import sys
import tempfile
import threading
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from server.app import create_app
from server.components.manager import ComponentManager
from server.core.config import Settings
from server.nodes.loader import _SnapshotLoader
from server.nodes.registry import NodeRegistry

PACKAGE_CONFIG = '''from pydantic import Field
from server.nodes import NodeConfig

class Inputs(NodeConfig):
    marker: str = Field(default="package", min_length=1)
    offset: int = Field(default=0, ge=0)
'''

PACKAGE_LOGIC = '''from server.nodes import FrameAnalysis, FrameInput, WorkflowNode

GENERATION = "first"

def summarize(marker, offset):
    return dict(id=offset + 1, label=f"{marker}:{GENERATION}", bbox=[1, 1, 20, 30],
                confidence=.9, holder=False, marked=False)

class HiddenNode(WorkflowNode):
    kind = "unexported_support_node"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def execute(self, inputs):
        raise AssertionError("Support implementation is not a public node")
'''

PACKAGE_NODE = '''from server.nodes import AnalysisResult, FrameAnalysis, FrameInput, WorkflowNode
from .config import Inputs

class DropInNode(WorkflowNode):
    kind = "KIND"
    title = "New package analysis"
    category = "custom"
    config_type = Inputs
    input_ports = {"image": FrameInput}
    output_ports = {"result": FrameAnalysis}
    capabilities = ("person_detection",)
    constructions = 0

    def __init__(self, config, context):
        super().__init__(config, context)
        type(self).constructions += 1

    def execute(self, inputs):
        from .logic import summarize
        frame = inputs["image"]
        person = summarize(self.config.marker, self.config.offset)
        return {"result": FrameAnalysis(frame, AnalysisResult([person], [], "normal", frame.timestamp))}
'''

PACKAGE_INIT = '''from .node import DropInNode
from .logic import HiddenNode

__all__ = ["DropInNode"]
'''


def workflow(kind, config=None):
    return dict(nodes=[dict(id="analysis", kind=kind, config=config or {},
                            connections={"image": dict(node_id=None, port="frame")})],
                outputs={"analysis": dict(node_id="analysis", port="result")})


class NodeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.path = self.root / "assets" / "backend" / "pipeline.json"
        self.path.parent.mkdir(parents=True)
        self.package("base", "discovery_base")
        self.manifest = dict(input={"queue_capacity": 2}, defaults={"confidence": .35, "device": "cpu"},
                             node_paths=["nodes"], node_providers=[], workflow=workflow("discovery_base"))
        self.write_manifest()

    def tearDown(self):
        self.temporary.cleanup()

    def write_manifest(self):
        self.path.write_text(json.dumps(self.manifest), encoding="utf-8")
        return Settings(root=self.root)

    def package(self, name, kind):
        directory = self.root / "nodes" / name
        directory.mkdir(parents=True)
        for filename, source in (("__init__.py", PACKAGE_INIT), ("config.py", PACKAGE_CONFIG),
                                 ("logic.py", PACKAGE_LOGIC), ("node.py", PACKAGE_NODE.replace("KIND", kind))):
            (directory / filename).write_text(source, encoding="utf-8")
        return directory

    def video(self):
        path = self.root / "input.avi"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (64, 48))
        self.assertTrue(writer.isOpened())
        try:
            for _ in range(6):
                writer.write(np.zeros((48, 64, 3), dtype=np.uint8))
        finally:
            writer.release()
        return path

    def test_drop_in_package_reloads_applies_and_executes_through_public_api_then_can_be_removed(self):
        app = create_app(Settings(root=self.root))
        video = self.video()
        with TestClient(app) as client:
            original = client.get("/api/pipeline")
            self.assertEqual(original.status_code, 200, original.text)
            self.assertEqual({item["kind"] for item in original.json()["catalog"]}, {"discovery_base"})
            added = self.package("new_analysis", "drop_in_analysis")
            before = self.path.read_bytes()
            discovered = client.post("/api/pipeline/reload", json={})
            self.assertEqual(discovered.status_code, 200, discovered.text)
            self.assertEqual(self.path.read_bytes(), before)
            catalog = {item["kind"]: item for item in discovered.json()["catalog"]}
            self.assertEqual(set(catalog), {"discovery_base", "drop_in_analysis"})
            descriptor = catalog["drop_in_analysis"]
            self.assertEqual(descriptor["default_config"], dict(marker="package", offset=0))
            self.assertEqual(descriptor["config_schema"]["properties"]["offset"]["minimum"], 0)
            self.assertEqual(descriptor["input_ports"], [dict(name="image", type="FrameInput",
                                                             accepted_types=["FrameInput"], required=True)])
            self.assertEqual(descriptor["output_ports"], [dict(name="result", type="FrameAnalysis")])
            configuration = discovered.json()["configuration"]
            configuration["workflow"] = workflow("drop_in_analysis", dict(marker="configured", offset=40))
            saved = client.put("/api/pipeline", json=dict(configuration=configuration,
                                                          revision=discovered.json()["revision"]))
            self.assertEqual(saved.status_code, 200, saved.text)
            provider = app.state.service.components.registry.providers["drop_in_analysis"]
            self.assertEqual(provider.constructions, 0, "Discovery, schema and apply must not construct algorithms")
            uploaded = client.post("/api/sources", files={"file": ("input.avi", video.read_bytes())})
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            source_id = uploaded.json()["id"]
            started = client.post("/api/runs", json=dict(source_id=source_id, frame_stride=1))
            self.assertEqual(started.status_code, 201, started.text)
            run = app.state.runs.get(started.json()["id"])
            run.thread.join(timeout=5)
            result = client.get(f"/api/runs/{run.data['id']}").json()
            self.assertEqual(result["state"], "completed", result)
            self.assertEqual(result["processed_frames"], 6)
            self.assertEqual(result["persons"][0]["id"], 41)
            self.assertEqual(result["persons"][0]["label"], "configured:first")
            self.assertEqual(provider.constructions, 1)
            self.assertEqual(run.metadata_for(1)["persons"][0]["label"], "configured:first")

            self.assertTrue(added.resolve().is_relative_to(self.root))
            shutil.rmtree(added)
            removed = client.post("/api/pipeline/reload", json={})
            self.assertEqual(removed.status_code, 200, removed.text)
            self.assertEqual({item["kind"] for item in removed.json()["catalog"]}, {"discovery_base"})
            self.assertEqual(removed.json()["configuration"]["workflow"]["nodes"][0]["kind"], "drop_in_analysis")
            invalid = client.put("/api/pipeline", json=dict(configuration=removed.json()["configuration"],
                                                            revision=removed.json()["revision"]))
            self.assertEqual(invalid.status_code, 422)
            repaired = removed.json()["configuration"]
            repaired["workflow"] = workflow("discovery_base")
            response = client.put("/api/pipeline", json=dict(configuration=repaired,
                                                             revision=removed.json()["revision"]))
            self.assertEqual(response.status_code, 200, response.text)
            started = client.post("/api/runs", json=dict(source_id=source_id))
            self.assertEqual(started.status_code, 201, started.text)
            restored = app.state.runs.get(started.json()["id"])
            restored.thread.join(timeout=5)
            self.assertEqual(restored.snapshot()["state"], "completed", restored.snapshot())
            self.assertEqual(restored.snapshot()["persons"][0]["label"], "package:first")

    def test_direct_package_path_honors_exports_and_preserves_shared_internal_data_types(self):
        package = self.root / "nodes" / "typed"
        package.mkdir()
        (package / "__init__.py").write_text(
            "from .producer import Producer\nfrom .consumer import Consumer\n__all__ = ['Producer', 'Consumer']\n",
            encoding="utf-8")
        (package / "types.py").write_text(
            "from dataclasses import dataclass\nfrom server.nodes import FrameInput\n"
            "@dataclass(frozen=True)\nclass Packet:\n    frame: FrameInput\n", encoding="utf-8")
        (package / "producer.py").write_text(
            "from server.nodes import FrameInput, WorkflowNode\nfrom .types import Packet\n"
            "class Producer(WorkflowNode):\n    kind = 'typed_producer'\n"
            "    input_ports = {'image': FrameInput}\n    output_ports = {'packet': Packet}\n"
            "    def execute(self, inputs):\n        return {'packet': Packet(inputs['image'])}\n", encoding="utf-8")
        (package / "consumer.py").write_text(
            "from server.nodes import AnalysisResult, FrameAnalysis, WorkflowNode\nfrom .types import Packet\n"
            "class Consumer(WorkflowNode):\n    kind = 'typed_consumer'\n"
            "    input_ports = {'packet': Packet}\n    output_ports = {'result': FrameAnalysis}\n"
            "    def execute(self, inputs):\n        frame = inputs['packet'].frame\n"
            "        return {'result': FrameAnalysis(frame, AnalysisResult([], [], 'normal', frame.timestamp))}\n",
            encoding="utf-8")
        self.manifest["node_paths"] = ["nodes/typed"]
        self.manifest["workflow"] = dict(nodes=[
            dict(id="first", kind="typed_producer", config={},
                 connections={"image": dict(node_id=None, port="frame")}),
            dict(id="final", kind="typed_consumer", config={},
                 connections={"packet": dict(node_id="first", port="packet")})],
            outputs={"analysis": dict(node_id="final", port="result")})
        manager = ComponentManager(self.write_manifest())
        producer, consumer = (manager.registry.providers[kind] for kind in ("typed_producer", "typed_consumer"))
        self.assertIs(producer.output_ports["packet"], consumer.input_ports["packet"])
        analyzer = manager.create_analyzer(.5)
        try:
            self.assertEqual(analyzer.analyze(None, 1).timestamp, 1)
        finally:
            analyzer.close()

    def test_fingerprint_and_execution_use_one_capture_of_each_source_file(self):
        package = self.root / "nodes" / "base"
        changed = package / "logic.py"
        reads = Counter()
        original_read = Path.read_bytes

        def read_once(path):
            value = original_read(path)
            if path.parent == package and path.suffix == ".py":
                reads[path.name] += 1
            if path == changed and reads[path.name] == 1:
                path.write_text(PACKAGE_LOGIC.replace('"first"', '"later"'), encoding="utf-8")
            return value

        with patch.object(Path, "read_bytes", read_once):
            original = ComponentManager(Settings(root=self.root))
        self.assertEqual(reads, dict.fromkeys(("__init__.py", "config.py", "logic.py", "node.py"), 1))
        refreshed = ComponentManager(Settings(root=self.root))
        self.assertIsNot(original.registry.providers["discovery_base"], refreshed.registry.providers["discovery_base"])
        first, later = original.create_analyzer(.5), refreshed.create_analyzer(.5)
        try:
            self.assertEqual(first.analyze(None, 0).persons[0]["label"], "package:first")
            self.assertEqual(later.analyze(None, 0).persons[0]["label"], "package:later")
        finally:
            first.close()
            later.close()

    def test_concurrent_reload_waits_for_complete_package_and_reuses_type_identity(self):
        entered, release = threading.Event(), threading.Event()
        execute = _SnapshotLoader.exec_module

        def delay(loader, module):
            if module.__name__ == loader.namespace:
                entered.set()
                if not release.wait(timeout=3):
                    raise TimeoutError("Test did not release package initialization")
            return execute(loader, module)

        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(_SnapshotLoader, "exec_module", delay):
            try:
                first = pool.submit(NodeRegistry, Settings(root=self.root))
                self.assertTrue(entered.wait(timeout=2))
                second = pool.submit(NodeRegistry, Settings(root=self.root))
                with self.assertRaises(TimeoutError):
                    second.result(timeout=.05)
                release.set()
                first_provider = first.result(timeout=3).providers["discovery_base"]
                second_provider = second.result(timeout=3).providers["discovery_base"]
                self.assertIs(first_provider, second_provider)
                self.assertIs(first_provider.config_type, second_provider.config_type)
            finally:
                release.set()

    def test_failed_package_import_removes_its_partial_modules(self):
        initializer = self.root / "nodes" / "base" / "__init__.py"
        initializer.write_text(PACKAGE_INIT + '\nraise RuntimeError("broken package")\n', encoding="utf-8")
        before = set(sys.modules)
        with self.assertRaisesRegex(RuntimeError, "broken package"):
            NodeRegistry(Settings(root=self.root))
        self.assertFalse([name for name in set(sys.modules) - before if name.startswith("mrt_external_")])
        initializer.write_text(PACKAGE_INIT, encoding="utf-8")
        self.assertEqual(set(NodeRegistry(Settings(root=self.root)).providers), {"discovery_base"})


if __name__ == "__main__":
    unittest.main()
