"""Verify segmented analysis metadata, playback retention, and backpressure."""

import threading
import unittest

import numpy as np
from server.core.errors import RunError
from server.services.runs.session import Run
from server.services.runs.timeline import AnalysisTimeline
from server.types.contracts import AnalysisResult
from server.types.stream import (
    FramePacket,
)


def metadata(sequence):
    return dict(sequence=sequence, source_timestamp=(sequence - 1) / 30,
                width=1280, height=720, persons=[{"id": 1, "bbox": [1, 2, 3, 4]}], objects=[])


class TimelineTests(unittest.TestCase):
    def make(self, segment_frames=3, **options):
        lock, cancelled = threading.RLock(), threading.Event()
        timeline = AnalysisTimeline(segment_frames, lock=lock, cancel_event=cancelled, **options)
        return timeline, lock, cancelled

    @staticmethod
    def append_range(timeline, first, last):
        for sequence in range(first, last + 1):
            timeline.append(metadata(sequence))

    def test_pending_segment_is_invisible_until_complete_and_following_segment_stays_independent(self):
        timeline, _, _ = self.make()
        self.append_range(timeline, 1, 2)
        self.assertFalse(timeline.ready)
        self.assertIsNone(timeline.get(1))
        self.assertEqual(timeline.stats()["pending_frames"], 2)
        timeline.append(metadata(3))
        self.assertTrue(timeline.ready)
        self.assertEqual(timeline.get(1), metadata(1))
        timeline.append(metadata(4))
        self.assertEqual(timeline.get(3), metadata(3))
        self.assertIsNone(timeline.get(4))
        self.append_range(timeline, 5, 6)
        self.assertEqual(timeline.stats()["ready_segments"], 2)
        self.assertEqual(timeline.get(6), metadata(6))

    def test_third_segment_waits_for_consumption_of_a_whole_ready_segment(self):
        timeline, _, cancel = self.make()
        self.append_range(timeline, 1, 6)
        entered, complete = threading.Event(), threading.Event()
        failures = []

        def write_third():
            try:
                self.append_range(timeline, 7, 8)
                entered.set()
                timeline.append(metadata(9))
            except Exception as exc:
                failures.append(exc)
            finally:
                complete.set()

        writer = threading.Thread(target=write_third)
        writer.start()
        try:
            self.assertTrue(entered.wait(timeout=1))
            self.assertFalse(complete.wait(timeout=0.03))
            self.assertEqual(timeline.stats()["ready_segments"], 2)
            self.assertEqual(timeline.stats()["pending_frames"], 3)
            self.assertIsNone(timeline.get(9))
            self.assertEqual(timeline.register("viewer"), 1)
            timeline.advance("viewer", 2)
            self.assertFalse(complete.wait(timeout=0.03), "Partial playback must not free a segment")
            timeline.advance("viewer", 3)
            self.assertTrue(complete.wait(timeout=1))
            self.assertEqual(failures, [])
            self.assertIsNone(timeline.get(1))
            self.assertEqual(timeline.get(9), metadata(9))
            self.assertEqual(timeline.stats()["ready_segments"], 2)
            self.assertEqual(timeline.stats()["pending_frames"], 0)
        finally:
            cancel.set()
            writer.join(timeout=1)
        self.assertFalse(writer.is_alive())

    def test_slowest_reader_controls_release_and_last_departure_keeps_unplayed_segments(self):
        timeline, _, _ = self.make(segment_frames=2)
        self.append_range(timeline, 1, 4)
        self.assertEqual(timeline.register("fast"), 1)
        self.assertEqual(timeline.register("slow"), 1)
        timeline.advance("fast", 4)
        timeline.advance("slow", 1)
        self.assertIsNotNone(timeline.get(1))
        timeline.advance("slow", 2)
        self.assertIsNone(timeline.get(1))
        self.assertEqual(timeline.peek_start(), 3)
        timeline.unregister("fast")
        timeline.unregister("slow")
        self.assertEqual(timeline.stats()["ready_segments"], 1)
        self.assertIsNotNone(timeline.get(3))
        self.assertEqual(timeline.register("replacement"), 3)
        timeline.advance("replacement", 4)
        self.assertFalse(timeline.ready)
        self.assertEqual(timeline.stats()["metadata_bytes"], 0)
        self.assertEqual(timeline.peek_start(), 5)

    def test_departing_slow_reader_releases_segments_consumed_by_remaining_reader(self):
        timeline, _, _ = self.make(segment_frames=2)
        self.append_range(timeline, 1, 4)
        timeline.register("fast")
        timeline.register("slow")
        timeline.advance("fast", 4)
        timeline.unregister("slow")
        self.assertFalse(timeline.ready)
        self.assertEqual(timeline.stats()["metadata_bytes"], 0)

    def test_retained_json_is_immutable_from_input_and_readers(self):
        timeline, _, _ = self.make(segment_frames=1)
        original = metadata(1)
        timeline.append(original)
        original["persons"][0]["bbox"][0] = 999
        first = timeline.get(1)
        self.assertEqual(first["persons"][0]["bbox"][0], 1)
        first["persons"].clear()
        self.assertEqual(timeline.get(1), metadata(1))

    def test_byte_limit_rejects_without_committing_a_partial_frame(self):
        timeline, _, _ = self.make(segment_frames=2, metadata_limit_bytes=1024)
        timeline.append(metadata(1))
        before = timeline.stats()
        oversized = dict(metadata(2), label="x" * 4096)
        with self.assertRaises(RunError) as error:
            timeline.append(oversized)
        self.assertEqual((error.exception.code, error.exception.status), ("playback_buffer_full", 413))
        self.assertEqual(timeline.stats(), before)
        self.assertEqual(timeline.last_sequence, 1)
        timeline.append(metadata(2))
        self.assertIsNotNone(timeline.get(2))

    def test_sequences_and_total_are_checked_and_finish_publishes_final_partial_segment(self):
        timeline, _, _ = self.make()
        for invalid in (0, True, 2):
            with self.subTest(sequence=invalid), self.assertRaises(ValueError):
                timeline.append(metadata(invalid))
        timeline.append(metadata(1))
        for invalid in (1, 3):
            with self.assertRaises(ValueError):
                timeline.append(metadata(invalid))
        with self.assertRaises(ValueError):
            timeline.finish(2)
        self.assertFalse(timeline.finished)
        self.assertIsNone(timeline.get(1))
        timeline.finish(1)
        self.assertTrue(timeline.finished)
        self.assertEqual(timeline.get(1), metadata(1))
        timeline.finish(1)
        with self.assertRaises(ValueError):
            timeline.append(metadata(2))

    def test_finish_flush_obeys_backpressure_and_cancel_unblocks_it(self):
        timeline, _, cancel = self.make()
        self.append_range(timeline, 1, 7)
        entered, complete = threading.Event(), threading.Event()
        failures = []

        def finish():
            entered.set()
            try:
                timeline.finish(7)
            except Exception as exc:
                failures.append(exc)
            finally:
                complete.set()

        writer = threading.Thread(target=finish)
        writer.start()
        try:
            self.assertTrue(entered.wait(timeout=1))
            self.assertFalse(complete.wait(timeout=0.03))
            self.assertFalse(timeline.finished)
            cancel.set()
            self.assertTrue(complete.wait(timeout=0.2))
            self.assertEqual(len(failures), 1)
            self.assertIsInstance(failures[0], RunError)
            self.assertEqual(failures[0].code, "analysis_cancelled")
            self.assertFalse(timeline.finished)
            self.assertEqual(timeline.stats()["pending_frames"], 1)
        finally:
            cancel.set()
            writer.join(timeout=1)

    def test_append_cancel_unblocks_while_outer_run_lock_is_recursively_held(self):
        timeline, lock, cancel = self.make(segment_frames=1)
        self.append_range(timeline, 1, 2)
        entered, complete, reader_complete = (threading.Event() for _ in range(3))
        failures, read = [], []

        def append():
            try:
                with lock:
                    with lock:
                        entered.set()
                        timeline.append(metadata(3))
            except Exception as exc:
                failures.append(exc)
            finally:
                complete.set()

        def reader():
            read.append(timeline.get(1))
            reader_complete.set()

        writer = threading.Thread(target=append)
        viewer = threading.Thread(target=reader)
        writer.start()
        try:
            self.assertTrue(entered.wait(timeout=1))
            self.assertFalse(complete.wait(timeout=0.03))
            viewer.start()
            self.assertTrue(reader_complete.wait(timeout=1), "Condition.wait must release every RLock recursion")
            self.assertEqual(read, [metadata(1)])
            cancel.set()
            self.assertTrue(complete.wait(timeout=0.2))
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0].code, "analysis_cancelled")
        finally:
            cancel.set()
            writer.join(timeout=1)
            if viewer.ident is not None:
                viewer.join(timeout=1)

    def test_empty_timeline_can_finish_and_future_playback_progress_is_rejected(self):
        empty, _, _ = self.make()
        self.assertEqual(empty.register("viewer"), 1)
        empty.finish(0)
        self.assertTrue(empty.finished)
        self.assertFalse(empty.ready)
        self.assertEqual(empty.last_sequence, 0)
        empty.advance("viewer", 0)
        with self.assertRaises(ValueError):
            empty.advance("viewer", 1)


