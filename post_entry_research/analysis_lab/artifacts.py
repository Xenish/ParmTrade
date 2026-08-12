"""Deterministic Stage-8 result artifacts; never writes into a source run directory."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config import POST_ENTRY_ANALYSIS_ENGINE_VERSION, POST_ENTRY_ANALYSIS_SCHEMA_VERSION, canonical_json, stable_hash


def write_json_atomic(path: str | Path, payload: Mapping[str, Any]) -> Path:
    target = Path(path); target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    encoded = (canonical_json(dict(payload)) + "\n").encode("utf-8")
    try:
        with tmp.open("wb") as handle:
            handle.write(encoded); handle.flush(); os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists(): tmp.unlink(missing_ok=True)
    return target


def analysis_run_id(*, source_manifest: Mapping[str, Any], split_manifest: Mapping[str, Any], analysis_config: Mapping[str, Any]) -> str:
    return stable_hash({"sourceManifest": source_manifest, "splitManifest": split_manifest, "analysisConfig": analysis_config, "schemaVersion": POST_ENTRY_ANALYSIS_SCHEMA_VERSION, "engineVersion": POST_ENTRY_ANALYSIS_ENGINE_VERSION})[:24]


def initialize_analysis_run(*, output_root: str | Path, source_manifest: Mapping[str, Any], split_manifest: Mapping[str, Any], analysis_config: Mapping[str, Any]) -> Path:
    run_id = analysis_run_id(source_manifest=source_manifest, split_manifest=split_manifest, analysis_config=analysis_config)
    root = Path(output_root).resolve() / run_id
    root.mkdir(parents=True, exist_ok=True)
    write_json_atomic(root / "source_manifest.json", source_manifest)
    write_json_atomic(root / "split_manifest.json", split_manifest)
    write_json_atomic(root / "analysis_config.json", dict(analysis_config))
    write_json_atomic(root / "analysis_lab_summary.json", {
        "schemaVersion": POST_ENTRY_ANALYSIS_SCHEMA_VERSION, "engineVersion": POST_ENTRY_ANALYSIS_ENGINE_VERSION,
        "analysisRunId": run_id, "sourceLifecycleCount": source_manifest.get("lifecycleCount"),
        "sourceSnapshotCount": source_manifest.get("snapshotCount"), "splitCounts": split_manifest.get("counts"),
        "apiRequestCount": 0,
    })
    return root


def write_hypothesis(root: str | Path, hypothesis: Mapping[str, Any]) -> Path:
    path = Path(root) / "hypotheses" / f"{hypothesis['hypothesisId']}__r{hypothesis['revision']}.json"
    return write_json_atomic(path, hypothesis)


def write_result(root: str | Path, result: Mapping[str, Any]) -> Path:
    path = Path(root) / "results" / str(result["splitRole"]).lower() / f"{result['resultId']}.json"
    return write_json_atomic(path, result)


def append_holdout_ledger(root: str | Path, ledger: Mapping[str, Any]) -> Path:
    target = Path(root) / "analysis_holdout_access_ledger.jsonl"; target.parent.mkdir(parents=True, exist_ok=True)
    record = dict(ledger)
    record.setdefault("executedAt", datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
    encoded = (canonical_json(record) + "\n").encode("utf-8")
    with target.open("ab") as handle:
        handle.write(encoded); handle.flush(); os.fsync(handle.fileno())
    return target


def read_holdout_ledger(root: str | Path) -> list[dict[str, Any]]:
    path = Path(root) / "analysis_holdout_access_ledger.jsonl"
    if not path.exists(): return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
