"""In-memory analyzed runs, media ownership and channel fakes shared by transport tests."""

import asyncio
import json
import threading
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
from aiortc.mediastreams import VIDEO_TIME_BASE, convert_timebase
from server.core.errors import ServiceError


def rtp_timestamp(frame):
    return convert_timebase(frame.pts, frame.time_base, VIDEO_TIME_BASE)


class AnalyzedRun:
    """Source-independent analyzed frames for transport lifecycle tests."""

    def __init__(self):
        self.lock = threading.RLock()
        self.playback_cancel_event = threading.Event()
        self.frame = np.full((48, 64, 3), 80, dtype=np.uint8)
        self.limit = 300
        self.metadata = {}
        self.data = {"id": "test", "state": "running", "processed_frames": 0, "playback_ready": True,
                     "input": {"kind": "camera", "fps": 30, "width": 64, "height": 48}}
        self.readers = {}
        self.advanced = []

    def snapshot(self):
        return dict(deepcopy(self.data), playback_cancelled=self.playback_cancel_event.is_set())

    def metadata_for(self, sequence):
        if not 1 <= sequence <= self.limit:
            return None
        return deepcopy(self.metadata.get(sequence, dict(
            run_id="test", sequence=sequence, source_timestamp=4.5 + (sequence - 1) / 30,
            width=64, height=48, persons=[], objects=[], alert_level=None,
            action=None, analysis_timestamp=4.5 + (sequence - 1) / 30)))

    def open_playback_reader(self):
        return SimpleNamespace(read=lambda sequence: self.frame.copy() if sequence <= self.limit else None,
                               close=lambda: None)

    def playback_start_sequence(self):
        return 1

    def playback_buffer_ready(self, sequence=None):
        return True

    def register_playback(self, reader):
        self.readers[reader] = 1
        return 1

    def advance_playback(self, reader, sequence):
        self.advanced.append(sequence)

    def unregister_playback(self, reader):
        self.readers.pop(reader, None)


class RunRegistry:
    def __init__(self, run):
        self.run = run
        self.leases = 0

    def acquire_media(self, run):
        self.leases += 1

    def release_media(self, run):
        self.leases -= 1

    def get(self, run_id):
        if self.run is None:
            raise ServiceError("run_not_found", 404)
        return self.run


class SnapshotSocket:
    def __init__(self):
        self.sent = []
        self.accepted = False
        self.closed = None
        self.disconnected = asyncio.Event()

    async def accept(self):
        self.accepted = True

    async def send_json(self, value):
        self.sent.append(value)

    async def receive(self):
        await self.disconnected.wait()
        return {"type": "websocket.disconnect"}

    async def close(self, code):
        self.closed = code

    async def wait_sent(self, count):
        deadline = asyncio.get_running_loop().time() + 1
        while len(self.sent) < count:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("Expected snapshot was not delivered")
            await asyncio.sleep(.005)


class MetadataChannel:
    def __init__(self, state="open"):
        self.readyState = state
        self.bufferedAmount = 0
        self.sent = []
        self.listeners = {}

    def on(self, event, listener):
        self.listeners.setdefault(event, []).append(listener)

    def remove_listener(self, event, listener):
        listeners = self.listeners.get(event, [])
        if listener in listeners:
            listeners.remove(listener)

    def send(self, value):
        self.sent.append(json.loads(value))

    def open(self):
        self.readyState = "open"
        for listener in tuple(self.listeners.get("open", [])):
            listener()
