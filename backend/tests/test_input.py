"""Input backpressure, ordering and resource ownership without file outputs."""

import queue
import tempfile
import threading
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import av
import numpy as np
from server.input.video import VideoProducer
from server.services.runs.consumer import RunConsumer
from server.services.runs.session import Run
from server.types.contracts import AnalysisResult
from server.types.stream import FramePacket, InputComplete, InputOpened
from server.utils.video import probe_video


class FakeCapture:
    def __init__(self, count=3, *, opened=True, shape=(8, 16, 3),
                 raise_after=None, release_gate=None):
        self.count = count
        self.opened = opened
        self.shape = shape
        self.raise_after = raise_after
        self.release_gate = release_gate
        self.read_count = 0
        self.released = False
        self.second_read = threading.Event()
        self.third_read = threading.Event()
        self.release_entered = threading.Event()

    def isOpened(self):
        return self.opened

    def get(self, property_id):
        return 0.0

    def read(self):
        self.read_count += 1
        if self.read_count == 2:
            self.second_read.set()
        if self.read_count == 3:
            self.third_read.set()
        if self.raise_after is not None and self.read_count > self.raise_after:
            raise RuntimeError("decoder failed")
        if self.read_count > self.count:
            return False, None
        return True, np.full(self.shape, self.read_count - 1, dtype=np.uint8)

    def release(self):
        self.release_entered.set()
        if self.release_gate is not None and not self.release_gate.wait(timeout=2):
            raise TimeoutError("release gate was not opened")
        self.released = True


