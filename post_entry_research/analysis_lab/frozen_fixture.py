"""Generate the deterministic Stage-8 confirmatory-workflow fixture."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from ..derived_artifacts import sha256_file
from .artifacts import write_json_atomic, write_result
from .config import AnalysisConfig, canonical_json, stable_hash
from .dataset import build_lifecycle_dataset
from .experiments import execute_holdout, run_experiment
from .hypothesis import freeze_hypothesis, register_hypothesis
from .source_registry import canonical_source_key, register_sources
from .splits import SplitSpec, create_split_manifest

FIXED_TIME = "2000-01-01T00:00:00Z"
HOUR_MS = 60 * 60_000


def _write_jsonl(path: Path, rows: list[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    encoded = "".join(canonical_json(dict(row)) + "\n" for row in rows).encode("utf-8")
    try:
        with temporary.open("wb") as handle:
            handle.write(encoded); handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists(): temporary.unlink(missing_ok=True)


def _source_run(ordinal: int, status: str) -> dict[str, Any]:
    run = {
        "sourceOrdinal": ordinal, "knowledgeStatus": status,
        "stage4FeatureSha256": stable_hash({"fixture": ordinal, "artifact": "stage4Feature"}),
        "stage4MarketStructureSha256": stable_hash({"fixture": ordinal, "artifact": "stage4MarketStructure"}),
        "stage5DerivedSha256": stable_hash({"fixture": ordinal, "artifact": "stage5Derived"}),
        "stage6FutureLabelSha256": stable_hash({"fixture": ordinal, "artifact": "stage6FutureLabel"}),
        "snapshotCount": 4, "lifecycleCount": 4,
        "schema": {"stage4": ["1.0", "fixture"], "stage5": ["1.0", "fixture"], "stage6": ["1.0", "fixture"]},
    }
    run["sourceKey"] = canonical_source_key(run)
    return run


def _rows_and_manifest() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    groups = (
        ("DEVELOPMENT", (10, 11, 12, 13)),
        ("VALIDATION", (21, 22, 23, 24)),
        ("UNTOUCHED_HOLDOUT", (31, 32, 33, 34)),
    )
    source_runs = [_source_run(index, status) for index, (status, _entries) in enumerate(groups)]
    validated = []
    rows: list[dict[str, Any]] = []
    for source_index, (status, entries) in enumerate(groups):
        source = source_runs[source_index]
        validated.append({
            "sourceOrdinal": source_index, "knowledgeStatus": status,
            "post_entry_feature_path.jsonl": source["stage4FeatureSha256"],
            "post_entry_market_structure_raw.jsonl": source["stage4MarketStructureSha256"],
            "post_entry_derived_path.jsonl": source["stage5DerivedSha256"],
            "post_entry_derived_summary.json": stable_hash({"fixture": source_index, "artifact": "stage5Summary"}),
            "post_entry_future_labels.jsonl": source["stage6FutureLabelSha256"],
            "post_entry_future_labels_summary.json": stable_hash({"fixture": source_index, "artifact": "stage6Summary"}),
        })
        for item_index, entry_hour in enumerate(entries):
            lifecycle = f"FIX-{source_index}-{item_index}"
            minutes = 0 if item_index < 2 else 15
            entry = entry_hour * HOUR_MS
            rows.append({
                "identity": {"pathSnapshotId": f"{lifecycle}:{entry + minutes * 60_000}", "lifecycleId": lifecycle,
                             "symbol": f"S{source_index}", "entryTimeMs": entry, "entryPrice": 100.0,
                             "analysisTimeMs": entry + minutes * 60_000, "minutesSinceEntry": minutes},
                "feature": {"features": {}, "thresholdMembership": {}},
                "derived": {"derivedQuality": {}, "runningState": {}},
                "label": {"labelQuality": {"fixed60m": "COMPLETE"},
                          "fixedHorizons": {"60m": {"longMfePct": 0.0 if item_index < 2 else 2.0, "longMaePct": -0.25}}},
                "sourceQuality": "COMPLETE", "sourceKnowledgeStatus": status,
                "sourceRegistryKey": source["sourceKey"],
            })
    manifest = {"sourceRuns": source_runs, "lifecycleCount": 12, "snapshotCount": 12,
                "knowledgeStatus": "MIXED", "validatedSourceRuns": validated}
    manifest["sourceManifestHash"] = stable_hash(manifest)
    for row in rows: row["sourceManifestHash"] = manifest["sourceManifestHash"]
    return rows, manifest


def generate_frozen_analysis_fixture(target: str | Path) -> Path:
    root = Path(target).resolve(); root.mkdir(parents=True, exist_ok=True)
    rows, source_manifest = _rows_and_manifest()
    config = AnalysisConfig(min_lifecycle_support=2, min_positive_count=1, min_negative_count=1,
                            bootstrap_resamples=200, confidence_level=.90)
    split_spec = SplitSpec(dev_end_time_ms=20 * HOUR_MS, validation_end_time_ms=30 * HOUR_MS,
                           holdout_end_time_ms=40 * HOUR_MS)
    split = create_split_manifest(build_lifecycle_dataset(rows), split_spec)
    hypothesis = register_hypothesis({
        "hypothesisId": "STAGE8-FIXTURE-001", "title": "Stage8 confirmatory workflow fixture",
        "researchFamily": "LONG_CONTINUATION", "researchQuestion": "Higher causal cohort has positive future MFE association",
        "mode": "CONFIRMATORY", "cohortSpec": {"operator": "GE", "value": 15},
        "featureSpec": {"features": ["minutesSinceEntry"]}, "labelSpec": {"label": "fixed60m.longMfePct"},
        "metricSpec": {"triggerMode": "FIRST_TRIGGER_PER_LIFECYCLE"}, "splitSpec": split["splitSpec"],
        "weightingSpec": {"mode": "LIFECYCLE_EQUAL"}, "expectedDirection": "POSITIVE",
    }, source_manifest_hash=source_manifest["sourceManifestHash"], config_hash=stable_hash(config.to_dict()), now=FIXED_TIME)
    frozen = freeze_hypothesis(hypothesis, now="2000-01-02T00:00:00Z")
    dev = run_experiment(rows, split, frozen, split_role="DEV", analysis_config=config)
    validation = run_experiment(rows, split, frozen, split_role="VALIDATION", analysis_config=config)
    if validation["confirmatoryStatus"] != "PASS":
        raise RuntimeError("Frozen Stage8 fixture validation PASS üretmedi.")

    with tempfile.TemporaryDirectory() as td:
        transaction = Path(td); registry = transaction / "analysis_source_registry.jsonl"
        for run in source_manifest["sourceRuns"]:
            register_sources(registry, [run], knowledge_status=run["knowledgeStatus"], registered_at=FIXED_TIME)
        validation_path = write_result(transaction, validation)
        holdout, _ledger = execute_holdout(
            rows, split, frozen, validation_result_path=str(validation_path),
            output_root=str(transaction), source_registry_path=str(registry), analysis_config=config,
        )
        ledger = [json.loads(line) for line in (transaction / "analysis_holdout_access_ledger.jsonl").read_text(encoding="utf-8").splitlines() if line]
        for record in ledger: record["executedAt"] = "2000-01-03T00:00:00Z"
        source_registry = [json.loads(line) for line in registry.read_text(encoding="utf-8").splitlines() if line]
        for record in source_registry:
            record["registeredAt"] = "2000-01-03T00:00:00Z" if record["knowledgeStatus"] == "PREVIOUSLY_SEEN" else FIXED_TIME

    write_json_atomic(root / "source_manifest.json", source_manifest)
    write_json_atomic(root / "analysis_config.json", config.to_dict())
    write_json_atomic(root / "split_spec.json", split["splitSpec"])
    write_json_atomic(root / "split_manifest.json", split)
    write_json_atomic(root / "frozen_hypothesis_example.json", frozen)
    write_json_atomic(root / "dev_result.json", dev)
    write_json_atomic(root / "validation_result.json", validation)
    write_json_atomic(root / "holdout_result.json", holdout)
    _write_jsonl(root / "analysis_holdout_access_ledger.jsonl", ledger)
    _write_jsonl(root / "analysis_source_registry.jsonl", source_registry)
    _write_jsonl(root / "snapshot_research_dataset.jsonl", rows)
    summary = {
        "schemaVersion": "1.0", "engineVersion": "1.0-research", "analysisRunId": "STAGE8-FROZEN-CONFIRMATORY-V1",
        "sourceLifecycleCount": 12, "sourceSnapshotCount": 12, "splitCounts": split["counts"],
        "devStatus": dev["confirmatoryStatus"], "validationStatus": validation["confirmatoryStatus"],
        "holdoutStatus": holdout["confirmatoryStatus"], "apiRequestCount": 0,
    }
    write_json_atomic(root / "analysis_lab_summary.json", summary)
    artifact_names = (
        "source_manifest.json", "analysis_config.json", "split_spec.json", "split_manifest.json",
        "frozen_hypothesis_example.json", "dev_result.json", "validation_result.json", "holdout_result.json",
        "analysis_holdout_access_ledger.jsonl", "analysis_source_registry.jsonl",
        "snapshot_research_dataset.jsonl", "analysis_lab_summary.json",
    )
    write_json_atomic(root / "fixture_metadata.json", {
        "fixtureVersion": "post-entry-stage8-analysis-lab-v1", "purpose": "frozen full confirmatory workflow",
        "coverage": ["mixed per-run source status", "configurable confidence level", "DEV result", "VALIDATION PASS",
                     "direction gate", "transactional HOLDOUT result", "holdout access ledger"],
        "artifactHashes": {name: sha256_file(root / name) for name in artifact_names}, "apiRequestCount": 0,
    })
    return root


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(); parser.add_argument("target")
    print(generate_frozen_analysis_fixture(parser.parse_args().target))
