"""Slow ONNX inference must not block temporal sampling or revive old actions."""

import json
import threading
import time
import unittest
import weakref
from unittest.mock import Mock

import numpy as np
import test_actions as fixtures
from pydantic import ValidationError

from nodes.onnx_action.config import ActionConfig
from nodes.onnx_action.model import OnnxActionModel
from nodes.onnx_action.recognizer import ActionAnalyzer


class BlockingSession(fixtures.FakeSession):
    def __init__(self, *, fail=False):
        super().__init__(fail=fail)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def run(self, outputs, feed):
        self.calls += 1
        self.entered.set()
        if not self.release.wait(timeout=5):
            raise TimeoutError("Test did not release ONNX inference")
        return super().run(outputs, feed)


class AsyncActionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ActionTests()
        self.fixture.setUp()
        self.fixture.config["execution"] = {"mode": "latest"}
        self.addCleanup(self.fixture.tearDown)

    def analyzer(self, session):
        fixture = self.fixture
        fixture.config_path.write_text(json.dumps(fixture.config), encoding="utf-8")
        analyzer = ActionAnalyzer(fixture.model, fixture.labels, fixture.config_path,
                                  session_factory=lambda _: session)
        self.addCleanup(analyzer.close)
        if isinstance(session, BlockingSession):
            self.addCleanup(session.release.set)
        return analyzer

    def sample(self, analyzer, timestamp, *, frame=None):
        return analyzer.process(self.fixture.frame if frame is None else frame,
                                [self.fixture.person], timestamp)

    def test_sampling_continues_and_only_the_latest_waiting_clip_is_inferred(self):
        self.fixture.config["inference"]["prediction_interval_seconds"] = 0.1
        session = BlockingSession()
        analyzer = self.analyzer(session)
        self.sample(analyzer, 0)
        started = time.perf_counter()
        self.sample(analyzer, 0.1)
        self.assertLess(time.perf_counter() - started, 0.1)
        self.assertTrue(session.entered.wait(timeout=1))
        for index in range(2, 11):
            self.sample(analyzer, index / 10)
        self.assertEqual(session.calls, 1)
        self.assertEqual([row[0] for row in analyzer.frames], [0.9, 1.0])
        self.assertEqual(analyzer.status()["pending_clips"], 1)
        self.assertEqual(analyzer._pending.timestamp, 1.0)
        session.release.set()
        analyzer._inflight[1].result(timeout=2)
        self.sample(analyzer, 1.1)
        analyzer._inflight[1].result(timeout=2)
        people, status = self.sample(analyzer, 1.1)
        self.assertEqual(session.calls, 2, "Intermediate clips must be replaced, not queued")
        self.assertAlmostEqual(status["prediction_timestamp"], 1.0)
        self.assertTrue(people[0]["violence"])

    def test_late_result_keeps_source_ttl_instead_of_completion_time(self):
        session = BlockingSession()
        analyzer = self.analyzer(session)
        self.sample(analyzer, 0)
        self.sample(analyzer, 0.1)
        self.assertTrue(session.entered.wait(timeout=1))
        for timestamp in (0.2, 0.3, 0.4, 0.5):
            self.sample(analyzer, timestamp)
        session.release.set()
        analyzer._inflight[1].result(timeout=2)
        people, status = self.sample(analyzer, 0.5)
        self.assertIsNone(people[0]["violence"])
        self.assertIsNone(status["prediction_timestamp"])
        self.assertEqual(analyzer.predictions, {})
        self.assertEqual(session.calls, 1)

    def test_geometry_reset_discards_a_completed_old_generation(self):
        session = BlockingSession()
        analyzer = self.analyzer(session)
        self.sample(analyzer, 0)
        self.sample(analyzer, 0.1)
        self.assertTrue(session.entered.wait(timeout=1))
        resized = np.zeros((4, 8, 3), dtype=np.uint8)
        self.sample(analyzer, 0.2, frame=resized)
        session.release.set()
        analyzer._inflight[1].result(timeout=2)
        people, status = self.sample(analyzer, 0.2, frame=resized)
        self.assertEqual(status["state"], "warming_up")
        self.assertEqual(status["buffered_frames"], 1)
        self.assertIsNone(status["prediction_timestamp"])
        self.assertIsNone(people[0]["action_label"])

    def test_close_waits_for_one_worker_discards_pending_and_drains_valid_result(self):
        self.fixture.config["inference"]["prediction_interval_seconds"] = 0.1
        session = BlockingSession()
        analyzer = self.analyzer(session)
        self.sample(analyzer, 0)
        self.sample(analyzer, 0.1)
        self.assertTrue(session.entered.wait(timeout=1))
        self.sample(analyzer, 0.2)
        self.sample(analyzer, 0.3)
        sampled_image = weakref.ref(analyzer.frames[-1][1])
        finished = threading.Event()

        def close():
            analyzer.close()
            finished.set()

        worker = threading.Thread(target=close)
        worker.start()
        try:
            self.assertFalse(finished.wait(timeout=0.05))
        finally:
            session.release.set()
            worker.join(timeout=2)
        self.assertTrue(finished.is_set())
        self.assertEqual(session.calls, 1)
        self.assertEqual(analyzer.status()["pending_clips"], 0)
        self.assertFalse(analyzer.status()["inference_pending"])
        self.assertTrue(analyzer.predictions[7]["violence"])
        self.assertIsNone(analyzer.session)
        self.assertEqual(analyzer.status()["buffered_frames"], 0)
        self.assertIsNone(sampled_image(), "Closing must release sampled images while retaining final predictions")
        self.sample(analyzer, 0.4)
        self.assertEqual(session.calls, 1)

    def test_close_releases_images_and_session_even_when_worker_shutdown_fails(self):
        analyzer = self.analyzer(fixtures.FakeSession())
        analyzer.prepare()
        self.sample(analyzer, 0)
        sampled_image = weakref.ref(analyzer.frames[0][1])
        executor = Mock()
        executor.shutdown.side_effect = RuntimeError("shutdown failed")
        analyzer._executor, analyzer._owns_executor = executor, True
        with self.assertRaisesRegex(RuntimeError, "shutdown failed"):
            analyzer.close()
        self.assertIsNone(sampled_image())
        self.assertIsNone(analyzer.session)
        self.assertIsNone(analyzer._executor)
        analyzer.close()
        executor.shutdown.assert_called_once()

    def test_borrowed_model_outlives_logic_worker_and_is_not_closed_by_policy(self):
        fixture = self.fixture
        fixture.config_path.write_text(json.dumps(fixture.config), encoding="utf-8")
        session = BlockingSession()
        model = OnnxActionModel(fixture.model, fixture.labels, fixture.config_path, lambda _: session)
        model.close = Mock(wraps=model.close)
        self.addCleanup(model.close)
        analyzer = ActionAnalyzer(model=model, options={"execution_mode": "latest"})
        self.addCleanup(analyzer.close)
        self.addCleanup(session.release.set)
        self.sample(analyzer, 0)
        self.sample(analyzer, .1)
        self.assertTrue(session.entered.wait(timeout=1))
        sampled_image = weakref.ref(analyzer.frames[0][1])
        finished = threading.Event()
        worker = threading.Thread(target=lambda: (analyzer.close(), finished.set()))
        worker.start()
        try:
            self.assertFalse(finished.wait(timeout=.05))
            self.assertIs(model.session, session)
            model.close.assert_not_called()
        finally:
            session.release.set()
            worker.join(timeout=2)
        self.assertTrue(finished.is_set())
        self.assertIsNone(sampled_image())
        model.close.assert_not_called()
        self.assertIs(model.session, session, "Only the provider releases its borrowed session")
        model.close()
        self.assertIsNone(model.session)

    def test_policy_threshold_schema_rejects_values_the_runtime_cannot_accept(self):
        for threshold in (0., 1., -0.1, 1.1, float("nan"), True):
            with self.subTest(threshold=threshold), self.assertRaises(ValidationError):
                ActionConfig(threshold=threshold)

    def test_policy_overrides_do_not_mutate_a_shared_model_deployment(self):
        fixture = self.fixture
        fixture.config_path.write_text(json.dumps(fixture.config), encoding="utf-8")
        model = OnnxActionModel(fixture.model, fixture.labels, fixture.config_path, lambda _: fixtures.FakeSession())
        self.addCleanup(model.close)
        original, _ = model.configuration()
        first = ActionAnalyzer(model=model, options={"threshold": .2, "execution_mode": "latest"})
        second = ActionAnalyzer(model=model, options={"threshold": .8, "execution_mode": "complete"})
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        self.assertEqual(first.config["inference"]["threshold"], .2)
        self.assertEqual(second.config["inference"]["threshold"], .8)
        self.assertEqual(model.configuration()[0], original)
        self.assertEqual(first.config["preprocessing"], original["preprocessing"])

    def test_background_failure_is_reported_on_the_sampling_thread(self):
        session = BlockingSession(fail=True)
        analyzer = self.analyzer(session)
        self.sample(analyzer, 0)
        self.sample(analyzer, 0.1)
        self.assertTrue(session.entered.wait(timeout=1))
        session.release.set()
        with self.assertRaisesRegex(RuntimeError, "inference stopped"):
            analyzer._inflight[1].result(timeout=2)
        people, status = self.sample(analyzer, 0.1)
        self.assertEqual(status["state"], "failed")
        self.assertIn("inference stopped", status["error"])
        self.assertIsNone(people[0]["violence"])

    def test_prepare_only_initializes_session_and_is_failure_isolated(self):
        session = fixtures.FakeSession()
        analyzer = self.analyzer(session)
        analyzer.prepare()
        self.assertEqual(session.feeds, [])
        self.assertEqual(analyzer.status()["buffered_frames"], 0)
        self.assertIsNone(analyzer.last_timestamp)
        self.assertIsNone(analyzer._executor)
        invalid = self.analyzer(fixtures.FakeSession(clip_frames=16))
        invalid.prepare()
        people, status = self.sample(invalid, 0)
        self.assertEqual(status["state"], "failed")
        self.assertIsNone(people[0]["violence"])


