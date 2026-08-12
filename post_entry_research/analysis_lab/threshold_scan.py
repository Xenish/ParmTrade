"""DEV-only, non-promoting threshold scans for candidate Stage-8 hypotheses."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .experiments import run_experiment
from .config import stable_hash
from .hypothesis import EXPLORATORY, validate_hypothesis


def scan_thresholds(snapshot_rows: Sequence[Mapping[str, Any]], split_manifest: Mapping[str, Any], hypothesis: Mapping[str, Any], *, thresholds: Sequence[float], split_role: str = "DEV", min_support: int = 30) -> dict[str, Any]:
    validate_hypothesis(hypothesis)
    if hypothesis["mode"] != EXPLORATORY or split_role != "DEV":
        raise ValueError("Stage8 threshold scan yalnız EXPLORATORY DEV üzerinde çalışır.")
    if not thresholds or list(thresholds) != sorted(set(float(x) for x in thresholds)):
        raise ValueError("Threshold grid non-empty, unique ve artan olmalıdır.")
    results: list[dict[str, Any]] = []
    for threshold in thresholds:
        candidate = dict(hypothesis)
        candidate.pop("specHash", None)
        candidate["cohortSpec"] = {"operator": "GE", "value": float(threshold)}
        candidate["specHash"] = stable_hash(candidate)
        validate_hypothesis(candidate)
        result = run_experiment(snapshot_rows, split_manifest, candidate, split_role="DEV")
        result["threshold"] = float(threshold)
        result["candidateStatus"] = "CANDIDATE_HYPOTHESIS" if result["selectedLifecycleCount"] >= min_support else "INSUFFICIENT_SUPPORT"
        results.append(result)
    return {"status": "EXPLORATORY_ONLY_NOT_VALIDATED", "splitRole": "DEV", "minimumLifecycleSupport": min_support, "results": results}
