"""Bounded, sequential decoding outside the media event loop."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

PREFETCH_FRAMES = 3


class PlaybackReader:
    """Keep decoder operations and final close on one owned worker.

    Queued reads never advance the timeline's playback cursor. Camera input
    remains protected by its decoder lease until the queued close completes.
    """

    def __init__(self, factory):
        self._factory = factory
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mrt-playback")
        self._stopped = threading.Event()
        self._pending = {}
        self._closing = None
        self.reader = None
        self._error = None

    @staticmethod
    def _observe(future):
        if not future.cancelled():
            future.exception()

    def _read(self, sequence):
        if self._stopped.is_set():
            return None
        if self._error is not None:
            raise self._error
        try:
            if self.reader is None:
                self.reader = self._factory()
            if self._stopped.is_set():
                return None
            return self.reader.read(sequence)
        except Exception as exc:
            self._error = exc
            raise

    def prefetch(self, sequence):
        if self._stopped.is_set() or sequence in self._pending or len(self._pending) >= PREFETCH_FRAMES:
            return
        worker = self._executor.submit(self._read, sequence)
        future = asyncio.wrap_future(worker)
        future.add_done_callback(self._observe)
        self._pending[sequence] = worker, future

    async def read(self, sequence):
        if self._stopped.is_set():
            raise RuntimeError("Playback reader is closed")
        self.prefetch(sequence)
        if sequence not in self._pending:
            raise ValueError("Playback sequence is outside the bounded prefetch window")
        _, future = self._pending[sequence]
        try:
            frame = await asyncio.shield(future)
            if self._stopped.is_set():
                raise RuntimeError("Playback reader is closed")
            return frame
        finally:
            if future.done():
                self._pending.pop(sequence, None)

    def _close(self):
        reader, self.reader = self.reader, None
        if reader is not None:
            reader.close()

    def close(self):
        if self._stopped.is_set():
            return
        self._stopped.set()
        cancel_seek = getattr(self.reader, "cancel_seek", None)
        if cancel_seek is not None:
            cancel_seek()
        for worker, _ in self._pending.values():
            worker.cancel()
        self._pending.clear()
        self._closing = asyncio.wrap_future(self._executor.submit(self._close))
        self._closing.add_done_callback(self._observe)
        self._executor.shutdown(wait=False)

    async def wait_closed(self):
        if self._closing is not None:
            cancellation = None
            while True:
                try:
                    await asyncio.shield(self._closing)
                    break
                except asyncio.CancelledError as exc:
                    # Decoder ownership must outlive cancellation of a peer's
                    # cleanup task. Propagate it only after the lease is safe.
                    if cancellation is None:
                        cancellation = exc
                except Exception as exc:
                    if cancellation is not None:
                        raise cancellation from exc
                    raise
            if cancellation is not None:
                raise cancellation
