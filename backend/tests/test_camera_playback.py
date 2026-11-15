"""Original camera chunks, complete inference, pacing and exact frame metadata."""

import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from aiortc.codecs.vpx import Vp8Encoder
from aiortc.mediastreams import MediaStreamError
from server.media.video import BufferedVideoTrack
from server.services.runs.manager import RunManager
from server.types.contracts import AnalysisResult


class _Channel:
    readyState = "open"
    bufferedAmount = 0

    def __init__(self):
        self.sent = []

    def on(self, *args):
        pass

    def remove_listener(self, *args):
        pass

    def send(self, value):
        self.sent.append(json.loads(value))


class CameraPlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_camera_chunks_play_in_order_at_capture_rate_and_release_after_all_readers(self):
        captured, capture_return, first_segment, continue_analysis = (threading.Event() for _ in range(4))
        analyzed = []

        class Capture:
            count = 0
            released = False

            def isOpened(self):
                return True

            def get(self, key):
                return 30 if key == cv2.CAP_PROP_FPS else 0

            def read(self):
                if self.count == 12:
                    captured.set()
                    if not capture_return.wait(3):
                        raise TimeoutError("Capture was not stopped")
                    return False, None
                frame = np.full((48, 64, 3), self.count * 10, dtype=np.uint8)
                self.count += 1
                return True, frame

            def release(self):
                self.released = True

        class Analyzer:
            def __init__(self, **kwargs):
                pass

            def analyze(self, frame, timestamp):
                index = round(float(frame[0, 0, 0]) / 10)
                if index == 3:
                    first_segment.set()
                    if not continue_analysis.wait(3):
                        raise TimeoutError("Analysis was not released")
                time.sleep(.005)
                analyzed.append(index)
                return AnalysisResult([dict(id=index + 1, bbox=[index, 2, index + 10, 20], confidence=.9)],
                                      [], "normal", timestamp)

        capture = Capture()
        with tempfile.TemporaryDirectory() as temporary:
            settings = SimpleNamespace(
                runtime_path=Path(temporary), input_queue_capacity=2, default_confidence=.35,
                pipeline={"playback": {"segment_seconds": .1, "ready_segments": 2, "prebuffer_segments": 2}})
            manager = RunManager(settings, analyzer_factory=Analyzer,
                                 components=SimpleNamespace(component_options=lambda role: {}))
            timestamps = iter(1_000_000_000 + round(index / 30 * 1e9) for index in range(12))
            active = idle = run = None
            with patch("server.input.camera_spool.open_capture", return_value=capture), \
                    patch("server.input.camera_spool.time.perf_counter_ns", side_effect=lambda: next(timestamps)):
                try:
                    run = manager.start(dict(id="camera", kind="camera", fps=None, total_frames=None), 0, .35, 1)
                    self.assertTrue(await asyncio.to_thread(captured.wait, 2))
                    self.assertTrue(await asyncio.to_thread(first_segment.wait, 2))
                    self.assertIsNotNone(run.metadata_for(1))
                    self.assertIsNone(run.metadata_for(4))
                    self.assertFalse(run.snapshot()["playback_ready"], "First segment alone is below prebuffer")
                    manager.stop(run.data["id"])
                    self.assertFalse(run.stop_event.is_set(), "Stopping capture must drain complete analysis")
                    capture_return.set()
                    continue_analysis.set()
                    deadline = asyncio.get_running_loop().time() + 3
                    while not run.snapshot()["playback_ready"]:
                        self.assertLess(asyncio.get_running_loop().time(), deadline)
                        await asyncio.sleep(.005)
                    idle, active, channel = BufferedVideoTrack(run), BufferedVideoTrack(run), _Channel()
                    await idle.prime()
                    await idle.recv()
                    active.set_metadata_channel(channel)
                    await active.prime()
                    encoder, sent = Vp8Encoder(), []
                    for index in range(12):
                        frame = await asyncio.wait_for(active.recv(), 2)
                        sent.append(time.perf_counter())
                        _, codec_pts = encoder.encode(frame)
                        packet = channel.sent[-1]
                        self.assertEqual(packet["sequence"], index + 1)
                        self.assertEqual(packet["pts"], codec_pts)
                        self.assertAlmostEqual(packet["source_timestamp"], index / 30, places=8)
                        self.assertEqual(packet["persons"][0]["id"], index + 1)
                        self.assertEqual(packet["persons"][0]["bbox"][0], index)
                        self.assertEqual(int(frame.to_ndarray(format="bgr24")[0, 0, 0]), index * 10)
                        active.acknowledge_first_frame()
                    await asyncio.to_thread(run.thread.join, 2)
                    self.assertFalse(run.thread.is_alive())
                    self.assertEqual(run.snapshot()["state"], "stopped")
                    self.assertEqual(run.snapshot()["total_frames"], 12)
                    self.assertEqual(analyzed, list(range(12)))
                    with self.assertRaises(MediaStreamError):
                        await active.recv()
                    self.assertEqual([row["type"] for row in channel.sent].count("playback-buffering"), 0)
                    self.assertGreater(sent[-1] - sent[1], .29)
                    self.assertLess(max(b - a for a, b in zip(sent[1:], sent[2:])), .25)
                    self.assertEqual(run.timeline.stats()["metadata_bytes"], 0)
                    self.assertEqual(run.camera_input.stats()["chunks"], 1, "The pinned viewer still leases its input")
                    idle.stop()
                    self.assertEqual(run.camera_input.stats()["chunks"], 0)
                    self.assertFalse(run.camera_input.directory.exists())
                    self.assertTrue(capture.released)
                finally:
                    capture_return.set()
                    continue_analysis.set()
                    if run is not None:
                        run.capture_stop_event.set()
                        run.stop_event.set()
                    for track in (active, idle):
                        if track is not None:
                            track.stop()
                    await asyncio.to_thread(manager.close, 3)
