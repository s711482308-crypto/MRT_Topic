"""Playback scheduling and the video track timing contract."""

import asyncio
import unittest
from unittest.mock import patch

import numpy as np
from aiortc.mediastreams import MediaStreamError
from media_fixtures import AnalyzedRun, MetadataChannel, rtp_timestamp
from server.media.playback_clock import PlaybackClock
from server.media.video import BufferedVideoTrack


class PlaybackClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_scheduler_pause_rebases_without_bursting_remaining_frames(self):
        clock, stopped, delays = PlaybackClock(), asyncio.Event(), []

        async def elapsed(awaitable, timeout):
            awaitable.close()
            delays.append(timeout)
            raise asyncio.TimeoutError

        with patch("server.media.playback_clock.time.perf_counter", side_effect=[10, 11, 11.01]), \
                patch("server.media.playback_clock.asyncio.wait_for", side_effect=elapsed):
            await clock.pace(0, stopped)
            await clock.pace(0.1, stopped)
            await clock.pace(0.2, stopped)
        self.assertEqual(len(delays), 1)
        self.assertAlmostEqual(delays[0], 0.09)

    async def test_replay_media_clock_ignores_small_scheduler_jitter(self):
        clock, stopped = PlaybackClock(), asyncio.Event()
        with patch("server.media.playback_clock.time.perf_counter", side_effect=[10, 10.04, 10.08]):
            await clock.pace(0, stopped)
            self.assertEqual(clock.presentation_time(10.002), 10)
            await clock.pace(1 / 30, stopped)
            self.assertAlmostEqual(clock.presentation_time(10.042), 10 + 1 / 30)
            await clock.pace(2 / 30, stopped)
            self.assertAlmostEqual(clock.presentation_time(10.083), 10 + 2 / 30)

    async def test_native_30_fps_preserves_100ms_jitter_budget(self):
        for lateness, rebase in ((.09, False), (.11, True)):
            with self.subTest(lateness=lateness):
                clock, stopped = PlaybackClock(), asyncio.Event()
                now = 10 + 1 / 30 + lateness
                with patch("server.media.playback_clock.time.perf_counter", side_effect=[10, now]):
                    await clock.pace(0, stopped)
                    await clock.pace(1 / 30, stopped)
                self.assertAlmostEqual(clock.wall_anchor, 10 + (lateness if rebase else 0))
                self.assertAlmostEqual(clock.presentation_time(now), now if rebase else 10 + 1 / 30)

    async def test_replay_deadlines_do_not_accumulate_previous_frame_lateness(self):
        clock, stopped, delays = PlaybackClock(), asyncio.Event(), []

        async def elapsed(awaitable, timeout):
            awaitable.close()
            delays.append(timeout)
            raise asyncio.TimeoutError

        with patch("server.media.playback_clock.time.perf_counter", side_effect=[10, 10.15, 10.16]), \
                patch("server.media.playback_clock.asyncio.wait_for", side_effect=elapsed):
            await clock.pace(0, stopped)
            await clock.pace(0.1, stopped)
            await clock.pace(0.2, stopped)
        self.assertEqual(len(delays), 1)
        self.assertAlmostEqual(delays[0], 0.04)


