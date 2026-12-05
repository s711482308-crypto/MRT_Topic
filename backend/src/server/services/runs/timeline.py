"""Keep complete playback segments in bounded RAM with reader backpressure."""

import json
import threading
from collections import deque
from contextlib import contextmanager

from ...core.config import DEFAULT_PLAYBACK
from ...core.errors import RunError


class AnalysisTimeline:
    """One ordered producer, complete ready segments, and per-reader progress.

    The condition deliberately shares the run's RLock: waiting for playback
    space releases every recursive acquisition held by publish_analysis().
    JSON bytes isolate retained results from callers' mutable model objects.
    """

    def __init__(self, segment_frames: int | None, max_ready_segments: int = DEFAULT_PLAYBACK.ready_segments,
                 metadata_limit_bytes: int = DEFAULT_PLAYBACK.metadata_limit_bytes, *,
                 lock, cancel_event: threading.Event):
        if (segment_frames is not None and (type(segment_frames) is not int or segment_frames <= 0)) or any(
                type(value) is not int or value <= 0 for value in (max_ready_segments, metadata_limit_bytes)):
            raise ValueError("Timeline segment sizes and byte limit must be positive integers")
        self.segment_frames = segment_frames
        self.max_ready_segments = max_ready_segments
        self.metadata_limit_bytes = metadata_limit_bytes
        self._condition = threading.Condition(lock)
        self._cancel_event = cancel_event
        self._segments = deque()
        self._pending = []
        self._readers = {}
        self._last_sequence = 0
        self._released_end = 0
        self._metadata_bytes = 0
        self._finished = False
        self._writer_busy = False

    def _check_cancelled(self):
        if self._cancel_event.is_set():
            raise RunError("analysis_cancelled", 409)

    def _wait(self):
        self._check_cancelled()
        self._condition.wait(timeout=0.025)
        self._check_cancelled()

    @contextmanager
    def _writer(self):
        with self._condition:
            while self._writer_busy:
                self._wait()
            self._check_cancelled()
            self._writer_busy = True
            try:
                yield
            finally:
                self._writer_busy = False
                self._condition.notify_all()

    def append(self, metadata: dict):
        self._check_cancelled()
        sequence = metadata.get("sequence")
        if type(sequence) is not int or sequence <= 0:
            raise ValueError("Analysis metadata sequence must be a positive integer")
        encoded = json.dumps(metadata, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False).encode("utf-8")
        with self._writer():
            if self._finished:
                raise ValueError("Analysis timeline is already finished")
            if sequence != self._last_sequence + 1:
                raise ValueError("Analysis metadata must have contiguous frame sequences")
            if self._metadata_bytes + len(encoded) > self.metadata_limit_bytes:
                raise RunError("playback_buffer_full", 413)
            self._pending.append(encoded)
            self._metadata_bytes += len(encoded)
            self._last_sequence = sequence
            if len(self._pending) == self.segment_frames:
                self._publish_pending()

    def _publish_pending(self):
        if not self._pending:
            return
        while len(self._segments) >= self.max_ready_segments:
            self._wait()
        self._check_cancelled()
        start = self._last_sequence - len(self._pending) + 1
        self._segments.append((start, tuple(self._pending)))
        self._pending.clear()
        self._condition.notify_all()

    def finish(self, total_frames: int):
        if type(total_frames) is not int or total_frames < 0:
            raise ValueError("Analysis total frame count must be a non-negative integer")
        with self._writer():
            if total_frames != self._last_sequence:
                raise ValueError("Analysis total frame count does not match its final sequence")
            if not self._finished:
                self._publish_pending()
                self._finished = True
                self._condition.notify_all()

    def finish_segment(self, total_frames: int):
        """Publish an input-defined boundary after every frame was analyzed."""
        with self._writer():
            if self._finished or total_frames != self._last_sequence:
                raise ValueError("Input segment boundary must match the unfinished timeline")
            self._publish_pending()

    def get(self, sequence: int) -> dict | None:
        with self._condition:
            encoded = self._entry(sequence)
            return json.loads(encoded) if encoded is not None else None

    def _entry(self, sequence):
        for start, frames in self._segments:
            offset = sequence - start
            if 0 <= offset < len(frames):
                return frames[offset]
        return None

    def buffer_ready(self, sequence: int | None = None, *, minimum_segments: int = 1,
                     allow_tail: bool = False) -> bool:
        """Use retained capacity, including segments held by slower readers.

        Requiring this many segments strictly ahead of a fast reader can
        deadlock when a slower reader occupies part of the bounded capacity.
        The requested frame must still belong to a fully published segment.
        """
        if type(minimum_segments) is not int or not 1 <= minimum_segments <= self.max_ready_segments:
            raise ValueError("Playback prebuffer must fit within ready segment capacity")
        with self._condition:
            available = bool(self._segments) if sequence is None else self._entry(sequence) is not None
            return available and (len(self._segments) >= minimum_segments or self._finished or allow_tail)

    def _start(self) -> int:
        return self._segments[0][0] if self._segments else self._released_end + 1

    def peek_start(self) -> int:
        with self._condition:
            return self._start()

    def register(self, reader_id) -> int:
        with self._condition:
            start = self._start()
            self._readers[reader_id] = start - 1
            return start

    def advance(self, reader_id, sequence: int):
        if type(sequence) is not int or sequence < 0:
            raise ValueError("Playback progress must be a non-negative integer")
        with self._condition:
            if reader_id not in self._readers:
                return
            ready_end = (self._segments[-1][0] + len(self._segments[-1][1]) - 1
                         if self._segments else self._released_end)
            if sequence > ready_end:
                raise ValueError("Playback cannot advance past complete ready analysis")
            self._readers[reader_id] = max(self._readers[reader_id], sequence)
            self._release_consumed()

    def _release_consumed(self):
        if not self._readers:
            return
        progress = min(self._readers.values())
        while self._segments:
            start, frames = self._segments[0]
            end = start + len(frames) - 1
            if end > progress:
                break
            self._segments.popleft()
            self._metadata_bytes -= sum(map(len, frames))
            self._released_end = end
        self._condition.notify_all()

    def unregister(self, reader_id):
        with self._condition:
            self._readers.pop(reader_id, None)
            # An absent final viewer does not mean unplayed data was consumed.
            self._release_consumed()
            self._condition.notify_all()

    @property
    def ready(self) -> bool:
        with self._condition:
            return bool(self._segments)

    @property
    def finished(self) -> bool:
        with self._condition:
            return self._finished

    @property
    def last_sequence(self) -> int:
        with self._condition:
            return self._last_sequence

    @property
    def released_sequence(self) -> int:
        with self._condition:
            return self._released_end

    def stats(self) -> dict:
        with self._condition:
            return dict(ready_segments=len(self._segments), metadata_bytes=self._metadata_bytes,
                        pending_frames=len(self._pending))
