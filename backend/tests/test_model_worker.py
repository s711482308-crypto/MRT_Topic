"""Borrowed models and source-owned processors have separate lifetimes."""

import gc
import threading
import unittest
import weakref
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

from server.nodes import ModelWorker


class BorrowedModel:
    def __init__(self):
        self.prepare = Mock()
        self.close = Mock()


class Processor:
    def __init__(self):
        self.prepare = Mock()
        self.close = Mock()
        self.frames = []


class ModelWorkerTests(unittest.TestCase):
    def setUp(self):
        self.model = BorrowedModel()

    def tearDown(self):
        self.model.prepare.assert_not_called()
        self.model.close.assert_not_called()

    def test_reading_status_is_lazy_and_repeated_get_uses_one_processor(self):
        processor = Processor()
        factory = Mock(return_value=processor)
        worker = ModelWorker(factory)
        self.assertIsNone(worker.value)
        factory.assert_not_called()
        self.assertIs(worker.get(self.model), processor)
        self.assertIs(worker.get(self.model), processor)
        self.assertIs(worker.value, processor)
        factory.assert_called_once_with(self.model)
        processor.prepare.assert_not_called()
        worker.close()
        worker.close()
        processor.close.assert_called_once_with()
        self.assertIs(worker.value, processor, "Closed status remains observable without rebuilding")
        with self.assertRaisesRegex(RuntimeError, "closed"):
            worker.get(self.model)

    def test_changed_model_is_rejected_without_discarding_the_original_binding(self):
        processor = Processor()
        factory = Mock(return_value=processor)
        worker = ModelWorker(factory)
        try:
            worker.get(self.model)
            other = BorrowedModel()
            with self.assertRaisesRegex(ValueError, "cannot change"):
                worker.get(other)
            self.assertIs(worker.get(self.model), processor)
            factory.assert_called_once_with(self.model)
            other.prepare.assert_not_called()
            other.close.assert_not_called()
        finally:
            worker.close()

    def test_prepare_is_explicit_and_partial_processor_is_retained_before_callback(self):
        processor = Processor()
        seen = []

        def prepare(value):
            self.assertIs(worker.value, value)
            seen.append(value)
            value.prepare()

        worker = ModelWorker(lambda _: processor, prepare=prepare)
        self.assertIs(worker.get(self.model), processor)
        self.assertIs(worker.get(self.model), processor)
        self.assertEqual(seen, [processor])
        processor.prepare.assert_called_once_with()
        worker.close()
        processor.close.assert_called_once_with()

    def test_factory_failure_propagates_and_cannot_retry(self):
        failure = ValueError("factory failed")
        factory = Mock(side_effect=failure)
        worker = ModelWorker(factory)
        with self.assertRaises(ValueError) as caught:
            worker.get(self.model)
        self.assertIs(caught.exception, failure)
        self.assertIsNone(worker.value)
        with self.assertRaisesRegex(RuntimeError, "previously failed"):
            worker.get(self.model)
        factory.assert_called_once_with(self.model)
        worker.close()
        worker.close()

    def test_prepare_failure_propagates_without_retry_and_partial_worker_closes_once(self):
        processor = Processor()
        failure = RuntimeError("prepare failed")
        processor.prepare.side_effect = failure
        factory = Mock(return_value=processor)
        worker = ModelWorker(factory, prepare=lambda value: value.prepare())
        with self.assertRaises(RuntimeError) as caught:
            worker.get(self.model)
        self.assertIs(caught.exception, failure)
        self.assertIs(worker.value, processor)
        with self.assertRaisesRegex(RuntimeError, "previously failed"):
            worker.get(self.model)
        factory.assert_called_once_with(self.model)
        processor.prepare.assert_called_once_with()
        worker.close()
        worker.close()
        processor.close.assert_called_once_with()

    def test_close_failure_propagates_once_and_does_not_reopen_or_retain_factory(self):
        processor = Processor()
        failure = RuntimeError("close failed")
        processor.close.side_effect = failure
        worker = ModelWorker(lambda _: processor)
        worker.get(self.model)
        with self.assertRaises(RuntimeError) as caught:
            worker.close()
        self.assertIs(caught.exception, failure)
        worker.close()
        processor.close.assert_called_once_with()
        self.assertIs(worker.value, processor)
        self.assertIsNone(worker._model)
        self.assertIsNone(worker._factory)
        self.assertIsNone(worker._prepare)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            worker.get(self.model)

    def test_factory_cannot_transfer_ownership_of_the_borrowed_model(self):
        factory = Mock(side_effect=lambda model: model)
        worker = ModelWorker(factory)
        with self.assertRaisesRegex(ValueError, "not the borrowed model"):
            worker.get(self.model)
        self.assertIsNone(worker.value)
        with self.assertRaisesRegex(RuntimeError, "previously failed"):
            worker.get(self.model)
        worker.close()
        factory.assert_called_once_with(self.model)

    def test_invalid_factory_results_keep_original_error_and_safe_rollback(self):
        for invalid in (None, object(), SimpleNamespace(close=None)):
            with self.subTest(result=invalid):
                factory = Mock(return_value=invalid)
                worker = ModelWorker(factory)
                with self.assertRaisesRegex(TypeError, "processor must implement close"):
                    worker.get(self.model)
                self.assertIsNone(worker.value)
                with self.assertRaisesRegex(RuntimeError, "previously failed"):
                    worker.get(self.model)
                worker.close()
                worker.close()
                factory.assert_called_once_with(self.model)

    def test_each_source_and_new_job_has_its_own_worker_even_for_same_model(self):
        factory = Mock(side_effect=lambda _: Processor())
        first, second = ModelWorker(factory), ModelWorker(factory)
        one, two = first.get(self.model), second.get(self.model)
        one.frames.append(1)
        self.assertIsNot(one, two)
        self.assertEqual(two.frames, [])
        first.close()
        one.close.assert_called_once_with()
        two.close.assert_not_called()
        self.assertIs(second.get(self.model), two)
        next_job = ModelWorker(factory)
        three = next_job.get(self.model)
        self.assertNotIn(three, (one, two))
        self.assertEqual(three.frames, [])
        second.close()
        next_job.close()
        self.assertEqual(factory.call_count, 3)

    def test_close_before_creation_releases_factory_and_prepare_closures_without_building(self):
        factory_capture, prepare_capture = Processor(), Processor()
        factory_ref, prepare_ref = weakref.ref(factory_capture), weakref.ref(prepare_capture)
        worker = ModelWorker(lambda model, captured=factory_capture: captured,
                             prepare=lambda value, captured=prepare_capture: captured.prepare())
        del factory_capture, prepare_capture
        gc.collect()
        self.assertIsNotNone(factory_ref())
        self.assertIsNotNone(prepare_ref())
        worker.close()
        worker.close()
        gc.collect()
        self.assertIsNone(factory_ref())
        self.assertIsNone(prepare_ref())
        self.assertIsNone(worker.value)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            worker.get(self.model)

    def test_close_releases_the_helpers_borrowed_model_reference(self):
        processor = Processor()
        worker = ModelWorker(lambda _: processor)
        model = BorrowedModel()
        reference = weakref.ref(model)
        worker.get(model)
        del model
        gc.collect()
        self.assertIsNotNone(reference())
        worker.close()
        gc.collect()
        self.assertIsNone(reference())
        self.assertIs(worker.value, processor)

    def test_concurrent_gets_create_and_prepare_once(self):
        entered, release = threading.Event(), threading.Event()
        processor = Processor()
        calls = []

        def factory(model):
            calls.append(model)
            entered.set()
            if not release.wait(2):
                raise TimeoutError("Test did not release factory")
            return processor

        worker = ModelWorker(factory, prepare=lambda value: value.prepare())
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(worker.get, self.model)
                self.assertTrue(entered.wait(1))
                second = pool.submit(worker.get, self.model)
                release.set()
                self.assertIs(first.result(timeout=1), processor)
                self.assertIs(second.result(timeout=1), processor)
            self.assertEqual(calls, [self.model])
            processor.prepare.assert_called_once_with()
        finally:
            release.set()
            worker.close()

    def test_close_waits_for_inflight_prepare_and_does_not_race_worker_creation(self):
        entered, release, closing = threading.Event(), threading.Event(), threading.Event()
        processor = Processor()
        operations = []

        def prepare(value):
            entered.set()
            if not release.wait(2):
                raise TimeoutError("Test did not release preparation")
            operations.append("prepare")

        worker = ModelWorker(lambda _: processor, prepare=prepare)
        processor.close.side_effect = lambda: operations.append("close")

        def close():
            closing.set()
            worker.close()

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                getting = pool.submit(worker.get, self.model)
                self.assertTrue(entered.wait(1))
                closer = pool.submit(close)
                self.assertTrue(closing.wait(1))
                self.assertFalse(closer.done())
                processor.close.assert_not_called()
                release.set()
                self.assertIs(getting.result(timeout=1), processor)
                closer.result(timeout=1)
            self.assertEqual(operations, ["prepare", "close"])
            processor.close.assert_called_once_with()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                worker.get(self.model)
        finally:
            release.set()
            worker.close()

    def test_reentrant_close_during_factory_or_prepare_cannot_reopen_processor(self):
        for stage in ("factory", "prepare"):
            with self.subTest(stage=stage):
                processor = Processor()

                def factory(model):
                    if stage == "factory":
                        worker.close()
                    return processor

                def prepare(value):
                    if stage == "prepare":
                        worker.close()

                worker = ModelWorker(factory, prepare=prepare)
                with self.assertRaisesRegex(RuntimeError, "closed"):
                    worker.get(self.model)
                self.assertIs(worker.value, processor)
                worker.close()
                processor.close.assert_called_once_with()
                self.assertIsNone(worker._model)
                with self.assertRaisesRegex(RuntimeError, "closed"):
                    worker.get(self.model)


if __name__ == "__main__":
    unittest.main()
