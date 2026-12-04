"""Immutable run metadata and input-consumer failure boundaries."""

import queue
import threading
import unittest
from unittest.mock import patch

import numpy as np
from server.input.video import VideoProducer
from server.services.runs.consumer import RunConsumer
from server.services.runs.session import Run
from server.types.contracts import AnalysisResult
from server.types.stream import (
    FramePacket,
)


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


class ConsumerBoundaryTests(unittest.TestCase):
    def test_reader_close_error_still_closes_model_and_publishes_terminal_failure(self):
        run = Run(dict(id="source", kind="video", fps=30, total_frames=1), .35, 1)
        run.data["queue_capacity"] = 1
        closed = threading.Event()

        class Producer:
            ident = None

            def start(self):
                pass

        class Stream:
            def __iter__(self):
                yield FramePacket(0, 0, np.zeros((8, 16, 3), dtype=np.uint8))

            def close(self):
                raise RuntimeError("decoder close failure")

        class Analyzer:
            def analyze(self, frame, timestamp):
                return AnalysisResult([], [], "normal", timestamp)

            def close(self):
                closed.set()

        with patch("server.services.runs.consumer.VideoProducer", return_value=Producer()), \
                patch("server.services.runs.consumer.file_packets", return_value=Stream()), \
                self.assertLogs("server.services.runs.consumer", level="ERROR"):
            RunConsumer(lambda **kwargs: Analyzer()).process(
                run, dict(id="source", kind="video", fps=30, total_frames=1), "input")
        self.assertTrue(closed.is_set())
        self.assertEqual(run.snapshot()["state"], "failed")
        self.assertEqual(run.snapshot()["error"]["code"], "video_decode_failed")

    def test_completion_published_after_get_timeout_is_consumed_before_failure(self):
        timed_out = threading.Event()
        source = dict(id="source", kind="video", fps=30, total_frames=1, width=16, height=8)
        run = Run(source, 0.35, 1)
        run.data["queue_capacity"] = 1
        producer = None

        class Capture:
            frames = 0
            released = False

            def isOpened(self):
                return True

            def read(self):
                if self.frames == 0:
                    self.frames += 1
                    return True, np.zeros((8, 16, 3), dtype=np.uint8)
                if not timed_out.wait(timeout=2):
                    raise TimeoutError("Consumer did not reach its empty queue boundary")
                return False, None

            def release(self):
                self.released = True

        class Analyzer:
            def analyze(self, frame, timestamp):
                return AnalysisResult([], [], "normal", timestamp)

        class BoundaryQueue(queue.Queue):
            calls = 0

            def get(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 2:
                    try:
                        return super().get(timeout=0.01)
                    except queue.Empty:
                        timed_out.set()
                        if not producer.done_event.wait(timeout=2):
                            raise TimeoutError("Producer did not publish completion after timeout")
                        # Preserve the timeout already observed by the consumer;
                        # the producer has now released capture and queued EOF.
                        raise
                return super().get(*args, **kwargs)

        def create_producer(*args, **kwargs):
            nonlocal producer
            producer = VideoProducer(*args, **kwargs)
            return producer

        capture = Capture()
        with patch("server.input.video.open_capture", return_value=capture), \
                patch("server.services.runs.consumer.VideoProducer", side_effect=create_producer), \
                patch("server.services.runs.consumer.Queue", BoundaryQueue):
            RunConsumer(lambda **kwargs: Analyzer()).process(run, source, "memory-input")
        self.assertTrue(timed_out.is_set())
        self.assertTrue(capture.released)
        self.assertTrue(producer.done_event.is_set())
        self.assertFalse(producer.is_alive())
        self.assertEqual(run.data["state"], "completed", run.data["error"])
        self.assertEqual(run.data["processed_frames"], 1)
        self.assertIsNone(run.data["error"])


if __name__ == "__main__":
    unittest.main()
