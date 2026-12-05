"""Temporary original camera input preserves order and actual capture times."""

import errno
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import av
import numpy as np
from server.input.camera_spool import CameraSpoolProducer
from server.input.camera_store import CameraInputStore
from server.services.runs.session import Run
from server.types.stream import FramePacket, InputComplete, InputSegmentComplete


class FakeCamera:
    def __init__(self, count=7, stop=None, *, opened=True, frames=None):
        self.frames = frames if frames is not None else [
            np.full((16, 24, 3), [index, index * 2, index * 3], dtype=np.uint8) for index in range(count)]
        self.stop = stop
        self.opened = opened
        self.index = 0
        self.released = False

    def isOpened(self):
        return self.opened

    def get(self, key):
        return 30

    def read(self):
        if self.index >= len(self.frames):
            return False, None
        frame = self.frames[self.index]
        self.index += 1
        if self.index == len(self.frames) and self.stop is not None:
            self.stop.set()
        return True, frame

    def release(self):
        self.released = True


class CameraSpoolTests(unittest.TestCase):
    def make(self, camera=None, *, count=7, chunk_seconds=0.1, on_opened=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name) / "assets" / "backend" / "input-cache" / "run"
        capture_stop, cancel = threading.Event(), threading.Event()
        camera = camera or FakeCamera(count, capture_stop)
        producer = CameraSpoolProducer(0, {"kind": "camera"}, directory, capture_stop, cancel,
                                       chunk_seconds=chunk_seconds, on_opened=on_opened)
        self.addCleanup(self.cleanup, producer)
        return producer, camera, directory

    @staticmethod
    def cleanup(producer):
        producer.cancel()
        if producer.ident is not None:
            producer.join(timeout=2)

    def capture(self, producer, camera, times=None):
        if times is None:
            times = [1_000_000_000 + index * 33_333_333 for index in range(len(camera.frames))]
        with patch("server.input.camera_spool.open_capture", return_value=camera), \
                patch("server.input.camera_spool.time.perf_counter_ns", side_effect=times):
            producer.start()
            producer.join(timeout=3)
        self.assertFalse(producer.is_alive())
        self.assertTrue(producer.done_event.is_set())

    def test_shared_store_path_survives_windows_resolve_prefix_changes_but_rejects_foreign_store(self):
        original, _, directory = self.make()
        store = original.store
        extended = Path("\\\\?\\" + str(store.directory))
        self.assertNotEqual(extended, store.directory)
        with patch.object(Path, "resolve", return_value=extended):
            producer = CameraSpoolProducer(0, {"kind": "camera"}, store.directory,
                                           threading.Event(), threading.Event(), store=store)
        self.assertIs(producer.directory, store.directory)
        self.assertIs(producer.store, store)
        self.assertFalse(directory.exists(), "Shared-store construction must not create camera input")
        foreign = CameraInputStore(directory.parent / "foreign")
        with self.assertRaisesRegex(ValueError, "share a directory"):
            CameraSpoolProducer(0, {"kind": "camera"}, directory,
                                threading.Event(), threading.Event(), store=foreign)

    def test_slow_reader_cannot_block_capture_or_drop_frames_and_times_are_exact(self):
        opened = []
        producer, camera, directory = self.make(on_opened=opened.append)
        self.assertFalse(directory.exists(), "Construction must not create input folders")
        times = [1_000_000_000, 1_011_000_000, 1_051_000_000, 1_103_000_000,
                 1_111_000_000, 1_222_000_000, 1_270_000_000]
        self.capture(producer, camera, times)
        self.assertTrue(camera.released)
        self.assertEqual(producer.frame_count, 7)
        self.assertEqual(len(list(directory.glob("*.mkv"))), 3,
                         "Capture must complete before any inference reader consumes paths")
        self.assertEqual(list(directory.glob("*.part")), [])
        packets = list(producer.packets())
        frames = [packet for packet in packets if isinstance(packet, FramePacket)]
        self.assertEqual([item.index for item in frames], list(range(7)))
        self.assertEqual([item.timestamp for item in frames], [(value - times[0]) / 1e9 for value in times])
        for packet, original in zip(frames, camera.frames):
            np.testing.assert_array_equal(packet.frame, original)
        self.assertEqual(packets[-1], InputComplete(7))
        self.assertEqual([packet.frame_count for packet in packets if isinstance(packet, InputSegmentComplete)], [3, 6, 7])
        self.assertEqual((opened[0].fps, opened[0].width, opened[0].height), (30, 24, 16))
        self.assertTrue(directory.exists(), "Analyzed input remains available for delayed playback")
        self.assertEqual(producer.store.stats()["analyzed_chunks"], 3)
        producer.store.release_through(7)
        self.assertFalse(directory.exists())

    def test_stop_capture_flushes_partial_chunk_and_does_not_cancel_reader(self):
        producer, camera, directory = self.make(count=2, chunk_seconds=2)
        self.capture(producer, camera)
        producer.stop_capture()
        self.assertFalse(producer.consumer_cancel_event.is_set())
        self.assertEqual(len(list(directory.glob("*.mkv"))), 1)
        packets = list(producer.packets())
        self.assertEqual(len([item for item in packets if isinstance(item, FramePacket)]), 2)
        self.assertEqual(packets[-1], InputComplete(2))

    def test_disk_reserve_stops_before_first_read(self):
        producer, camera, directory = self.make()
        with patch("server.input.camera_store.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.capture(producer, camera)
        self.assertEqual(camera.index, 0)
        self.assertTrue(camera.released)
        self.assertFalse(directory.exists())
        self.assertEqual(list(producer.packets()), [InputComplete(0, "spool_low_space")])
        self.assertTrue(producer.store.storage_status(None)["reserve_reached"])

    def test_disk_reserve_seals_pending_input_without_a_viewer_and_allows_drain(self):
        producer, camera, directory = self.make(chunk_seconds=2)
        reserve = 512 * 1024 ** 2
        with patch("server.input.camera_store.shutil.disk_usage",
                   side_effect=[SimpleNamespace(free=value) for value in (reserve + 100, reserve + 50, reserve)]):
            self.capture(producer, camera)
        self.assertEqual(camera.index, 2)
        self.assertTrue(producer.capture_stop_event.is_set())
        self.assertFalse(producer.consumer_cancel_event.is_set())
        self.assertFalse(list(directory.glob("*.part")))
        retained = sum(path.stat().st_size for path in directory.iterdir())
        self.assertGreater(retained, 0)
        run = Run({"id": "camera", "kind": "camera"}, .5, 1)
        run.camera_input = producer.store
        self.assertEqual(run.snapshot()["camera_storage"], dict(
            retained_bytes=retained, free_bytes=reserve, reserve_reached=True, backlog_seconds=.033))
        packets = list(producer.packets())
        self.assertEqual([p.index for p in packets if isinstance(p, FramePacket)], [0, 1])
        self.assertEqual(packets[-1], InputComplete(2))
        self.assertTrue(directory.exists())
        producer.store.release_through(2)
        self.assertEqual(producer.store.storage_status(.033333333)["retained_bytes"], 0)
        self.assertFalse(directory.exists())

    def test_retained_byte_count_includes_sealed_file_that_could_not_be_removed(self):
        producer, camera, directory = self.make(count=2)
        self.capture(producer, camera)
        list(producer.packets())
        video = next(directory.glob("*.mkv"))
        unlink = Path.unlink

        def keep_open_file(path, **options):
            if path == video:
                raise PermissionError("input file is open")
            return unlink(path, **options)

        with patch.object(Path, "unlink", keep_open_file), self.assertLogs("server.input.camera_store"):
            producer.store.release_through(2)
        self.assertEqual(producer.store.storage_status(None)["retained_bytes"], video.stat().st_size)

    def test_chunk_is_deleted_only_after_analysis_boundary_and_playback_release(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        files = sorted(directory.glob("*.mkv"))
        reader = producer.packets()
        for _ in range(3):
            next(reader)
        self.assertTrue(files[0].exists(), "The final yielded frame may still be in inference")
        self.assertEqual(producer.store.stats()["analyzed_chunks"], 0)
        self.assertEqual(next(reader), InputSegmentComplete(3))
        self.assertTrue(files[0].exists(), "Analysis completion alone does not release raw playback input")
        self.assertEqual(producer.store.stats()["analyzed_chunks"], 1)
        producer.store.release_through(3)
        self.assertFalse(files[0].exists())
        self.assertEqual(next(reader).index, 3)
        producer.cancel()
        reader.close()
        self.assertTrue(files[1].exists())
        self.assertTrue(files[2].exists())

    def test_closing_reader_mid_chunk_retains_unanalyzed_original_input(self):
        producer, camera, directory = self.make(count=4, chunk_seconds=2)
        self.capture(producer, camera)
        original = next(directory.glob("*.mkv"))
        timing = next(directory.glob("*.jsonl"))
        reader = producer.packets()
        self.assertEqual(next(reader).index, 0)
        reader.close()
        self.assertTrue(original.is_file())
        self.assertTrue(timing.is_file())
        with av.open(str(original), "r") as container:
            self.assertEqual(sum(1 for _ in container.decode(video=0)), 4)

    def test_cancel_unlocks_waiting_reader_and_preserves_final_capture_chunk(self):
        read_blocked, release_read, reader_finished = (threading.Event() for _ in range(3))

        class BlockingCamera(FakeCamera):
            def read(self):
                if self.index == 1:
                    read_blocked.set()
                    if not release_read.wait(timeout=3):
                        raise TimeoutError("Test did not release camera read")
                return super().read()

        producer, camera, directory = self.make(camera=BlockingCamera(count=2), chunk_seconds=2)
        received, failures = [], []

        def consume():
            try:
                received.extend(producer.packets())
            except Exception as exc:
                failures.append(exc)
            finally:
                reader_finished.set()

        reader = None
        with patch("server.input.camera_spool.open_capture", return_value=camera):
            try:
                producer.start()
                self.assertTrue(read_blocked.wait(timeout=2))
                reader = threading.Thread(target=consume)
                reader.start()
                producer.cancel()
                self.assertTrue(reader_finished.wait(timeout=1))
                self.assertEqual(received, [])
                self.assertEqual(failures, [])
            finally:
                release_read.set()
                producer.join(timeout=2)
                if reader is not None:
                    reader.join(timeout=2)
        self.assertFalse(producer.is_alive())
        self.assertTrue(camera.released)
        self.assertEqual(producer.frame_count, 2)
        self.assertEqual(len(list(directory.glob("*.mkv"))), 1)
        self.assertEqual(len(list(directory.glob("*.jsonl"))), 1)

    def test_unavailable_camera_has_no_empty_cache_directory(self):
        producer, camera, directory = self.make(camera=FakeCamera(opened=False))
        self.capture(producer, camera)
        self.assertEqual(list(producer.packets()), [InputComplete(0, "camera_unavailable")])
        self.assertTrue(camera.released)
        self.assertFalse(directory.exists())

    def test_read_failure_drains_all_captured_input_before_error(self):
        producer, camera, _ = self.make(camera=FakeCamera(count=4), chunk_seconds=0.1)
        self.capture(producer, camera)
        packets = list(producer.packets())
        self.assertEqual([item.index for item in packets if isinstance(item, FramePacket)], [0, 1, 2, 3])
        self.assertEqual(packets[-1], InputComplete(4, "camera_read_failed"))
        self.assertTrue(camera.released)

    def test_disk_full_and_write_failures_are_distinct_and_keep_partial_input(self):
        for error, expected in ((errno.ENOSPC, "spool_disk_full"), (errno.EIO, "spool_write_failed")):
            with self.subTest(error=error):
                producer, camera, directory = self.make(count=1)
                with patch("server.input.camera_spool._ChunkWriter.write", side_effect=OSError(error, "write failure")), \
                        self.assertLogs("server.input.camera_spool", level="ERROR"):
                    self.capture(producer, camera)
                self.assertEqual(list(producer.packets()), [InputComplete(1, expected)])
                self.assertTrue(camera.released)
                self.assertTrue(list(directory.glob("*.part")))

    def test_invalid_time_index_stops_reader_and_preserves_original_chunks(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        timing = sorted(directory.glob("*.jsonl"))[0]
        rows = timing.read_text(encoding="utf-8").splitlines()
        timing.write_text("\n".join(rows[:-1]) + "\n", encoding="utf-8")
        with self.assertLogs("server.input.camera_spool", level="ERROR"):
            packets = list(producer.packets())
        self.assertEqual(packets, [InputComplete(7, "spool_read_failed")])
        self.assertTrue(producer.consumer_cancel_event.is_set())
        self.assertEqual(len(list(directory.glob("*.mkv"))), 3)

    def test_recording_keeps_native_pixels_and_reader_fits_analysis_frame_once(self):
        opened = []
        original = np.full((800, 1600, 3), 70, dtype=np.uint8)
        producer, camera, directory = self.make(count=1, on_opened=opened.append)
        camera.frames = [original]
        self.capture(producer, camera)
        with av.open(str(next(directory.glob("*.mkv"))), "r") as container:
            native = next(container.decode(video=0))
            self.assertEqual((native.width, native.height), (1600, 800))
        header = json.loads(next(directory.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((header["width"], header["height"]), (1600, 800))
        frames = list(producer.packets())
        self.assertEqual(frames[0].frame.shape, (640, 1280, 3))
        self.assertEqual((opened[0].width, opened[0].height), (1280, 640))

    def test_playback_reader_reuses_each_chunk_decoder_and_original_pixels(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        with patch("server.input.camera_reader.av.open", wraps=av.open) as opened:
            list(producer.packets())
        self.assertEqual(opened.call_count, 3, "Analysis opens once per input chunk, not once per frame")
        reader = producer.store.reader()
        try:
            with patch("server.input.camera_reader.av.open", wraps=av.open) as opened:
                for sequence, original in enumerate(camera.frames, start=1):
                    np.testing.assert_array_equal(reader.read(sequence), original)
            self.assertEqual(opened.call_count, 3, "Playback shares the same sequential decoder implementation")
            self.assertEqual(producer.store.stats()["read_leases"], 0)
            self.assertTrue(directory.exists())
        finally:
            reader.close()
        producer.store.release_through(7)
        self.assertFalse(directory.exists())

    def test_two_open_readers_prevent_deletion_until_last_lease_closes(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        list(producer.packets())
        first = sorted(directory.glob("*.mkv"))[0]
        slow, fast = producer.store.reader(), producer.store.reader()
        try:
            slow.read(1)
            fast.read(1)
            self.assertEqual(producer.store.stats()["read_leases"], 2)
            producer.store.release_through(3)
            self.assertTrue(first.exists())
            fast.close()
            self.assertTrue(first.exists())
            slow.close()
            self.assertFalse(first.exists())
            self.assertEqual(producer.store.stats()["read_leases"], 0)
            self.assertEqual(producer.store.stats()["chunks"], 2)
        finally:
            slow.close()
            fast.close()

    def test_leased_old_chunk_does_not_block_retiring_later_chunks_and_gap_lookup_is_empty(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        list(producer.packets())
        first, second, last = sorted(directory.glob("*.mkv"))
        old, current = producer.store.reader(), producer.store.reader()
        try:
            old.read(1)
            producer.store.release_through(6)
            self.assertTrue(first.exists(), "This old input is still being decoded")
            self.assertFalse(second.exists(), "The old lease must not pin a later fully played chunk")
            self.assertTrue(last.exists())
            self.assertIsNone(current.read(4), "Bisect lookup must not return a frame across a retired gap")
            np.testing.assert_array_equal(current.read(7), camera.frames[6])
            old.close()
            self.assertFalse(first.exists())
            self.assertIsNone(current.read(1))
            producer.store.release_through(7)
            self.assertFalse(directory.exists())
        finally:
            old.close()
            current.close()

    def test_released_watermark_does_not_delete_a_still_unanalyzed_chunk(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        first = sorted(directory.glob("*.mkv"))[0]
        producer.store.release_through(3)
        self.assertTrue(first.exists())
        reader = producer.packets()
        try:
            for _ in range(3):
                next(reader)
            self.assertTrue(first.exists())
            self.assertEqual(next(reader), InputSegmentComplete(3))
            self.assertFalse(first.exists())
        finally:
            reader.close()

    def test_store_reader_seeks_within_chunk_and_preserves_unplayed_input(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        reader = producer.store.reader()
        try:
            np.testing.assert_array_equal(reader.read(5), camera.frames[4])
            np.testing.assert_array_equal(reader.read(4), camera.frames[3])
            packet = reader.packet(6)
            self.assertEqual(packet.index, 5)
            np.testing.assert_array_equal(packet.frame, camera.frames[5])
            self.assertIsNone(reader.read(8), "Capture has no such completed frame yet")
        finally:
            reader.close()
        self.assertEqual(producer.store.stats()["read_leases"], 0)
        self.assertEqual(len(list(directory.glob("*.mkv"))), 3)

    def test_store_construction_and_missing_frame_read_do_not_create_resources(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "input-cache" / "run"
            store = CameraInputStore(directory)
            reader = store.reader()
            self.assertFalse(directory.exists())
            with patch("server.input.camera_reader.av.open") as opened:
                self.assertIsNone(reader.read(1))
                opened.assert_not_called()
            reader.close()
            reader.close()
            self.assertFalse(directory.exists())
            with self.assertRaisesRegex(RuntimeError, "closed"):
                reader.read(1)

    def test_geometry_changes_publish_explicit_input_boundaries(self):
        producer, camera, _ = self.make(count=2, chunk_seconds=2)
        camera.frames = [np.zeros((16, 24, 3), dtype=np.uint8), np.full((20, 30, 3), 70, dtype=np.uint8)]
        self.capture(producer, camera)
        packets = list(producer.packets())
        self.assertEqual([item.frame_count for item in packets if isinstance(item, InputSegmentComplete)], [1, 2])
        self.assertEqual([item.frame.shape for item in packets if isinstance(item, FramePacket)], [(16, 24, 3), (20, 30, 3)])

    def test_store_does_not_remove_directory_while_capture_may_be_opening_a_chunk(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "input-cache" / "run"
            store = CameraInputStore(directory)
            directory.mkdir(parents=True)
            store.release_through(0)
            self.assertTrue(directory.exists(), "The live writer may create its partial files next")
            store.finish_capture()
            self.assertFalse(directory.exists())

    def test_failed_decoder_open_releases_lease_and_preserves_original_input(self):
        producer, camera, directory = self.make()
        self.capture(producer, camera)
        reader = producer.store.reader()
        try:
            with patch("server.input.camera_reader.av.open", side_effect=OSError("decoder unavailable")):
                with self.assertRaisesRegex(OSError, "decoder unavailable"):
                    reader.read(1)
            self.assertEqual(producer.store.stats()["read_leases"], 0)
            self.assertEqual(len(list(directory.glob("*.mkv"))), 3)
        finally:
            reader.close()
