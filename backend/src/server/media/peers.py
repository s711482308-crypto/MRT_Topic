"""Own peer resources independently from capture and model processing."""

import asyncio
import json
import logging

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

from ..core.errors import ServiceError
from .aioice_compat import install_stun_retry_guard
from .video import BufferedVideoTrack

CONNECT_TIMEOUT_SECONDS = 30
DISCONNECT_GRACE_SECONDS = 3.0
FINAL_FRAME_ACK_TIMEOUT_SECONDS = 10

logger = logging.getLogger(__name__)


class PeerManager:
    def __init__(self, runs):
        install_stun_retry_guard()
        self.runs = runs
        self._tracks = {}
        self._watchers = {}
        self._leases = {}
        self._recovery_deadlines = {}
        self._cleanups = {}
        self._closed = False

    async def answer(self, run_id, sdp, offer_type):
        if self._closed:
            raise ServiceError("service_closed", 503)
        run = self.runs.get(run_id)
        if run.playback_cancel_event.is_set():
            raise ServiceError("media_unavailable", 503)
        # Host candidates suffice; no external STUN or TURN servers are queried.
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            self.runs.acquire_media(run)
        except Exception:
            await peer.close()
            raise
        self._leases[peer] = run

        try:
            track = BufferedVideoTrack(run)
            self._tracks[peer] = track

            @peer.on("connectionstatechange")
            def connection_state():
                self._observe_connection(peer)
                if peer.connectionState in {"closed", "failed"}:
                    # close() itself emits this event. Scheduling owned cleanup
                    # avoids recursively waiting on the close that emitted it.
                    self._start_release(peer)

            @peer.on("datachannel")
            def data_channel(channel):
                if channel.label != "mrt-clock":
                    return
                track.set_metadata_channel(channel)

                @channel.on("message")
                def clock_message(message):
                    if not isinstance(message, str):
                        return
                    try:
                        payload = json.loads(message)
                    except ValueError:
                        return
                    if isinstance(payload, dict) and payload.get("type") == "first-frame-presented":
                        track.acknowledge_first_frame()
                    elif isinstance(payload, dict) and payload.get("type") == "final-frame-presented":
                        track.acknowledge_final_frame(payload.get("sequence"), payload.get("pts"))

            await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=offer_type))
            if not any(item.kind == "video" and item.direction in {"recvonly", "sendrecv"}
                       for item in peer.getTransceivers()):
                raise ValueError("A receiving video transceiver is required")
            if peer.sctp is None:
                raise ValueError("A media clock data channel is required")
            peer.addTrack(track)
            await asyncio.wait_for(track.prime(), timeout=CONNECT_TIMEOUT_SECONDS)
            await peer.setLocalDescription(await peer.createAnswer())
            if self._closed or peer not in self._tracks or run.playback_cancel_event.is_set():
                raise MediaStreamError
            self._watchers[peer] = asyncio.create_task(self._watch(peer, run_id, run))
            return dict(sdp=peer.localDescription.sdp, type=peer.localDescription.type,
                        media_time_origin=track.source_time_origin)
        except (asyncio.TimeoutError, MediaStreamError) as exc:
            await self._release(peer)
            raise ServiceError("media_unavailable", 503) from exc
        except asyncio.CancelledError:
            await self._release(peer)
            raise
        except Exception as exc:
            await self._release(peer)
            raise ServiceError("invalid_media_offer", 422) from exc

    def _observe_connection(self, peer):
        if peer not in self._tracks:
            return
        state = peer.connectionState
        if state == "connected":
            # Presence remembers that the initial-connect timeout no longer applies.
            self._recovery_deadlines[peer] = None
        elif state not in {"failed", "closed"} and (
                state == "disconnected" or peer in self._recovery_deadlines):
            if self._recovery_deadlines.get(peer) is None:
                self._recovery_deadlines[peer] = asyncio.get_running_loop().time() + DISCONNECT_GRACE_SECONDS

    async def _watch(self, peer, run_id, run):
        connection_deadline = asyncio.get_running_loop().time() + CONNECT_TIMEOUT_SECONDS
        terminal_deadline = None
        try:
            while peer in self._tracks:
                if run.playback_cancel_event.is_set():
                    break
                self._observe_connection(peer)
                now = asyncio.get_running_loop().time()
                recovery_deadline = self._recovery_deadlines.get(peer)
                if peer.connectionState in {"failed", "closed"}:
                    break
                if recovery_deadline is not None and now >= recovery_deadline:
                    break
                if peer not in self._recovery_deadlines and now >= connection_deadline:
                    break
                try:
                    current = self.runs.get(run_id)
                except ServiceError:
                    break
                if current is not run:
                    break
                track = self._tracks.get(peer)
                if track is None:
                    break
                if track.readyState == "ended":
                    if not track.first_frame_acknowledged or track.final_frame_presented.is_set():
                        break
                    if terminal_deadline is None:
                        terminal_deadline = now + FINAL_FRAME_ACK_TIMEOUT_SECONDS
                    if now >= terminal_deadline:
                        break
                delay = min(0.25, max(0, recovery_deadline - asyncio.get_running_loop().time())) \
                    if recovery_deadline is not None else 0.25
                if terminal_deadline is not None:
                    delay = min(delay, max(0, terminal_deadline - asyncio.get_running_loop().time()))
                    try:
                        await asyncio.wait_for(track.final_frame_presented.wait(), delay)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(delay)
        finally:
            # External cleanup cancels and joins this watcher. It has already
            # removed the track, so the watcher must not wait back on that task.
            if peer in self._tracks:
                await self._release(peer)

    def _start_release(self, peer):
        existing = self._cleanups.get(peer)
        if existing is not None:
            return existing
        track = self._tracks.pop(peer, None)
        lease = self._leases.pop(peer, None)
        watcher = self._watchers.pop(peer, None)
        self._recovery_deadlines.pop(peer, None)
        if track is None and lease is None and watcher is None:
            return None
        if watcher is asyncio.current_task():
            watcher = None
        task = asyncio.create_task(self._cleanup(peer, track, lease, watcher))
        # asyncio keeps only weak task references. A transport/decoder wait can
        # otherwise outlive its callback and disappear before releasing a lease.
        self._cleanups[peer] = task

        def finished(completed):
            self._cleanups.pop(peer, None)
            if not completed.cancelled():
                error = completed.exception()
                if error is not None:
                    logger.error("Media peer cleanup failed", exc_info=(type(error), error, error.__traceback__))

        task.add_done_callback(finished)
        return task

    async def _release(self, peer):
        task = self._start_release(peer)
        if task is not None:
            await self._wait_cleanup(task)

    @staticmethod
    async def _wait_cleanup(task):
        cancellation = None
        while True:
            try:
                # A cancelled waiter still owns its decoder until cleanup has
                # finished, without cancelling the shared task or other waiters.
                await asyncio.shield(task)
                break
            except asyncio.CancelledError as exc:
                if task.cancelled():
                    raise
                if cancellation is None:
                    cancellation = exc
            except Exception as exc:
                if cancellation is not None:
                    raise cancellation from exc
                raise
        if cancellation is not None:
            raise cancellation

    async def _cleanup(self, peer, track, lease, watcher):
        try:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            try:
                if track is not None:
                    try:
                        track.stop()
                    finally:
                        await track.wait_closed()
            finally:
                await peer.close()
        finally:
            if lease is not None:
                self.runs.release_media(lease)

    async def close(self):
        self._closed = True
        peers = set(self._tracks) | set(self._leases) | set(self._watchers) | set(self._cleanups)
        tasks = [task for peer in peers if (task := self._start_release(peer)) is not None]
        results = await asyncio.gather(*(self._wait_cleanup(task) for task in tasks), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
