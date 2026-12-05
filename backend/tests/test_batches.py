"""Analyze exactly the checked sources while isolating incompatible clocks."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from batch_fixtures import RecordingIdentityNode, SourceBatchFixture, camera_producer
from server.core.errors import RunError
from server.input.video import VideoProducer
from server.services.runs.batch import AnalysisBatch


class AnalysisBatchTests(SourceBatchFixture, unittest.TestCase):
    def test_one_checked_source_uses_batch_entry_and_current_snapshot(self):
        self.assertIsNone(self.client.get("/api/runs/batch/current").json())
        missing = self.client.post("/api/runs/batch/stop")
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(missing.json()["detail"]["code"], "batch_not_found")
        batch = self.start_batch(self.sources[:1])
        runs = self.finish(batch)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].snapshot()["state"], "completed")
        self.assertEqual(runs[0].snapshot()["processed_frames"], 6)
        self.assertEqual(runs[0].data["source_id"], self.sources[0]["id"])
        self.assertEqual(runs[0].data["tracking_group_id"], batch["id"])
        current = self.client.get("/api/runs/batch/current")
        self.assertEqual(current.headers["cache-control"], "no-store")
        self.assertEqual(current.json()["id"], batch["id"])
        self.assertEqual(self.identities[0].close_calls, 1)
        self.assertEqual(self.instances[0].context.source_count, 1)
        self.assertEqual(self.identities[0].context.source_count, 1)

    def test_all_checked_videos_run_in_one_batch(self):
        sources = self.sources + [self.upload(f"extra-{index}.avi") for index in range(4)]
        batch = self.start_batch(sources)
        runs = self.finish(batch)
        self.assertEqual({run.data["source_id"] for run in runs}, {source["id"] for source in sources})
        self.assertEqual(len(self.instances), 6)
        self.assertTrue(all(run.snapshot()["state"] == "completed" for run in runs))
        self.assertTrue(all(run.snapshot()["processed_frames"] == 6 for run in runs))
        self.assertEqual(len(self.identities), 1)
        self.assertEqual(self.identities[0].close_calls, 1)

    def test_mixed_sources_share_only_with_their_clock_domain_and_close_each_job(self):
        cameras = [self.camera(f"live-{index}", index) for index in range(3)]
        jobs, recording = self.recording_jobs()
        with recording, patch("server.services.runs.consumer.CameraSpoolProducer", camera_producer(500.25)):
            batch = self.start_batch(self.sources + cameras)
            runs = self.finish(batch)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(len(self.identities), 2)
        self.assertTrue(all(identity.close_calls == 1 for identity in self.identities))
        self.assertTrue(all(job.close.call_count == 1 for job in jobs))
        domains = {}
        for run in runs:
            snapshot = run.snapshot()
            self.assertEqual(snapshot["state"], "completed", snapshot)
            domains.setdefault(snapshot["input"]["kind"], set()).add(snapshot["tracking_group_id"])
            metadata = run.metadata_for(1)
            expected_time = .125 if snapshot["input"]["kind"] == "camera" else 0
            self.assertEqual(metadata["analysis_timestamp"], expected_time)
            self.assertEqual(metadata["source_timestamp"], expected_time)
        self.assertEqual(len(domains["video"]), 1)
        self.assertEqual(len(domains["camera"]), 1)
        self.assertTrue(domains["video"].isdisjoint(domains["camera"]))
        expected = [{source["id"] for source in self.sources}, {source["id"] for source in cameras}]
        observed = [{source for source, _ in identity.observations} for identity in self.identities]
        self.assertCountEqual(observed, expected)
        self.assertCountEqual([node.context.source_count for node in self.instances], [2, 2, 3, 3, 3])
        for identity in self.identities:
            self.assertEqual(identity.context.source_count, len({source for source, _ in identity.observations}))
            times = {timestamp for _, timestamp in identity.observations}
            self.assertTrue(all(timestamp < 1 for timestamp in times) or times == {500.25})

    def test_analysis_does_not_require_multicamera_tracking_capability(self):
        document = self.client.get("/api/pipeline").json()
        document["configuration"]["workflow"]["nodes"] = document["configuration"]["workflow"]["nodes"][:1]
        document["configuration"]["workflow"]["outputs"]["analysis"] = {"node_id": "scene", "port": "analysis"}
        response = self.client.put("/api/pipeline", json={"configuration": document["configuration"], "revision": document["revision"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.client.get("/api/status").json()["capabilities"]["multicamera_tracking"])
        batch = self.start_batch()
        self.assertTrue(all(run.snapshot()["state"] == "completed" for run in self.finish(batch)))
        self.assertEqual(self.identities, [])

    def test_invalid_selection_rejects_before_admission_without_partial_work(self):
        cameras = [self.camera(name, 0) for name in ("first", "same device")]
        cases = [([], 422, None),
                 ([self.sources[0]["id"]] * 2, 422, "invalid_analysis_sources"),
                 (["f" * 32] * 2, 422, "invalid_analysis_sources"),
                 (["f" * 32], 404, "source_not_found"),
                 ([camera["id"] for camera in cameras], 422, "duplicate_camera"),
                 (["invalid"], 422, None)]
        for selection, status, code in cases:
            with self.subTest(selection=selection):
                response = self.client.post("/api/runs/batch", json={"source_ids": selection})
                self.assertEqual(response.status_code, status, response.text)
                if code:
                    self.assertEqual(response.json()["detail"]["code"], code)
        with self.assertRaises(RunError) as raised:
            self.app.state.service.start_batch([], .35, 1)
        self.assertEqual(raised.exception.code, "invalid_analysis_sources")
        self.assertEqual(self.instances, [])
        self.assertIsNone(self.app.state.runs.batch_snapshot())

    def test_batch_stop_cancels_every_selected_video_and_preserves_admission(self):
        self.release = self.gate()
        batch = self.start_batch()
        self.assertTrue(all(instance.entered.wait(timeout=2) for instance in self.wait_instances()))
        response = self.client.post("/api/runs/batch", json={"source_ids": [self.sources[0]["id"]]})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.app.state.runs.batch_snapshot()["id"], batch["id"])
        response = self.client.post("/api/runs/batch/stop")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(run["state"] == "stopping" for run in response.json()["runs"]))
        self.release.set()
        self.assertTrue(all(run.snapshot()["state"] == "stopped" for run in self.finish(batch)))

    def test_stop_during_input_start_does_not_restore_running_before_cleanup(self):
        self.close_release = self.gate()
        original_start = VideoProducer.start

        def start_and_cancel(producer):
            original_start(producer)
            self.app.state.runs.stop_batch()

        with patch.object(VideoProducer, "start", start_and_cancel):
            batch = self.start_batch(self.sources[:1])
            node = self.wait_instances(1)[0]
            self.assertTrue(node.closing.wait(2))
            run = self.app.state.runs.get(batch["runs"][0]["id"])
            self.assertTrue(run.thread.is_alive())
            self.assertEqual(run.snapshot()["state"], "stopping")
            self.assertTrue(run.stop_event.is_set())
            self.assertTrue(run.playback_cancel_event.is_set())
            self.close_release.set()
            self.assertEqual(self.finish(batch)[0].snapshot()["state"], "stopped")

    def test_partial_start_rolls_back_unstarted_domains_and_keeps_live_handles(self):
        self.release = self.gate()
        sources = self.sources + [self.camera("live", 0)]
        jobs, recording = self.recording_jobs()
        original_start = threading.Thread.start
        started = []

        def fail_second_worker(thread):
            if thread.name.startswith("mrt-") and thread.name != "mrt-video-input":
                if started:
                    raise RuntimeError("worker start failed")
                started.append(thread)
                original_start(thread)
                self.assertTrue(self.wait_instances(1)[0].entered.wait(timeout=2))
                return
            original_start(thread)

        manager = self.app.state.runs
        with recording, patch("server.services.runs.batch.threading.Thread.start", fail_second_worker):
            with self.assertRaises(RunError) as raised:
                self.app.state.service.start_batch([source["id"] for source in sources], .35, 1)
        self.assertEqual(raised.exception.code, "batch_start_failed")
        batch = manager.batch_snapshot()
        self.assertEqual(len(batch["runs"]), 3)
        self.assertTrue(all(run.stop_event.is_set() for run in manager.runs.values()))
        self.assertEqual(sum(job.close.call_count for job in jobs), 1)
        self.assertEqual(self.identities[0].close_calls, 0)
        with self.assertRaises(TimeoutError):
            manager.close(timeout=.01)
        self.assertEqual(len(manager.runs), 3)
        self.release.set()
        self.finish(batch)
        self.assertTrue(all(job.close.call_count == 1 for job in jobs))
        self.assertEqual(self.identities[0].close_calls, 1)
        manager.close(timeout=2)
        self.assertEqual(manager.runs, {})

    def test_failed_start_still_cancels_remaining_sources_if_job_cleanup_fails(self):
        sources = self.sources + [self.camera("live", 0)]
        jobs, recording = self.recording_jobs()
        original_start = threading.Thread.start
        original_close = RecordingIdentityNode.close
        started = []

        def failing_close(identity):
            original_close(identity)
            raise RuntimeError("identity cleanup failed")

        def fail_second_worker(thread):
            if thread.name.startswith("mrt-") and thread.name != "mrt-video-input":
                if started:
                    raise RuntimeError("worker start failed")
                started.append(thread)
                original_start(thread)
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
                return
            original_start(thread)

        manager = self.app.state.runs
        with recording, patch.object(RecordingIdentityNode, "close", failing_close), \
                patch("server.services.runs.batch.threading.Thread.start", fail_second_worker), \
                self.assertLogs("server.services.runs.batch", level="ERROR"):
            with self.assertRaises(RunError) as raised:
                self.app.state.service.start_batch([source["id"] for source in sources], .35, 1)
        self.assertEqual(raised.exception.code, "batch_start_failed")
        self.assertTrue(all(run.stop_event.is_set() for run in manager.runs.values()))
        self.assertTrue(all(run.snapshot()["state"] == "failed" for run in list(manager.runs.values())[1:]))
        self.assertTrue(all(job.close.call_count == 1 for job in jobs))

    def test_constructor_rollback_closes_all_jobs_and_keeps_original_error(self):
        jobs = [SimpleNamespace(close=Mock(side_effect=RuntimeError("close failed"))),
                SimpleNamespace(close=Mock())]
        components = SimpleNamespace(create_job=Mock(side_effect=jobs))
        create_run = Mock(side_effect=ValueError("run construction failed"))
        sources = [(dict(id="video", kind="video"), self.root / "unused.avi"),
                   (dict(id="camera", kind="camera"), 0)]
        with self.assertLogs("server.services.runs.batch", level="ERROR"):
            with self.assertRaisesRegex(ValueError, "run construction failed"):
                AnalysisBatch(sources, components, create_run, .35, 1)
        self.assertTrue(all(job.close.call_count == 1 for job in jobs))
