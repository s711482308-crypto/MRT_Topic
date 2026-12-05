"""Video metadata and bounded display frames; no HTTP or worker state."""

import math
from pathlib import Path

import av
import cv2

from ..core.errors import ServiceError


def file_timing(path: Path) -> tuple[int | None, float | None]:
    """Read declared stream timing without estimating a frame count from FPS."""
    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError("Missing video stream")
        stream = container.streams.video[0]
        duration = None
        if stream.duration is not None:
            duration = float(stream.duration * stream.time_base)
        elif len(container.streams) == 1 and container.duration is not None:
            duration = container.duration / av.time_base
        return stream.frames or None, duration


def probe_video(path: Path) -> dict:
    capture = cv2.VideoCapture(str(path))
    try:
        ok, frame = capture.read()
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        if not ok or frame is None or not math.isfinite(fps) or fps <= 0:
            raise ValueError("Unreadable video input")
        count, duration = file_timing(path)
        return dict(fps=round(fps, 4), total_frames=count,
                    duration_seconds=round(duration, 3) if duration is not None else None,
                    width=int(frame.shape[1]), height=int(frame.shape[0]))
    except (OSError, ValueError, av.FFmpegError) as exc:
        raise ServiceError("invalid_video", 422) from exc
    finally:
        capture.release()


def fit_frame(frame, max_width: int = 1280):
    """Preserve aspect ratio and coordinates used by every downstream detector."""
    if frame.shape[1] <= max_width:
        return frame
    ratio = max_width / frame.shape[1]
    return cv2.resize(frame, (max_width, max(1, int(frame.shape[0] * ratio))))