class InputProducerTests(unittest.TestCase):
    def producer(self, capture, *, expected=None, capacity=2, fps=25, on_opened=None):
        output = queue.Queue(maxsize=capacity)
        stop = threading.Event()
        producer = VideoProducer(Path("memory-input.avi"),
                                 dict(fps=fps, total_frames=capture.count if expected is None else expected),
                                 output, stop, on_opened=on_opened)
        mocked = patch("server.input.video.cv2.VideoCapture", return_value=capture)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.addCleanup(self.cleanup_producer, producer, capture)
        return producer, output, stop

    @staticmethod
    def cleanup_producer(producer, capture):
        if capture.release_gate is not None:
            capture.release_gate.set()
        producer.stop_event.set()
        if producer.ident is not None:
            producer.join(timeout=2)

    def collect(self, producer, output):
        producer.start()
        packets = []
        while True:
            packet = output.get(timeout=2)
            packets.append(packet)
            if isinstance(packet, InputComplete):
                break
        producer.join(timeout=2)
        self.assertFalse(producer.is_alive())
        self.assertTrue(producer.done_event.is_set())
        return packets

    def test_frames_remain_fifo_with_native_timestamps_and_no_drops(self):
        capture = FakeCapture(count=7)
        producer, output, _ = self.producer(capture, capacity=1, fps=25)
        packets = self.collect(producer, output)
        frames = packets[:-1]
        self.assertTrue(all(isinstance(item, FramePacket) for item in frames))
        self.assertEqual([item.index for item in frames], list(range(7)))
        self.assertEqual([item.timestamp for item in frames], [index / 25 for index in range(7)])
        self.assertEqual([int(item.frame[0, 0, 0]) for item in frames], list(range(7)))
        self.assertEqual(packets[-1], InputComplete(frame_count=7))
        self.assertTrue(capture.released)

    def test_missing_duplicate_and_backward_positions_bridge_from_last_valid_pts(self):
        capture = FakeCapture(count=7)
        positions = iter([1000, 1040, 1240, float("nan"), 1240, 1200, 1600])
        capture.get = lambda _: next(positions)
        producer, output, _ = self.producer(capture, fps=25)
        timestamps = [item.timestamp for item in self.collect(producer, output)[:-1]]
        np.testing.assert_allclose(timestamps, [0, .04, .24, .28, .32, .36, .60])

    def test_full_queue_applies_backpressure_and_cancellation_releases_capture(self):
        capture = FakeCapture(count=100)
        producer, output, stop = self.producer(capture, capacity=1)
        producer.start()
        self.assertTrue(capture.second_read.wait(timeout=1))
        self.assertFalse(capture.third_read.wait(timeout=0.05))
        self.assertEqual(output.qsize(), 1)
        stop.set()
        producer.join(timeout=1)
        self.assertFalse(producer.is_alive())
        self.assertTrue(capture.released)
        self.assertTrue(producer.done_event.is_set())
        self.assertEqual(output.get_nowait().index, 0)
        self.assertTrue(output.empty())

    def test_terminal_packet_and_done_event_follow_capture_release(self):
        gate = threading.Event()
        capture = FakeCapture(count=1, release_gate=gate)
        producer, output, _ = self.producer(capture)
        producer.start()
        self.assertIsInstance(output.get(timeout=1), FramePacket)
        self.assertTrue(capture.release_entered.wait(timeout=1))
        self.assertTrue(output.empty())
        self.assertFalse(producer.done_event.is_set())
        gate.set()
        self.assertEqual(output.get(timeout=1), InputComplete(1))
        producer.join(timeout=1)
        self.assertTrue(capture.released)
        self.assertTrue(producer.done_event.is_set())

    def test_cancellation_can_interrupt_terminal_publication_into_full_queue(self):
        capture = FakeCapture(count=1)
        producer, output, stop = self.producer(capture, capacity=1)
        producer.start()
        self.assertTrue(capture.release_entered.wait(timeout=1))
        self.assertTrue(capture.released)
        self.assertFalse(producer.done_event.is_set())
        stop.set()
        producer.join(timeout=1)
        self.assertTrue(producer.done_event.is_set())
        self.assertFalse(producer.is_alive())
        self.assertIsInstance(output.get_nowait(), FramePacket)

    def test_unexpected_early_eof_is_visible_after_remaining_frames(self):
        capture = FakeCapture(count=3)
        producer, output, _ = self.producer(capture, expected=100)
        packets = self.collect(producer, output)
        self.assertEqual(len(packets), 4)
        self.assertEqual(packets[-1], InputComplete(3, "video_decode_failed"))
        self.assertEqual(producer.terminal_error, "video_decode_failed")

    def test_small_container_frame_count_difference_is_tolerated(self):
        capture = FakeCapture(count=3)
        producer, output, _ = self.producer(capture, expected=5)
        self.assertEqual(self.collect(producer, output)[-1], InputComplete(3))

    def test_first_open_or_read_failure_reports_invalid_video(self):
        for opened in (False, True):
            with self.subTest(opened=opened):
                capture = FakeCapture(count=0, opened=opened)
                producer, output, _ = self.producer(capture, expected=100)
                self.assertEqual(self.collect(producer, output), [InputComplete(0, "invalid_video")])
                self.assertTrue(capture.released)

    def test_decode_exception_reports_error_and_releases_capture(self):
        capture = FakeCapture(count=3, raise_after=1)
        producer, output, _ = self.producer(capture)
        with self.assertLogs("server.input.video", level="ERROR"):
            packets = self.collect(producer, output)
        self.assertEqual(packets[-1], InputComplete(1, "video_decode_failed"))
        self.assertTrue(capture.released)

    def test_display_resize_preserves_aspect_and_input_packet_coordinates(self):
        capture = FakeCapture(count=1, shape=(800, 1600, 3))
        producer, output, _ = self.producer(capture)
        packets = self.collect(producer, output)
        self.assertEqual(packets[0].frame.shape, (640, 1280, 3))

    def test_opened_callback_reports_native_fps_and_analysis_geometry_once(self):
        opened = []
        capture = FakeCapture(count=2, shape=(800, 1600, 3))
        producer, output, _ = self.producer(capture, fps=29.97, on_opened=opened.append)
        self.collect(producer, output)
        self.assertEqual(opened, [InputOpened(29.97, 1280, 640)])

    def test_cancelled_producer_does_not_open_source(self):
        capture = FakeCapture()
        producer, output, stop = self.producer(capture)
        stop.set()
        with patch("server.input.video.open_capture") as opened:
            producer.start()
            producer.join(timeout=1)
        opened.assert_not_called()
        self.assertTrue(producer.done_event.is_set())
        self.assertTrue(output.empty())

    def test_invalid_fps_is_rejected_before_opening_source(self):
        for fps in (0, -1, float("nan"), float("inf")):
            with self.subTest(fps=fps):
                producer, output, _ = self.producer(FakeCapture(), fps=fps)
                with patch("server.input.video.open_capture") as opened, \
                        self.assertLogs("server.input.video", level="ERROR"):
                    self.assertEqual(self.collect(producer, output), [InputComplete(0, "invalid_video")])
                opened.assert_not_called()

    def test_release_failure_preserves_the_source_error(self):
        capture = FakeCapture(count=0, opened=False)

        def fail_release():
            raise RuntimeError("release failed")

        capture.release = fail_release
        output, stop = queue.Queue(maxsize=1), threading.Event()
        producer = VideoProducer(Path("memory-input.avi"), {"fps": 30}, output, stop)
        with patch("server.input.video.open_capture", return_value=capture), \
                self.assertLogs("server.input.video", level="ERROR"):
            producer.start()
            producer.join(timeout=2)
        self.assertFalse(producer.is_alive())
        self.assertTrue(producer.done_event.is_set())
        self.assertEqual(output.get_nowait(), InputComplete(0, "invalid_video"))


