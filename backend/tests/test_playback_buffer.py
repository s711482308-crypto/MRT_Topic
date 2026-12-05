"""Playback watermarks absorb inference jitter without exposing partial analysis."""

import json
import tempfile
import unittest
from pathlib import Path

from server.core.config import Settings
from server.services.runs.manager import RunManager
from server.services.runs.session import Run


def metadata(sequence):
    return dict(sequence=sequence, source_timestamp=sequence - 1,
                width=64, height=48, persons=[], objects=[])


class PlaybackBufferTests(unittest.TestCase):
    def make(self, **options):
        run = Run(dict(id="source", kind="video", fps=1, total_frames=12, width=64, height=48),
                  0.35, 1, segment_seconds=2, **options)
        run.data["state"] = "running"
        return run

    @staticmethod
    def append(run, first, last):
        for sequence in range(first, last + 1):
            run.timeline.append(metadata(sequence))

    def test_initial_playback_waits_for_two_complete_segments(self):
        run = self.make()
        self.append(run, 1, 2)
        self.assertIsNotNone(run.metadata_for(1))
        self.assertFalse(run.playback_buffer_ready(1))
        self.assertFalse(run.snapshot()["playback_ready"])
        run.timeline.append(metadata(3))
        self.assertFalse(run.playback_buffer_ready(1))
        self.assertFalse(run.playback_buffer_ready(3), "Pending metadata is not playable")
        run.timeline.append(metadata(4))
        self.assertTrue(run.playback_buffer_ready(1))
        self.assertTrue(run.snapshot()["playback_ready"])
        self.assertFalse(run.playback_buffer_ready(5))
        self.assertEqual(run.timeline.stats()["ready_segments"], 2)

    def test_starvation_keeps_connection_but_resume_waits_for_high_water(self):
        run = self.make()
        self.append(run, 1, 4)
        self.assertTrue(run.snapshot()["playback_ready"])
        run.register_playback("viewer")
        run.advance_playback("viewer", 4)
        self.assertTrue(run.snapshot()["playback_ready"], "Temporary starvation must keep the existing peer alive")
        self.assertFalse(run.playback_buffer_ready(5))
        self.append(run, 5, 6)
        self.assertIsNotNone(run.metadata_for(5))
        self.assertFalse(run.playback_buffer_ready(5))
        self.append(run, 7, 8)
        self.assertTrue(run.playback_buffer_ready(5))
        self.assertEqual(run.timeline.stats()["ready_segments"], 2)
        self.assertFalse(run.playback_buffer_ready(1), "Released analysis cannot be reused")

    def test_short_file_eof_flushes_without_waiting_for_a_second_segment(self):
        run = self.make()
        run.timeline.append(metadata(1))
        self.assertFalse(run.snapshot()["playback_ready"])
        run.finish_analysis(1)
        self.assertTrue(run.playback_buffer_ready(1))
        self.assertTrue(run.snapshot()["playback_ready"])
        run.register_playback("viewer")
        run.advance_playback("viewer", 1)
        self.assertFalse(run.playback_buffer_ready())
        self.assertFalse(run.snapshot()["playback_ready"])

    def test_terminal_runs_play_existing_complete_tail_but_not_pending_frames(self):
        for state in ("completed", "stopped", "failed"):
            with self.subTest(state=state):
                run = self.make()
                self.append(run, 1, 3)
                self.assertFalse(run.playback_buffer_ready(1))
                run.data["state"] = state
                self.assertTrue(run.playback_buffer_ready(1))
                self.assertTrue(run.snapshot()["playback_ready"])
                self.assertFalse(run.playback_buffer_ready(3))

    def test_slow_reader_capacity_counts_toward_fast_reader_resume(self):
        run = self.make()
        self.append(run, 1, 4)
        run.register_playback("fast")
        run.register_playback("slow")
        run.advance_playback("fast", 4)
        run.advance_playback("slow", 2)
        self.assertEqual(run.timeline.stats()["ready_segments"], 1)
        self.assertFalse(run.playback_buffer_ready(5))
        self.append(run, 5, 6)
        self.assertIsNotNone(run.metadata_for(3), "The slower viewer still owns this old segment")
        self.assertIsNotNone(run.metadata_for(5))
        self.assertTrue(run.playback_buffer_ready(5),
                        "Demanding two segments ahead of fast would deadlock at the two-segment capacity")
        self.assertFalse(run.playback_buffer_ready(7))

    def test_one_segment_configuration_is_supported_explicitly(self):
        run = self.make(ready_segments=1, prebuffer_segments=1)
        self.append(run, 1, 2)
        self.assertTrue(run.playback_buffer_ready(1))
        self.assertTrue(run.snapshot()["playback_ready"])
        for invalid in (0, True, 3):
            with self.subTest(prebuffer=invalid), self.assertRaisesRegex(ValueError, "prebuffer"):
                self.make(prebuffer_segments=invalid)


class PlaybackConfigTests(unittest.TestCase):
    def test_prebuffer_is_positive_and_fits_capacity(self):
        manifest = json.loads((Path(__file__).resolve().parents[2] / "assets/backend/pipeline.json").read_text(
            encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "assets/backend/pipeline.json"
            path.parent.mkdir(parents=True)
            for value in (0, True, "2", 3):
                with self.subTest(prebuffer=value):
                    manifest["playback"].update(ready_segments=2, prebuffer_segments=value)
                    path.write_text(json.dumps(manifest), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "prebuffer_segments"):
                        Settings(root=root)
            manifest["playback"].update(ready_segments=1, prebuffer_segments=1)
            path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(Settings(root=root).pipeline["playback"]["prebuffer_segments"], 1)

    def test_effective_settings_are_applied_to_runs_and_follow_the_configuration_snapshot(self):
        root = Path(__file__).resolve().parents[2]
        settings = Settings(root=root)
        manifest = dict(settings.pipeline)
        manifest.pop("playback", None)
        settings = settings.with_pipeline(manifest)
        source = dict(id="source", kind="video", fps=10)
        direct = Run(source, .35, 1)
        manager = RunManager(settings, components=object())
        defaults = manager._create_run(source, root / "input.avi", .35, 1)
        self.assertEqual(defaults.segment_seconds, direct.segment_seconds)
        self.assertEqual(defaults.timeline.max_ready_segments, direct.timeline.max_ready_segments)
        self.assertEqual(defaults.timeline.metadata_limit_bytes, direct.timeline.metadata_limit_bytes)
        self.assertEqual(defaults.snapshot()["playback_pacing"], direct.snapshot()["playback_pacing"])

        changed = dict(manifest, playback=dict(segment_seconds=.5, ready_segments=1, prebuffer_segments=1,
                                               metadata_limit_mb=7, pacing="adaptive"))
        candidate = settings.with_pipeline(changed)
        manager.replace_configuration(candidate, object())
        configured = manager._create_run(source, root / "input.avi", .35, 1)
        self.assertEqual(configured.segment_seconds, .5)
        self.assertEqual(configured.timeline.segment_frames, 5)
        self.assertEqual(configured.timeline.max_ready_segments, 1)
        self.assertEqual(configured.timeline.metadata_limit_bytes, 7 * 1024 * 1024)
        self.assertEqual(configured.snapshot()["playback_pacing"], "adaptive")
        self.assertEqual(settings.playback.segment_seconds, direct.segment_seconds)
