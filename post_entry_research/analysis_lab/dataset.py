"""Logical Stage-8 datasets.  Joined rows retain Stage 4/5/6 origin separation."""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config import canonical_json, stable_hash
from .sources import AnalysisSourceIntegrityError, AnalysisSourceSpec, build_source_manifest, normalize_source_specs, validate_stage4_to_6_sources, validate_stage7b_policy_sources


def _row_hash(row: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(dict(row)).encode("utf-8")).hexdigest()


def value_at(row: Mapping[str, Any], dotted_path: str) -> Any:
    current: Any = row
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _identity(feature: Mapping[str, Any], derived: Mapping[str, Any], label: Mapping[str, Any]) -> None:
    for key in ("pathSnapshotId", "lifecycleId", "symbol", "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry"):
        if feature.get(key) != derived.get(key) or feature.get(key) != label.get(key):
            raise AnalysisSourceIntegrityError(f"Stage8 snapshot one-to-one identity mismatch: {key}")


def build_snapshot_research_dataset(run_dirs: Sequence[str | Path | AnalysisSourceSpec], *, knowledge_status: str = "DEVELOPMENT",
                                    source_registry_path: str | Path | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return joined snapshot rows and an immutable source manifest.

    Missing Stage5/6 rows are retained only as explicit missing-source rows; duplicate
    IDs and identity disagreement are hard errors.
    """
    # Build and durably register source knowledge before exposing any joined row.
    source_specs = normalize_source_specs(run_dirs, default_knowledge_status=knowledge_status)
    manifest = build_source_manifest(
        source_specs, knowledge_status=knowledge_status,
        source_registry_path=source_registry_path,
    )
    rows: list[dict[str, Any]] = []
    source_runs: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    seen_lifecycles: set[str] = set()
    for source_index, source_spec in enumerate(source_specs):
        root = Path(source_spec.run_dir).resolve()
        features, derived, labels, hashes = validate_stage4_to_6_sources(root)
        by_d = {row["pathSnapshotId"]: row for row in derived}
        by_l = {row["pathSnapshotId"]: row for row in labels}
        if len(by_d) != len(derived) or len(by_l) != len(labels):
            raise AnalysisSourceIntegrityError("Stage8 duplicate Stage5/6 pathSnapshotId hard error.")
        path_ids = {row["pathSnapshotId"] for row in features}
        if len(path_ids) != len(features) or path_ids & seen_paths:
            raise AnalysisSourceIntegrityError("Stage8 duplicate Stage4 pathSnapshotId hard error.")
        lifecycle_ids = {row["lifecycleId"] for row in features}
        if lifecycle_ids & seen_lifecycles:
            raise AnalysisSourceIntegrityError("Stage8 duplicate lifecycleId across source runs hard error.")
        seen_paths.update(path_ids); seen_lifecycles.update(lifecycle_ids)
        for feature in features:
            path_id = feature["pathSnapshotId"]
            derived_row, label_row = by_d.get(path_id), by_l.get(path_id)
            if derived_row is not None and label_row is not None:
                _identity(feature, derived_row, label_row)
                source_quality = "COMPLETE"
            else:
                source_quality = "MISSING_STAGE5_OR_STAGE6"
            rows.append({
                "identity": {key: feature[key] for key in ("pathSnapshotId", "lifecycleId", "symbol", "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry")},
                "feature": feature, "derived": derived_row, "label": label_row,
                "sourceQuality": source_quality,
                "sourceKnowledgeStatus": source_spec.knowledge_status,
                "sourceRegistryKey": manifest["sourceRuns"][source_index]["sourceKey"],
                "featureSourceRowHash": _row_hash(feature),
                "derivedSourceRowHash": _row_hash(derived_row) if derived_row is not None else None,
                "labelSourceRowHash": _row_hash(label_row) if label_row is not None else None,
            })
        source_runs.append({"sourceOrdinal": len(source_runs), "knowledgeStatus": source_spec.knowledge_status, **hashes})
    rows.sort(key=lambda row: (row["identity"]["entryTimeMs"], row["identity"]["lifecycleId"], row["identity"]["analysisTimeMs"]))
    # Dataset sourceRuns retain the complete six-artifact validation hashes while
    # the registry manifest above owns the canonical Stage4/5/6 identity fields.
    manifest = {**manifest, "validatedSourceRuns": source_runs}
    manifest["sourceManifestHash"] = hashlib.sha256(canonical_json(manifest).encode("utf-8")).hexdigest()
    for row in rows:
        row["sourceManifestHash"] = manifest["sourceManifestHash"]
    return rows, manifest


def build_lifecycle_dataset(snapshot_rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in snapshot_rows:
        grouped[str(row["identity"]["lifecycleId"])].append(row)
    result: list[dict[str, Any]] = []
    for lifecycle_id, rows in sorted(grouped.items()):
        ordered = sorted(rows, key=lambda item: int(item["identity"]["analysisTimeMs"]))
        first, last = ordered[0], ordered[-1]
        result.append({
            "lifecycleId": lifecycle_id, "symbol": first["identity"]["symbol"],
            "entryTimeMs": first["identity"]["entryTimeMs"], "entryPrice": first["identity"]["entryPrice"],
            "snapshotCount": len(ordered), "completeSnapshotCount": sum(x["sourceQuality"] == "COMPLETE" for x in ordered),
            "firstPathSnapshotId": first["identity"]["pathSnapshotId"], "lastPathSnapshotId": last["identity"]["pathSnapshotId"],
            "rows": list(ordered),
        })
    return result


def build_policy_dataset(run_dirs: Sequence[str | Path]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Stage7B-gated, one-to-one simulation/evaluation dataset; never a feature matrix."""
    output: list[dict[str, Any]] = []
    manifests: list[dict[str, Any]] = []
    seen_simulations: set[str] = set()
    for run_dir in run_dirs:
        root = Path(run_dir).resolve()
        simulations, _events, evaluations, hashes = validate_stage7b_policy_sources(root)
        by_eval = {row["simulationId"]: row for row in evaluations}
        if len(by_eval) != len(evaluations):
            raise AnalysisSourceIntegrityError("Stage8 duplicate policy evaluation simulationId.")
        for simulation in simulations:
            sim_id = simulation["simulationId"]
            if sim_id in seen_simulations or sim_id not in by_eval:
                raise AnalysisSourceIntegrityError("Stage8 policy simulation/evaluation one-to-one binding bozuk.")
            evaluation = by_eval[sim_id]
            if evaluation["policyId"] != simulation["policyId"] or evaluation["lifecycleId"] != simulation["lifecycleId"]:
                raise AnalysisSourceIntegrityError("Stage8 policy evaluation identity mismatch.")
            seen_simulations.add(sim_id)
            output.append({"simulation": simulation, "evaluation": evaluation, "simulationId": sim_id, "lifecycleId": simulation["lifecycleId"], "policyId": simulation["policyId"]})
        manifests.append({"runDir": str(root), **hashes, "stage7BReconciliationVersion": "1.0"})
    return output, {"sourceRuns": manifests, "simulationCount": len(output), "stage7BStatus": "PASS"}


def stage8_feature_matrix_hash(snapshot_rows: Sequence[Mapping[str, Any]]) -> str:
    """Hash only causal X inputs; Stage6 labels are deliberately excluded."""
    matrix = [{
        "identity": row["identity"], "feature": row["feature"],
        "derived": row["derived"], "sourceQuality": row["sourceQuality"],
    } for row in snapshot_rows]
    return stable_hash(matrix)
