"""Raw-frame timing, local WebRTC delivery and pushed analysis lifecycle."""

import asyncio
import json
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import VIDEO_TIME_BASE, MediaStreamError, convert_timebase
from server.core.errors import ServiceError
from server.input.video import FileFrameReader
from server.media.peers import PeerManager
from server.media.updates import send_updates
from server.media.video import BufferedVideoTrack
from server.services.runs.session import Run


def rtp_timestamp(frame):
    return convert_timebase(frame.pts, frame.time_base, VIDEO_TIME_BASE)


class _Run:
    """Source-independent analyzed frames for transport lifecycle tests."""

    def __init__(self):
        self.lock = threading.RLock()
        self.frame = np.full((48, 64, 3), 80, dtype=np.uint8)
        self.limit = 300
        self.metadata = {}
        self.data = {"id": "test", "state": "running", "processed_frames": 0, "playback_ready": True,
                     "input": {"kind": "camera", "fps": 30, "width": 64, "height": 48}}
        self.readers = {}
        self.advanced = []

    def snapshot(self):
        return deepcopy(self.data)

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


class _Runs:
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


class _Socket:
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


class _Channel:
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


class VideoTrackTests(unittest.IsolatedAsyncioTestCase):
    async def test_frame_metadata_matches_actual_vp8_and_h264_encoder_timestamps(self):
        from aiortc.codecs.h264 import H264Encoder
        from aiortc.codecs.vpx import Vp8Encoder

        for encoder_type in (Vp8Encoder, H264Encoder):
            run, channel = _Run(), _Channel()
            track = BufferedVideoTrack(run)
            track.set_metadata_channel(channel)
            encoder = encoder_type()
            try:
                await track.prime()
                for index in range(6):
                    frame = await track.recv()
                    _, encoded_timestamp = encoder.encode(frame)
                    self.assertEqual(channel.sent[-1]["pts"], encoded_timestamp, (encoder_type.__name__, index))
                    track.acknowledge_first_frame()
            finally:
                track.stop()

    async def test_first_frame_is_pinned_and_media_origin_matches_pts_zero(self):
        run = _Run()
        original = run.frame.copy()
        track = BufferedVideoTrack(run)
        try:
            await track.prime()
            run.frame.fill(0)
            first = await track.recv()
            track.acknowledge_first_frame()
            second = await track.recv()
            self.assertEqual(track.source_time_origin, 4.5)
            self.assertEqual(first.pts, 0)
            self.assertGreater(rtp_timestamp(second), 0)
            np.testing.assert_array_equal(first.to_ndarray(format="bgr24"), original)
        finally:
            track.stop()

    async def test_terminal_analysis_does_not_truncate_remaining_buffered_frames(self):
        run = _Run()
        run.data["state"] = "stopped"
        run.limit = 3
        track = BufferedVideoTrack(run)
        try:
            await track.prime()
            for _ in range(3):
                await track.recv()
                track.acknowledge_first_frame()
            with self.assertRaises(MediaStreamError):
                await track.recv()
            self.assertEqual(track.readyState, "ended")
        finally:
            track.stop()

    async def test_underflow_does_not_repeat_frames_and_stop_unblocks_it(self):
        run = _Run()
        run.limit = 1
        track = BufferedVideoTrack(run)
        await track.prime()
        await track.recv()
        track.acknowledge_first_frame()
        waiting = asyncio.create_task(track.recv())
        await asyncio.sleep(0.03)
        self.assertFalse(waiting.done())
        track.stop()
        with self.assertRaises(MediaStreamError):
            await asyncio.wait_for(waiting, timeout=0.2)

    async def test_not_ready_run_cannot_open_playback_reader(self):
        run = _Run()
        run.data.update(state="failed", playback_ready=False)
        track = BufferedVideoTrack(run)
        with patch.object(run, "open_playback_reader") as opened:
            with self.assertRaises(MediaStreamError):
                await track.prime()
            opened.assert_not_called()

    async def test_first_frame_ack_gates_all_later_frames(self):
        track = BufferedVideoTrack(_Run())
        try:
            track.acknowledge_first_frame()
            self.assertFalse(track.first_frame_acknowledged)
            await track.prime()
            await track.recv()
            waiting = asyncio.create_task(track.recv())
            await asyncio.sleep(0.03)
            self.assertFalse(waiting.done())
            track.acknowledge_first_frame()
            self.assertGreater(rtp_timestamp(await asyncio.wait_for(waiting, .2)), 0)
        finally:
            track.stop()

    async def test_missing_ack_times_out_and_stop_unblocks_ack_wait(self):
        for stop in (False, True):
            track = BufferedVideoTrack(_Run())
            await track.prime()
            await track.recv()
            with patch("server.media.video.FIRST_FRAME_ACK_TIMEOUT_SECONDS", 0.03):
                waiting = asyncio.create_task(track.recv())
                if stop:
                    await asyncio.sleep(.01)
                    track.stop()
                with self.assertRaises(MediaStreamError):
                    await asyncio.wait_for(waiting, .2)
            self.assertEqual(track.readyState, "ended")
            self.assertFalse(track.first_frame_acknowledged)

    async def test_pinned_metadata_stays_paired_with_its_own_frame(self):
        run, channel = _Run(), _Channel()
        run.metadata[1] = dict(run.metadata_for(1), persons=[{"id": 7}])
        run.metadata[2] = dict(run.metadata_for(2), persons=[{"id": 8}])
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            run.metadata[1]["persons"][0]["id"] = 99
            first = await track.recv()
            track.acknowledge_first_frame()
            second = await track.recv()
            self.assertEqual([row["pts"] for row in channel.sent], [rtp_timestamp(first), rtp_timestamp(second)])
            self.assertEqual([row["persons"][0]["id"] for row in channel.sent], [7, 8])
        finally:
            track.stop()
        self.assertEqual(channel.listeners["open"], [])

    async def test_mismatched_metadata_clears_overlay(self):
        run, channel = _Run(), _Channel()
        run.metadata[1] = dict(run.metadata_for(1), sequence=99, persons=[{"id": 99}])
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            await track.recv()
            self.assertEqual(channel.sent[0]["persons"], [])
            self.assertIsNone(channel.sent[0]["alert_level"])
        finally:
            track.stop()

    async def test_pending_and_congested_metadata_never_block_video(self):
        run, channel = _Run(), _Channel("connecting")
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            await track.recv()
            self.assertEqual(channel.sent, [])
            self.assertIsInstance(track._pending_metadata, str)
            channel.open()
            self.assertEqual(channel.sent[0]["pts"], 0)
            track.acknowledge_first_frame()
            channel.bufferedAmount = 256 * 1024
            await track.recv()
            self.assertEqual(len(channel.sent), 1)
            self.assertIsNone(track._pending_metadata)
            channel.bufferedAmount = 0
            await track.recv()
            self.assertEqual(channel.sent[-1]["sequence"], 3)
        finally:
            track.stop()

    async def test_invalid_or_oversized_metadata_does_not_fail_video(self):
        run, channel = _Run(), _Channel()
        run.metadata[1] = dict(run.metadata_for(1), persons=[{"bbox": object()}])
        run.metadata[2] = dict(run.metadata_for(2), persons=[{"label": "x" * (65 * 1024)}])
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            with self.assertLogs("server.media.video", level="WARNING"):
                first = await track.recv()
            self.assertEqual(first.pts, 0)
            track.acknowledge_first_frame()
            await track.recv()
            self.assertEqual(channel.sent, [])
            self.assertEqual(track.readyState, "live")
        finally:
            track.stop()


class ReplayTrackTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_scheduler_pause_rebases_without_bursting_remaining_frames(self):
        track = BufferedVideoTrack(_Run())
        delays = []

        async def elapsed(awaitable, timeout):
            awaitable.close()
            delays.append(timeout)
            raise asyncio.TimeoutError

        try:
            with patch("server.media.video.time.perf_counter", side_effect=[10, 11, 11.01]), \
                    patch("server.media.video.asyncio.wait_for", side_effect=elapsed):
                await track._pace(0)
                await track._pace(0.1)
                await track._pace(0.2)
            self.assertEqual(len(delays), 1)
            self.assertAlmostEqual(delays[0], 0.09)
        finally:
            track.stop()

    async def test_replay_media_clock_ignores_small_scheduler_jitter(self):
        track = BufferedVideoTrack(_Run())
        try:
            with patch("server.media.video.time.perf_counter", side_effect=[10, 10.04, 10.08]):
                await track._pace(0)
                self.assertEqual(track._presentation_time(0, 10.002), 10)
                await track._pace(1 / 30)
                self.assertAlmostEqual(track._presentation_time(1 / 30, 10.042), 10 + 1 / 30)
                await track._pace(2 / 30)
                self.assertAlmostEqual(track._presentation_time(2 / 30, 10.083), 10 + 2 / 30)
        finally:
            track.stop()

    async def test_replay_deadlines_do_not_accumulate_previous_frame_lateness(self):
        track = BufferedVideoTrack(_Run())
        delays = []

        async def elapsed(awaitable, timeout):
            awaitable.close()
            delays.append(timeout)
            raise asyncio.TimeoutError

        try:
            with patch("server.media.video.time.perf_counter", side_effect=[10, 10.15, 10.16]), \
                    patch("server.media.video.asyncio.wait_for", side_effect=elapsed):
                await track._pace(0)
                await track._pace(0.1)
                await track._pace(0.2)
            self.assertEqual(len(delays), 1)
            self.assertAlmostEqual(delays[0], 0.04)
        finally:
            track.stop()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "input.avi"
        writer = cv2.VideoWriter(str(self.path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (64, 48))
        self.assertTrue(writer.isOpened())
        try:
            for index in range(6):
                writer.write(np.full((48, 64, 3), 30 + index * 20, dtype=np.uint8))
        finally:
            writer.release()

    def replay_run(self):
        run = _Run()
        run.data.update(state="completed", playback_ready=True, total_frames=6)
        run.data["input"]["kind"] = "video"
        run.playback_target = self.path
        run.open_playback_reader = lambda: FileFrameReader(self.path)
        run.readers = {}
        run.advanced = []
        run.playback_start_sequence = lambda: 1
        run.register_playback = lambda reader: run.readers.setdefault(reader, 1)
        run.advance_playback = lambda reader, sequence: run.advanced.append(sequence)
        run.unregister_playback = lambda reader: run.readers.pop(reader, None)
        run.playback_buffer_ready = lambda sequence=None: True
        run.metadata_for = lambda sequence: dict(
            run_id="test", sequence=sequence, source_timestamp=(sequence - 1) / 30,
            width=64, height=48, persons=[{"id": sequence, "bbox": [1, 2, 10, 20]}],
            objects=[], alert_level="normal", action=None, analysis_timestamp=(sequence - 1) / 30)
        return run

    async def test_replay_decodes_every_original_frame_with_matching_metadata_and_codec_pts(self):
        from aiortc.codecs.vpx import Vp8Encoder

        run, channel = self.replay_run(), _Channel()
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        encoder = Vp8Encoder()
        try:
            await track.prime()
            capture = track._reader._capture
            for index in range(6):
                frame = await track.recv()
                _, encoded_timestamp = encoder.encode(frame)
                self.assertEqual(channel.sent[-1]["pts"], encoded_timestamp)
                self.assertEqual(channel.sent[-1]["sequence"], index + 1)
                self.assertEqual(channel.sent[-1]["persons"][0]["id"], index + 1)
                self.assertAlmostEqual(float(frame.to_ndarray(format="bgr24").mean()), 30 + index * 20, delta=2)
                track.acknowledge_first_frame()
            with self.assertRaises(MediaStreamError):
                await track.recv()
            self.assertFalse(capture.isOpened())
            self.assertEqual(track.readyState, "ended")
            self.assertIsNone(track._reader)
            self.assertEqual(run.advanced, list(range(1, 7)))
            self.assertEqual(run.readers, {})
        finally:
            track.stop()

    async def test_replay_pacing_starts_after_first_frame_ack_and_stop_interrupts_delay(self):
        run = self.replay_run()
        track = BufferedVideoTrack(run)
        await track.prime()
        capture = track._reader._capture
        await track.recv()
        await asyncio.sleep(0.05)
        track.acknowledge_first_frame()
        started = asyncio.get_running_loop().time()
        await track.recv()
        self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 0.025)
        run.metadata_for = lambda sequence: dict(
            source_timestamp=60.0, sequence=sequence, width=64, height=48, run_id="test")
        waiting = asyncio.create_task(track.recv())
        await asyncio.sleep(0.01)
        self.assertFalse(waiting.done())
        track.stop()
        with self.assertRaises(MediaStreamError):
            await asyncio.wait_for(waiting, timeout=0.2)
        self.assertFalse(capture.isOpened())

    async def test_incomplete_analysis_does_not_open_replay_and_missing_metadata_releases_decoder(self):
        run = self.replay_run()
        run.data.update(state="running", playback_ready=False)
        track = BufferedVideoTrack(run)
        with patch("server.input.video.open_capture") as opened:
            with self.assertRaises(MediaStreamError):
                await track.prime()
            opened.assert_not_called()
        run.data.update(state="completed", playback_ready=True)
        run.metadata_for = lambda sequence: None
        track = BufferedVideoTrack(run)
        with self.assertRaises(MediaStreamError):
            await track.prime()
        self.assertIsNone(track._reader)
        self.assertEqual(track.readyState, "ended")

    async def test_completed_file_offer_plays_to_eof_and_releases_source_lease(self):
        run = self.replay_run()
        runs = _Runs(run)
        peers = PeerManager(runs)
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        client.addTransceiver("video", direction="recvonly")
        channel = client.createDataChannel("mrt-clock")
        metadata = []

        @channel.on("message")
        def received(message):
            metadata.append(json.loads(message))

        try:
            await client.setLocalDescription(await client.createOffer())
            answer = await peers.answer("test", client.localDescription.sdp, client.localDescription.type)
            track = next(iter(peers._tracks.values()))
            self.assertIsInstance(track, BufferedVideoTrack)
            self.assertEqual(runs.leases, 1)
            await client.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            await asyncio.wait_for(track.first_frame_sent.wait(), timeout=5)
            deadline = asyncio.get_running_loop().time() + 5
            while channel.readyState != "open":
                self.assertLess(asyncio.get_running_loop().time(), deadline)
                await asyncio.sleep(0.01)
            # Python lacks rVFC; this exercises the already browser-validated ACK wire.
            channel.send(json.dumps({"type": "first-frame-presented"}))
            while peers._tracks or runs.leases:
                self.assertLess(asyncio.get_running_loop().time(), deadline)
                await asyncio.sleep(0.02)
            self.assertEqual([frame["sequence"] for frame in metadata if frame["type"] == "frame"], list(range(1, 7)))
            self.assertEqual(metadata[-1]["type"], "playback-ended")
            self.assertEqual(runs.leases, 0)
            self.assertEqual(peers._leases, {})
            self.assertIsNone(track._reader)
        finally:
            await peers.close()
            await client.close()

    async def test_segments_wait_for_complete_metadata_then_resume_native_pacing(self):
        run, channel = self.replay_run(), _Channel()
        run.data["state"] = "running"
        original = run.metadata_for
        available = [2]
        run.metadata_for = lambda sequence: original(sequence) if sequence <= available[0] else None
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            first = await track.recv()
            track.acknowledge_first_frame()
            second = await track.recv()
            waiting = asyncio.create_task(track.recv())
            await asyncio.sleep(0.12)
            self.assertFalse(waiting.done(), "No frame may leave an unfinished segment")
            self.assertEqual(channel.sent[-1]["type"], "playback-buffering")
            available[0] = 4
            third = await asyncio.wait_for(waiting, timeout=0.2)
            self.assertGreater(rtp_timestamp(third) - rtp_timestamp(second), 9000)
            self.assertEqual(channel.sent[-1]["source_timestamp"], 2 / 30)
            self.assertTrue(any(row["type"] == "playback-playing" for row in channel.sent))
            started = asyncio.get_running_loop().time()
            await track.recv()
            self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 0.025)
            run.data["state"] = "completed"
            with self.assertRaises(MediaStreamError):
                await track.recv()
            self.assertEqual(channel.sent[-1]["type"], "playback-ended")
            self.assertEqual(run.advanced, [1, 2, 3, 4])
            self.assertEqual(run.readers, {})
            self.assertEqual(first.pts, 0)
        finally:
            track.stop()

    async def test_underflow_refills_watermark_before_resuming_and_terminal_tail_is_not_stranded(self):
        run, channel = self.replay_run(), _Channel()
        run.data["state"] = "running"
        original = run.metadata_for
        available, refill_ready = [1], [False]
        run.metadata_for = lambda sequence: original(sequence) if sequence <= available[0] else None
        run.playback_buffer_ready = lambda sequence=None: refill_ready[0]
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            await track.recv()
            track.acknowledge_first_frame()
            waiting = asyncio.create_task(track.recv())
            await asyncio.sleep(0.03)
            available[0] = 3
            await asyncio.sleep(0.04)
            self.assertFalse(waiting.done(), "One segment must not trigger repeated stop/start")
            self.assertEqual([row["type"] for row in channel.sent].count("playback-buffering"), 1)
            refill_ready[0] = True
            await asyncio.wait_for(waiting, timeout=0.2)
            await track.recv()
            refill_ready[0] = False
            waiting = asyncio.create_task(track.recv())
            await asyncio.sleep(0.03)
            available[0] = 4
            run.data["state"] = "completed"
            await asyncio.wait_for(waiting, timeout=0.2)
            self.assertEqual(run.advanced, [1, 2, 3, 4])
        finally:
            track.stop()

    async def test_new_reader_seeks_to_earliest_retained_segment(self):
        run, channel = self.replay_run(), _Channel()
        run.playback_start_sequence = lambda: 4
        run.register_playback = lambda reader: run.readers.setdefault(reader, 4)
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            frame = await track.recv()
            self.assertEqual(channel.sent[-1]["sequence"], 4)
            self.assertAlmostEqual(float(frame.to_ndarray(format="bgr24").mean()), 90, delta=2)
            self.assertEqual(frame.pts, 0)
            track.acknowledge_first_frame()
        finally:
            track.stop()
        self.assertEqual(run.advanced, [4])
        self.assertEqual(run.readers, {})

    async def test_unacknowledged_viewer_cannot_block_active_viewer_or_later_segment_publication(self):
        run = Run(dict(id="source", kind="video", fps=30, total_frames=6), .35, 1,
                  segment_seconds=2 / 30)
        run.playback_target = self.path
        run.data["state"] = "running"

        def metadata(sequence):
            return dict(run_id=run.data["id"], sequence=sequence, source_timestamp=(sequence - 1) / 30,
                        width=64, height=48, persons=[], objects=[], alert_level=None,
                        action=None, analysis_timestamp=(sequence - 1) / 30)

        for sequence in range(1, 5):
            run.timeline.append(metadata(sequence))
        run.snapshot()
        idle, active = BufferedVideoTrack(run), BufferedVideoTrack(run)
        completed, failures = threading.Event(), []

        def finish():
            try:
                for sequence in (5, 6):
                    run.timeline.append(metadata(sequence))
                run.finish_analysis(6)
                run.data["state"] = "completed"
            except Exception as exc:
                failures.append(exc)
            finally:
                completed.set()

        writer = threading.Thread(target=finish)
        try:
            await idle.prime()
            await idle.recv()
            await active.prime()
            await active.recv()
            active.acknowledge_first_frame()
            writer.start()
            await active.recv()
            self.assertTrue(await asyncio.to_thread(completed.wait, 1), "A hidden viewer must not pin segment one")
            self.assertEqual(failures, [])
            for _ in range(4):
                await active.recv()
            self.assertFalse(idle.first_frame_acknowledged)
            self.assertTrue(run.timeline_complete(6))
        finally:
            run.stop_event.set()
            idle.stop()
            active.stop()
            if writer.ident is not None:
                await asyncio.to_thread(writer.join, 1)

    async def test_late_first_ack_joins_current_retained_segment_with_exact_frame_metadata(self):
        run = Run(dict(id="source", kind="video", fps=30, total_frames=6), .35, 1,
                  segment_seconds=2 / 30, ready_segments=3)
        run.playback_target = self.path
        run.data["state"] = "completed"
        for sequence in range(1, 7):
            run.timeline.append(dict(run_id=run.data["id"], sequence=sequence,
                                     source_timestamp=(sequence - 1) / 30,
                                     width=64, height=48, persons=[], objects=[], alert_level=None,
                                     action=None, analysis_timestamp=(sequence - 1) / 30))
        run.finish_analysis(6)
        idle, active, channel = BufferedVideoTrack(run), BufferedVideoTrack(run), _Channel()
        idle.set_metadata_channel(channel)
        try:
            await idle.prime()
            await idle.recv()
            await active.prime()
            await active.recv()
            active.acknowledge_first_frame()
            await active.recv()
            self.assertEqual(run.playback_start_sequence(), 3)
            idle.acknowledge_first_frame()
            frame = await idle.recv()
            self.assertEqual(channel.sent[-1]["sequence"], 3)
            self.assertEqual(channel.sent[-1]["source_timestamp"], 2 / 30)
            self.assertAlmostEqual(float(frame.to_ndarray(format="bgr24").mean()), 70, delta=2)
            self.assertGreater(frame.pts, 0)
        finally:
            idle.stop()
            active.stop()