class FrameMetadataTests(unittest.TestCase):
    def test_camera_chunk_metadata_is_immutable_and_hidden_until_its_boundary(self):
        run = Run(dict(id="source", kind="camera", fps=None, total_frames=None), .35, 1)
        first = FramePacket(0, 0, np.zeros((4, 8, 3), dtype=np.uint8))
        newer = FramePacket(1, .5, np.ones((8, 16, 3), dtype=np.uint8))
        person = dict(id=7, bbox=[1, 1, 4, 3], confidence=.9)
        result = AnalysisResult([person], [], "normal", 0, action={"labels": {1: "Fight"}})
        run.publish_analysis(first, result)
        self.assertIsNone(run.metadata_for(1))
        run.finish_segment(1)
        saved = run.metadata_for(1)
        self.assertEqual((saved["width"], saved["height"]), (8, 4))
        self.assertFalse(run.snapshot()["playback_ready"])
        person["bbox"][0] = 99
        result.action["labels"][1] = "Changed"
        saved["persons"][0]["bbox"][0] = 88
        self.assertEqual(run.metadata_for(1)["persons"][0]["bbox"][0], 1)
        self.assertEqual(run.metadata_for(1)["action"]["labels"]["1"], "Fight")
        run.publish_analysis(newer, AnalysisResult([], [], "normal", .5))
        self.assertIsNone(run.metadata_for(2))
        run.finish_segment(2)
        self.assertTrue(run.snapshot()["playback_ready"])
        self.assertEqual(run.metadata_for(2)["source_timestamp"], .5)
        self.assertEqual(run.metadata_for(2)["width"], 16)

    def test_camera_segments_use_capture_boundaries_even_with_unknown_or_variable_fps(self):
        run = Run(dict(id="source", kind="camera", fps=None, total_frames=None), .35, 1)
        frame = np.zeros((4, 8, 3), dtype=np.uint8)
        for index, timestamp in enumerate((0, .04, .5)):
            run.publish_analysis(FramePacket(index, timestamp, frame), AnalysisResult([], [], "normal", timestamp))
        self.assertIsNone(run.metadata_for(1))
        run.finish_segment(3)
        self.assertEqual(run.metadata_for(3)["source_timestamp"], .5)
        run.publish_analysis(FramePacket(3, .9, frame), AnalysisResult([], [], "normal", .9))
        run.finish_segment(4)
        run.finish_analysis(4)
        self.assertTrue(run.snapshot()["playback_ready"])
        run.register_playback("viewer")
        run.advance_playback("viewer", 3)
        self.assertIsNone(run.metadata_for(1))
        self.assertEqual(run.metadata_for(4)["source_timestamp"], .9)
        run.advance_playback("viewer", 4)
        self.assertEqual(run.timeline.stats()["metadata_bytes"], 0)
        self.assertTrue(run.timeline_complete(4))
