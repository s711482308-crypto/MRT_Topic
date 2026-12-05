"""Run every accepted frame through the configured pipeline before presentation."""

import logging
import time
from copy import deepcopy
from pathlib import Path
from queue import Empty, Queue

from ...core.errors import RunError
from ...input.camera_spool import CameraSpoolProducer
from ...input.video import VideoProducer
from ...types.stream import InputComplete, InputSegmentComplete
from .session import Run

logger = logging.getLogger(__name__)


def file_packets(producer, packets, stop_event):
    while not stop_event.is_set():
        try:
            packet = packets.get(timeout=0.1)
        except Empty:
            if stop_event.is_set():
                break
            if producer.done_event.is_set() and packets.empty():
                raise RunError("video_decode_failed", 422)
            continue
        try:
            yield packet
        finally:
            packets.task_done()


class RunConsumer:
    def __init__(self, create_analyzer, on_finished=None):
        self.create_analyzer = create_analyzer
        self.on_finished = on_finished

    def process(self, run: Run, source: dict, path: Path | str | int):
        producer = analyzer = stream = None
        camera = source.get("kind") == "camera"
        packets = None if camera else Queue(maxsize=run.data["queue_capacity"])
        index, processed = 0, 0
        terminal_error = None
        eof_complete = False
        try:
            with run.lock:
                run.input_queue = packets
            analyzer = self.create_analyzer(confidence=run.data["confidence"], frame_stride=run.data["frame_stride"])
            prepare = getattr(analyzer, "prepare", None)
            if prepare:
                prepare()
            if run.stop_event.is_set() or run.capture_stop_event.is_set():
                return
            if camera:
                producer = CameraSpoolProducer(
                    path, source, run.camera_input.directory, run.capture_stop_event, run.stop_event,
                    store=run.camera_input, chunk_seconds=run.segment_seconds,
                    on_opened=run.input_opened)
                stream = producer.packets()
            else:
                producer = VideoProducer(path, source, packets, run.stop_event, on_opened=run.input_opened)
                stream = file_packets(producer, packets, run.stop_event)
            producer.start()
            with run.lock:
                if not run.capture_stop_event.is_set() and not run.stop_event.is_set():
                    run.data["state"] = "running"
            started = time.perf_counter()
            input_started = time.perf_counter()
            for packet in stream:
                input_seconds = time.perf_counter() - input_started
                if run.stop_event.is_set():
                    break
                if isinstance(packet, InputComplete):
                    index = packet.frame_count
                    if camera or not packet.error_code:
                        with run.lock:
                            run.data["total_frames"] = index
                    if packet.error_code:
                        raise RunError(packet.error_code, 422)
                    eof_complete = True
                    break
                if isinstance(packet, InputSegmentComplete):
                    run.finish_segment(packet.frame_count)
                    input_started = time.perf_counter()
                    continue
                index = packet.index + 1
                if camera and run.data["tracking_group_id"] and packet.capture_timestamp is None:
                    raise RunError("capture_timestamp_missing", 422)
                analyze_packet = getattr(analyzer, "analyze_packet", None)
                analysis_started = time.perf_counter()
                result = (analyze_packet(packet, source["id"], run.data["tracking_group_id"])
                          if analyze_packet else analyzer.analyze(packet.frame, packet.timestamp))
                run.record_analysis_work(packet.timestamp, input_seconds + time.perf_counter() - analysis_started)
                processed += 1
                self._publish_result(run, packet, result, analyzer, processed, started)
                input_started = time.perf_counter()
            if not run.stop_event.is_set() and processed == 0:
                raise RunError("invalid_video", 422)
            if eof_complete and not run.stop_event.is_set():
                run.finish_analysis(index)
        except Exception as exc:
            cancelled = isinstance(exc, RunError) and exc.code == "analysis_cancelled" and run.stop_event.is_set()
            if not cancelled:
                logger.exception("Analysis run failed")
                code = exc.code if isinstance(exc, RunError) else "inference_failed"
                terminal_error = dict(code=code, detail=code)
        finally:
            requested_stop = run.stop_event.is_set() or run.capture_stop_event.is_set()
            run.capture_stop_event.set()
            run.stop_event.set()
            if producer is not None:
                try:
                    if camera:
                        producer.cancel()
                    if producer.ident is not None:
                        producer.join()
                except Exception:
                    logger.exception("Input capture failed to close")
                    terminal_error = terminal_error or dict(code="inference_failed", detail="inference_failed")
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    logger.exception("Input reader failed to close")
                    code = "spool_read_failed" if camera else "video_decode_failed"
                    terminal_error = terminal_error or dict(code=code, detail=code)
            while packets is not None:
                try:
                    packets.get_nowait()
                    packets.task_done()
                except Empty:
                    break
            final_action = None
            if analyzer is not None:
                try:
                    close = getattr(analyzer, "close", None)
                    if close:
                        close()
                    status = getattr(analyzer, "action_status", None)
                    if status:
                        final_action = status()
                except Exception:
                    logger.exception("Analysis resources failed to close")
                    if terminal_error is None:
                        terminal_error = dict(code="inference_failed", detail="inference_failed")
            if self.on_finished is not None:
                try:
                    self.on_finished(run)
                except Exception:
                    logger.exception("Group workflow resources failed to close")
                    terminal_error = terminal_error or dict(code="inference_failed", detail="inference_failed")
            self._finish_run(run, source, index, camera, requested_stop, terminal_error, final_action)

    @staticmethod
    def _publish_result(run, packet, result, analyzer, processed, started):
        """Publish exact-frame data and its current run view under the same lock."""
        with run.lock:
            metadata = run.publish_analysis(packet, result)
            run.events.extend(deepcopy(result.events))
            metrics = getattr(analyzer, "metrics", lambda: {})()
            run.model_metrics = deepcopy(metrics) if isinstance(metrics, dict) else {}
            run.data.update(
                analysis_timestamp=result.timestamp,
                analysis_size=dict(width=packet.frame.shape[1], height=packet.frame.shape[0]),
                processed_frames=processed,
                video_seconds=round(packet.timestamp, 3),
                processing_fps=round(processed / max(time.perf_counter() - started, 0.001), 2),
                alert_level=result.alert_level, persons=metadata["persons"], objects=metadata["objects"],
                action=metadata["action"])

    @staticmethod
    def _finish_run(run, source, index, camera, requested_stop, terminal_error, final_action):
        """Publish terminal state only after input, analyzer and group cleanup."""
        with run.lock:
            run.input_queue = None
            if final_action is not None:
                run.data["action"] = deepcopy(final_action)
            if terminal_error is not None:
                run.data.update(state="failed", error=terminal_error)
            else:
                stopped = requested_stop or run.data["state"] == "stopping"
                run.data["state"] = "stopped" if stopped else "completed"
                if run.data["state"] == "completed":
                    if not run.timeline_complete(index):
                        run.data.update(state="failed", error=dict(code="incomplete_analysis", detail="incomplete_analysis"))
                    else:
                        run.data["total_frames"] = index
                        if not camera and source.get("duration_seconds") is not None:
                            run.data["video_seconds"] = max(run.data["video_seconds"], source["duration_seconds"])
                        run._sync_playback()
