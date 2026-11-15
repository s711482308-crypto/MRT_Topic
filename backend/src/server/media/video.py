"""Pace fully analyzed original frames independently of model execution."""

import asyncio
import json
import logging
import time
from fractions import Fraction
from uuid import uuid4

from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError
from av import VideoFrame

from ..types.runs import TERMINAL_STATES

FRAME_TIME_BASE = Fraction(1, 1_000_000)
FIRST_FRAME_ACK_TIMEOUT_SECONDS = 10
METADATA_BUFFER_LIMIT_BYTES = 256 * 1024
METADATA_MESSAGE_LIMIT_BYTES = 64 * 1024

logger = logging.getLogger(__name__)


class BufferedVideoTrack(MediaStreamTrack):
    kind = "video"

    def __init__(self, run):
        super().__init__()
        self.run = run
        self.source_time_origin = None
        self._pending = None
        self._pts = -1
        self._frame_microseconds = -1
        self._presentation_origin = None
        self.first_frame_sent = asyncio.Event()
        self.first_frame_acknowledged = False
        self._advance = asyncio.Event()
        self._metadata_channel = None
        self._pending_metadata = None
        self._reader = None
        self._decode_index = 0
        self._source_anchor = None
        self._wall_anchor = None
        self._frame_deadline = None
        self._previous_timestamp = None
        self._frame_interval = 1 / (run.data.get("input", {}).get("fps") or 30)
        self._stopped = asyncio.Event()
        self._reader_id = uuid4().hex
        self._registered = False
        self._buffering = False

    async def recv(self):
        if self.first_frame_sent.is_set() and not self.first_frame_acknowledged:
            try:
                await asyncio.wait_for(self._advance.wait(), timeout=FIRST_FRAME_ACK_TIMEOUT_SECONDS)
            except asyncio.TimeoutError as exc:
                self.stop()
                raise MediaStreamError from exc
        if self.readyState != "live":
            raise MediaStreamError
        if self._pending is not None:
            frame, sequence, timestamp, metadata = self._pending
            self._pending = None
        else:
            frame, sequence, timestamp, metadata = await self._next_frame()
        if self.source_time_origin is None:
            self.source_time_origin = timestamp
        await self._pace(timestamp)
        if self.readyState != "live":
            raise MediaStreamError
        output = VideoFrame.from_ndarray(frame, format="bgr24")
        now = time.perf_counter()
        presentation_time = self._presentation_time(timestamp, now)
        if self._presentation_origin is None:
            self._presentation_origin = presentation_time
        microseconds = round((presentation_time - self._presentation_origin) * 1_000_000)
        if self._frame_microseconds >= 0:
            microseconds = max(self._frame_microseconds + 12, microseconds)
        self._frame_microseconds = microseconds
        # PyAV's VP8 encoder rescales through microseconds before it
        # returns the RTP timestamp. Normalize both video and metadata
        # to that clock; otherwise every third 30-fps frame loses a tick.
        output.pts = microseconds
        output.time_base = FRAME_TIME_BASE
        self._pts = microseconds * 90_000 // 1_000_000
        self._publish_metadata(frame, sequence, timestamp, metadata)
        self.first_frame_sent.set()
        self._frame_sent(sequence)
        return output

    def set_metadata_channel(self, channel):
        if self._metadata_channel is not None:
            self._metadata_channel.remove_listener("open", self._flush_metadata)
        self._metadata_channel = channel
        channel.on("open", self._flush_metadata)
        self._flush_metadata()

    def _publish_metadata(self, frame, sequence, timestamp, metadata):
        payload = dict(
            type="frame", run_id=self.run.data["id"], sequence=sequence, pts=self._pts,
            source_timestamp=timestamp, width=frame.shape[1], height=frame.shape[0],
            persons=[], objects=[], alert_level=None, action=None, analysis_timestamp=None)
        if (isinstance(metadata, dict) and metadata.get("run_id") == payload["run_id"]
                and metadata.get("sequence") == sequence and metadata.get("source_timestamp") == timestamp
                and metadata.get("width") == payload["width"] and metadata.get("height") == payload["height"]):
            for key in ("persons", "objects", "alert_level", "action", "analysis_timestamp"):
                if key in metadata:
                    payload[key] = metadata[key]
        try:
            message = json.dumps(payload, separators=(",", ":"), allow_nan=False)
            if len(message.encode("utf-8")) > METADATA_MESSAGE_LIMIT_BYTES:
                self._pending_metadata = None
                return
        except (TypeError, ValueError):
            logger.warning("Skipping invalid frame presentation metadata", exc_info=True)
            self._pending_metadata = None
            return
        # Before SCTP opens, only the pinned first frame can be outstanding.
        # Afterwards each new message replaces any unsent message, never video.
        self._pending_metadata = message
        self._flush_metadata()

    def _flush_metadata(self):
        channel = self._metadata_channel
        if (self._pending_metadata is None or channel is None or channel.readyState != "open"):
            return
        message, self._pending_metadata = self._pending_metadata, None
        if channel.bufferedAmount + len(message.encode("utf-8")) > METADATA_BUFFER_LIMIT_BYTES:
            return
        try:
            channel.send(message)
        except Exception:
            # The video path remains useful even if one overlay cannot be sent.
            logger.warning("Skipping unavailable frame metadata channel", exc_info=True)

    async def prime(self):
        with self.run.lock:
            ready = self.run.data.get("playback_ready", False)
        if not ready:
            self.stop()
            raise MediaStreamError
        try:
            # A connecting/background viewer only pins this one frame. It must
            # not retain the whole analysis buffer before presentation is ACKed.
            start = self.run.playback_start_sequence()
            self._reader = self.run.open_playback_reader()
            self._decode_index = start - 1
            self._pending = await self._next_frame()
            self.source_time_origin = self._pending[2]
        except Exception:
            self.stop()
            raise

    async def _next_frame(self):
        if self.readyState != "live" or self._reader is None:
            raise MediaStreamError
        try:
            sequence = self._decode_index + 1
            metadata = self.run.metadata_for(sequence)
            while (self.readyState == "live" and (
                    metadata is None or (self._buffering and not self.run.playback_buffer_ready(sequence)))):
                with self.run.lock:
                    terminal = self.run.data["state"] in TERMINAL_STATES
                if terminal:
                    if metadata is not None:
                        break
                    self._finish_playback()
                    raise MediaStreamError
                if not self._buffering:
                    self._buffering = True
                    self._send_control("playback-buffering")
                try:
                    await asyncio.wait_for(self._stopped.wait(), 0.02)
                except asyncio.TimeoutError:
                    pass
                metadata = self.run.metadata_for(sequence)
            if self.readyState != "live":
                raise MediaStreamError
            if self._buffering:
                self._buffering = False
                self._source_anchor = self._wall_anchor = None
                self._send_control("playback-playing")
            frame = self._reader.read(sequence)
            if frame is None:
                self._finish_playback()
                raise MediaStreamError
            self._decode_index += 1
            return frame, self._decode_index, metadata["source_timestamp"], metadata
        except Exception as exc:
            self.stop()
            raise MediaStreamError from exc

    def acknowledge_first_frame(self):
        was_acknowledged = self.first_frame_acknowledged
        if self.readyState == "live" and self.first_frame_sent.is_set() and not was_acknowledged:
            try:
                start = self.run.register_playback(self._reader_id)
                self._registered = True
                if start > self._decode_index + 1:
                    # Active viewers can have consumed the pinned segment while
                    # this viewer was negotiating or hidden. Join retained data.
                    self._decode_index = start - 1
                    self._source_anchor = self._wall_anchor = None
                else:
                    self.run.advance_playback(self._reader_id, self._decode_index)
                    # Negotiation is outside the native replay pacing clock.
                    self._wall_anchor = time.perf_counter()
                self.first_frame_acknowledged = True
                self._advance.set()
            except Exception:
                logger.warning("Unable to activate replay viewer", exc_info=True)
                self.stop()

    async def _pace(self, timestamp):
        now = time.perf_counter()
        if self._previous_timestamp is not None and timestamp > self._previous_timestamp:
            self._frame_interval = timestamp - self._previous_timestamp
        self._previous_timestamp = timestamp
        if self._source_anchor is None or self._wall_anchor is None:
            self._source_anchor, self._wall_anchor = timestamp, now
        # A fixed segment deadline absorbs encoder/timer jitter instead of
        # adding it to every following frame. Buffering resets this anchor.
        self._frame_deadline = self._wall_anchor + max(0, timestamp - self._source_anchor)
        self._recover_late_deadline(now)
        delay = self._frame_deadline - now
        if delay > 0:
            try:
                await asyncio.wait_for(self._stopped.wait(), delay)
            except asyncio.TimeoutError:
                pass

    def _recover_late_deadline(self, now):
        # Preserve normal timer/encoder jitter, but never burst a backlog of
        # frames after a long scheduler pause. Every frame still leaves in order.
        lateness = now - self._frame_deadline
        if lateness > max(0.1, self._frame_interval * 3):
            self._wall_anchor += lateness
            self._frame_deadline = now

    def _presentation_time(self, timestamp, now):
        # Give the browser a stable native-rate clock instead of embedding
        # millisecond scheduler jitter in every RTP timestamp.
        self._recover_late_deadline(now)
        return self._frame_deadline

    def _frame_sent(self, sequence):
        if self._registered:
            self.run.advance_playback(self._reader_id, sequence)

    def _send_control(self, state):
        channel = self._metadata_channel
        if channel is not None and channel.readyState == "open":
            try:
                channel.send(json.dumps(dict(type=state, run_id=self.run.data["id"])))
            except Exception:
                logger.warning("Skipping unavailable playback control channel", exc_info=True)

    def _finish_playback(self):
        self._send_control("playback-ended")
        self.stop()

    def stop(self):
        reader, self._reader = self._reader, None
        try:
            if reader is not None:
                reader.close()
        finally:
            try:
                if self._registered:
                    self._registered = False
                    self.run.unregister_playback(self._reader_id)
            finally:
                self._pending = self._pending_metadata = None
                if self._metadata_channel is not None:
                    self._metadata_channel.remove_listener("open", self._flush_metadata)
                    self._metadata_channel = None
                self._advance.set()
                self._stopped.set()
                super().stop()
