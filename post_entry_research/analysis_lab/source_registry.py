"""Append-only Stage-8 source knowledge registry.

The registry binds knowledge state to source bytes, not to a caller supplied
manifest label.  This prevents a previously inspected Stage4/5/6 source from
later being presented as an untouched holdout.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config import canonical_json, stable_hash

SOURCE_REGISTRY_FILENAME = "analysis_source_registry.jsonl"
KNOWLEDGE_STATUSES = frozenset({
    "DEVELOPMENT", "VALIDATION", "PREVIOUSLY_SEEN", "UNTOUCHED_HOLDOUT",
})
_SOURCE_HASH_KEYS = (
    "stage4FeatureSha256", "stage4MarketStructureSha256",
    "stage5DerivedSha256", "stage6FutureLabelSha256",
)


class AnalysisSourceRegistryError(RuntimeError):
    pass


def canonical_source_key(source_hashes: Mapping[str, str]) -> str:
    payload = {key: source_hashes[key] for key in _SOURCE_HASH_KEYS}
    if any(not isinstance(value, str) or len(value) != 64 for value in payload.values()):
        raise AnalysisSourceRegistryError("Stage8 source registry SHA-256 contract bozuk.")
    return stable_hash(payload)


def read_source_registry(path: str | Path) -> list[dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        return []
    records: list[dict[str, Any]] = []
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
        for line_no, line in enumerate(lines, 1):
            if not line.strip():
                raise AnalysisSourceRegistryError(f"Source registry boş satır içeriyor: {line_no}")
            record = json.loads(line)
            required = {"sourceKey", "sourceHashes", "knowledgeStatus", "registeredAt"}
            if not isinstance(record, dict) or set(record) != required:
                raise AnalysisSourceRegistryError("Source registry exact record schema bozuk.")
            if record["knowledgeStatus"] not in KNOWLEDGE_STATUSES:
                raise AnalysisSourceRegistryError("Source registry knowledgeStatus geçersiz.")
            if record["sourceKey"] != canonical_source_key(record["sourceHashes"]):
                raise AnalysisSourceRegistryError("Source registry canonical sourceKey uyuşmuyor.")
            records.append(record)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise AnalysisSourceRegistryError(f"Source registry okunamadı: {error}") from error
    return records


def register_sources(
    path: str | Path, source_runs: Sequence[Mapping[str, Any]], *,
    knowledge_status: str, registered_at: str | None = None,
) -> list[dict[str, Any]]:
    """Persist source knowledge before returning a dataset or manifest.

    UNTOUCHED_HOLDOUT is legal only when every canonical source key is new or
    already registered exclusively as UNTOUCHED_HOLDOUT.  Any other recorded
    access permanently prevents relabelling that source as untouched.
    """
    if knowledge_status not in KNOWLEDGE_STATUSES:
        raise ValueError("Geçersiz Stage8 source knowledge status.")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = read_source_registry(target)
    statuses_by_key: dict[str, set[str]] = {}
    for record in existing:
        statuses_by_key.setdefault(record["sourceKey"], set()).add(record["knowledgeStatus"])
    pending: list[dict[str, Any]] = []
    timestamp = registered_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    for source in source_runs:
        hashes = {key: source[key] for key in _SOURCE_HASH_KEYS}
        source_key = canonical_source_key(hashes)
        prior = statuses_by_key.get(source_key, set())
        if knowledge_status == "UNTOUCHED_HOLDOUT" and prior - {"UNTOUCHED_HOLDOUT"}:
            raise AnalysisSourceRegistryError(
                "Stage8 holdout laundering engellendi: daha önce görülen source "
                "UNTOUCHED_HOLDOUT olarak yeniden etiketlenemez."
            )
        if knowledge_status not in prior:
            record = {
                "sourceKey": source_key, "sourceHashes": hashes,
                "knowledgeStatus": knowledge_status, "registeredAt": timestamp,
            }
            pending.append(record)
            statuses_by_key.setdefault(source_key, set()).add(knowledge_status)
    if pending:
        # A single append+fsync makes registration durable before dataset access
        # returns.  JSONL remains append-only and independently auditable.
        encoded = "".join(canonical_json(record) + "\n" for record in pending).encode("utf-8")
        with target.open("ab") as handle:
            handle.write(encoded); handle.flush(); os.fsync(handle.fileno())
    return pending


def mark_source_keys_previously_seen(path: str | Path, source_keys: Sequence[str]) -> None:
    """Permanently consume untouched status for sources opened by holdout."""
    records = read_source_registry(path)
    hashes_by_key = {record["sourceKey"]: record["sourceHashes"] for record in records}
    missing = set(source_keys) - set(hashes_by_key)
    if missing:
        raise AnalysisSourceRegistryError("Holdout source key registry'de yok.")
    register_sources(
        path, [{**hashes_by_key[key]} for key in sorted(set(source_keys))],
        knowledge_status="PREVIOUSLY_SEEN",
    )


__all__ = [
    "SOURCE_REGISTRY_FILENAME", "KNOWLEDGE_STATUSES", "AnalysisSourceRegistryError",
    "canonical_source_key", "read_source_registry", "register_sources",
    "mark_source_keys_previously_seen",
]
