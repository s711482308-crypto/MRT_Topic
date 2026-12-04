"""Pushed run snapshots and WebSocket lifecycle independent of frame timing."""

import asyncio
import unittest
from unittest.mock import patch

from media_fixtures import AnalyzedRun, RunRegistry, SnapshotSocket
from server.media.updates import send_updates


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_playback_change_notification_does_not_require_another_analyzed_frame(self):
        run, socket = AnalyzedRun(), SnapshotSocket()
        run.data["playback_ready"] = False
        task = asyncio.create_task(send_updates(socket, RunRegistry(run), "test"))
        try:
            await socket.wait_sent(1)
            run.data["playback_ready"] = True
            await socket.wait_sent(2)
            self.assertEqual(len(socket.sent), 2)
            self.assertTrue(socket.sent[-1]["playback_ready"])
            self.assertEqual(socket.sent[-1]["processed_frames"], 0)
            run.playback_cancel_event.set()
            await socket.wait_sent(3)
            self.assertTrue(socket.sent[-1]["playback_cancelled"])
            self.assertEqual(socket.sent[-1]["processed_frames"], 0)
            run.data.update(playback_pacing="adaptive", playback_rate=.3)
            await socket.wait_sent(4)
            self.assertEqual(socket.sent[-1]["playback_pacing"], "adaptive")
            self.assertEqual(socket.sent[-1]["playback_rate"], .3)
            self.assertEqual(socket.sent[-1]["processed_frames"], 0)
        finally:
            run.data["state"] = "stopped"
            await asyncio.wait_for(task, 1)

    async def test_only_analysis_or_state_changes_push_and_terminal_closes(self):
        run, socket = AnalyzedRun(), SnapshotSocket()
        task = asyncio.create_task(send_updates(socket, RunRegistry(run), "test"))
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
        run, socket = AnalyzedRun(), SnapshotSocket()
        with patch("server.media.updates.SNAPSHOT_INTERVAL_SECONDS", 1):
            task = asyncio.create_task(send_updates(socket, RunRegistry(run), "test"))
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
        socket = SnapshotSocket()
        task = asyncio.create_task(send_updates(socket, RunRegistry(AnalyzedRun()), "test"))
        await asyncio.sleep(0.01)
        socket.disconnected.set()
        await asyncio.wait_for(task, timeout=0.5)
        missing = SnapshotSocket()
        await send_updates(missing, RunRegistry(None), "missing")
        self.assertFalse(missing.accepted)
        self.assertEqual(missing.closed, 1008)


if __name__ == "__main__":
    unittest.main()
