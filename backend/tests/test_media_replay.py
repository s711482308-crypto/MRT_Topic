"""Complete-segment replay, source pacing and camera-input lifetime."""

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
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.codecs.vpx import Vp8Encoder
from aiortc.mediastreams import MediaStreamError
from media_fixtures import AnalyzedRun, MetadataChannel, RunRegistry, rtp_timestamp
from runtime_fixtures import write_test_video
from server.core.config import PlaybackSettings
from server.input.video import FileFrameReader
from server.media.peers import PeerManager
from server.media.video import BufferedVideoTrack
from server.services.runs.manager import RunManager
from server.services.runs.session import Run
from server.types.contracts import AnalysisResult


class ReplayTrackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = write_test_video(Path(self.directory.name) / "input.avi", range(30, 150, 20))

    def replay_run(self):
        run = AnalyzedRun()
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

    async def test_empty_playback_ends_with_explicit_null_frame_identity(self):
        run, channel = self.replay_run(), MetadataChannel()
        run.metadata_for = lambda sequence: None
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            with self.assertRaises(MediaStreamError):
                await track.prime()
            self.assertEqual(channel.sent, [dict(type="playback-ended", run_id="test", sequence=None, pts=None)])
            self.assertFalse(track.first_frame_sent.is_set())
            self.assertFalse(track.final_frame_presented.is_set())
        finally:
            track.stop()
            await track.wait_closed()

    async def test_replay_decodes_every_original_frame_with_matching_metadata_and_codec_pts(self):
        run, channel = self.replay_run(), MetadataChannel()
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        encoder = Vp8Encoder()
        try:
            await track.prime()
            capture = track._reader.reader._capture
            for index in range(6):
                frame = await track.recv()
                _, encoded_timestamp = encoder.encode(frame)
                self.assertEqual(channel.sent[-1]["pts"], encoded_timestamp)
                self.assertEqual(channel.sent[-1]["sequence"], index + 1)
                self.assertEqual(channel.sent[-1]["persons"][0]["id"], index + 1)
                self.assertAlmostEqual(float(frame.to_ndarray(format="bgr24").mean()), 30 + index * 20, delta=2)
                track.acknowledge_first_frame()
            last_pts = channel.sent[-1]["pts"]
            track.acknowledge_final_frame(6, last_pts)
            self.assertFalse(track.final_frame_presented.is_set(), "An early ACK cannot finish a live stream")
            with self.assertRaises(MediaStreamError):
                await track.recv()
            self.assertEqual(channel.sent[-1], dict(type="playback-ended", run_id="test", sequence=6, pts=last_pts))
            for sequence, pts in ((5, last_pts), (6, last_pts - 1), (True, last_pts), (6.0, last_pts), (6, None)):
                track.acknowledge_final_frame(sequence, pts)
                self.assertFalse(track.final_frame_presented.is_set())
            track.acknowledge_final_frame(6, last_pts)
            self.assertTrue(track.final_frame_presented.is_set())
            await track.wait_closed()
            self.assertFalse(capture.isOpened())
            self.assertEqual(track.readyState, "ended")
            self.assertIsNone(track._reader)
            self.assertEqual(run.advanced, list(range(1, 7)))
            self.assertEqual(run.readers, {})
        finally:
            track.stop()
            await track.wait_closed()

    async def test_replay_pacing_starts_after_first_frame_ack_and_stop_interrupts_delay(self):
        run = self.replay_run()
        track = BufferedVideoTrack(run)
        waiting = None
        clock, delays = [10.0], []

        async def elapsed(awaitable, timeout):
            awaitable.close()
            delays.append(timeout)
            clock[0] += timeout
            raise asyncio.TimeoutError

        try:
            await track.prime()
            capture = track._reader.reader._capture
            with patch("server.media.playback_clock.time.perf_counter", side_effect=lambda: clock[0]):
                await track.recv()
                # Negotiation took ten seconds; only time since presentation
                # ACK belongs to the next frame's native replay deadline.
                clock[0] = 20.0
                track.acknowledge_first_frame()
                clock[0] += .01  # Decoder/encoder work has already used 10 ms.
                with patch("server.media.playback_clock.asyncio.wait_for", side_effect=elapsed):
                    await track.recv()
                self.assertEqual(len(delays), 1)
                self.assertAlmostEqual(delays[0], 1 / 30 - .01)

                run.metadata_for = lambda sequence: dict(
                    source_timestamp=60.0, sequence=sequence, width=64, height=48, run_id="test")
                waiting = asyncio.create_task(track.recv())
                await asyncio.sleep(0.01)
                self.assertFalse(waiting.done())
                track.stop()
                await track.wait_closed()
                with self.assertRaises(MediaStreamError):
                    await asyncio.wait_for(waiting, timeout=0.2)
            self.assertFalse(capture.isOpened())
        finally:
            track.stop()
            await track.wait_closed()
            if waiting is not None:
                await asyncio.gather(waiting, return_exceptions=True)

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
        runs = RunRegistry(run)
        peers = PeerManager(runs)
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        client.addTransceiver("video", direction="recvonly")
        channel = client.createDataChannel("mrt-clock")
        metadata = []

        @channel.on("message")
        def received(message):
            payload = json.loads(message)
            metadata.append(payload)
            if payload["type"] == "playback-ended":
                # This Python transport test checks the exact ACK wire. Real
                # browser presentation is verified separately through rVFC.
                channel.send(json.dumps(dict(type="final-frame-presented", sequence=payload["sequence"], pts=payload["pts"])))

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
        run, channel = self.replay_run(), MetadataChannel()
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
            await track.wait_closed()

    async def test_underflow_refills_watermark_before_resuming_and_terminal_tail_is_not_stranded(self):
        run, channel = self.replay_run(), MetadataChannel()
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
            # A refill watermark applies after actual starvation, not while
            # the next frame is still on time for its presentation deadline.
            track.clock.deadline = time.perf_counter() - 1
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
            await track.wait_closed()

    async def test_new_reader_seeks_to_earliest_retained_segment(self):
        run, channel = self.replay_run(), MetadataChannel()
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
            await track.wait_closed()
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
            await idle.wait_closed()
            active.stop()
            await active.wait_closed()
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
        idle, active, channel = BufferedVideoTrack(run), BufferedVideoTrack(run), MetadataChannel()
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
            await idle.wait_closed()
            active.stop()
            await active.wait_closed()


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
                runtime_path=Path(temporary), input_queue_capacity=2, default_confidence=.35, camera_reserve_mb=1,
                playback=PlaybackSettings(segment_seconds=.1, ready_segments=2, prebuffer_segments=2))
            manager = RunManager(settings, analyzer_factory=Analyzer,
                                 components=SimpleNamespace(required_assets=lambda: []))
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
                    idle, active, channel = BufferedVideoTrack(run), BufferedVideoTrack(run), MetadataChannel()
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
                    await idle.wait_closed()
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
                            await track.wait_closed()
                    await asyncio.to_thread(manager.close, 3)


if __name__ == "__main__":
    unittest.main()
