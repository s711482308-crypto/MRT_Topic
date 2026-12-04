"""Share bounded authoritative control snapshots between workbench viewers."""

import threading
import time

SNAPSHOT_INTERVAL_SECONDS = 0.2


class WorkbenchState:
    """Sample existing state, never construct a graph or execute analysis.

    The cache is shared by every control connection in this app. Callers treat
    returned snapshots as immutable; only the latest sample is retained here.
    """

    def __init__(self, service):
        self.service = service
        self._lock = threading.RLock()
        self._snapshot = None
        self._sampled_at = 0.0

    def snapshot(self, *, force=False):
        with self._lock:
            now = time.monotonic()
            if not force and self._snapshot is not None and now - self._sampled_at < SNAPSHOT_INTERVAL_SECONDS:
                return self._snapshot
            # Match admission's lock order so a sample cannot pair a new batch
            # with the previous single run or configuration capabilities.
            with self.service.runs.lock:
                batch = self.service.current_batch()
                snapshot = dict(status=self.service.status(), sources=self.service.sources.list(),
                                batch=batch, run=None if batch else self.service.current_run(),
                                pipeline_revision=self.service.pipeline.revision())
            self._snapshot, self._sampled_at = snapshot, now
            return snapshot


def _batch_identity(batch):
    if batch is None:
        return None
    return batch["id"], tuple((run["id"], run["source_id"]) for run in batch["runs"])


def changed_state(previous, current):
    """Omitted fields are unchanged; explicit null clears a previous domain."""
    changed = {key: current[key] for key in ("status", "sources", "pipeline_revision")
               if current[key] != previous[key]}
    batch = current["batch"]
    if _batch_identity(batch) != _batch_identity(previous["batch"]):
        changed["batch"] = batch
    elif batch is not None:
        before = {run["id"]: run for run in previous["batch"]["runs"]}
        runs = [run for run in batch["runs"] if before[run["id"]] != run]
        if runs:
            changed["runs"] = runs
    if current["run"] != previous["run"]:
        changed["run"] = current["run"]
    return changed