class VariableFrameRateTests(unittest.TestCase):
    @staticmethod
    def write_clip(path, times):
        with av.open(str(path), "w") as container:
            stream = container.add_stream("mpeg4", rate=25)
            stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
            stream.codec_context.time_base = Fraction(1, 1000)
            stream.codec_context.gop_size = 5
            for index, timestamp in enumerate(times):
                image = np.full((48, 64, 3), index * 3, dtype=np.uint8)
                frame = av.VideoFrame.from_ndarray(image, format="bgr24")
                frame.pts, frame.time_base = timestamp, Fraction(1, 1000)
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)

    def test_file_pts_drive_analysis_and_late_viewers_get_the_matching_pixels(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        times = [1000 + index * 40 + (8000 if index >= 15 else 0) for index in range(50)]
        for extension in ("mp4", "mkv"):
            with self.subTest(extension=extension):
                path = Path(directory.name) / f"vfr.{extension}"
                self.write_clip(path, times)
                source = dict(probe_video(path), id="vfr", kind="video")
                if extension == "mkv":
                    self.assertIsNone(source["total_frames"])
                    # A pre-upgrade catalog can have an FPS-derived estimate.
                    source["total_frames"] = 250
                observed, pixels = [], []

                class Analyzer:
                    def analyze(self, image, timestamp):
                        observed.append(timestamp)
                        pixels.append(image[0, 0].copy())
                        return AnalysisResult([], [], "normal", timestamp)

                run = Run(source, .5, 1, segment_seconds=300)
                run.data["queue_capacity"] = 1
                run.playback_target = path
                RunConsumer(lambda **options: Analyzer()).process(run, source, path)
                self.assertEqual(run.snapshot()["state"], "completed", run.snapshot()["error"])
                self.assertEqual(run.snapshot()["total_frames"], len(times))
                expected = [(value - times[0]) / 1000 for value in times]
                np.testing.assert_allclose(observed, expected)
                np.testing.assert_allclose([run.metadata_for(i + 1)["source_timestamp"] for i in range(len(times))],
                                           expected)
                reader = run.open_playback_reader()
                try:
                    for sequence in (12, 13, 41, 42, 9, 50):
                        np.testing.assert_array_equal(reader.read(sequence)[0, 0], pixels[sequence - 1])
                finally:
                    reader.close()


class CaptureFactoryTests(unittest.TestCase):
    def test_network_camera_uses_open_and_read_timeouts(self):
        from server.input.capture import open_capture

        with patch("server.input.capture.cv2.VideoCapture") as factory:
            open_capture("rtsp://camera.local/stream", True)
        args = factory.call_args.args
        self.assertEqual(args[0], "rtsp://camera.local/stream")
        self.assertIn(5000, args[2])
        self.assertIn(2000, args[2])


if __name__ == "__main__":
    unittest.main()
