"""Temporary directory links used to verify package resource boundaries."""

import os
import subprocess
from contextlib import contextmanager
from unittest import SkipTest


@contextmanager
def directory_link(link, target):
    """Create a symlink or Windows junction and remove only that link on exit."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise SkipTest("Directory symlinks are unavailable")
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, text=True)
        if result.returncode:
            raise SkipTest("Directory symlinks and junctions are unavailable")
    try:
        yield
    finally:
        # Never recurse into the target, including for Windows junctions.
        if link.is_symlink():
            link.unlink()
        else:
            link.rmdir()
