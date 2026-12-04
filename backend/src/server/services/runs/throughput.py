"""Estimate sustainable replay speed without counting playback backpressure."""

import math
import time
from collections import deque

RATE_WINDOW_FRAMES = 32
SUPPLY_MARGIN = 0.9
RATE_RECOVERY_PER_SECOND = 0.08
MIN_PLAYBACK_RATE = 1e-6


class AnalysisThroughput:
    """Bounded source-time / active-work observations for complete analysis.

    Active work includes input acquisition and analysis, never timeline waits.
    Source timestamps remain untouched; this rate only controls presentation.
    """

    def __init__(self):
        self._samples = deque(maxlen=RATE_WINDOW_FRAMES)
        self._previous_timestamp = None
        self._updated_at = None
        self.rate = 1.0

    def observe(self, timestamp, active_seconds, *, now=None):
        if not math.isfinite(timestamp) or timestamp < 0:
            return self.rate
        now = time.monotonic() if now is None else now
        elapsed = max(0, now - self._updated_at) if self._updated_at is not None else 0
        self._updated_at = now
        previous, self._previous_timestamp = self._previous_timestamp, timestamp
        if previous is None or not math.isfinite(active_seconds) or active_seconds <= 0:
            return self.rate
        source_seconds = timestamp - previous
        if source_seconds <= 0:
            return self.rate
        self._samples.append((source_seconds, active_seconds))
        target = max(MIN_PLAYBACK_RATE, min(1.0, SUPPLY_MARGIN
                     * sum(source for source, _ in self._samples)
                     / sum(active for _, active in self._samples)))
        # The bounded observation window smooths decreases; recover gradually
        # so an isolated fast result cannot drain the next complete segment.
        self.rate = min(target, self.rate + elapsed * RATE_RECOVERY_PER_SECOND)
        return self.rate
