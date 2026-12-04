"""Source-preserving playback deadlines and the shared video/metadata RTP clock."""

import asyncio
import time
from fractions import Fraction

FRAME_TIME_BASE = Fraction(1, 1_000_000)
BUFFERING_NOTICE_GRACE_SECONDS = 0.02
MIN_LATE_FRAME_GRACE_SECONDS = 0.1
MAX_LATE_FRAME_GRACE_SECONDS = 0.25


class PlaybackClock:
    """Schedule presentation independently from decoding and model observations."""

    def __init__(self, fps=None, *, adaptive=False):
        self.adaptive = adaptive
        self.source_anchor = None
        self.wall_anchor = None
        self.deadline = None
        self.previous_timestamp = None
        self.frame_interval = 1 / (fps or 30)
        self.source_interval = self.frame_interval
        self._presentation_origin = None
        self._frame_microseconds = -1
        self.pts = -1

    def restart_segment(self):
        self.source_anchor = self.wall_anchor = None

    def first_frame_presented(self):
        # Negotiation does not belong to the source's replay pacing clock.
        self.wall_anchor = time.perf_counter()
        if self.adaptive:
            self.deadline = self.wall_anchor

    async def pace(self, timestamp, stopped, *, rate=1):
        now = time.perf_counter()
        previous = self.previous_timestamp
        if previous is not None and timestamp > previous:
            self.frame_interval = self.source_interval = timestamp - previous
        self.previous_timestamp = timestamp
        reset = self.source_anchor is None or self.wall_anchor is None
        if reset:
            self.source_anchor, self.wall_anchor = timestamp, now
        # Fixed deadlines absorb ordinary encoder/timer jitter. A new complete
        # segment starts a fresh anchor after actual buffering.
        if self.adaptive:
            interval = max(0, timestamp - previous) if previous is not None else 0
            self.frame_interval = interval / rate
            self.deadline = self.deadline + self.frame_interval if self.deadline is not None and not reset else now
        else:
            self.deadline = self.wall_anchor + max(0, timestamp - self.source_anchor)
        self._recover_late_deadline(now)
        delay = self.deadline - now
        if delay > 0:
            try:
                await asyncio.wait_for(stopped.wait(), delay)
            except asyncio.TimeoutError:
                pass

    def buffering_due(self, *, rate=1):
        if self.deadline is None:
            return True
        deadline = self.deadline + self.source_interval / rate
        return time.perf_counter() >= deadline + BUFFERING_NOTICE_GRACE_SECONDS

    def _recover_late_deadline(self, now):
        # Slow playback must not turn three frame intervals into several
        # seconds of tolerance and then burst overdue frames at the receiver.
        lateness = now - self.deadline
        grace = min(MAX_LATE_FRAME_GRACE_SECONDS,
                    max(MIN_LATE_FRAME_GRACE_SECONDS, self.frame_interval * 3))
        if lateness > grace:
            self.wall_anchor += lateness
            self.deadline = now

    def presentation_time(self, now):
        self._recover_late_deadline(now)
        return self.deadline

    def stamp(self, now):
        presentation = self.presentation_time(now)
        if self._presentation_origin is None:
            self._presentation_origin = presentation
        microseconds = round((presentation - self._presentation_origin) * 1_000_000)
        if self._frame_microseconds >= 0:
            microseconds = max(self._frame_microseconds + 12, microseconds)
        self._frame_microseconds = microseconds
        # PyAV's VP8 encoder rescales through microseconds. Both the video
        # frame and its metadata use this exact conversion to avoid tick drift.
        self.pts = microseconds * 90_000 // 1_000_000
        return microseconds
