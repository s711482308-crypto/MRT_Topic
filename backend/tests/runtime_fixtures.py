"""Isolated runtime setup for tests that inject analysis implementations."""

import shutil
from pathlib import Path

from server.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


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