class VideoTrackTests(unittest.IsolatedAsyncioTestCase):
    async def test_frame_metadata_matches_actual_vp8_and_h264_encoder_timestamps(self):
        from aiortc.codecs.h264 import H264Encoder
        from aiortc.codecs.vpx import Vp8Encoder

        for encoder_type in (Vp8Encoder, H264Encoder):
            run, channel = AnalyzedRun(), MetadataChannel()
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
                await track.wait_closed()

    async def test_first_frame_is_pinned_and_media_origin_matches_pts_zero(self):
        run = AnalyzedRun()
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
            await track.wait_closed()

    async def test_terminal_analysis_does_not_truncate_remaining_buffered_frames(self):
        run = AnalyzedRun()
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
            await track.wait_closed()

    async def test_underflow_does_not_repeat_frames_and_stop_unblocks_it(self):
        run = AnalyzedRun()
        run.limit = 1
        track = BufferedVideoTrack(run)
        await track.prime()
        await track.recv()
        track.acknowledge_first_frame()
        waiting = asyncio.create_task(track.recv())
        await asyncio.sleep(0.03)
        self.assertFalse(waiting.done())
        track.stop()
        await track.wait_closed()
        with self.assertRaises(MediaStreamError):
            await asyncio.wait_for(waiting, timeout=0.2)

    async def test_not_ready_run_cannot_open_playback_reader(self):
        run = AnalyzedRun()
        run.data.update(state="failed", playback_ready=False)
        track = BufferedVideoTrack(run)
        with patch.object(run, "open_playback_reader") as opened:
            with self.assertRaises(MediaStreamError):
                await track.prime()
            opened.assert_not_called()

    async def test_first_frame_ack_gates_all_later_frames(self):
        track = BufferedVideoTrack(AnalyzedRun())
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
            await track.wait_closed()

    async def test_missing_ack_times_out_and_stop_unblocks_ack_wait(self):
        for stop in (False, True):
            track = BufferedVideoTrack(AnalyzedRun())
            await track.prime()
            await track.recv()
            with patch("server.media.video.FIRST_FRAME_ACK_TIMEOUT_SECONDS", 0.03):
                waiting = asyncio.create_task(track.recv())
                if stop:
                    await asyncio.sleep(.01)
                    track.stop()
                    await track.wait_closed()
                with self.assertRaises(MediaStreamError):
                    await asyncio.wait_for(waiting, .2)
            self.assertEqual(track.readyState, "ended")
            self.assertFalse(track.first_frame_acknowledged)

    async def test_pinned_metadata_stays_paired_with_its_own_frame(self):
        run, channel = AnalyzedRun(), MetadataChannel()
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
            await track.wait_closed()
        self.assertEqual(channel.listeners["open"], [])

    async def test_group_frame_metadata_preserves_source_group_and_candidate_identity(self):
        run, channel = AnalyzedRun(), MetadataChannel()
        run.data.update(source_id="camera-a", tracking_group_id="group-a")
        run.metadata[1] = dict(run.metadata_for(1), source_id="camera-a", tracking_group_id="group-a",
                               persons=[dict(id=7, global_id=19, identity_status="candidate")])
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            frame = await track.recv()
            payload = channel.sent[0]
            self.assertEqual(payload["pts"], rtp_timestamp(frame))
            self.assertEqual(payload["run_id"], "test")
            self.assertEqual(payload["source_id"], "camera-a")
            self.assertEqual(payload["tracking_group_id"], "group-a")
            self.assertEqual(payload["persons"], [dict(id=7, global_id=19, identity_status="candidate")])
        finally:
            track.stop()
            await track.wait_closed()

    async def test_wrong_source_or_group_metadata_clears_overlay_but_preserves_owned_identity(self):
        for incorrect in ({"source_id": "other-camera"}, {"tracking_group_id": "other-group"}):
            with self.subTest(incorrect=incorrect):
                run, channel = AnalyzedRun(), MetadataChannel()
                run.data.update(source_id="camera-a", tracking_group_id="group-a")
                run.metadata[1] = dict(run.metadata_for(1), persons=[dict(id=7)], **incorrect)
                track = BufferedVideoTrack(run)
                track.set_metadata_channel(channel)
                try:
                    await track.prime()
                    await track.recv()
                    payload = channel.sent[0]
                    self.assertEqual(payload["source_id"], "camera-a")
                    self.assertEqual(payload["tracking_group_id"], "group-a")
                    self.assertEqual(payload["persons"], [])
                    self.assertIsNone(payload["analysis_timestamp"])
                finally:
                    track.stop()
                    await track.wait_closed()

    async def test_mismatched_metadata_clears_overlay(self):
        run, channel = AnalyzedRun(), MetadataChannel()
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
            await track.wait_closed()

    async def test_pending_and_congested_metadata_never_block_video(self):
        run, channel = AnalyzedRun(), MetadataChannel("connecting")
        track = BufferedVideoTrack(run)
        track.set_metadata_channel(channel)
        try:
            await track.prime()
            await track.recv()
            self.assertEqual(channel.sent, [])
            self.assertIsInstance(track._metadata.pending, str)
            channel.open()
            self.assertEqual(channel.sent[0]["pts"], 0)
            track.acknowledge_first_frame()
            channel.bufferedAmount = 256 * 1024
            await track.recv()
            self.assertEqual(len(channel.sent), 1)
            self.assertIsNone(track._metadata.pending)
            channel.bufferedAmount = 0
            await track.recv()
            self.assertEqual(channel.sent[-1]["sequence"], 3)
        finally:
            track.stop()
            await track.wait_closed()

    async def test_invalid_or_oversized_metadata_does_not_fail_video(self):
        run, channel = AnalyzedRun(), MetadataChannel()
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
            await track.wait_closed()


if __name__ == "__main__":
    unittest.main()
