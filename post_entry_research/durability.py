"""Small cross-platform durability helpers for atomic artifact replacement."""
from __future__ import annotations

import os
from pathlib import Path


def fsync_parent_directory(path: str | Path) -> None:
    parent = Path(path).parent
    try:
        directory_fd = os.open(str(parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        # Directory fsync is not supported by every platform/filesystem.
        pass
