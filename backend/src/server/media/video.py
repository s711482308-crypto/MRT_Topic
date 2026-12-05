"""Deliver analyzed original frames and own media readers and presentation ACKs."""

import asyncio
import logging
import time
from uuid import uuid4

from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError
from av import VideoFrame

from ..types.runs import TERMINAL_STATES
from .frame_metadata import FrameMetadataChannel
from .playback_clock import FRAME_TIME_BASE, PlaybackClock
from .playback_reader import PREFETCH_FRAMES, PlaybackReader

FIRST_FRAME_ACK_TIMEOUT_SECONDS = 10

logger = logging.getLogger(__name__)


class BufferedVideoTrack(MediaStreamTrack):
    kind = "video"

    def __init__(self, run):
        super().__init__()
        self.run = run
        self.source_time_origin = None
        self._pending = None
        self.clock = PlaybackClock(run.data.get("input", {}).get("fps"),
                                   adaptive=run.data.get("playback_pacing") == "adaptive")
        self.first_frame_sent = asyncio.Event()
        self.first_frame_acknowledged = False
        self.final_frame_presented = asyncio.Event()
        self._final_frame = None
        self._last_sequence = None
        self._advance = asyncio.Event()
        self._metadata = FrameMetadataChannel(run, logger)
        self._reader = None
        self._closing_reader = None
        self._decode_index = 0
        self._stopped = asyncio.Event()
        self._reader_id = uuid4().hex
        self._registered = False
        self._buffering = False

    async def recv(self):
        self._check_live()
        if self.first_frame_sent.is_set() and not self.first_frame_acknowledged:
            try:
                await asyncio.wait_for(self._advance.wait(), timeout=FIRST_FRAME_ACK_TIMEOUT_SECONDS)
            except asyncio.TimeoutError as exc:
                self.stop()
                raise MediaStreamError from exc
        self._check_live()
        if self._pending is not None:
            frame, sequence, timestamp, metadata = self._pending
            self._pending = None
        else:
            frame, sequence, timestamp, metadata = await self._next_frame()
        if self.source_time_origin is None:
            self.source_time_origin = timestamp
        self._prefetch_frames()
        await self.clock.pace(timestamp, self._stopped, rate=self._playback_rate())
        self._check_live()
        output = VideoFrame.from_ndarray(frame, format="bgr24")
        output.pts = self.clock.stamp(time.perf_counter())
        output.time_base = FRAME_TIME_BASE
        self._metadata.publish(frame, sequence, timestamp, metadata, self.clock.pts)
        self.first_frame_sent.set()
        self._frame_sent(sequence)
        return output

    def set_metadata_channel(self, channel):
        self._metadata.set_channel(channel)

    async def prime(self):
        self._check_live()
        with self.run.lock:
            ready = self.run.data.get("playback_ready", False)
        if not ready:
            self.stop()
            raise MediaStreamError
        try:
            # A connecting/background viewer only pins this one frame. It must
            # not retain the whole analysis buffer before presentation is ACKed.
            start = self.run.playback_start_sequence()
            self._reader = PlaybackReader(self.run.open_playback_reader)
            self._decode_index = start - 1
            self._pending = await self._next_frame()
            self.source_time_origin = self._pending[2]
        except (Exception, asyncio.CancelledError):
            self.stop()
            raise

    async def _next_frame(self):
        self._check_live()
        if self._reader is None:
            raise MediaStreamError
        try:
            sequence = self._decode_index + 1
            metadata = self.run.metadata_for(sequence)
            while (self.readyState == "live" and (
                    metadata is None or (self._buffering and not self.run.playback_buffer_ready(sequence)))):
                self._check_live()
                with self.run.lock:
                    terminal = self.run.data["state"] in TERMINAL_STATES
                if terminal:
                    if metadata is not None:
                        break
                    self._finish_playback()
                    raise MediaStreamError
                if not self._buffering and self.clock.buffering_due(rate=self._playback_rate()):
                    self._buffering = True
                    self._metadata.send_control("playback-buffering")
                try:
                    await asyncio.wait_for(self._stopped.wait(), 0.02)
                except asyncio.TimeoutError:
                    pass
                metadata = self.run.metadata_for(sequence)
            self._check_live()
            if self._buffering:
                self._buffering = False
                self.clock.restart_segment()
                self._metadata.send_control("playback-playing")
            frame = await self._reader.read(sequence)
            self._check_live()
            if frame is None:
                self._finish_playback()
                raise MediaStreamError
            self._decode_index += 1
            return frame, self._decode_index, metadata["source_timestamp"], metadata
        except asyncio.CancelledError:
            self.stop()
            raise
        except Exception as exc:
            self.stop()
            raise MediaStreamError from exc

    def _prefetch_frames(self):
        if (self.run.playback_cancel_event.is_set()
                or not self.first_frame_acknowledged or self._reader is None):
            return
        # Only complete, published analysis may authorize an original-frame
        # decode. At most three frames overlap pacing and encoder work.
        for sequence in range(self._decode_index + 1, self._decode_index + PREFETCH_FRAMES + 1):
            if self.run.metadata_for(sequence) is None:
                break
            self._reader.prefetch(sequence)

    def acknowledge_first_frame(self):
        if self.run.playback_cancel_event.is_set():
            self.stop()
            return
        was_acknowledged = self.first_frame_acknowledged
        if self.readyState == "live" and self.first_frame_sent.is_set() and not was_acknowledged:
            try:
                start = self.run.register_playback(self._reader_id)
                self._registered = True
                if start > self._decode_index + 1:
                    # Active viewers can have consumed the pinned segment while
                    # this viewer was negotiating or hidden. Join retained data.
                    self._decode_index = start - 1
                    self.clock.restart_segment()
                else:
                    self.run.advance_playback(self._reader_id, self._decode_index)
                    self.clock.first_frame_presented()
                self.first_frame_acknowledged = True
                self._advance.set()
                self._prefetch_frames()
            except Exception:
                logger.warning("Unable to activate replay viewer", exc_info=True)
                self.stop()

    def _playback_rate(self):
        with self.run.lock:
            return self.run.data["playback_rate"] if self.clock.adaptive else 1

    def _frame_sent(self, sequence):
        self._last_sequence = sequence
        if self._registered:
            self.run.advance_playback(self._reader_id, sequence)

    def _finish_playback(self):
        if self._last_sequence is not None:
            self._final_frame = self._last_sequence, self.clock.pts
            self._metadata.send_control("playback-ended", sequence=self._last_sequence, pts=self.clock.pts)
        else:
            self._metadata.send_control("playback-ended", sequence=None, pts=None)
        self.stop()

    def acknowledge_final_frame(self, sequence, pts):
        # Only this peer's exact terminal frame can release its presentation
        # grace. Ignore early, stale and malformed control acknowledgements.
        if (type(sequence) is int and type(pts) is int
                and self._final_frame is not None and (sequence, pts) == self._final_frame):
            self.final_frame_presented.set()

    def _check_live(self):
        if self.run.playback_cancel_event.is_set():
            self.stop()
        if self.readyState != "live":
            raise MediaStreamError

    def stop(self):
        reader, self._reader = self._reader, None
        try:
            if reader is not None:
                reader.close()
                self._closing_reader = reader
        finally:
            try:
                if self._registered:
                    self._registered = False
                    self.run.unregister_playback(self._reader_id)
            finally:
                self._pending = None
                self._metadata.close()
                self._advance.set()
                self._stopped.set()
                super().stop()

    async def wait_closed(self):
        if self._closing_reader is not None:
            await self._closing_reader.wait_closed()
