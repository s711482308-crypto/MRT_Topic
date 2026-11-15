"""Project application: configure and call the reusable MRT server library."""

from pathlib import Path

from server.app import create_app
from server.core.config import Settings


def build_app(root: Path | None = None):
    project_root = Path(root) if root is not None else Path(__file__).resolve().parents[3]
    return create_app(Settings(root=project_root))
