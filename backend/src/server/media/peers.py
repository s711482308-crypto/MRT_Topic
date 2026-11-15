"""Own peer resources independently from capture and model processing."""

import asyncio
import json

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

from ..core.errors import ServiceError
from .video import BufferedVideoTrack

CONNECT_TIMEOUT_SECONDS = 30
DISCONNECT_GRACE_SECONDS = 3.0


class PeerManager:
    def __init__(self, runs):
        self.runs = runs
        self._tracks = {}
        self._watchers = {}
        self._leases = {}
        self._recovery_deadlines = {}
        self._closed = False

    async def answer(self, run_id, sdp, offer_type):
        if self._closed:
            raise ServiceError("service_closed", 503)
        run = self.runs.get(run_id)
        # This is a local service: host candidates suffice, with no unsolicited STUN traffic.
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            self.runs.acquire_media(run)
        except Exception:
            await peer.close()
            raise
        self._leases[peer] = run
        track = BufferedVideoTrack(run)
        self._tracks[peer] = track

        @peer.on("connectionstatechange")
        async def connection_state():
            self._observe_connection(peer)
            if peer.connectionState in {"closed", "failed"}:
                await self._release(peer)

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

        try:
            await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=offer_type))
            if not any(item.kind == "video" and item.direction in {"recvonly", "sendrecv"}
                       for item in peer.getTransceivers()):
                raise ValueError("A receiving video transceiver is required")
            if peer.sctp is None:
                raise ValueError("A media clock data channel is required")
            peer.addTrack(track)
            await asyncio.wait_for(track.prime(), timeout=CONNECT_TIMEOUT_SECONDS)
            await peer.setLocalDescription(await peer.createAnswer())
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
        try:
            while peer in self._tracks:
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
                    if track.first_frame_acknowledged:
                        await asyncio.sleep(1)
                    break
                delay = min(0.25, max(0, recovery_deadline - asyncio.get_running_loop().time())) \
                    if recovery_deadline is not None else 0.25
                await asyncio.sleep(delay)
        finally:
            await self._release(peer)

    async def _release(self, peer):
        track = self._tracks.pop(peer, None)
        lease = self._leases.pop(peer, None)
        watcher = self._watchers.pop(peer, None)
        self._recovery_deadlines.pop(peer, None)
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        try:
            if track is not None:
                try:
                    track.stop()
                finally:
                    await peer.close()
        finally:
            if lease is not None:
                self.runs.release_media(lease)

    async def close(self):
        self._closed = True
        await asyncio.gather(*(self._release(peer) for peer in tuple(self._tracks)))
