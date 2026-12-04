"""A quiet workbench shares one change-only control stream across all runs."""

import asyncio
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from server.api.updates import send_workbench_updates
from server.app import create_app
from server.core.config import Settings
from server.services.workbench_state import WorkbenchState
from test_pipeline import configuration


def view():
    return dict(status={"service": "MRT Server"}, sources=[], batch=None, run=None, pipeline_revision="saved")


def run(identifier, frames=0, state="running"):
    return dict(id=identifier, source_id="source-" + identifier, processed_frames=frames, state=state)


class State:
    def __init__(self):
        self.value = view()
        self.forced = 0

    def snapshot(self, *, force=False):
        self.forced += int(force)
        return deepcopy(self.value)


class Socket:
    def __init__(self):
        self.sent = []
        self.incoming = asyncio.Queue()
        self.closed = None
        self.gate = None
        self.sending = asyncio.Event()
        self.inflight = self.maximum_inflight = 0

    async def accept(self):
        pass

    async def send_json(self, message):
        self.inflight += 1
        self.maximum_inflight = max(self.maximum_inflight, self.inflight)
        try:
            if self.gate is not None:
                self.sending.set()
                await self.gate.wait()
            self.sent.append(message)
        finally:
            self.inflight -= 1

    async def receive_json(self):
        message = await self.incoming.get()
        if message is None:
            raise WebSocketDisconnect()
        return message

    async def close(self, code):
        self.closed = code

    async def wait_sent(self, count):
        async def ready():
            while len(self.sent) < count:
                await asyncio.sleep(.002)
        await asyncio.wait_for(ready(), 1)


class WorkbenchStreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.interval = patch("server.api.updates.SNAPSHOT_INTERVAL_SECONDS", .01)
        self.interval.start()
        self.addCleanup(self.interval.stop)

    async def test_idle_is_silent_one_changed_run_is_a_delta_and_terminal_keeps_control_open(self):
        state, socket = State(), Socket()
        task = asyncio.create_task(send_workbench_updates(socket, state))
        try:
            await socket.wait_sent(1)
            self.assertEqual(socket.sent[0], dict(type="snapshot", **view()))
            await asyncio.sleep(.04)
            self.assertEqual(len(socket.sent), 1)
            state.value["batch"] = dict(id="batch", runs=[run("one"), run("two")])
            await socket.wait_sent(2)
            self.assertEqual(set(socket.sent[-1]), {"type", "batch"})
            state.value["batch"]["runs"][0].update(processed_frames=4, state="completed")
            await socket.wait_sent(3)
            self.assertEqual(socket.sent[-1], dict(type="update", runs=[run("one", 4, "completed")]))
            state.value["batch"]["runs"][1]["state"] = "stopped"
            await socket.wait_sent(4)
            self.assertFalse(task.done(), "Terminal analysis must not disconnect workbench control")
            state.value["batch"] = dict(id="next", runs=[run("three")])
            await socket.wait_sent(5)
            self.assertEqual(socket.sent[-1]["batch"]["id"], "next")
            self.assertIsNone(socket.closed)
        finally:
            await socket.incoming.put(None)
            await asyncio.wait_for(task, 1)

    async def test_explicit_resync_always_acknowledges_current_state_and_invalid_requests_close(self):
        state, socket = State(), Socket()
        task = asyncio.create_task(send_workbench_updates(socket, state))
        await socket.wait_sent(1)
        await socket.incoming.put(dict(type="resync", request_id="after-command"))
        await socket.wait_sent(2)
        self.assertEqual(socket.sent[-1], dict(type="snapshot", request_id="after-command", **view()))
        self.assertEqual(state.forced, 2)
        await socket.incoming.put(dict(type="poll"))
        await asyncio.wait_for(task, 1)
        self.assertEqual(socket.closed, 1008)

    async def test_single_to_batch_clears_previous_run_and_control_changes_need_no_analyzed_frame(self):
        state, socket = State(), Socket()
        state.value["run"] = run("single")
        task = asyncio.create_task(send_workbench_updates(socket, state))
        try:
            await socket.wait_sent(1)
            state.value.update(run=None, batch=dict(id="batch", runs=[run("one"), run("two")]))
            await socket.wait_sent(2)
            self.assertIsNone(socket.sent[-1]["run"])
            self.assertEqual(socket.sent[-1]["batch"]["id"], "batch")
            for field, value in (("playback_ready", True), ("playback_rate", .3),
                                 ("input", dict(width=640, height=480, fps=30)),
                                 ("action", dict(state="failed")),
                                 ("error", dict(code="camera_read_failed")), ("playback_cancelled", True)):
                state.value["batch"]["runs"][0][field] = value
                count = len(socket.sent)
                await socket.wait_sent(count + 1)
                message = socket.sent[-1]
                self.assertEqual(set(message), {"type", "runs"})
                self.assertEqual(len(message["runs"]), 1)
                self.assertEqual(message["runs"][0][field], value)
                self.assertEqual(message["runs"][0]["processed_frames"], 0)
            state.value.update(batch=None, run=run("next"))
            count = len(socket.sent)
            await socket.wait_sent(count + 1)
            self.assertIsNone(socket.sent[-1]["batch"])
            self.assertEqual(socket.sent[-1]["run"]["id"], "next")
        finally:
            await socket.incoming.put(None)
            await asyncio.wait_for(task, 1)

    async def test_slow_viewer_retains_no_progress_queue_and_times_out_without_leaking_a_send(self):
        state, socket = State(), Socket()
        state.value["run"] = run("one")
        task = asyncio.create_task(send_workbench_updates(socket, state))
        try:
            await socket.wait_sent(1)
            socket.gate = asyncio.Event()
            state.value["run"]["processed_frames"] = 1
            await asyncio.wait_for(socket.sending.wait(), 1)
            for sequence in range(2, 1000):
                state.value["run"]["processed_frames"] = sequence
            socket.gate.set()
            await socket.wait_sent(3)
            self.assertEqual([value["run"]["processed_frames"] for value in socket.sent], [0, 1, 999])
            self.assertEqual(socket.maximum_inflight, 1)
        finally:
            socket.gate.set()
            await socket.incoming.put(None)
            await asyncio.wait_for(task, 1)
        socket = Socket()
        socket.gate = asyncio.Event()
        with patch("server.api.updates.SEND_TIMEOUT_SECONDS", .02):
            await asyncio.wait_for(send_workbench_updates(socket, state), 1)
        self.assertEqual(socket.closed, 1013)
        self.assertEqual(socket.inflight, 0)


class WorkbenchSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "assets/backend/pipeline.json"
        self.path.parent.mkdir(parents=True)
        self.configuration = configuration()
        self.path.write_text(json.dumps(self.configuration), encoding="utf-8")
        self.app = create_app(Settings(root=self.root))

    def test_shared_sampler_and_revision_cache_do_not_rebuild_catalogs_for_idle_viewers(self):
        service = self.app.state.service
        state = WorkbenchState(service)
        revision = service.pipeline.snapshot()["revision"]
        with patch.object(service, "status", wraps=service.status) as status, \
                patch.object(service.pipeline, "_read", wraps=service.pipeline._read) as read, \
                patch.object(service.pipeline, "snapshot", side_effect=AssertionError("Do not rebuild the catalog")):
            first = state.snapshot()
            for _ in range(10):
                self.assertIs(state.snapshot(), first)
            self.assertEqual(first["pipeline_revision"], revision)
            self.assertEqual(status.call_count, 1)
            state.snapshot(force=True)
            self.assertEqual(read.call_count, 1)
            self.path.write_text("{", encoding="utf-8")
            self.assertIsNone(state.snapshot(force=True)["pipeline_revision"])
            self.assertIsNone(state.snapshot(force=True)["pipeline_revision"])
            self.assertEqual(read.call_count, 2, "Invalid files are retried only after another file change")
            self.path.write_text(json.dumps(self.configuration, indent=4), encoding="utf-8")
            self.assertEqual(state.snapshot(force=True)["pipeline_revision"], revision)
            self.assertEqual(read.call_count, 3)

    def test_public_socket_initializes_without_http_reads_and_observes_other_client_source_changes(self):
        with TestClient(self.app) as client:
            with client.websocket_connect("/api/updates") as socket:
                initial = socket.receive_json()
                self.assertEqual(initial["type"], "snapshot")
                self.assertEqual(initial["sources"], [])
                self.assertIsNone(initial["batch"])
                self.assertIsNone(initial["run"])
                with patch("server.services.workbench.probe_camera"):
                    added = client.post("/api/sources/cameras", json=dict(name="Other viewer", device=0))
                self.assertEqual(added.status_code, 201, added.text)
                update = socket.receive_json()
                self.assertEqual(update, dict(type="update", sources=[added.json()]))
                socket.send_json(dict(type="resync", request_id="after-source"))
                refreshed = socket.receive_json()
                self.assertEqual(refreshed["request_id"], "after-source")
                self.assertEqual(refreshed["sources"], [added.json()])
                changed = deepcopy(self.configuration)
                changed["workflow"]["nodes"][0]["config"] = dict(label="External edit")
                self.path.write_text(json.dumps(changed), encoding="utf-8")
                update = socket.receive_json()
                self.assertEqual(set(update), {"type", "pipeline_revision"})
                self.assertEqual(update["pipeline_revision"], client.get("/api/pipeline").json()["revision"])
            with client.websocket_connect("/api/updates") as socket:
                self.assertEqual(socket.receive_json()["sources"], [added.json()])


if __name__ == "__main__":
    unittest.main()
