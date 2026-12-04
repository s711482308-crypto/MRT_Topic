"""Check one camera frame in a bounded process without retaining image data."""

import json
import os
import subprocess
import sys
import threading

from ..core.errors import ServiceError

PROBE_TIMEOUT_SECONDS = 8
CAMERA_ERRORS = frozenset({"camera_unavailable", "camera_read_failed"})


def open_capture(target, live):
    # The child installs its watchdog before importing native capture libraries.
    from .capture import open_capture as capture

    return capture(target, live=live)


def read_camera_frame(target: int | str) -> None:
    """Own the capture until one frame is readable, including failure paths."""
    capture = None
    try:
        try:
            capture = open_capture(target, live=True)
            opened = capture.isOpened()
        except Exception as exc:
            raise ServiceError("camera_unavailable", 422) from exc
        if not opened:
            raise ServiceError("camera_unavailable", 422)
        try:
            ok, frame = capture.read()
        except Exception as exc:
            raise ServiceError("camera_read_failed", 422) from exc
        if not ok or frame is None or not frame.size:
            raise ServiceError("camera_read_failed", 422)
    finally:
        if capture is not None:
            preserving_error = sys.exc_info()[0] is not None
            try:
                capture.release()
            except Exception as exc:
                if not preserving_error:
                    raise ServiceError("camera_unavailable", 422) from exc


def probe_camera(target: int | str) -> None:
    """A process deadline also bounds local camera drivers ignoring read timeouts."""
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", "server.input.camera_probe"],
            input=json.dumps({"target": target}), capture_output=True, text=True,
            timeout=PROBE_TIMEOUT_SECONDS, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        payload = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise ServiceError("camera_unavailable", 422) from None
    if not isinstance(payload, dict):
        raise ServiceError("camera_unavailable", 422)
    if payload.get("ok") is True:
        return
    code = payload.get("error")
    raise ServiceError(code if isinstance(code, str) and code in CAMERA_ERRORS else "camera_unavailable", 422)


def _terminate_stalled_probe():
    # A forced server stop must not leave its camera probe holding a device.
    os._exit(1)


def main():
    watchdog = threading.Timer(PROBE_TIMEOUT_SECONDS, _terminate_stalled_probe)
    watchdog.daemon = True
    watchdog.start()
    try:
        try:
            payload = json.load(sys.stdin)
            read_camera_frame(payload["target"])
        except ServiceError as exc:
            result = {"error": exc.code}
        except (KeyError, TypeError, ValueError):
            result = {"error": "camera_unavailable"}
        else:
            result = {"ok": True}
        print(json.dumps(result))
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    main()
