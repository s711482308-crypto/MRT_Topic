"""Own batch workers, clock-domain jobs and partial-start cleanup."""

import logging
import threading
from collections import defaultdict
from uuid import uuid4

from ...core.errors import RunError
from .consumer import RunConsumer

logger = logging.getLogger(__name__)


class AnalysisBatch:
    """Share group state only among sources with comparable observation clocks."""

    def __init__(self, sources, components, create_run, confidence, frame_stride, analyzer_factory=None):
        self.id = uuid4().hex
        self.runs = []
        self._jobs = {}
        self._pending = {}
        self._completion_lock = threading.Lock()
        domains = defaultdict(list)
        for source, _ in sources:
            domains[source.get("kind", "video")].append(source["id"])
        group_ids = {domain: self.id if len(domains) == 1 else uuid4().hex for domain in domains}
        try:
            for domain, source_ids in domains.items():
                self._jobs[domain] = components.create_job(source_ids=source_ids)
                self._pending[domain] = set()
            for source, target in sources:
                domain = source.get("kind", "video")
                run = create_run(source, target, confidence, frame_stride, group_ids[domain])
                self.runs.append(run)
                self._pending[domain].add(run.data["id"])
                consumer = RunConsumer(
                    analyzer_factory or self._jobs[domain].create_analyzer,
                    on_finished=lambda run, domain=domain: self._finished(domain, run))
                run.thread = threading.Thread(target=consumer.process, args=(run, source, target),
                                              daemon=True, name=f"mrt-{run.data['id'][:8]}")
        except BaseException:
            for job in self._jobs.values():
                try:
                    job.close()
                except Exception:
                    logger.exception("Batch workflow failed to close after construction failed")
            raise

    def _finished(self, domain, run):
        # Independent of admission: service close can join workers without a lock cycle.
        with self._completion_lock:
            pending = self._pending[domain]
            pending.discard(run.data["id"])
            job = self._jobs.get(domain)
            if job is not None:
                job.source_progress.finish(run.data["source_id"])
                if not pending:
                    del self._jobs[domain]
                    job.close()

    def start(self):
        started = set()
        try:
            for run in self.runs:
                run.thread.start()
                started.add(run.data["id"])
        except Exception as exc:
            for run in self.runs:
                run.capture_stop_event.set()
                run.stop_event.set()
                if run.data["id"] not in started:
                    domain = run.data["input"]["kind"]
                    try:
                        self._finished(domain, run)
                    except Exception:
                        logger.exception("Batch workflow failed to close after worker start failed")
                    finally:
                        with run.lock:
                            run.data.update(state="failed", error=dict(code="batch_start_failed"))
            raise RunError("batch_start_failed", 503) from exc
