"""Durable Stage-6 future-label artifact helpers."""
from __future__ import annotations

from pathlib import Path

from .artifacts import _JsonlIdentityStore
from .derived_artifacts import sha256_file, write_json_atomic

FUTURE_LABEL_PATH_FILENAME = "post_entry_future_labels.jsonl"
FUTURE_LABEL_SUMMARY_FILENAME = "post_entry_future_labels_summary.json"


class PostEntryFutureLabelArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="pathSnapshotId", validator=validator)


__all__ = [
    "FUTURE_LABEL_PATH_FILENAME", "FUTURE_LABEL_SUMMARY_FILENAME",
    "PostEntryFutureLabelArtifactStore", "sha256_file", "write_json_atomic",
]

CANONICAL_LIFECYCLE_OUTCOMES_FILENAME = "canonical_lifecycle_outcomes.jsonl"
CANONICAL_LIFECYCLE_OUTCOMES_SUMMARY_FILENAME = "canonical_lifecycle_outcomes_summary.json"


class CanonicalLifecycleOutcomeArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="outcomeRecordId", validator=validator)


__all__ += [
    "CANONICAL_LIFECYCLE_OUTCOMES_FILENAME",
    "CANONICAL_LIFECYCLE_OUTCOMES_SUMMARY_FILENAME",
    "CanonicalLifecycleOutcomeArtifactStore",
]
