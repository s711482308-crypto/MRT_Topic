"""Isolated project settings, model stand-ins and video inputs for tests."""

import shutil
from pathlib import Path

import cv2
import numpy as np
from server.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def write_test_video(path: Path, colors=(0,) * 6) -> Path:
    """Write one 64×48 MJPEG frame per BGR color or gray level at 30 FPS."""
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (64, 48))
    try:
        if not writer.isOpened():
            raise RuntimeError("OpenCV could not create the test video")
        for color in colors:
            writer.write(np.full((48, 64, 3), color, dtype=np.uint8))
    finally:
        writer.release()
    return path


def runtime_settings(root: Path, **options) -> Settings:
    shutil.copytree(PROJECT_ROOT / "nodes", root / "nodes",
                    ignore=shutil.ignore_patterns("__pycache__", "resources"))
    manifest = root / "assets" / "backend" / "pipeline.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes((PROJECT_ROOT / "assets" / "backend" / "pipeline.json").read_bytes())
    return Settings(root=root, **options)


def ensure_fixture_assets(app):
    """Satisfy admission checks without loading any injected model resources."""
    for resource in app.state.service.components.required_assets():
        if not resource.exists():
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_text("fixture resource; injected analyzer never loads it", encoding="utf-8")
