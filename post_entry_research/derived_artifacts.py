"""Durable deterministic Stage-5 derived artifact helpers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Mapping

from .artifacts import _JsonlIdentityStore
from .durability import fsync_parent_directory

DERIVED_PATH_FILENAME = "post_entry_derived_path.jsonl"
DERIVED_SUMMARY_FILENAME = "post_entry_derived_summary.json"


class PostEntryDerivedArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="pathSnapshotId", validator=validator)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json_atomic(path: str | Path, payload: Mapping) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ) + "\n").encode("utf-8")
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        fsync_parent_directory(target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
