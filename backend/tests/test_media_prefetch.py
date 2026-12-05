"""Bounded replay prefetch and decoder ownership under slow input I/O."""

import asyncio
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from aiortc.codecs.vpx import Vp8Encoder
from aiortc.mediastreams import MediaStreamError
from media_fixtures import AnalyzedRun, MetadataChannel, RunRegistry
from server.input.video import FileFrameReader
from server.media.peers import PeerManager
from server.media.playback_reader import PlaybackReader
from server.media.video import BufferedVideoTrack


class PrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_closing_a_late_viewer_cancels_ordinal_scan_after_current_grab(self):
        entered, release = threading.Event(), threading.Event()
        capture = Mock()

        def grab():
            entered.set()
            if not release.wait(timeout=2):
                raise TimeoutError("Test did not release the current native grab")
            return True

        capture.grab.side_effect = grab
        with patch("server.input.video.open_capture", return_value=capture):
            reader = PlaybackReader(lambda: FileFrameReader("input.mp4"))
            reading = asyncio.create_task(reader.read(10_000))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                reader.close()
                capture.release.assert_not_called()
                release.set()
                with self.assertRaisesRegex(RuntimeError, "cancelled"):
                    await asyncio.wait_for(reading, 1)
                await reader.wait_closed()
                capture.grab.assert_called_once()
                capture.release.assert_called_once()
            finally:
                release.set()
                reader.close()
                await reader.wait_closed()

    async def test_slow_boundary_prefetch_preserves_frames_and_does_not_block_another_source(self):
        run, channel = AnalyzedRun(), MetadataChannel()
        run.data["state"] = "completed"
        run.limit = 4
        reads, closed, decoder_threads = [], [], set()
        boundary, resume = threading.Event(), threading.Event()

        def read(sequence):
            decoder_threads.add(threading.get_ident())
            reads.append(sequence)
            if sequence == 5:
                boundary.set()
                if not resume.wait(2):
                    raise TimeoutError("Test did not release the chunk boundary")
            return np.full_like(run.frame, sequence)

        def close():
            decoder_threads.add(threading.get_ident())
            closed.append(True)

        run.open_playback_reader = lambda: SimpleNamespace(read=read, close=close)
        track, other = BufferedVideoTrack(run), BufferedVideoTrack(AnalyzedRun())
        track.set_metadata_channel(channel)
        encoder = Vp8Encoder()
        try:
            await track.prime()
            first = await track.recv()
            _, first_pts = encoder.encode(first)
            self.assertEqual(channel.sent[-1]["pts"], first_pts)
            await asyncio.sleep(.04)
            self.assertEqual(reads, [1], "A viewer awaiting first presentation may pin only one frame")
            track.acknowledge_first_frame()
            await asyncio.sleep(.04)
            self.assertEqual(reads, [1, 2, 3, 4], "A paused consumer must not decode the entire source")
            run.limit = 8
            second = await track.recv()
            _, second_pts = encoder.encode(second)
            self.assertEqual(channel.sent[-1]["pts"], second_pts)
            self.assertTrue(await asyncio.to_thread(boundary.wait, 1))
            self.assertEqual(channel.sent[-1]["sequence"], 2, "Decode the next chunk before its playback boundary")
            self.assertEqual(reads, [1, 2, 3, 4, 5])
            # Another source can negotiate and present while this decoder is
            # deliberately blocked; no event-loop-wide decoder stall is allowed.
            await asyncio.wait_for(other.prime(), .5)
            await asyncio.wait_for(other.recv(), .5)
            resume.set()
            for sequence in range(3, 9):
                frame = await track.recv()
                _, codec_pts = encoder.encode(frame)
                self.assertEqual(int(frame.to_ndarray(format="bgr24")[0, 0, 0]), sequence)
                self.assertEqual(channel.sent[-1]["sequence"], sequence)
                self.assertEqual(channel.sent[-1]["pts"], codec_pts)
            with self.assertRaises(MediaStreamError):
                await track.recv()
            await track.wait_closed()
            self.assertEqual(reads, list(range(1, 9)))
            self.assertEqual(run.advanced, list(range(1, 9)))
            self.assertEqual(closed, [True])
            self.assertEqual(len(decoder_threads), 1)
            self.assertNotIn(threading.get_ident(), decoder_threads)
        finally:
            resume.set()
            for item in (track, other):
                item.stop()
                await item.wait_closed()

    async def test_stop_during_open_or_read_waits_for_decoder_before_releasing_media_lease(self):
        cases = (("open", False, False), ("read", False, False), ("read", True, False),
                 ("open", False, True), ("read", False, True))
        for blocked_stage, close_failure, batch_cancel in cases:
            with self.subTest(stage=blocked_stage, close_failure=close_failure, batch_cancel=batch_cancel):
                run = AnalyzedRun()
                entered, resume = threading.Event(), threading.Event()
                operations = []

                def pause(stage):
                    operations.append(stage)
                    if stage == blocked_stage:
                        entered.set()
                        if not resume.wait(2):
                            raise TimeoutError("Test did not release decoder I/O")

                def read(sequence):
                    pause("read")
                    return run.frame.copy()

                def close():
                    operations.append("close")
                    if close_failure:
                        raise RuntimeError("decoder close failed")

                def opened():
                    pause("open")
                    return SimpleNamespace(read=read, close=close)

                run.open_playback_reader = opened
                track = BufferedVideoTrack(run)
                runs = RunRegistry(run)
                peers = PeerManager(runs)

                class Peer:
                    closed = False
                    connectionState = "connected"

                    async def close(self):
                        self.closed = True

                peer = Peer()
                runs.acquire_media(run)
                peers._tracks[peer], peers._leases[peer] = track, run
                priming = asyncio.create_task(track.prime())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                    if batch_cancel:
                        run.playback_cancel_event.set()
                        releasing = asyncio.create_task(peers._watch(peer, "test", run))
                        peers._watchers[peer] = releasing
                    else:
                        releasing = asyncio.create_task(peers._release(peer))
                    await asyncio.sleep(.03)
                    self.assertEqual(track.readyState, "ended")
                    self.assertFalse(releasing.done())
                    self.assertFalse(peer.closed)
                    self.assertEqual(runs.leases, 1)
                    self.assertNotIn("close", operations, "Closing may not race an active decoder operation")
                    for _ in range(2):
                        releasing.cancel()
                        await asyncio.sleep(.01)
                        self.assertFalse(releasing.done(), "Cancellation must still wait for the decoder lease")
                        self.assertEqual(runs.leases, 1)
                    with self.assertLogs("server.media.peers", level="ERROR") if close_failure else nullcontext():
                        resume.set()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(releasing, 1)
                    if close_failure:
                        with self.assertRaisesRegex(RuntimeError, "decoder close failed"):
                            await track.wait_closed()
                    with self.assertRaises(MediaStreamError):
                        await priming
                    self.assertTrue(peer.closed)
                    self.assertEqual(runs.leases, 0)
                    self.assertEqual(operations[-1], "close")
                    self.assertEqual(operations.count("close"), 1)
                    if blocked_stage == "open":
                        self.assertNotIn("read", operations, "A stop during open must not start a later read")
                finally:
                    resume.set()
                    await asyncio.gather(priming, return_exceptions=True)
                    await peers.close()

    async def test_read_outside_full_prefetch_window_is_rejected_without_dropping_queued_frames(self):
        reads = []
        reader = PlaybackReader(lambda: SimpleNamespace(
            read=lambda sequence: reads.append(sequence) or sequence, close=lambda: None))
        try:
            for sequence in (1, 2, 3):
                reader.prefetch(sequence)
            with self.assertRaisesRegex(ValueError, "bounded prefetch window"):
                await reader.read(4)
            self.assertEqual([await reader.read(sequence) for sequence in (1, 2, 3)], [1, 2, 3])
            self.assertEqual(await reader.read(4), 4)
            self.assertEqual(reads, [1, 2, 3, 4])
        finally:
            reader.close()
            await reader.wait_closed()


if __name__ == "__main__":
    unittest.main()