class PeerTests(unittest.IsolatedAsyncioTestCase):
    async def connected_signaling_peer(self):
        class SignalingPeer:
            connectionState = "new"
            sctp = object()
            close_calls = 0

            def __init__(self):
                self.handlers = {}

            def on(self, event):
                def register(callback):
                    self.handlers[event] = callback
                    return callback
                return register

            async def setRemoteDescription(self, description):
                pass

            def getTransceivers(self):
                return [SimpleNamespace(kind="video", direction="recvonly")]

            def addTrack(self, track):
                self.track = track

            async def createAnswer(self):
                return SimpleNamespace(sdp="answer", type="answer")

            async def setLocalDescription(self, description):
                self.localDescription = description

            async def change(self, state):
                self.connectionState = state
                await self.handlers["connectionstatechange"]()

            async def close(self):
                self.close_calls += 1
                await self.change("closed")

        run = _Run()
        runs, peer = _Runs(run), SignalingPeer()
        manager = PeerManager(runs)
        with patch("server.media.peers.RTCPeerConnection", return_value=peer):
            await manager.answer("test", "offer", "offer")
        await peer.change("connected")
        return manager, peer, runs

    async def test_temporary_disconnect_recovers_without_releasing_track_or_reusing_old_deadline(self):
        peers, peer, _ = await self.connected_signaling_peer()
        with patch("server.media.peers.CONNECT_TIMEOUT_SECONDS", 0), \
                patch("server.media.peers.DISCONNECT_GRACE_SECONDS", 0.15):
            original_track = peers._tracks[peer]
            try:
                await asyncio.sleep(0.01)
                self.assertEqual(peer.close_calls, 0, "A previously connected peer ignores the expired initial timeout")
                await peer.change("disconnected")
                first_deadline = peers._recovery_deadlines[peer]
                await asyncio.sleep(0.03)
                self.assertEqual(peer.close_calls, 0)
                await peer.change("connected")
                self.assertIsNone(peers._recovery_deadlines[peer])
                await asyncio.sleep(0.03)
                await peer.change("disconnected")
                self.assertGreater(peers._recovery_deadlines[peer], first_deadline)
                await peer.change("connected")
                await asyncio.sleep(0.17)
                self.assertIs(peers._tracks[peer], original_track)
                self.assertEqual(peer.close_calls, 0)
                self.assertEqual(original_track.readyState, "live")
            finally:
                await peers.close()
            self.assertEqual(peers._recovery_deadlines, {})
            self.assertEqual(peers._watchers, {})

    async def test_disconnect_timeout_releases_track_watcher_and_source_lease(self):
        peers, peer, runs = await self.connected_signaling_peer()
        with patch("server.media.peers.CONNECT_TIMEOUT_SECONDS", 0), \
                patch("server.media.peers.DISCONNECT_GRACE_SECONDS", 0.03):
            watcher = peers._watchers[peer]
            await peer.change("disconnected")
            await asyncio.wait_for(watcher, timeout=0.5)
            self.assertEqual(peer.close_calls, 1)
            self.assertEqual(runs.leases, 0)
            self.assertEqual(peers._tracks, {})
            self.assertEqual(peers._leases, {})
            self.assertEqual(peers._watchers, {})
            self.assertEqual(peers._recovery_deadlines, {})
            await peers.close()

    async def test_manager_close_during_recovery_and_terminal_peer_states_leave_no_resources(self):
        for state in ("disconnected", "failed", "closed"):
            with self.subTest(state=state):
                peers, peer, runs = await self.connected_signaling_peer()
                watcher = peers._watchers[peer]
                await peer.change(state)
                if state == "disconnected":
                    self.assertEqual(peer.close_calls, 0)
                    self.assertIn(peer, peers._tracks)
                else:
                    self.assertEqual(peer.close_calls, 1, "Failed/closed peers have no recovery grace")
                    self.assertEqual(peers._tracks, {})
                await asyncio.wait_for(peers.close(), timeout=0.5)
                self.assertTrue(watcher.done())
                self.assertEqual(peer.close_calls, 1)
                self.assertEqual(runs.leases, 0)
                self.assertEqual(peers._tracks, {})
                self.assertEqual(peers._leases, {})
                self.assertEqual(peers._watchers, {})
                self.assertEqual(peers._recovery_deadlines, {})

    async def test_track_cleanup_error_still_closes_peer_and_releases_lease(self):
        peers, peer, runs = await self.connected_signaling_peer()
        track = peers._tracks[peer]
        stop = track.stop

        def failed_stop():
            stop()
            raise RuntimeError("decoder release failure")

        with patch.object(track, "stop", side_effect=failed_stop):
            with self.assertRaisesRegex(RuntimeError, "decoder release failure"):
                await peers.close()
        self.assertEqual(peer.close_calls, 1)
        self.assertEqual(runs.leases, 0)
        self.assertEqual(peers._tracks, {})
        self.assertEqual(peers._leases, {})
        self.assertEqual(peers._watchers, {})
        self.assertEqual(peers._recovery_deadlines, {})

    async def test_replay_lease_is_released_when_offer_is_invalid(self):
        run = _Run()
        run.data["input"]["kind"] = "video"
        runs = _Runs(run)
        peers = PeerManager(runs)
        with self.assertRaisesRegex(ServiceError, "invalid_media_offer"):
            await peers.answer("test", "invalid", "offer")
        self.assertEqual(runs.leases, 0)
        self.assertEqual(peers._leases, {})
        self.assertEqual(peers._tracks, {})
        await peers.close()

    async def test_completed_replay_peer_remains_live_until_decoder_eof(self):
        run = _Run()
        run.data.update(state="completed", playback_ready=True)
        runs, track = _Runs(run), BufferedVideoTrack(run)
        peers = PeerManager(runs)

        class IdlePeer:
            connectionState = "connected"
            closed = False

            async def close(self):
                self.closed = True

        peer = IdlePeer()
        runs.acquire_media(run)
        peers._leases[peer] = run
        peers._tracks[peer] = track
        watcher = asyncio.create_task(peers._watch(peer, "test", run))
        peers._watchers[peer] = watcher
        try:
            await asyncio.sleep(1.05)
            self.assertFalse(peer.closed, "Analysis completion is not replay EOF")
            self.assertEqual(runs.leases, 1)
            track.stop()
            await asyncio.wait_for(watcher, timeout=0.5)
            self.assertTrue(peer.closed)
            self.assertEqual(runs.leases, 0)
            self.assertEqual(peers._leases, {})
        finally:
            await peers.close()

    async def test_invalid_offer_releases_resources(self):
        peers = PeerManager(_Runs(_Run()))
        with self.assertRaisesRegex(ServiceError, "invalid_media_offer"):
            await peers.answer("test", "invalid", "offer")
        self.assertEqual(peers._tracks, {})
        self.assertEqual(peers._watchers, {})
        await peers.close()
        with self.assertRaisesRegex(ServiceError, "service_closed"):
            await peers.answer("test", "invalid", "offer")

    async def test_local_peer_receives_video_and_manager_close_releases_it(self):
        run = _Run()
        peers = PeerManager(_Runs(run))
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        received = asyncio.Future()

        @client.on("track")
        def on_track(track):
            if not received.done():
                received.set_result(track)

        client.addTransceiver("video", direction="recvonly")
        clock_channel = client.createDataChannel("mrt-clock")
        metadata = []

        @clock_channel.on("message")
        def frame_metadata(message):
            metadata.append(json.loads(message))

        producer = None
        try:
            await client.setLocalDescription(await client.createOffer())
            answer = await peers.answer("test", client.localDescription.sdp, client.localDescription.type)
            self.assertEqual(answer["type"], "answer")
            self.assertEqual(answer["media_time_origin"], 4.5)
            await client.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            server_track = next(iter(peers._tracks.values()))
            await asyncio.wait_for(server_track.first_frame_sent.wait(), timeout=5)
            deadline = asyncio.get_running_loop().time() + 5
            while clock_channel.readyState != "open":
                self.assertLess(asyncio.get_running_loop().time(), deadline)
                await asyncio.sleep(0.01)
            clock_channel.send("invalid-json")
            await asyncio.sleep(0.02)
            self.assertFalse(server_track.first_frame_acknowledged)
            # The Python jitter buffer needs a following timestamp to emit a frame.
            # This tests channel wiring; only a real browser can validate rVFC ACK.
            clock_channel.send(json.dumps({"type": "first-frame-presented"}))

            remote = await asyncio.wait_for(received, timeout=5)
            frame = await asyncio.wait_for(remote.recv(), timeout=5)
            self.assertEqual((frame.width, frame.height), (64, 48))
            self.assertEqual(client.connectionState, "connected")
            self.assertTrue(peers._tracks)
            self.assertTrue(metadata)
            self.assertEqual(metadata[0]["type"], "frame")
            self.assertEqual(metadata[0]["pts"], 0)
            self.assertEqual(metadata[0]["run_id"], "test")
        finally:
            if producer is not None:
                producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)
            await peers.close()
            await client.close()
        self.assertEqual(peers._tracks, {})
        self.assertEqual(peers._watchers, {})

    async def test_replacing_run_releases_idle_peer_and_watcher(self):
        run = _Run()
        runs = _Runs(run)
        peers = PeerManager(runs)
        # Hashable test peer with the same close contract as RTCPeerConnection.
        class IdlePeer:
            closed = False
            connectionState = "new"

            async def close(self):
                self.closed = True

        peer = IdlePeer()
        track = BufferedVideoTrack(run)
        peers._tracks[peer] = track
        watcher = asyncio.create_task(peers._watch(peer, "test", run))
        peers._watchers[peer] = watcher
        runs.run = _Run()
        await asyncio.wait_for(watcher, timeout=1)
        self.assertTrue(peer.closed)
        self.assertEqual(track.readyState, "ended")
        self.assertEqual(peers._tracks, {})
        await peers.close()

    async def test_abandoned_negotiation_has_a_bounded_lifetime(self):
        run = _Run()
        peers = PeerManager(_Runs(run))

        class IdlePeer:
            connectionState = "new"
            closed = False

            async def close(self):
                self.closed = True

        peer = IdlePeer()
        peers._tracks[peer] = BufferedVideoTrack(run)
        with patch("server.media.peers.CONNECT_TIMEOUT_SECONDS", 0):
            await asyncio.wait_for(peers._watch(peer, "test", run), timeout=0.2)
        self.assertTrue(peer.closed)
        self.assertEqual(peers._tracks, {})
        await peers.close()

    async def test_completed_clip_keeps_peer_until_first_frame_ack_deadline(self):
        run = _Run()
        run.data["state"] = "completed"
        peers = PeerManager(_Runs(run))

        class IdlePeer:
            connectionState = "connected"
            closed = False

            async def close(self):
                self.closed = True

        peer = IdlePeer()
        track = BufferedVideoTrack(run)
        await track.prime()
        await track.recv()
        peers._tracks[peer] = track
        watcher = asyncio.create_task(peers._watch(peer, "test", run))
        peers._watchers[peer] = watcher
        try:
            await asyncio.sleep(1.05)
            self.assertFalse(watcher.done(), "Terminal grace must not preempt the first-frame ACK deadline")
            self.assertFalse(peer.closed)
            with patch("server.media.video.FIRST_FRAME_ACK_TIMEOUT_SECONDS", 0.01):
                with self.assertRaises(MediaStreamError):
                    await track.recv()
            await asyncio.wait_for(watcher, timeout=0.3)
            self.assertTrue(peer.closed)
            self.assertEqual(peers._tracks, {})
            self.assertEqual(peers._watchers, {})
        finally:
            await peers.close()

    async def test_offer_without_clock_data_channel_is_rejected_without_peer_leak(self):
        peers = PeerManager(_Runs(_Run()))
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        client.addTransceiver("video", direction="recvonly")
        try:
            await client.setLocalDescription(await client.createOffer())
            with self.assertRaisesRegex(ServiceError, "invalid_media_offer"):
                await peers.answer("test", client.localDescription.sdp, client.localDescription.type)
            self.assertEqual(peers._tracks, {})
            self.assertEqual(peers._watchers, {})
        finally:
            await peers.close()
            await client.close()


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_ready_segment_notification_does_not_require_another_analyzed_frame(self):
        run, socket = _Run(), _Socket()
        run.data["playback_ready"] = False
        task = asyncio.create_task(send_updates(socket, _Runs(run), "test"))
        try:
            await socket.wait_sent(1)
            run.data["playback_ready"] = True
            await socket.wait_sent(2)
            self.assertEqual(len(socket.sent), 2)
            self.assertTrue(socket.sent[-1]["playback_ready"])
            self.assertEqual(socket.sent[-1]["processed_frames"], 0)
        finally:
            run.data["state"] = "stopped"
            await asyncio.wait_for(task, 1)

    async def test_only_analysis_or_state_changes_push_and_terminal_closes(self):
        run, socket = _Run(), _Socket()
        task = asyncio.create_task(send_updates(socket, _Runs(run), "test"))
        await asyncio.sleep(0.01)
        self.assertTrue(socket.accepted)
        self.assertEqual(len(socket.sent), 1)
        run.data["processing_fps"] = 99
        await asyncio.sleep(0.07)
        self.assertEqual(len(socket.sent), 1)
        run.data["processed_frames"] += 1
        await asyncio.sleep(0.24)
        self.assertEqual(len(socket.sent), 2)
        run.data["state"] = "stopped"
        await asyncio.wait_for(task, timeout=1)
        self.assertEqual(len(socket.sent), 3)
        self.assertEqual(socket.closed, 1000)

    async def test_frame_rate_analysis_updates_coalesce_without_delaying_terminal_state(self):
        run, socket = _Run(), _Socket()
        with patch("server.media.updates.SNAPSHOT_INTERVAL_SECONDS", 1):
            task = asyncio.create_task(send_updates(socket, _Runs(run), "test"))
            await asyncio.sleep(0.01)
            for sequence in range(1, 10):
                run.data["processed_frames"] = sequence
                await asyncio.sleep(0.005)
            self.assertEqual(len(socket.sent), 1)
            run.data["state"] = "completed"
            await asyncio.wait_for(task, timeout=0.3)
        self.assertEqual(len(socket.sent), 2)
        self.assertEqual(socket.sent[-1]["processed_frames"], 9)
        self.assertEqual(socket.sent[-1]["state"], "completed")

    async def test_quiet_socket_detects_disconnect_and_missing_run_rejects(self):
        socket = _Socket()
        task = asyncio.create_task(send_updates(socket, _Runs(_Run()), "test"))
        await asyncio.sleep(0.01)
        socket.disconnected.set()
        await asyncio.wait_for(task, timeout=0.5)
        missing = _Socket()
        await send_updates(missing, _Runs(None), "missing")
        self.assertFalse(missing.accepted)
        self.assertEqual(missing.closed, 1008)
