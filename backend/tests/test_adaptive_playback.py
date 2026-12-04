"""Complete-frame adaptive replay preserves clocks while avoiding cyclic starvation."""

import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from aiortc.codecs.vpx import Vp8Encoder
from aiortc.mediastreams import MediaStreamError
from media_fixtures import AnalyzedRun, MetadataChannel, rtp_timestamp
from server.core.config import Settings
from server.media.video import BufferedVideoTrack
from server.services.runs.consumer import RunConsumer
from server.services.runs.session import Run
from server.services.runs.throughput import AnalysisThroughput
from server.types.contracts import AnalysisResult
from server.types.stream import FramePacket, InputComplete, InputSegmentComplete

FRAME = np.zeros((48, 64, 3), dtype=np.uint8)


def source(fps=30):
    return dict(id="fixture", kind="video", fps=fps, width=64, height=48, total_frames=90)


def result(timestamp):
    return AnalysisResult([], [], None, timestamp)


class TimedMetadataChannel(MetadataChannel):
    def __init__(self):
        super().__init__()
        self.waiting_since = None
        self.wait_seconds = 0

    def send(self, value):
        super().send(value)
        state = self.sent[-1]["type"]
        if state == "playback-buffering":
            self.waiting_since = time.perf_counter()
        elif state in {"playback-playing", "playback-ended"} and self.waiting_since is not None:
            self.wait_seconds += time.perf_counter() - self.waiting_since
            self.waiting_since = None


class ThroughputTests(unittest.TestCase):
    def test_rate_uses_recent_active_work_and_recovers_without_speed_bursts(self):
        estimate = AnalysisThroughput()
        for index in range(40):
            estimate.observe(index / 30, .1, now=index * .1)
        slow = estimate.rate
        self.assertGreater(slow, 0)
        self.assertLess(slow, 1 / 3)
        for index in range(40, 80):
            estimate.observe(index / 30, .001, now=3.9 + (index - 39) * .001)
        self.assertGreater(estimate.rate, slow)
        self.assertLess(estimate.rate, slow + .01, "A burst of cheap frames may not drain the next segment")
        # Waiting without a viewer is not input/analysis work. Once the recent
        # supply is fast, elapsed playback time permits a gradual recovery.
        estimate.observe(80 / 30, .001, now=20)
        self.assertEqual(estimate.rate, 1)
        self.assertEqual(len(estimate._samples), 32)

    def test_fast_models_and_slow_camera_input_do_not_invent_a_native_fps(self):
        estimate = AnalysisThroughput()
        for index in range(40):
            # A 5-fps source can be analyzed at 8 fps. Input waits belong in
            # supply cost; capture and inference are not added as whole chunks.
            active = .125 if index % 10 else .875
            estimate.observe(index / 5, active, now=index / 5)
        self.assertGreater(estimate.rate, .85)
        self.assertLessEqual(estimate.rate, 1)
        fast = AnalysisThroughput()
        for index in range(40):
            fast.observe(index / 30, .005, now=index * .005)
        self.assertEqual(fast.rate, 1)

    def test_adaptive_needs_one_complete_segment_and_native_preserves_prebuffer(self):
        for pacing in ("native", "adaptive"):
            run = Run(source(), .35, 1, segment_seconds=.1, pacing=pacing)
            for index in range(3):
                timestamp = index / 30
                run.record_analysis_work(timestamp, .1)
                run.publish_analysis(FramePacket(index, timestamp, FRAME), result(timestamp))
            self.assertEqual(run.snapshot()["playback_ready"], pacing == "adaptive")
            self.assertEqual(run.snapshot()["playback_pacing"], pacing)
            self.assertEqual(run.snapshot()["playback_rate"] == 1, pacing == "native")

    def test_invalid_pacing_is_rejected_by_configuration_and_run(self):
        for pacing in (True, None, [], "fast"):
            with self.subTest(pacing=pacing):
                with self.assertRaisesRegex(ValueError, "pacing"):
                    Settings._validate_pipeline(dict(input=dict(queue_capacity=1), playback=dict(pacing=pacing)))
                with self.assertRaisesRegex(ValueError, "pacing"):
                    Run(source(), .35, 1, pacing=pacing)

    def test_consumer_excludes_metadata_and_segment_backpressure_from_supply_rate(self):
        clock = SimpleNamespace(now=0.0)
        run = Run(source(), .35, 1, segment_seconds=.1, ready_segments=4, pacing="adaptive")
        run.data["queue_capacity"] = 1
        original_publish, original_finish = run.publish_analysis, run.finish_segment

        def publish(packet, analysis):
            clock.now += 500
            return original_publish(packet, analysis)

        def finish(count):
            clock.now += 500
            return original_finish(count)

        def packets(*args):
            for index in range(3):
                if index == 2:
                    yield InputSegmentComplete(index)
                clock.now += .025
                yield FramePacket(index, index / 30, FRAME)
            yield InputComplete(3)

        def analyze(frame, timestamp):
            clock.now += .125
            return result(timestamp)

        producer = SimpleNamespace(start=lambda: None, ident=None)
        analyzer = SimpleNamespace(analyze=analyze, close=lambda: None)
        run.publish_analysis, run.finish_segment = publish, finish
        with patch("server.services.runs.consumer.VideoProducer", return_value=producer), \
                patch("server.services.runs.consumer.file_packets", side_effect=packets), \
                patch("server.services.runs.consumer.time.perf_counter", side_effect=lambda: clock.now):
            RunConsumer(lambda **kwargs: analyzer).process(run, source(), "unused")
        snapshot = run.snapshot()
        self.assertEqual(snapshot["state"], "completed")
        self.assertEqual(snapshot["processed_frames"], 3)
        self.assertGreater(snapshot["playback_rate"], .15)
        self.assertLess(snapshot["playback_rate"], .25)
        self.assertLess(snapshot["processing_fps"], .01)


class AdaptiveReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_fps_replay_preserves_small_jitter_and_rebases_long_pauses_without_bursting(self):
        cases = ((11.2, [.79, 1], [10, 11.2, 12, 13], [0, 90_000, 180_000, 270_000]),
                 (12.8, [.99, 1], [10, 12.8, 13.8, 14.8], [0, 252_000, 342_000, 432_000]))
        for arrival, expected_delays, expected_presented, expected_pts in cases:
            with self.subTest(second_frame_arrival=arrival):
                run, channel = AnalyzedRun(), MetadataChannel()
                run.limit = 4
                run.data.update(state="completed", playback_pacing="adaptive", playback_rate=1 / 30)
                original_metadata = run.metadata_for

                def metadata(sequence):
                    item = original_metadata(sequence)
                    if item is not None:
                        item.update(source_timestamp=(sequence - 1) / 30, analysis_timestamp=(sequence - 1) / 30)
                    return item

                run.metadata_for = metadata
                track = BufferedVideoTrack(run)
                track.set_metadata_channel(channel)
                clock = SimpleNamespace(now=10)
                delays, presented, codec_pts = [], [], []

                async def elapsed(awaitable, timeout):
                    awaitable.close()
                    delays.append(timeout)
                    clock.now += timeout
                    raise asyncio.TimeoutError

                try:
                    await track.prime()
                    encoder = Vp8Encoder()
                    with patch("server.media.playback_clock.time.perf_counter", side_effect=lambda: clock.now), \
                            patch("server.media.playback_clock.asyncio.wait_for", side_effect=elapsed):
                        for requested_at in (10, arrival, arrival + .01, arrival + .02):
                            clock.now = max(clock.now, requested_at)
                            frame = await track.recv()
                            presented.append(clock.now)
                            _, pts = encoder.encode(frame)
                            codec_pts.append(pts)
                            self.assertEqual(rtp_timestamp(frame), pts)
                            if len(presented) == 1:
                                track.acknowledge_first_frame()
                        with self.assertRaises(MediaStreamError):
                            await track.recv()
                    self.assertEqual(len(delays), len(expected_delays))
                    for actual, expected in zip(delays, expected_delays):
                        self.assertAlmostEqual(actual, expected)
                    for actual, expected in zip(presented, expected_presented):
                        self.assertAlmostEqual(actual, expected)
                    frames = [item for item in channel.sent if item["type"] == "frame"]
                    self.assertEqual([item["sequence"] for item in frames], [1, 2, 3, 4])
                    self.assertEqual([item["source_timestamp"] for item in frames], [index / 30 for index in range(4)])
                    self.assertEqual([item["analysis_timestamp"] for item in frames], [index / 30 for index in range(4)])
                    self.assertEqual([item["pts"] for item in frames], expected_pts)
                    self.assertEqual(codec_pts, expected_pts)
                    self.assertEqual(run.advanced, [1, 2, 3, 4])
                finally:
                    track.stop()
                    await track.wait_closed()

    async def test_next_segment_arriving_before_frame_deadline_does_not_report_buffering(self):
        for now, late in ((10.02, False), (10.13, True)):
            with self.subTest(late=late):
                run, channel = AnalyzedRun(), MetadataChannel()
                run.limit = 2
                track = BufferedVideoTrack(run)
                track.set_metadata_channel(channel)
                try:
                    await track.prime()
                    await track.recv()
                    track.acknowledge_first_frame()
                    track.clock.deadline = 10
                    track.clock.source_interval = .1
                    original = run.metadata_for
                    calls = 0

                    def metadata(sequence):
                        nonlocal calls
                        calls += 1
                        return None if calls == 1 else original(sequence)

                    async def arrived(awaitable, timeout):
                        awaitable.close()
                        raise asyncio.TimeoutError

                    run.metadata_for = metadata
                    with patch("server.media.playback_clock.time.perf_counter", return_value=now), \
                            patch("server.media.video.asyncio.wait_for", side_effect=arrived):
                        _, sequence, _, _ = await track._next_frame()
                    self.assertEqual(sequence, 2)
                    controls = [message["type"] for message in channel.sent if message["type"] != "frame"]
                    self.assertEqual(controls, ["playback-buffering", "playback-playing"] if late else [])
                finally:
                    track.stop()
                    await track.wait_closed()

    async def test_slow_periodic_analysis_replays_every_frame_with_less_buffer_wait(self):
        measurements = {}
        for pacing in ("native", "adaptive"):
            run = Run(source(300), .35, 1, segment_seconds=.05, pacing=pacing)
            run.data["state"] = "running"
            run.open_playback_reader = lambda: SimpleNamespace(read=lambda sequence: FRAME.copy(), close=lambda: None)
            stop, finished = threading.Event(), threading.Event()
            failure = []

            def analyze():
                try:
                    for index in range(90):
                        if stop.is_set():
                            return
                        started = time.perf_counter()
                        # The third segment contains a late heavy action call.
                        stop.wait(.02 + (.2 if index == 35 else 0))
                        timestamp = index / 300
                        run.record_analysis_work(timestamp, time.perf_counter() - started)
                        run.publish_analysis(FramePacket(index, timestamp, FRAME), result(timestamp))
                    run.finish_analysis(90)
                    with run.lock:
                        run.data["state"] = "completed"
                except Exception as exc:
                    if not stop.is_set():
                        failure.append(exc)
                finally:
                    finished.set()

            producer = threading.Thread(target=analyze)
            requested_at = time.perf_counter()
            producer.start()
            channel, track = TimedMetadataChannel(), BufferedVideoTrack(run)
            track.set_metadata_channel(channel)
            try:
                while not run.snapshot()["playback_ready"]:
                    self.assertFalse(failure)
                    await asyncio.sleep(.005)
                first_ready_seconds = time.perf_counter() - requested_at
                await track.prime()
                waits, frames, peak_segments = [], [], 0
                encoder = Vp8Encoder()
                while True:
                    started = time.perf_counter()
                    try:
                        frame = await asyncio.wait_for(track.recv(), 3)
                    except MediaStreamError:
                        break
                    elapsed = time.perf_counter() - started
                    frames.append(channel.sent[-1]["sequence"])
                    waits.append(elapsed)
                    peak_segments = max(peak_segments, run.timeline.stats()["ready_segments"])
                    if len(frames) in {1, 45, 90}:
                        _, codec_pts = encoder.encode(frame)
                        self.assertEqual(channel.sent[-1]["pts"], codec_pts)
                        self.assertEqual(rtp_timestamp(frame), codec_pts)
                    if len(frames) == 1:
                        track.acknowledge_first_frame()
                self.assertEqual(frames, list(range(1, 91)))
                self.assertLessEqual(peak_segments, 2)
                self.assertEqual(run.timeline.stats()["metadata_bytes"], 0)
                self.assertEqual(failure, [])
                buffering = sum(message["type"] == "playback-buffering" for message in channel.sent)
                measurements[pacing] = dict(buffering=buffering, buffer_wait_seconds=channel.wait_seconds,
                                            first_ready_seconds=first_ready_seconds, max_frame_gap=max(waits))
            finally:
                stop.set()
                run.stop_event.set()
                track.stop()
                await track.wait_closed()
                await asyncio.to_thread(producer.join, 3)
                self.assertTrue(finished.is_set())
        self.assertGreater(measurements["native"]["buffering"], measurements["adaptive"]["buffering"])
        self.assertLess(measurements["adaptive"]["buffer_wait_seconds"],
                        measurements["native"]["buffer_wait_seconds"] * .5)


if __name__ == "__main__":
    unittest.main()
