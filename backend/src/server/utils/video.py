"""Video metadata and bounded display frames; no HTTP or worker state."""

import math
from pathlib import Path

import cv2

from ..core.errors import ServiceError


def probe_video(path: Path) -> dict:
    capture = cv2.VideoCapture(str(path))
    try:
        ok, frame = capture.read()
        if not ok or frame is None:
            raise ServiceError("invalid_video", 422)
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        count = float(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if not math.isfinite(fps) or fps <= 0 or not math.isfinite(count) or count < 1:
            raise ServiceError("invalid_video", 422)
        return dict(fps=round(fps, 4), total_frames=int(count),
                    duration_seconds=round(count / fps, 3),
                    width=int(frame.shape[1]), height=int(frame.shape[0]))
    finally:
        capture.release()


def fit_frame(frame, max_width: int = 1280):
    """Preserve aspect ratio and coordinates used by every downstream detector."""
    if frame.shape[1] <= max_width:
        return frame
    ratio = max_width / frame.shape[1]
    return cv2.resize(frame, (max_width, max(1, int(frame.shape[0] * ratio))))
