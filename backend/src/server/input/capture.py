"""Open file, local-camera and network-camera captures."""

import os
from pathlib import Path

import cv2


def open_capture(target: Path | str | int, live: bool):
    if isinstance(target, int):
        return cv2.VideoCapture(target, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
    if live:
        # FFmpeg accepts these timeouts only when opening the capture.
        return cv2.VideoCapture(str(target), cv2.CAP_FFMPEG, [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2000,
        ])
    return cv2.VideoCapture(str(target))
