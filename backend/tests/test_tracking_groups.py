"""Exercise grouped source ownership, clocks and memory-only identity delivery."""

import threading
import unittest
from unittest.mock import patch

import numpy as np
from batch_fixtures import SourceBatchFixture, camera_producer
from server.core.errors import RunError
from server.input.camera_spool import _ChunkWriter
from server.input.camera_store import CameraInputStore
from server.types.stream import (
    FramePacket,
    InputComplete,
    InputOpened,
    InputSegmentComplete,
)


class TrackingGroupTests(SourceBatchFixture, unittest.TestCase):
    def start_group(self, sources=None):
        response = self.client.post("/api/runs/group", json={
            "source_ids": [source["id"] for source in (self.sources if sources is None else sources)],
            "frame_stride": 1,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_group_api_analyzes_both_sources_with_precise_identity_metadata(self):
        self.assertIsNone(self.client.get("/api/runs/group/current").json())
        status = self.client.get("/api/status").json()
        self.assertTrue(status["capabilities"]["multicamera_tracking"])
        self.assertTrue(status["capabilities"]["reid"])
        group = self.start_group()
        runs = self.finish(group)
        self.assertEqual(len(self.instances), 2)
        self.assertIsNot(self.instances[0], self.instances[1])
        global_ids = set()
        for run in runs:
            snapshot = run.snapshot()
            self.assertEqual(snapshot["state"], "completed", snapshot)
            self.assertEqual(snapshot["processed_frames"], 6)
            self.assertEqual(snapshot["tracking_group_id"], group["id"])
            metadata = run.metadata_for(1)
            self.assertEqual(metadata["source_id"], snapshot["source_id"])
            self.assertEqual(metadata["tracking_group_id"], group["id"])
            self.assertEqual(metadata["sequence"], 1)
            self.assertEqual(metadata["source_timestamp"], 0)
            self.assertEqual(metadata["persons"][0]["id"], 1)
            self.assertEqual(metadata["persons"][0]["identity_scope"], "group")
            global_ids.add(metadata["persons"][0]["global_id"])
        self.assertEqual(len(global_ids), 1)
        response = self.client.get("/api/runs/group/current")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["id"], group["id"])
        self.assertFalse((self.settings.runtime_path / "runs").exists())

    def test_active_group_protects_every_source_and_rejects_single_or_second_group(self):
        self.release = self.gate()
        group = self.start_group()
        self.assertTrue(all(instance.entered.wait(timeout=2) for instance in self.wait_instances()))
        for source in self.sources:
            response = self.client.delete(f"/api/sources/{source['id']}")
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["detail"]["code"], "source_in_use")
        response = self.client.post("/api/runs", json={"source_id": self.sources[0]["id"]})
        self.assertEqual(response.status_code, 409, response.text)
        response = self.client.post("/api/runs/group", json={"source_ids": [source["id"] for source in self.sources]})
        self.assertEqual(response.status_code, 409, response.text)
        response = self.client.post("/api/runs/group/stop")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(run["state"] == "stopping" for run in response.json()["runs"]))
        self.release.set()
        self.assertTrue(all(run.snapshot()["state"] == "stopped" for run in self.finish(group)))

    def test_close_timeout_retains_all_handles_and_shared_identity_until_workers_release(self):
        self.release = self.gate()
        group = self.start_group()
        self.assertTrue(all(instance.entered.wait(timeout=2) for instance in self.wait_instances()))
        identity = self.identities[0]
        self.assertEqual(len(self.identities), 1)
        manager = self.app.state.runs
        with self.assertRaises(TimeoutError):
            manager.close(timeout=.01)
        self.assertEqual(set(manager.runs), {item["id"] for item in group["runs"]})
        self.assertEqual(identity.close_calls, 0)
        self.assertEqual(manager.batch_snapshot()["id"], group["id"])
        self.release.set()
        self.finish(group)
        self.assertEqual(identity.close_calls, 1)
        manager.close(timeout=2)
        self.assertEqual(manager.runs, {})
        self.assertIsNone(manager.batch_snapshot())

    def test_active_single_source_job_rejects_group_before_creating_identity_state(self):
        self.release = self.gate()
        response = self.client.post("/api/runs", json={"source_id": self.sources[0]["id"]})
        self.assertEqual(response.status_code, 201, response.text)
        run_id = response.json()["id"]
        self.assertTrue(self.wait_instances(1)[0].entered.wait(timeout=2))
        with patch.object(self.app.state.service.components, "create_job") as create_job:
            response = self.client.post("/api/runs/group", json={
                "source_ids": [source["id"] for source in self.sources],
            })
        self.assertEqual(response.status_code, 409, response.text)
        create_job.assert_not_called()
        self.assertIsNone(self.app.state.runs.batch_snapshot())
        self.client.post(f"/api/runs/{run_id}/stop")
        self.release.set()
        self.finish({"runs": [{"id": run_id}]})

    def test_identity_closes_once_after_last_analyzer_releases_and_next_group_is_isolated(self):
        self.close_release = self.gate()
        first = self.start_group()
        self.assertTrue(all(instance.closing.wait(timeout=2) for instance in self.wait_instances()))
        first_identity = self.identities[0]
        self.assertEqual(first_identity.close_calls, 0)
        self.assertTrue(first_identity.association.matcher._gallery)
        self.close_release.set()
        self.finish(first)
        self.assertEqual(first_identity.close_calls, 1)
        self.assertEqual(first_identity.association.matcher._gallery, {})
        self.close_release = None
        second = self.start_group()
        self.finish(second)
        self.assertEqual(len(self.identities), 2)
        second_identity = self.identities[1]
        self.assertIsNot(first_identity, second_identity)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second_identity.close_calls, 1)
        self.assertEqual(first_identity.close_calls, 1)
        self.assertEqual(len(self.instances), 4)

    def test_partial_worker_start_failure_cancels_all_and_retains_live_handle(self):
        self.release = self.gate()
        original_start = threading.Thread.start
        started = []

        def fail_second_worker(thread):
            if thread.name.startswith("mrt-") and thread.name != "mrt-video-input":
                if started:
                    raise RuntimeError("second source worker could not start")
                started.append(thread)
                original_start(thread)
                self.assertTrue(self.wait_instances(1)[0].entered.wait(timeout=2))
                return
            original_start(thread)

        manager = self.app.state.runs
        sources = [(self.app.state.sources.get(item["id"]),
                    self.app.state.sources.target(self.app.state.sources.get(item["id"])))
                   for item in self.sources]
        with patch("server.services.runs.manager.threading.Thread.start", fail_second_worker):
            with self.assertRaises(RunError) as raised:
                manager.start_group(sources, .35, 1)
        self.assertEqual(raised.exception.code, "group_start_failed")
        group = manager.batch_snapshot()
        identity = self.identities[0]
        self.assertEqual(len(group["runs"]), 2)
        self.assertEqual(identity.close_calls, 0)
        self.assertTrue(all(run.stop_event.is_set() for run in manager.runs.values()))
        self.assertEqual(sum(item["state"] == "failed" for item in group["runs"]), 1)
        self.release.set()
        self.finish(group)
        self.assertEqual(identity.close_calls, 1)

    def test_invalid_group_sources_are_rejected_before_starting_any_worker(self):
        camera = self.client.post("/api/sources/cameras", json={"name": "live", "device": 0}).json()
        same_camera = self.client.post("/api/sources/cameras", json={"name": "same device", "device": 0}).json()
        cases = [([self.sources[0]["id"], self.sources[0]["id"]], "invalid_tracking_sources"),
                 (["f" * 32, "f" * 32], "invalid_tracking_sources"),
                 ([self.sources[0]["id"], camera["id"]], "invalid_tracking_sources"),
                 ([camera["id"], same_camera["id"]], "duplicate_camera")]
        for selection, code in cases:
            with self.subTest(selection=selection):
                response = self.client.post("/api/runs/group", json={"source_ids": selection})
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["detail"]["code"], code)
        self.assertEqual(self.instances, [])
        self.assertIsNone(self.app.state.runs.batch_snapshot())

    def test_group_selection_limits_apply_before_resolution_and_to_direct_manager_calls(self):
        service = self.app.state.service
        selections = [[], ["f" * 32], ["f" * 32] * 2, [f"{index:032x}" for index in range(5)]]
        for selection in selections:
            with self.subTest(selection=selection, entry="service"):
                with self.assertRaises(RunError) as raised:
                    service.start_tracking_group(selection, .35, 1)
                self.assertEqual((raised.exception.code, raised.exception.status), ("invalid_tracking_sources", 422))
            with self.subTest(selection=selection, entry="manager"):
                sources = [(dict(id=identifier, kind="video"), self.root / "unused.avi") for identifier in selection]
                with self.assertRaises(RunError) as raised:
                    service.runs.start_group(sources, .35, 1)
                self.assertEqual((raised.exception.code, raised.exception.status), ("invalid_tracking_sources", 422))
        self.assertEqual(self.instances, [])
        self.assertIsNone(service.runs.batch_snapshot())

    def test_invalid_resolved_sources_keep_priority_over_missing_models_and_active_jobs(self):
        cameras = [self.client.post("/api/sources/cameras", json={"name": name, "device": 0}).json()
                   for name in ("live", "same device")]
        cases = [([self.sources[0]["id"], cameras[0]["id"]], "invalid_tracking_sources"),
                 ([camera["id"] for camera in cameras], "duplicate_camera")]

        def assert_invalid_sources():
            for selection, code in cases:
                with self.subTest(selection=selection):
                    response = self.client.post("/api/runs/group", json={"source_ids": selection})
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertEqual(response.json()["detail"]["code"], code)

        with patch.object(self.app.state.runs.components, "required_assets", return_value=[self.root / "missing.onnx"]):
            assert_invalid_sources()
            response = self.client.post("/api/runs/group", json={"source_ids": [source["id"] for source in self.sources]})
            self.assertEqual(response.status_code, 503, response.text)
            self.assertEqual(response.json()["detail"]["code"], "model_not_found")
        self.assertEqual(self.instances, [])
        self.release = self.gate()
        group = self.start_group()
        self.assertTrue(all(instance.entered.wait(timeout=2) for instance in self.wait_instances()))
        assert_invalid_sources()
        self.assertEqual(self.app.state.runs.batch_snapshot()["id"], group["id"])
        self.assertEqual(len(self.instances), 2)
        self.release.set()
        self.finish(group)

    def test_camera_group_uses_common_capture_clock_and_keeps_source_clock_for_analysis(self):
        cameras = [self.client.post("/api/sources/cameras", json={"name": f"live-{index}", "device": index}).json()
                   for index in range(2)]
        with patch("server.services.runs.consumer.CameraSpoolProducer", camera_producer(500.25)):
            group = self.start_group(cameras)
            runs = self.finish(group)
        identity = self.identities[0]
        self.assertTrue(all(run.snapshot()["state"] == "completed" for run in runs))
        self.assertEqual(set(identity.observations), {(source["id"], 500.25) for source in cameras})
        self.assertTrue(all(instance.timestamps == [.125] for instance in self.instances))
        self.assertTrue(all(run.metadata_for(1)["source_timestamp"] == .125 for run in runs))
        self.assertEqual(identity.close_calls, 1)

    def test_camera_group_rejects_missing_capture_clock_without_guessing_from_source_time(self):
        cameras = [self.client.post("/api/sources/cameras", json={"name": f"live-{index}", "device": index}).json()
                   for index in range(2)]
        with patch("server.services.runs.consumer.CameraSpoolProducer", camera_producer(None)), \
                self.assertLogs("server.services.runs.consumer", level="ERROR"):
            group = self.start_group(cameras)
            runs = self.finish(group)
        identity = self.identities[0]
        self.assertEqual(identity.observations, [])
        self.assertEqual(identity.close_calls, 1)
        for run in runs:
            self.assertEqual(run.snapshot()["state"], "failed")
            self.assertEqual(run.snapshot()["error"]["code"], "capture_timestamp_missing")
            self.assertEqual(run.snapshot()["processed_frames"], 0)
            self.assertIsNone(run.metadata_for(1))

    def test_stopping_camera_group_stops_both_captures_and_drains_each_tail(self):
        self.release = self.gate()
        base_producer = camera_producer(500)

        class DrainingCamera(base_producer):
            def run(self):
                if self.on_opened:
                    self.on_opened(InputOpened(30, 64, 48))
                self.capture_stop_event.wait(timeout=5)
                self.done_event.set()

            def packets(self):
                for index in range(3):
                    if index and not self.done_event.wait(timeout=2):
                        raise TimeoutError("Camera stop did not flush input")
                    yield FramePacket(index, index / 30,
                                      np.full((48, 64, 3), (0, 0, 255), dtype=np.uint8),
                                      capture_timestamp=500 + index / 30)
                yield InputSegmentComplete(3)
                yield InputComplete(3)

        cameras = [self.client.post("/api/sources/cameras", json={"name": f"live-{index}", "device": index}).json()
                   for index in range(2)]
        with patch("server.services.runs.consumer.CameraSpoolProducer", DrainingCamera):
            group = self.start_group(cameras)
            self.assertTrue(all(instance.entered.wait(timeout=2) for instance in self.wait_instances()))
            response = self.client.post("/api/runs/group/stop")
            self.assertEqual(response.status_code, 200, response.text)
            for run in self.app.state.runs.runs.values():
                self.assertTrue(run.capture_stop_event.is_set())
                self.assertFalse(run.stop_event.is_set())
            self.release.set()
            runs = self.finish(group)
        for run in runs:
            self.assertEqual(run.snapshot()["state"], "stopped")
            self.assertEqual(run.snapshot()["processed_frames"], 3)
            self.assertIsNotNone(run.metadata_for(3))
        self.assertTrue(all(len(instance.timestamps) == 3 for instance in self.instances))

    def test_camera_input_reader_preserves_capture_clock_separately_from_source_origin(self):
        directory = self.settings.runtime_path / "input-cache" / "clock-test"
        frame = np.full((48, 64, 3), (0, 0, 255), dtype=np.uint8)
        writer = _ChunkWriter(directory, 0, 10_000_000_000, frame.shape, 30, "ffv1", 1)
        writer.write(frame, 10_000_000_000)
        writer.write(frame, 10_125_000_000)
        chunk = writer.finish()
        store = CameraInputStore(directory)
        store.register(chunk)
        store.finish_capture()
        reader = store.reader()
        try:
            first, second = reader.packet(1), reader.packet(2)
            self.assertEqual((first.timestamp, first.capture_timestamp), (0, 10))
            self.assertEqual((second.timestamp, second.capture_timestamp), (.125, 10.125))
        finally:
            reader.close()
        store.mark_analyzed(chunk)
        store.release_through(2)
        self.assertFalse(directory.exists())


if __name__ == "__main__":
    unittest.main()
