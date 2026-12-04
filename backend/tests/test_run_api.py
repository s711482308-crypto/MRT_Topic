"""Run commands, live progress and action metadata transport."""

import threading
import unittest

import numpy as np
from api_fixtures import (
    ApiFixture,
    _FailedActions,
    _FakeAnalyzer,
    _ReadyActions,
    _UnarmedAnalyzer,
)


class RunApiTests(ApiFixture, unittest.TestCase):
    def test_run_analyzes_every_frame_and_retains_only_memory_metadata(self):
        source = self.upload()
        input_files = {path.relative_to(self.settings.runtime_path)
                       for path in self.settings.runtime_path.rglob("*") if path.is_file()}
        created = self.start(source["id"])
        self.assertEqual(created["queue_capacity"], self.settings.input_queue_capacity)
        self.assertGreaterEqual(created["queue_depth"], 0)
        self.assertLessEqual(created["queue_depth"], created["queue_capacity"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 6)
        self.assertEqual(completed["processed_frames"], 6)
        self.assertAlmostEqual(completed["analysis_timestamp"], 5 / 30)
        self.assertEqual(completed["analysis_size"], {"width": 64, "height": 48})
        self.assertEqual(completed["source_id"], source["id"])
        self.assertEqual(completed["queue_depth"], 0)
        self.assertEqual(completed["queue_capacity"], self.settings.input_queue_capacity)
        self.assertEqual(completed["persons"][0]["id"], 1)
        self.assertFalse(completed["persons"][0]["holder"])
        self.assertTrue(completed["persons"][0]["marked"])
        self.assertEqual(completed["alert_level"], "alert")
        self.assertEqual(len(self.instances), 1)
        np.testing.assert_allclose(self.instances[0].timestamps, [index / 30 for index in range(6)])
        self.assertEqual(self.instances[0].options, {"confidence": 0.35})

        run = self.app.state.runs.get(created["id"])
        self.assertTrue(completed["playback_ready"])
        metadata = run.metadata_for(6)
        self.assertEqual(metadata["sequence"], 6)
        self.assertAlmostEqual(metadata["source_timestamp"], 5 / 30)
        self.assertEqual((metadata["width"], metadata["height"]), (64, 48))
        self.assertEqual(metadata["persons"], completed["persons"])
        record = self.app.state.sources.get(source["id"])
        self.assertEqual(self.app.state.sources.path(record).read_bytes(), self.video)

        self.assertEqual({event["kind"] for event in completed["events"]},
                         {"weapon_detected", "holder_marked"})
        self.assertTrue(all(event["track_id"] == 1 for event in completed["events"]))
        self.assertEqual(len(completed["events"]), 2)
        self.assertFalse((self.settings.runtime_path / "runs").exists())
        self.assertEqual({path.relative_to(self.settings.runtime_path)
                          for path in self.settings.runtime_path.rglob("*") if path.is_file()}, input_files)
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}/events.csv").status_code, 404)
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}").headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/api/runs/current").headers["cache-control"], "no-store")
        second = self.start(source["id"])
        self.assertNotEqual(second["id"], created["id"])
        repeated = self.wait_for(second["id"], {"completed", "failed"})
        self.assertEqual(repeated["state"], "completed", repeated)
        self.assertEqual(repeated["persons"][0]["id"], 1)
        self.assertEqual(len(self.instances), 2)
        self.assertIsNot(self.instances[0], self.instances[1])
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}").status_code, 404)
        self.assertEqual(set(self.app.state.runs.runs), {second["id"]})
        self.app.state.service.close()
        self.assertIsNone(self.app.state.runs.current())
        self.assertEqual(self.app.state.runs.runs, {})

    def test_stop_blocks_concurrent_run_and_active_source_deletion(self):
        source = self.upload()
        self.entered = threading.Event()
        self.release = threading.Event()
        run = self.start(source["id"], frame_stride=1)
        self.assertTrue(self.entered.wait(timeout=2), "Worker did not enter inference")
        try:
            conflict = self.client.post("/api/runs", json={"source_id": source["id"]})
            self.assertEqual(conflict.status_code, 409, conflict.text)
            deletion = self.client.delete(f"/api/sources/{source['id']}")
            self.assertEqual(deletion.status_code, 409, deletion.text)
            stopped = self.client.post(f"/api/runs/{run['id']}/stop")
            self.assertEqual(stopped.status_code, 200, stopped.text)
            self.assertEqual(stopped.json()["state"], "stopping")
        finally:
            self.release.set()
        terminal = self.wait_for(run["id"], {"stopped", "failed"})
        self.assertEqual(terminal["state"], "stopped", terminal)
        self.assertLess(terminal["processed_frames"], source["total_frames"])
        self.assertEqual(self.client.delete(f"/api/sources/{source['id']}").status_code, 204)
        self.assertEqual(self.app.state.sources.list(), [])
        self.assertFalse(list(self.app.state.sources.directory.glob("*.avi")))

    def test_missing_model_fails_before_starting_worker(self):
        source = self.upload()
        self.model_path.unlink()
        response = self.client.post("/api/runs", json={"source_id": source["id"]})
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(len(self.instances), 0)
        self.assertIsNone(self.app.state.runs.current())

    def test_action_predictions_join_people_and_emit_combined_alert_events(self):
        for analyzer, expected_level in [(_FakeAnalyzer, "extreme"), (_UnarmedAnalyzer, "alert")]:
            with self.subTest(level=expected_level):
                self.replace_client(analyzer, _ReadyActions)
                status = self.client.get("/api/status").json()
                self.assertTrue(status["capabilities"]["action_detection"])
                source = self.upload()
                created = self.start(source["id"])
                completed = self.wait_for(created["id"], {"completed", "failed"})
                self.assertEqual(completed["state"], "completed", completed)
                self.assertEqual(completed["processed_frames"], 6)
                self.assertEqual(completed["action"]["state"], "ready")
                self.assertEqual(completed["alert_level"], expected_level)
                person = completed["persons"][0]
                self.assertEqual(person["id"], 1)
                self.assertTrue(person["violence"])
                self.assertEqual(person["action_label"], "Fight")
                self.assertAlmostEqual(person["action_score"], 0.9)
                self.assertAlmostEqual(person["action_timestamp"], 5 / 30)
                violence = [event for event in completed["events"]
                            if event["kind"] == "violence_detected"]
                self.assertEqual(len(violence), 1, "A continuous detection must not emit every frame")
                self.assertEqual(violence[0]["track_id"], 1)
                self.assertEqual(violence[0]["label"], "Fight")
                self.assertEqual(violence[0]["level"], expected_level)
                self.assertFalse((self.settings.runtime_path / "runs").exists())
                self.assertEqual(list(self.settings.runtime_path.rglob("*.csv")), [])
                self.assertEqual(list(self.settings.runtime_path.rglob("*.jpg")), [])

    def test_failed_action_module_keeps_detection_run_available_with_unknown_violence(self):
        self.replace_client(_FakeAnalyzer, _FailedActions)
        status = self.client.get("/api/status").json()
        self.assertTrue(status["capabilities"]["action_detection"])
        source = self.upload()
        created = self.start(source["id"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["processed_frames"], 6)
        self.assertIsNone(completed["error"])
        self.assertEqual(completed["action"]["state"], "failed")
        self.assertFalse(self.client.get("/api/status").json()["capabilities"]["action_detection"])
        self.assertEqual(completed["action"]["reason"], "action_inference_failed")
        self.assertEqual(completed["action"]["error"], "action model unavailable")
        self.assertEqual(completed["alert_level"], "alert")
        self.assertEqual(completed["persons"][0]["id"], 1)
        self.assertIsNone(completed["persons"][0]["violence"])
        self.assertIsNone(completed["persons"][0]["action_label"])
        self.assertIsNone(completed["persons"][0]["action_score"])
        self.assertEqual({event["kind"] for event in completed["events"]},
                         {"weapon_detected", "holder_marked"})
        self.assertIsNotNone(self.app.state.runs.get(created["id"]).metadata_for(6))

    def test_status_polling_reuses_action_metadata_and_prefers_current_pipeline_state(self):
        _ReadyActions.created = 0
        self.replace_client(_FakeAnalyzer, _ReadyActions)
        self.assertEqual(_ReadyActions.created, 0)
        for _ in range(3):
            self.assertIsNone(self.client.get("/api/status").json()["action"])
        self.assertEqual(_ReadyActions.created, 0)
        source = self.upload()
        created = self.start(source["id"])
        completed = self.wait_for(created["id"], {"completed", "failed"})
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(_ReadyActions.created, 1)
        self.assertEqual(self.client.get("/api/status").json()["action"], completed["action"])
        self.assertEqual(_ReadyActions.created, 1)


if __name__ == "__main__":
    unittest.main()
