"""WebRTC negotiation, reconnection and peer resource ownership."""

import asyncio
import gc
import json
import threading
import unittest
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from media_fixtures import AnalyzedRun, RunRegistry
from server.core.errors import ServiceError
from server.media import peers as peer_module
from server.media.peers import PeerManager
from server.media.video import BufferedVideoTrack


class PeerTests(unittest.IsolatedAsyncioTestCase):
    def signaling_peer(self):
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
                result = self.handlers["connectionstatechange"]()
                if result is not None:
                    await result

            async def close(self):
                self.close_calls += 1
                await self.change("closed")

        return SignalingPeer()

    async def connected_signaling_peer(self, run=None, manager=None):
        run = manager.runs.run if manager is not None else run or AnalyzedRun()
        runs, peer = manager.runs if manager is not None else RunRegistry(run), self.signaling_peer()
        manager = manager or PeerManager(runs)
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
                    await asyncio.wait_for(peers._release(peer), timeout=0.5)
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

    async def test_cleanup_survives_gc_and_cancelled_waiters_until_decoder_and_peer_finish(self):
        run = AnalyzedRun()
        decoder_started, decoder_release, decoder_closed = (threading.Event() for _ in range(3))
        self.addCleanup(decoder_release.set)

        def close_decoder():
            decoder_started.set()
            if not decoder_release.wait(5):
                raise TimeoutError("Test decoder was not released")
            decoder_closed.set()

        run.open_playback_reader = lambda: SimpleNamespace(read=lambda _: run.frame.copy(), close=close_decoder)
        peers, peer, runs = await self.connected_signaling_peer(run)
        track, watcher = peers._tracks[peer], peers._watchers[peer]
        peer_closing = asyncio.Event()
        transport_waiter = None
        finishing = False
        callers = []

        async def close_peer():
            nonlocal transport_waiter
            peer.close_calls += 1
            # The transport emits closed from inside close(), so its callback
            # must not await the cleanup that is waiting for this close.
            await peer.change("closed")
            if finishing:
                return
            future = asyncio.get_running_loop().create_future()
            transport_waiter = weakref.ref(future)
            peer_closing.set()
            # An owned cleanup must survive even when a transport's pending
            # future has no independent owner. This reproduces callback GC.
            await future

        peer.close = close_peer
        try:
            peer.connectionState = "failed"
            result = peer.handlers["connectionstatechange"]()
            if result is not None:
                # Match an emitter scheduling an async handler without keeping
                # an independent reference to the task after it starts.
                asyncio.create_task(result)
            self.assertTrue(await asyncio.to_thread(decoder_started.wait, 1))
            self.assertEqual(peers._tracks, {})
            self.assertEqual(runs.leases, 1, "Native decoder still owns the media")
            callers = [asyncio.create_task(peers._release(peer)),
                       asyncio.create_task(peers.close()), asyncio.create_task(peers.close())]
            await asyncio.sleep(.02)
            self.assertTrue(all(not task.done() for task in callers), "close must join cleanup removed from _tracks")
            callers[0].cancel()
            callers[1].cancel()
            await asyncio.sleep(.01)
            self.assertTrue(all(not task.done() for task in callers), "Cancelled waiters must retain decoder ownership")
            gc.collect()
            self.assertFalse(callers[2].done())
            self.assertEqual(runs.leases, 1)
            self.assertFalse(decoder_closed.is_set())
            decoder_release.set()
            await asyncio.wait_for(peer_closing.wait(), 1)
            await asyncio.sleep(0)
            gc.collect()
            self.assertIsNotNone(transport_waiter())
            self.assertFalse(transport_waiter().cancelled())
            self.assertEqual(runs.leases, 1, "Peer transport must finish before releasing its source")
            transport_waiter().set_result(None)
            results = await asyncio.wait_for(asyncio.gather(*callers, return_exceptions=True), 1)
            self.assertTrue(all(isinstance(result, asyncio.CancelledError) for result in results[:2]))
            self.assertIsNone(results[2])
            await asyncio.wait_for(watcher, 1)
            self.assertTrue(decoder_closed.is_set())
            self.assertEqual(track.readyState, "ended")
            self.assertEqual(peer.close_calls, 1)
            self.assertEqual(runs.leases, 0)
            self.assertEqual(peers._cleanups, {})
            self.assertEqual(peers._watchers, {})
            self.assertEqual(peers._leases, {})
        finally:
            finishing = True
            decoder_release.set()
            if transport_waiter is not None and (future := transport_waiter()) is not None and not future.done():
                future.set_result(None)
            await asyncio.gather(*callers, return_exceptions=True)
            await asyncio.wait_for(peers.close(), 1)

    async def test_resource_cleanup_errors_still_release_other_resources_and_lease(self):
        for stage in ("stop", "wait_closed", "peer_close"):
            with self.subTest(stage=stage):
                peers, peer, runs = await self.connected_signaling_peer()
                track = peers._tracks[peer]
                target, method = (peer, "close") if stage == "peer_close" else (track, stage)
                original = getattr(target, method)

                def failed_stop():
                    original()
                    raise RuntimeError("resource release failure")

                async def failed_close():
                    await original()
                    raise RuntimeError("resource release failure")

                failure = failed_stop if stage == "stop" else failed_close
                with patch.object(target, method, side_effect=failure), \
                        self.assertLogs("server.media.peers", level="ERROR"):
                    with self.assertRaisesRegex(RuntimeError, "resource release failure"):
                        await peers.close()
                self.assertEqual(peer.close_calls, 1)
                self.assertEqual(runs.leases, 0)
                self.assertEqual(peers._tracks, {})
                self.assertEqual(peers._leases, {})
                self.assertEqual(peers._watchers, {})
                self.assertEqual(peers._recovery_deadlines, {})
                self.assertEqual(peers._cleanups, {})

    async def test_partial_initialization_closes_peer_without_releasing_unacquired_lease(self):
        for stage in ("acquire", "track"):
            with self.subTest(stage=stage):
                runs = RunRegistry(AnalyzedRun())
                peers = PeerManager(runs)
                peer = Mock(close=AsyncMock())
                error = ServiceError("run_not_found", 404) if stage == "acquire" else RuntimeError("track setup failed")
                target, method = (runs, "acquire_media") if stage == "acquire" else (
                    peer_module, "BufferedVideoTrack")
                expected = "run_not_found" if stage == "acquire" else "invalid_media_offer"
                with patch("server.media.peers.RTCPeerConnection", return_value=peer), \
                        patch.object(target, method, side_effect=error), \
                        patch.object(runs, "release_media", wraps=runs.release_media) as release:
                    with self.assertRaisesRegex(ServiceError, expected):
                        await peers.answer("test", "offer", "offer")
                    self.assertEqual(release.call_count, int(stage == "track"))
                peer.close.assert_awaited_once()
                self.assertEqual(runs.leases, 0)
                self.assertEqual(peers._tracks, {})
                self.assertEqual(peers._leases, {})
                self.assertEqual(peers._watchers, {})
                self.assertEqual(peers._cleanups, {})
                await peers.close()

    async def test_cancelled_offer_and_manager_shutdown_join_primed_decoder_once(self):
        for interrupt in ("cancel", "shutdown"):
            with self.subTest(interrupt=interrupt):
                runs = RunRegistry(AnalyzedRun())
                peers, peer = PeerManager(runs), self.signaling_peer()
                entered, release = asyncio.Event(), asyncio.Event()
                prime = BufferedVideoTrack.prime
                primed = []

                async def waiting_prime(track):
                    await prime(track)
                    primed.append(track)
                    entered.set()
                    await release.wait()

                offer = None
                try:
                    with patch("server.media.peers.RTCPeerConnection", return_value=peer), \
                            patch.object(BufferedVideoTrack, "prime", waiting_prime):
                        offer = asyncio.create_task(peers.answer("test", "offer", "offer"))
                        await asyncio.wait_for(entered.wait(), 1)
                        self.assertEqual(runs.leases, 1)
                        if interrupt == "cancel":
                            offer.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await asyncio.wait_for(offer, 1)
                        else:
                            await asyncio.wait_for(peers.close(), 1)
                            self.assertFalse(offer.done())
                            release.set()
                            with self.assertRaisesRegex(ServiceError, "media_unavailable"):
                                await asyncio.wait_for(offer, 1)
                    self.assertEqual(peer.close_calls, 1)
                    self.assertEqual(primed[0].readyState, "ended")
                    await primed[0].wait_closed()
                    self.assertEqual(runs.leases, 0)
                    self.assertEqual(peers._tracks, {})
                    self.assertEqual(peers._leases, {})
                    self.assertEqual(peers._watchers, {})
                    self.assertEqual(peers._cleanups, {})
                finally:
                    release.set()
                    if offer is not None:
                        await asyncio.gather(offer, return_exceptions=True)
                    await peers.close()

    async def test_manager_close_joins_other_cleanup_before_propagating_one_peer_error(self):
        peers, failed, runs = await self.connected_signaling_peer()
        _, slow, _ = await self.connected_signaling_peer(manager=peers)
        entered, release = asyncio.Event(), asyncio.Event()
        stop = peers._tracks[failed].stop
        close = slow.close

        def failed_stop():
            stop()
            raise RuntimeError("decoder release failure")

        async def slow_close():
            entered.set()
            await release.wait()
            await close()

        slow.close = slow_close
        closer = None
        try:
            with patch.object(peers._tracks[failed], "stop", side_effect=failed_stop), \
                    self.assertLogs("server.media.peers", level="ERROR"):
                closer = asyncio.create_task(peers.close())
                await asyncio.wait_for(entered.wait(), 1)
                await asyncio.sleep(.01)
                self.assertFalse(closer.done(), "A failed peer must not detach another peer's cleanup")
                self.assertEqual(runs.leases, 1)
                release.set()
                with self.assertRaisesRegex(RuntimeError, "decoder release failure"):
                    await asyncio.wait_for(closer, 1)
            self.assertEqual(failed.close_calls, 1)
            self.assertEqual(slow.close_calls, 1)
            self.assertEqual(runs.leases, 0)
            self.assertEqual(peers._cleanups, {})
        finally:
            release.set()
            if closer is not None:
                await asyncio.gather(closer, return_exceptions=True)
            await peers.close()

    async def test_replay_lease_is_released_when_offer_is_invalid(self):
        run = AnalyzedRun()
        run.data["input"]["kind"] = "video"
        runs = RunRegistry(run)
        peers = PeerManager(runs)
        with self.assertRaisesRegex(ServiceError, "invalid_media_offer"):
            await peers.answer("test", "invalid", "offer")
        self.assertEqual(runs.leases, 0)
        self.assertEqual(peers._leases, {})
        self.assertEqual(peers._tracks, {})
        await peers.close()

    async def test_cancelled_batch_rejects_offer_without_allocating_peer_or_media_lease(self):
        run = AnalyzedRun()
        run.playback_cancel_event.set()
        runs = RunRegistry(run)
        peers = PeerManager(runs)
        with patch("server.media.peers.RTCPeerConnection") as create_peer:
            with self.assertRaisesRegex(ServiceError, "media_unavailable"):
                await peers.answer("test", "offer", "offer")
            create_peer.assert_not_called()
        self.assertEqual(runs.leases, 0)
        self.assertEqual(peers._tracks, {})
        await peers.close()

    async def test_batch_cancel_releases_playing_peer_but_natural_completed_run_keeps_playing(self):
        cancelled, cancelled_peer, cancelled_runs = await self.connected_signaling_peer()
        natural, natural_peer, natural_runs = await self.connected_signaling_peer()
        cancelled_track = cancelled._tracks[cancelled_peer]
        natural_track = natural._tracks[natural_peer]
        cancelled_runs.run.data["state"] = natural_runs.run.data["state"] = "completed"
        try:
            for track in (cancelled_track, natural_track):
                await track.recv()
                track.acknowledge_first_frame()
            watcher = cancelled._watchers[cancelled_peer]
            cancelled_runs.run.playback_cancel_event.set()
            with self.assertRaises(MediaStreamError):
                await cancelled_track.recv()
            await asyncio.wait_for(watcher, .7)
            self.assertEqual(cancelled_track.readyState, "ended")
            self.assertEqual(cancelled_peer.close_calls, 1)
            self.assertEqual(cancelled_runs.leases, 0)
            self.assertEqual(cancelled._tracks, {})
            self.assertEqual(cancelled._watchers, {})
            await natural_track.recv()
            self.assertEqual(natural_track.readyState, "live")
            self.assertEqual(natural_peer.close_calls, 0)
            self.assertEqual(natural_runs.leases, 1)
        finally:
            await cancelled.close()
            await natural.close()

    async def ended_signaling_peer(self):
        run = AnalyzedRun()
        run.limit = 1
        run.data["state"] = "completed"
        peers, peer, runs = await self.connected_signaling_peer(run)
        track = peers._tracks[peer]
        await track.recv()
        track.acknowledge_first_frame()
        with self.assertRaises(MediaStreamError):
            await track.recv()
        return peers, peer, runs, track

    async def test_terminal_presentation_ack_releases_peer_and_legacy_timeout_is_bounded(self):
        for acknowledge in (True, False):
            with self.subTest(acknowledge=acknowledge):
                peers, peer, runs, track = await self.ended_signaling_peer()
                watcher = peers._watchers[peer]
                try:
                    with patch("server.media.peers.FINAL_FRAME_ACK_TIMEOUT_SECONDS", .08):
                        await asyncio.sleep(.02)
                        self.assertFalse(watcher.done())
                        self.assertEqual(runs.leases, 1)
                        if acknowledge:
                            track.acknowledge_final_frame(1, track.clock.pts)
                        await asyncio.wait_for(watcher, .4)
                    self.assertEqual(track.final_frame_presented.is_set(), acknowledge)
                    self.assertEqual(peer.close_calls, 1)
                    self.assertEqual(runs.leases, 0)
                    self.assertEqual(peers._cleanups, {})
                finally:
                    await peers.close()

    async def test_terminal_ack_wait_keeps_cancel_connection_and_run_replacement_responsive(self):
        for interrupt in ("cancel", "failed", "replacement"):
            with self.subTest(interrupt=interrupt):
                peers, peer, runs, track = await self.ended_signaling_peer()
                watcher = peers._watchers[peer]
                try:
                    with patch("server.media.peers.FINAL_FRAME_ACK_TIMEOUT_SECONDS", 10):
                        await asyncio.sleep(.02)
                        self.assertFalse(watcher.done())
                        if interrupt == "cancel":
                            runs.run.playback_cancel_event.set()
                        elif interrupt == "failed":
                            await peer.change("failed")
                        else:
                            runs.run = AnalyzedRun()
                        await asyncio.wait_for(asyncio.gather(watcher, return_exceptions=True), .5)
                        await asyncio.wait_for(peers._release(peer), .5)
                    self.assertFalse(track.final_frame_presented.is_set())
                    self.assertEqual(peer.close_calls, 1)
                    self.assertEqual(runs.leases, 0)
                    self.assertEqual(peers._cleanups, {})
                finally:
                    await peers.close()

    async def test_completed_replay_peer_remains_live_until_decoder_eof(self):
        run = AnalyzedRun()
        run.data.update(state="completed", playback_ready=True)
        runs, track = RunRegistry(run), BufferedVideoTrack(run)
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
        peers = PeerManager(RunRegistry(AnalyzedRun()))
        with self.assertRaisesRegex(ServiceError, "invalid_media_offer"):
            await peers.answer("test", "invalid", "offer")
        self.assertEqual(peers._tracks, {})
        self.assertEqual(peers._watchers, {})
        await peers.close()
        with self.assertRaisesRegex(ServiceError, "service_closed"):
            await peers.answer("test", "invalid", "offer")

    async def test_local_peer_receives_video_and_manager_close_releases_it(self):
        run = AnalyzedRun()
        peers = PeerManager(RunRegistry(run))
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
            await peers.close()
            await client.close()
        self.assertEqual(peers._tracks, {})
        self.assertEqual(peers._watchers, {})

    async def test_replacing_run_releases_idle_peer_and_watcher(self):
        run = AnalyzedRun()
        runs = RunRegistry(run)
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
        runs.run = AnalyzedRun()
        await asyncio.wait_for(watcher, timeout=1)
        self.assertTrue(peer.closed)
        self.assertEqual(track.readyState, "ended")
        self.assertEqual(peers._tracks, {})
        await peers.close()

    async def test_abandoned_negotiation_has_a_bounded_lifetime(self):
        run = AnalyzedRun()
        peers = PeerManager(RunRegistry(run))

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
        run = AnalyzedRun()
        run.data["state"] = "completed"
        peers = PeerManager(RunRegistry(run))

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
        peers = PeerManager(RunRegistry(AnalyzedRun()))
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


if __name__ == "__main__":
    unittest.main()