class CompleteActionTests(unittest.TestCase):
    def test_default_mode_waits_for_each_due_clip_without_replacing_work(self):
        fixture = fixtures.ActionTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.config["inference"]["prediction_interval_seconds"] = 0.1
        fixture.config_path.write_text(json.dumps(fixture.config), encoding="utf-8")
        session = BlockingSession()
        analyzer = ActionAnalyzer(fixture.model, fixture.labels, fixture.config_path,
                                  session_factory=lambda _: session)
        self.addCleanup(analyzer.close)
        self.addCleanup(session.release.set)
        analyzer.process(fixture.frame, [fixture.person], 0)
        finished = threading.Event()
        predictions, failures = [], []

        def process_due_clips():
            try:
                for index in range(1, 6):
                    people, status = analyzer.process(fixture.frame, [fixture.person], index / 10)
                    predictions.append(people[0]["action_timestamp"])
                    self.assertFalse(status["inference_pending"])
            except Exception as exc:
                failures.append(exc)
            finally:
                finished.set()

        caller = threading.Thread(target=process_due_clips)
        caller.start()
        try:
            self.assertTrue(session.entered.wait(timeout=1))
            self.assertFalse(finished.wait(timeout=0.05), "Complete mode must wait for the selected clip")
        finally:
            session.release.set()
            caller.join(timeout=2)
        self.assertTrue(finished.is_set())
        self.assertEqual(failures, [])
        self.assertEqual(session.calls, 5)
        np.testing.assert_allclose(predictions, [0, 0.1, 0.2, 0.3, 0.4])
        self.assertEqual(analyzer.status()["pending_clips"], 0)


if __name__ == "__main__":
    unittest.main()
