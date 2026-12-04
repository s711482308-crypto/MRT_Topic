"""Presentation scheduling without media peers, video input or model resources."""

import asyncio
import unittest
from unittest.mock import patch

from server.media.playback_clock import PlaybackClock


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
