"""Thread-safe run state and bounded, fully analyzed playback segments."""

import threading
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from ...core.config import DEFAULT_PLAYBACK, PLAYBACK_PACING_MODES
from ...input.video import FileFrameReader
from ...types.runs import TERMINAL_STATES
from ...types.stream import FramePacket, InputOpened
from .throughput import AnalysisThroughput
from .timeline import AnalysisTimeline


class Run:
    def __init__(self, source: dict, confidence: float, frame_stride: int, *,
                 segment_seconds: float = DEFAULT_PLAYBACK.segment_seconds,
                 ready_segments: int = DEFAULT_PLAYBACK.ready_segments,
                 prebuffer_segments: int = DEFAULT_PLAYBACK.prebuffer_segments,
                 pacing: str = DEFAULT_PLAYBACK.pacing,
                 metadata_limit_bytes: int = DEFAULT_PLAYBACK.metadata_limit_bytes,
                 tracking_group_id: str | None = None):
        if type(prebuffer_segments) is not int or not 1 <= prebuffer_segments <= ready_segments:
            raise ValueError("Playback prebuffer must fit within ready segment capacity")
        if not isinstance(pacing, str) or pacing not in PLAYBACK_PACING_MODES:
            raise ValueError("Playback pacing must be native or adaptive")
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.capture_stop_event = threading.Event()
        self.playback_cancel_event = threading.Event()
        self.thread = None
        self.model_metrics = {}
        self.input_queue = None
        self.events = deque(maxlen=100)
        self.playback_target = None
        self.camera_input = None
        self.segment_seconds = segment_seconds
        self._playback_started = False
        self._prebuffer_segments = prebuffer_segments
        self._throughput = AnalysisThroughput()
        camera = source.get("kind") == "camera"
        self.timeline = AnalysisTimeline(
            None if camera else max(1, round((source.get("fps") or 30) * segment_seconds)), ready_segments,
            metadata_limit_bytes, lock=self.lock, cancel_event=self.stop_event)
        self.data = dict(
            id=uuid4().hex, source_id=source["id"], state="starting",
            tracking_group_id=tracking_group_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            confidence=confidence, frame_stride=frame_stride,
            processed_frames=0, total_frames=source.get("total_frames"),
            playback_ready=False, analysis_timestamp=None, analysis_size=None,
            playback_pacing=pacing, playback_rate=1.0,
            input=dict(kind=source.get("kind", "video"), fps=source.get("fps"),
                       width=source.get("width"), height=source.get("height")),
            video_seconds=0.0, processing_fps=0.0, alert_level=None,
            persons=[], objects=[], action=None, error=None,
        )

    def _sync_playback(self):
        self._playback_started = self._playback_started or self.playback_buffer_ready()
        exhausted = not self.timeline.ready and (
            self.timeline.finished or self.data["state"] in TERMINAL_STATES)
        self.data["playback_ready"] = (
            self._playback_started and not exhausted and not self.playback_cancel_event.is_set())

    def playback_buffer_ready(self, sequence: int | None = None) -> bool:
        with self.lock:
            return self.timeline.buffer_ready(
                sequence, minimum_segments=(1 if self.data["playback_pacing"] == "adaptive"
                                            else self._prebuffer_segments),
                allow_tail=self.data["state"] in TERMINAL_STATES)

    def record_analysis_work(self, timestamp: float, active_seconds: float):
        with self.lock:
            if self.data["playback_pacing"] == "adaptive":
                self.data["playback_rate"] = self._throughput.observe(timestamp, active_seconds)

    def snapshot(self) -> dict:
        with self.lock:
            self._sync_playback()
            snapshot = dict(deepcopy(self.data), events=deepcopy(list(self.events)),
                            playback_cancelled=self.playback_cancel_event.is_set(),
                            model_metrics=deepcopy(self.model_metrics),
                            queue_depth=self.input_queue.qsize() if self.input_queue is not None else 0)
            if self.camera_input is not None:
                snapshot["camera_storage"] = self.camera_input.storage_status(self.data["analysis_timestamp"])
            return snapshot

    def input_opened(self, metadata: InputOpened):
        with self.lock:
            self.data["input"].update(fps=metadata.fps, width=metadata.width, height=metadata.height)

    def publish_analysis(self, packet: FramePacket, result) -> dict:
        metadata = dict(
            run_id=self.data["id"], sequence=packet.index + 1,
            source_id=self.data["source_id"], tracking_group_id=self.data["tracking_group_id"],
            source_timestamp=packet.timestamp, width=packet.frame.shape[1], height=packet.frame.shape[0],
            persons=deepcopy(result.persons), objects=deepcopy(result.objects),
            alert_level=result.alert_level, action=deepcopy(result.action), analysis_timestamp=result.timestamp)
        with self.lock:
            self.timeline.append(metadata)
            self._sync_playback()
        return metadata

    def metadata_for(self, sequence: int) -> dict | None:
        return self.timeline.get(sequence)

    def finish_segment(self, total_frames: int):
        self.timeline.finish_segment(total_frames)
        with self.lock:
            self._sync_playback()

    def finish_analysis(self, total_frames: int):
        self.timeline.finish(total_frames)
        with self.lock:
            self._sync_playback()

    def timeline_complete(self, total_frames: int) -> bool:
        return self.timeline.finished and self.timeline.last_sequence == total_frames

    def playback_start_sequence(self) -> int:
        return self.timeline.peek_start()

    def register_playback(self, reader_id) -> int:
        return self.timeline.register(reader_id)

    def advance_playback(self, reader_id, sequence: int):
        self.timeline.advance(reader_id, sequence)
        self._release_played_input()

    def unregister_playback(self, reader_id):
        self.timeline.unregister(reader_id)
        self._release_played_input()

    def _release_played_input(self):
        if self.camera_input is not None:
            self.camera_input.release_through(self.timeline.released_sequence)
        with self.lock:
            self._sync_playback()

    def open_playback_reader(self):
        return self.camera_input.reader() if self.camera_input is not None else FileFrameReader(self.playback_target)
