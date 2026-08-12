"""Stage-7 evaluation phase. This is the only policy-simulator module that reads Stage-6 labels."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..future_label_artifacts import FUTURE_LABEL_PATH_FILENAME, sha256_file, write_json_atomic
from ..future_labels import load_and_validate_stage6_outputs
from .artifacts import POLICY_EVALUATIONS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_EVENTS_FILENAME, POLICY_SUMMARY_FILENAME, PolicyEvaluationArtifactStore
from .batch import load_and_validate_policy_simulation_outputs
from .config import DEFAULT_POLICY_SIMULATION_CONFIG, POST_ENTRY_POLICY_ENGINE_VERSION, POST_ENTRY_POLICY_SCHEMA_VERSION, PolicySimulationConfig

EVAL_COMPLETE = "COMPLETE"
EVAL_PARTIAL = "PARTIAL"


class PolicyEvaluationIntegrityError(RuntimeError):
    pass


def _finite_or_none(value: object, name: str) -> float | None:
    import math
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} numeric/null olmalıdır.")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{name} finite olmalıdır.")
    return v


def evaluate_policy_simulation(sim: Mapping, labels_by_id: Mapping[str, Mapping], *,
                               simulation_artifact_sha256: str, future_label_artifact_sha256: str) -> dict[str, Any]:
    lifecycle = sim["lifecycleId"]
    lifecycle_labels = [row for row in labels_by_id.values() if row["lifecycleId"] == lifecycle]
    if not lifecycle_labels:
        raise PolicyEvaluationIntegrityError("Simulation lifecycle için Stage6 label yok.")
    lifecycle_labels.sort(key=lambda r: r["analysisTimeMs"])
    t0 = lifecycle_labels[0]
    anchor_id = sim.get("evaluationAnchorPathSnapshotId") or lifecycle_labels[-1]["pathSnapshotId"]
    anchor = labels_by_id.get(anchor_id)
    if anchor is None or anchor["lifecycleId"] != lifecycle:
        raise PolicyEvaluationIntegrityError("Evaluation anchor Stage6 label bulunamadı.")
    t0_mfe = t0["remainingTrackedPath"]["remainingLongMfePct"] if t0["remainingTrackedPath"]["quality"] == "COMPLETE" else None
    capture = None
    if isinstance(t0_mfe, (int, float)) and float(t0_mfe) > 0:
        capture = float(sim["grossReturnPct"]) / float(t0_mfe)
    remaining = anchor["remainingTrackedPath"]
    peak = anchor["peakLabels"]
    quality = EVAL_COMPLETE if remaining["quality"] == "COMPLETE" and peak["quality"] == "COMPLETE" else EVAL_PARTIAL
    record = {
        "schemaVersion": POST_ENTRY_POLICY_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_POLICY_ENGINE_VERSION,
        "simulationId": sim["simulationId"],
        "policyId": sim["policyId"],
        "lifecycleId": lifecycle,
        "grossReturnPct": sim["grossReturnPct"],
        "t0FinalMfePct": t0_mfe,
        "captureRatioVsFinalMfe": capture,
        "evaluationAnchorPathSnapshotId": anchor_id,
        "postExitRemainingLongMfePct": remaining["remainingLongMfePct"] if remaining["quality"] == "COMPLETE" else None,
        "postExitRemainingLongMaePct": remaining["remainingLongMaePct"] if remaining["quality"] == "COMPLETE" else None,
        "finalPeakAlreadyObservedAtExit": peak["finalPeakAlreadyObserved"] if peak["quality"] == "COMPLETE" else None,
        "futureAdditionalMfeAfterExitPctPoints": peak["futureAdditionalRunningMfePctPoints"] if peak["quality"] == "COMPLETE" else None,
        "evaluationQuality": quality,
        "simulationArtifactSha256": simulation_artifact_sha256,
        "inputFutureLabelArtifactSha256": future_label_artifact_sha256,
    }
    validate_policy_evaluation_record(record)
    return record


def validate_policy_evaluation_record(record: Mapping) -> None:
    expected = {
        "schemaVersion", "engineVersion", "simulationId", "policyId", "lifecycleId",
        "grossReturnPct", "t0FinalMfePct", "captureRatioVsFinalMfe",
        "evaluationAnchorPathSnapshotId", "postExitRemainingLongMfePct",
        "postExitRemainingLongMaePct", "finalPeakAlreadyObservedAtExit",
        "futureAdditionalMfeAfterExitPctPoints", "evaluationQuality",
        "simulationArtifactSha256", "inputFutureLabelArtifactSha256",
    }
    if set(record) != expected:
        raise ValueError("Policy evaluation exact schema uyuşmuyor.")
    if record["schemaVersion"] != POST_ENTRY_POLICY_SCHEMA_VERSION or record["engineVersion"] != POST_ENTRY_POLICY_ENGINE_VERSION:
        raise ValueError("Policy evaluation version uyuşmuyor.")
    for key in ("simulationId", "policyId", "lifecycleId", "evaluationAnchorPathSnapshotId", "simulationArtifactSha256", "inputFutureLabelArtifactSha256"):
        if not isinstance(record[key], str) or not record[key].strip():
            raise ValueError(f"evaluation.{key} non-empty str olmalıdır.")
    _finite_or_none(record["grossReturnPct"], "grossReturnPct")
    for key in ("t0FinalMfePct", "captureRatioVsFinalMfe", "postExitRemainingLongMfePct", "postExitRemainingLongMaePct", "futureAdditionalMfeAfterExitPctPoints"):
        _finite_or_none(record[key], key)
    if record["finalPeakAlreadyObservedAtExit"] is not None and type(record["finalPeakAlreadyObservedAtExit"]) is not bool:
        raise ValueError("finalPeakAlreadyObservedAtExit bool/null olmalıdır.")
    if record["evaluationQuality"] not in {EVAL_COMPLETE, EVAL_PARTIAL}:
        raise ValueError("evaluationQuality geçersiz.")
    json.dumps(dict(record), sort_keys=True, allow_nan=False)


def run_policy_evaluation_batch(*, run_dir: str | Path,
                                config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG) -> list[dict]:
    """Read completed simulations first, then Stage6 labels. Never re-executes policy."""
    run_dir = Path(run_dir)
    watched = [
        run_dir / POLICY_SIMULATIONS_FILENAME, run_dir / POLICY_EVENTS_FILENAME, run_dir / POLICY_SUMMARY_FILENAME,
        run_dir / FUTURE_LABEL_PATH_FILENAME, run_dir / "post_entry_future_labels_summary.json",
    ]
    before = {p.name: sha256_file(p) for p in watched if p.exists()}
    sims, _events, _summary = load_and_validate_policy_simulation_outputs(run_dir=run_dir, config=config)
    simulation_sha = sha256_file(run_dir / POLICY_SIMULATIONS_FILENAME)
    label_rows, _label_summary = load_and_validate_stage6_outputs(run_dir=run_dir)
    label_sha = sha256_file(run_dir / FUTURE_LABEL_PATH_FILENAME)
    labels_by_id = {row["pathSnapshotId"]: row for row in label_rows}
    store = PolicyEvaluationArtifactStore(run_dir / POLICY_EVALUATIONS_FILENAME, validator=validate_policy_evaluation_record)
    generated: list[dict] = []
    for sim in sims:
        record = evaluate_policy_simulation(
            sim, labels_by_id, simulation_artifact_sha256=simulation_sha,
            future_label_artifact_sha256=label_sha,
        )
        store.append_if_absent(record)
        generated.append(record)
    after = {p.name: sha256_file(p) for p in watched if p.exists()}
    if before != after:
        raise PolicyEvaluationIntegrityError("Stage7 evaluation source simulation/Stage6 artifacts'ini mutate etti.")
    return generated


def load_and_validate_policy_evaluation_outputs(*, run_dir: str | Path,
                                                config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG) -> list[dict]:
    run_dir = Path(run_dir)
    sims, _events, _summary = load_and_validate_policy_simulation_outputs(run_dir=run_dir, config=config)
    label_rows, _ = load_and_validate_stage6_outputs(run_dir=run_dir)
    labels_by_id = {row["pathSnapshotId"]: row for row in label_rows}
    simulation_sha = sha256_file(run_dir / POLICY_SIMULATIONS_FILENAME)
    label_sha = sha256_file(run_dir / FUTURE_LABEL_PATH_FILENAME)
    path = run_dir / POLICY_EVALUATIONS_FILENAME
    PolicyEvaluationArtifactStore(path, validator=validate_policy_evaluation_record)
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, json.JSONDecodeError) as error:
        raise PolicyEvaluationIntegrityError(f"Policy evaluation artifact okunamadı: {error}") from error
    if len(rows) != len(sims):
        raise PolicyEvaluationIntegrityError("Policy evaluation row count simulation count ile uyuşmuyor.")
    by_sim = {row["simulationId"]: row for row in rows}
    if len(by_sim) != len(rows):
        raise PolicyEvaluationIntegrityError("Duplicate evaluation simulationId.")
    for sim in sims:
        actual = by_sim.get(sim["simulationId"])
        if actual is None:
            raise PolicyEvaluationIntegrityError("Simulation için evaluation row eksik.")
        expected = evaluate_policy_simulation(
            sim, labels_by_id, simulation_artifact_sha256=simulation_sha,
            future_label_artifact_sha256=label_sha,
        )
        if json.dumps(actual,sort_keys=True,separators=(",",":"),allow_nan=False) != json.dumps(expected,sort_keys=True,separators=(",",":"),allow_nan=False):
            raise PolicyEvaluationIntegrityError("Persisted evaluation simulation+Stage6 kaynaklarından canonical rebuild ile uyuşmuyor.")
    return rows



__all__ = [
    "PolicyEvaluationIntegrityError", "evaluate_policy_simulation",
    "validate_policy_evaluation_record", "run_policy_evaluation_batch",
    "load_and_validate_policy_evaluation_outputs",
]
