"""Rebuild the frozen Stage-4/5/6 compact-storage regression fixture.

This is intentionally offline.  It starts from the repository's frozen causal
Stage-4 observations, upgrades only the Stage-4 feature envelope, writes the
heavy MarketStructure payloads through the content-addressed store, and then
runs the normal Stage-5 and Stage-6 producers.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from market_structure_research.payload_store import (
    ResearchPayloadStore,
    artifact_storage_contract,
    canonical_json_bytes,
)
from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.artifacts import PostEntryMarketStructureArtifactStore
from post_entry_research.collector import (
    validate_market_structure_raw_record,
    validate_post_entry_feature_record,
)
from post_entry_research.derived import run_post_entry_derived_pass
from post_entry_research.future_labels import run_post_entry_future_label_pass
from post_entry_research.version import (
    POST_ENTRY_ENGINE_VERSION,
    POST_ENTRY_SCHEMA_VERSION,
)


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "fixtures" / "post_entry_stage4_example_v1"
TARGET = ROOT / "fixtures" / "post_entry_compact_stage456_v1"


def _load_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_bytes(b"".join(canonical_json_bytes(row) + b"\n" for row in rows))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(target: str | Path = TARGET) -> Path:
    target = Path(target)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    feature_rows = _load_jsonl(SOURCE / "post_entry_feature_path.jsonl")
    for row in feature_rows:
        row["schemaVersion"] = POST_ENTRY_SCHEMA_VERSION
        row["engineVersion"] = POST_ENTRY_ENGINE_VERSION
        validate_post_entry_feature_record(row)
    _write_jsonl(target / "post_entry_feature_path.jsonl", feature_rows)

    (target / "run_metadata.json").write_text(
        json.dumps(
            {
                "mode": "BATCH_HISTORICAL",
                "artifactStorage": artifact_storage_contract(),
                "fixtureKind": "FROZEN_COMPACT_STAGE_4_5_6",
            },
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    payload_store = ResearchPayloadStore(target, create=True)
    raw_store = PostEntryMarketStructureArtifactStore(
        target / "post_entry_market_structure_raw.jsonl",
        validator=validate_market_structure_raw_record,
        payload_store=payload_store,
    )
    raw_store.append_many(
        _load_jsonl(SOURCE / "post_entry_market_structure_raw.jsonl")
    )
    payload_store.checkpoint_manifest(observed_point_count=len(feature_rows))

    run_post_entry_derived_pass(
        run_dir=target,
        phase_adapter=MainMarketPhaseReplayAdapter(),
    )
    run_post_entry_future_label_pass(run_dir=target)
    payload_store.checkpoint_manifest(observed_point_count=len(feature_rows))
    # The process-lock file is runtime-only and is recreated on first write.
    payload_store.lock_path.unlink(missing_ok=True)

    artifact_names = (
        "run_metadata.json",
        "post_entry_feature_path.jsonl",
        "post_entry_market_structure_raw.jsonl",
        "post_entry_derived_path.jsonl",
        "post_entry_derived_summary.json",
        "post_entry_future_labels.jsonl",
        "post_entry_future_labels_summary.json",
        "research_payload_store/manifest.json",
        "research_payload_store/manifest_journal.jsonl",
    )
    blobs = sorted(
        path.relative_to(target).as_posix()
        for path in (target / "research_payload_store" / "blobs").rglob("*.json.zst")
    )
    metadata = {
        "fixtureVersion": "post-entry-compact-stage456-v2.0.0",
        "offline": True,
        "sourceFixture": SOURCE.name,
        "stage4SchemaVersion": POST_ENTRY_SCHEMA_VERSION,
        "stage4EngineVersion": POST_ENTRY_ENGINE_VERSION,
        "storageContract": artifact_storage_contract(),
        "featureRowCount": len(feature_rows),
        "rawIndexRowCount": len(raw_store.keys()),
        "blobCount": len(blobs),
        "fileSha256": {
            name: _sha(target / name) for name in (*artifact_names, *blobs)
        },
    }
    (target / "fixture_metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


if __name__ == "__main__":
    print(build())
