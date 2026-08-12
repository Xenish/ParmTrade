"""Read-only paired comparison of Stage-7B-gated frozen policy simulations."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from .metrics import bootstrap_effect


def paired_policy_comparison(policy_rows: Sequence[Mapping[str, Any]], *, policy_a: str, policy_b: str, metric: str = "netReturnPct") -> dict[str, Any]:
    by_lifecycle: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
    for row in policy_rows:
        by_lifecycle[str(row["lifecycleId"])][str(row["policyId"])] = row
    paired: list[dict[str, Any]] = []
    for lifecycle_id, policies in sorted(by_lifecycle.items()):
        if policy_a not in policies or policy_b not in policies: continue
        a = policies[policy_a]["simulation"].get(metric)
        b = policies[policy_b]["simulation"].get(metric)
        if not isinstance(a, (int, float)) or isinstance(a, bool) or not isinstance(b, (int, float)) or isinstance(b, bool):
            continue
        paired.append({"identity": {"lifecycleId": lifecycle_id, "symbol": policies[policy_a]["simulation"]["symbol"]}, "effect": float(b) - float(a)})
    effect = sum(row["effect"] for row in paired) / len(paired) if paired else None
    return {
        "comparisonType": "PAIRED_POLICY_COMPARISON", "policyA": policy_a, "policyB": policy_b, "metric": metric,
        "pairedLifecycleCount": len(paired), "meanDifferenceBMinusA": effect,
        "confidenceInterval": bootstrap_effect(paired, cluster_key="lifecycleId", seed=0),
        "winner": None, "status": "INSUFFICIENT_SUPPORT" if not paired else "COMPLETE",
    }
