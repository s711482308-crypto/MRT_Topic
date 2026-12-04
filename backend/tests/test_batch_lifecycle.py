"""Batch stop/restart and raw camera retention use the real graph and spool."""

import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import numpy as np
from batch_fixtures import FixtureSceneNode, SourceBatchFixture, camera_producer
from server.services.runs.timeline import AnalysisTimeline


class StoppableCapture:
    """Finish a bounded capture only after the batch requests camera stop."""

    def __init__(self, stop, clock, count=7):
        self.stop, self.count = stop, count
        self.clock = clock
        self.index = 0
        self.captured = threading.Event()
        self.released = threading.Event()

    def isOpened(self):
        return True

    def get(self, key):
        return 30

    def read(self):
        if self.index < self.count:
            self.clock.timestamp_ns = 500_000_000_000 + self.index * 33_333_333
            self.index += 1
            if self.index == self.count:
                self.captured.set()
            return True, np.full((48, 64, 3), self.index % 256, dtype=np.uint8)
        if not self.stop.wait(timeout=5):
            raise TimeoutError("Batch did not stop test camera capture")
        return False, None

    def release(self):
        self.released.set()


class BatchLifecycleTests(SourceBatchFixture, unittest.TestCase):
    @contextmanager
    def controlled_cameras(self, cameras, count=7):
        captures, capture_clock = {}, threading.local()
        real_counter = time.perf_counter_ns

        def capture_time():
            # Fixed source time keeps input chunk boundaries independent of CPU scheduling.
            return getattr(capture_clock, "timestamp_ns", None) or real_counter()

        def open_camera(device, **kwargs):
            source_id = cameras[device]["id"]
            run = next(run for run in self.app.state.runs.runs.values() if run.data["source_id"] == source_id)
            captures[device] = StoppableCapture(run.capture_stop_event, capture_clock, count)
            return captures[device]

        with patch("server.input.camera_spool.open_capture", side_effect=open_camera), \
                patch("server.input.camera_spool.time.perf_counter_ns", side_effect=capture_time):
            yield captures

    def assert_closed_job(self, job):
        self.assertEqual(job.close.call_count, 1)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            job.create_analyzer(.35, 1)

    def assert_closed_identity(self, identity):
        self.assertEqual(identity.close_calls, 1)
        self.assertTrue(identity.association.matcher._closed)
        self.assertEqual(identity.association.matcher._gallery, {})
        self.assertEqual(identity.association.matcher._locals, {})

    def test_six_source_stop_then_restart_releases_old_jobs_and_isolates_new_state(self):
        sources = self.sources + [self.upload(f"extra-{index}.avi") for index in range(4)]
        self.release = self.gate()
        jobs, recording = self.recording_jobs()
        closed = []
        original_close = FixtureSceneNode.close

        def close_scene(node):
            closed.append(node)
            original_close(node)

        with recording, patch.object(FixtureSceneNode, "close", close_scene):
            first = self.start_batch(sources)
            self.assertTrue(all(node.entered.wait(timeout=2) for node in self.wait_instances(6)))
            response = self.client.post("/api/runs/batch/stop")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(all(run["state"] == "stopping" for run in response.json()["runs"]))
            self.release.set()
            stopped = self.finish(first)
            self.assertTrue(all(run.snapshot()["state"] == "stopped" for run in stopped))
            self.assertTrue(all(run.input_queue is None and not run.thread.is_alive() for run in stopped))
            self.assertEqual(len(closed), 6)
            self.assert_closed_job(jobs[0])
            self.assert_closed_identity(self.identities[0])

            self.release = None
            second = self.start_batch(sources)
            completed = self.finish(second)
            self.assertNotEqual(first["id"], second["id"])
            self.assertTrue({run["id"] for run in first["runs"]}.isdisjoint(run.data["id"] for run in completed))
            self.assertTrue(all(run.snapshot()["state"] == "completed" for run in completed))
            self.assertEqual(len(jobs), 2)
            self.assertEqual(len(self.identities), 2)
            self.assertIsNot(self.identities[0].association.matcher, self.identities[1].association.matcher)
            for run in completed:
                for sequence in range(1, 7):
                    metadata = run.metadata_for(sequence)
                    self.assertEqual(metadata["source_id"], run.data["source_id"])
                    self.assertEqual(metadata["tracking_group_id"], second["id"])
                    self.assertAlmostEqual(metadata["analysis_timestamp"], (sequence - 1) / 30)
                reader_id = f"verify-{run.data['id']}"
                run.register_playback(reader_id)
                run.advance_playback(reader_id, 6)
                run.unregister_playback(reader_id)
                self.assertEqual(run.timeline.stats(), dict(ready_segments=0, metadata_bytes=0, pending_frames=0))
            self.assertEqual(len(closed), 12)
            self.assertEqual(len({id(node) for node in closed}), 12)
            for job, identity in zip(jobs, self.identities):
                self.assert_closed_job(job)
                self.assert_closed_identity(identity)
        self.app.state.runs.close(timeout=2)
        self.assertIsNone(self.app.state.runs.batch_snapshot())
        self.assertFalse(any(self.app.state.runs.source_is_active(source["id"]) for source in sources))

    def test_mixed_batch_cancel_keeps_backlog_and_ownership_until_cleanup_then_restarts_cleanly(self):
        cameras = [self.camera("live", 0)]
        sources = self.sources + cameras
        self.release, self.close_release = self.gate(), self.gate()
        manager = self.app.state.runs
        jobs, recording = self.recording_jobs()
        with recording, self.controlled_cameras(cameras, count=300) as captures:
            batch = self.start_batch(sources)
            self.assertTrue(all(node.entered.wait(2) for node in self.wait_instances(3)))
            self.assertTrue(captures[0].captured.wait(2))
            for _ in range(2):
                response = self.client.post("/api/runs/batch/stop")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(all(run["state"] == "stopping" for run in response.json()["runs"]))
                self.assertTrue(all(run["playback_cancelled"] for run in response.json()["runs"]))
            for run in manager.runs.values():
                self.assertTrue(run.stop_event.is_set())
                self.assertEqual(run.capture_stop_event.is_set(), run.camera_input is not None)
                self.assertTrue(manager.source_is_active(run.data["source_id"]))
            selection = {"source_ids": [source["id"] for source in sources]}
            self.assertEqual(self.client.post("/api/runs/batch", json=selection).status_code, 409)
            self.assertEqual(self.client.delete(f"/api/sources/{cameras[0]['id']}").status_code, 409)
            self.release.set()
            self.assertTrue(all(node.closing.wait(2) for node in self.instances))
            self.assertEqual(self.client.post("/api/runs/batch", json=selection).status_code, 409)
            self.assertTrue(all(run.snapshot()["state"] == "stopping" for run in manager.runs.values()))
            self.close_release.set()
            runs = self.finish(batch)
        self.assertTrue(captures[0].released.is_set())
        self.assertTrue(all(run.snapshot()["state"] == "stopped" and run.snapshot()["error"] is None for run in runs))
        camera_run = next(run for run in runs if run.camera_input is not None)
        retained = camera_run.camera_input.stats()
        self.assertEqual(retained["captured_frames"], 300)
        self.assertEqual(retained["analyzed_chunks"], 0)
        self.assertEqual(retained["read_leases"], 0)
        self.assertTrue(retained["capture_finished"])
        self.assertGreater(retained["chunks"], 0)
        self.assertEqual(camera_run.snapshot()["processed_frames"], 0)
        self.assertTrue(camera_run.camera_input.directory.exists())
        self.assertTrue(list(camera_run.camera_input.directory.glob("*.mkv")))
        for job, identity in zip(jobs, self.identities):
            self.assert_closed_job(job)
            self.assert_closed_identity(identity)
        self.assertEqual(self.client.post("/api/runs/batch/stop").status_code, 200)

        self.release = self.close_release = None
        with patch("server.services.runs.consumer.CameraSpoolProducer", camera_producer(501.25)):
            next_batch = self.start_batch(sources)
            completed = self.finish(next_batch)
        self.assertNotEqual(next_batch["id"], batch["id"])
        self.assertTrue(all(run.snapshot()["state"] == "completed" for run in completed))
        self.assertTrue(all(not run.snapshot()["playback_cancelled"] for run in completed))
        self.assertTrue(all(run.snapshot()["playback_ready"] for run in completed))
        self.assertTrue(camera_run.camera_input.directory.exists(), "New admission must not delete cancelled raw input")

    def test_batch_cancel_unblocks_full_camera_timeline_without_any_viewer(self):
        document = self.client.get("/api/pipeline").json()
        document["configuration"]["playback"].update(segment_seconds=.1, ready_segments=2, prebuffer_segments=1)
        applied = self.client.put("/api/pipeline", json={"configuration": document["configuration"], "revision": document["revision"]})
        self.assertEqual(applied.status_code, 200, applied.text)
        cameras = [self.camera("live", 0)]
        blocked = threading.Event()
        original_wait = AnalysisTimeline._wait

        def waiting(timeline):
            if len(timeline._segments) == timeline.max_ready_segments:
                blocked.set()
            original_wait(timeline)

        jobs, recording = self.recording_jobs()
        with recording, self.controlled_cameras(cameras, count=300) as captures, \
                patch.object(AnalysisTimeline, "_wait", waiting):
            batch = self.start_batch(self.sources + cameras)
            self.assertTrue(all(node.entered.wait(2) for node in self.wait_instances(3)))
            self.assertTrue(captures[0].captured.wait(2))
            self.assertTrue(blocked.wait(2), "Analysis must actually be waiting for an absent viewer")
            runs = list(self.app.state.runs.runs.values())
            run = next(run for run in runs if run.camera_input is not None)
            for video in (run for run in runs if run.camera_input is None):
                video.thread.join(2)
                self.assertEqual(video.snapshot()["state"], "completed")
                self.assertTrue(video.snapshot()["playback_ready"])
            self.assertEqual(run.timeline.stats()["ready_segments"], 2)
            self.assertTrue(run.thread.is_alive())
            response = self.client.post("/api/runs/batch/stop")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(all(item["playback_cancelled"] and not item["playback_ready"]
                                for item in response.json()["runs"]))
            self.assertEqual([item["state"] for item in response.json()["runs"][:2]], ["completed", "completed"])
            self.finish(batch)
        self.assertEqual(run.snapshot()["state"], "stopped")
        self.assertTrue(run.snapshot()["playback_cancelled"])
        self.assertFalse(run.snapshot()["playback_ready"])
        self.assertIsNone(run.snapshot()["error"])
        self.assertLess(run.snapshot()["processed_frames"], 300)
        self.assertTrue(captures[0].released.is_set())
        retained = run.camera_input.stats()
        self.assertEqual(retained["captured_frames"], 300)
        self.assertLess(retained["analyzed_chunks"], retained["chunks"])
        self.assertEqual(retained["read_leases"], 0)
        self.assertTrue(run.camera_input.directory.exists())
        for job, identity in zip(jobs, self.identities):
            self.assert_closed_job(job)
            self.assert_closed_identity(identity)

    def test_legacy_group_finish_drains_mixed_camera_tail_until_all_readers_release(self):
        document = self.client.get("/api/pipeline").json()
        document["configuration"]["playback"].update(segment_seconds=.1, ready_segments=4, prebuffer_segments=1)
        applied = self.client.put("/api/pipeline", json={"configuration": document["configuration"], "revision": document["revision"]})
        self.assertEqual(applied.status_code, 200, applied.text)
        videos = self.sources + [self.upload("extra.avi")]
        cameras = [self.camera(f"live-{index}", index) for index in range(3)]
        self.release = self.gate()
        manager = self.app.state.runs
        jobs, recording = self.recording_jobs()
        with recording, self.controlled_cameras(cameras) as captures:
            batch = self.start_batch(videos + cameras)
            self.assertTrue(all(node.entered.wait(timeout=2) for node in self.wait_instances(6)))
            self.assertTrue(all(capture.captured.wait(timeout=2) for capture in captures.values()))
            response = self.client.post("/api/runs/group/stop")
            self.assertEqual(response.status_code, 200, response.text)
            for run in manager.runs.values():
                camera = run.data["input"]["kind"] == "camera"
                self.assertEqual(run.capture_stop_event.is_set(), camera)
                self.assertEqual(run.stop_event.is_set(), not camera)
                self.assertFalse(run.playback_cancel_event.is_set())
            self.release.set()
            runs = self.finish(batch)
        self.assertEqual(len(captures), 3)
        self.assertTrue(all(capture.released.is_set() for capture in captures.values()))
        self.assertTrue(all(run.snapshot()["state"] == "stopped" and run.input_queue is None for run in runs))
        self.assertEqual(len(jobs), 2)
        for job, identity in zip(jobs, self.identities):
            self.assert_closed_job(job)
            self.assert_closed_identity(identity)
        self.assertTrue(all(node.closing.is_set() for node in self.instances))
        camera_runs = [run for run in runs if run.camera_input is not None]
        video_runs = [run for run in runs if run.camera_input is None]
        self.assertTrue(all(run.snapshot()["processed_frames"] < run.snapshot()["total_frames"] for run in video_runs))
        self.assertTrue(all(run.snapshot()["error"] is None for run in runs))
        self.assertEqual(sorted(len(node.timestamps) for node in self.instances), [1, 1, 1, 7, 7, 7])
        self.assertTrue({run.data["tracking_group_id"] for run in camera_runs}.isdisjoint(
            run.data["tracking_group_id"] for run in video_runs))
        for run in camera_runs:
            self.assertEqual(run.snapshot()["processed_frames"], 7)
            self.assertEqual(run.snapshot()["total_frames"], 7)
            self.assertEqual(run.camera_input.stats()["analyzed_chunks"], 3)
            self.assertEqual(run.camera_input.stats()["read_leases"], 0)
            self.assertTrue(run.camera_input.directory.exists())
            self._consume_camera_readers(run, manager)

    def _consume_camera_readers(self, run, manager):
        readers = {name: run.open_playback_reader() for name in ("fast", "slow", "held")}
        active = set()
        try:
            for name in ("fast", "slow"):
                manager.acquire_media(run)
                active.add(name)
                run.register_playback(name)
            self.assertEqual(readers["held"].packet(1).index, 0)
            for sequence in range(1, 8):
                metadata = run.metadata_for(sequence)
                packet = readers["fast"].packet(sequence)
                self.assertEqual(packet.timestamp, metadata["source_timestamp"])
                self.assertEqual(metadata["analysis_timestamp"], packet.timestamp)
                self.assertEqual(packet.index + 1, metadata["sequence"])
            run.advance_playback("fast", 7)
            self.assertEqual(run.camera_input.stats()["chunks"], 3)
            for sequence in range(1, 4):
                readers["slow"].packet(sequence)
            run.advance_playback("slow", 3)
            self.assertEqual(run.camera_input.stats()["read_leases"], 1)
            self.assertEqual(run.camera_input.stats()["chunks"], 3, "Open decoder must pin the consumed first chunk")
            readers["held"].close()
            self.assertEqual(run.camera_input.stats()["chunks"], 2)
            for sequence in range(4, 8):
                readers["slow"].packet(sequence)
            run.advance_playback("slow", 7)
            self.assertEqual(run.timeline.stats(), dict(ready_segments=0, metadata_bytes=0, pending_frames=0))
            self.assertEqual(run.camera_input.stats()["chunks"], 0)
            self.assertEqual(run.camera_input.stats()["read_leases"], 0)
            self.assertFalse(run.camera_input.directory.exists())
            self.assertTrue(manager.source_is_active(run.data["source_id"]))
            for name in ("fast", "slow"):
                readers[name].close()
                run.unregister_playback(name)
                manager.release_media(run)
                active.remove(name)
                self.assertEqual(manager.source_is_active(run.data["source_id"]), bool(active))
        finally:
            for reader in readers.values():
                reader.close()
            for name in active:
                run.unregister_playback(name)
                manager.release_media(run)
