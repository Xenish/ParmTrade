"""Deterministic, NaN-safe weighted Stage-8 metrics and cluster bootstrap."""
from __future__ import annotations

import math
import random
from collections import defaultdict
from statistics import median
from typing import Any, Mapping, Sequence


def _confidence_indices(sample_count: int, confidence_level: float) -> tuple[int, int]:
    if not 0.0 < float(confidence_level) < 1.0:
        raise ValueError("confidence_level (0,1) olmalıdır.")
    alpha = 1.0 - float(confidence_level)
    lower = alpha / 2.0
    upper = 1.0 - alpha / 2.0
    return int(lower * (sample_count - 1)), int(upper * (sample_count - 1))


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def weighted_mean(values: Sequence[float], weights: Sequence[float]) -> float | None:
    if not values or len(values) != len(weights):
        return None
    denom = sum(weights)
    return None if denom <= 0 else sum(value * weight for value, weight in zip(values, weights)) / denom


def lifecycle_equal_weights(rows: Sequence[Mapping[str, Any]], *, mode: str = "LIFECYCLE_EQUAL") -> list[float]:
    if mode == "SNAPSHOT_EQUAL":
        return [1.0] * len(rows)
    if mode not in {"LIFECYCLE_EQUAL", "SYMBOL_EQUAL"}:
        raise ValueError("Geçersiz weighting mode.")
    groups: dict[str, list[int]] = defaultdict(list)
    key = "lifecycleId" if mode == "LIFECYCLE_EQUAL" else "symbol"
    for index, row in enumerate(rows):
        groups[str(row["identity"][key])].append(index)
    weights = [0.0] * len(rows)
    if mode == "LIFECYCLE_EQUAL":
        for indices in groups.values():
            for index in indices: weights[index] = 1.0 / len(indices)
    else:
        for indices in groups.values():
            for index in indices: weights[index] = 1.0 / (len(groups) * len(indices))
    return weights


def binary_metrics(*, selected: Sequence[bool], labels: Sequence[bool], weights: Sequence[float]) -> dict[str, Any]:
    if not (len(selected) == len(labels) == len(weights)):
        raise ValueError("binary metric arrays aynı uzunlukta olmalıdır.")
    total = sum(weights); selected_weight = sum(w for s, w in zip(selected, weights) if s)
    positives = sum(w for label, w in zip(labels, weights) if label)
    selected_positive = sum(w for s, label, w in zip(selected, labels, weights) if s and label)
    selected_rate = selected_positive / selected_weight if selected_weight else None
    baseline_rate = positives / total if total else None
    risk_difference = selected_rate - baseline_rate if selected_rate is not None and baseline_rate is not None else None
    risk_ratio = selected_rate / baseline_rate if selected_rate is not None and baseline_rate not in (None, 0.0) else None
    precision = selected_rate
    recall = selected_positive / positives if positives else None
    coverage = selected_weight / total if total else None
    return {
        "baselinePositiveRate": baseline_rate, "selectedPositiveRate": selected_rate,
        "riskDifference": risk_difference, "riskRatio": risk_ratio, "precision": precision,
        "recall": recall, "coverage": coverage,
        "lift": risk_ratio, "weightedPopulation": total, "weightedSelected": selected_weight,
    }


def continuous_metrics(*, selected: Sequence[bool], values: Sequence[float], weights: Sequence[float]) -> dict[str, Any]:
    if not (len(selected) == len(values) == len(weights)):
        raise ValueError("continuous metric arrays aynı uzunlukta olmalıdır.")
    base = weighted_mean(values, weights)
    sub_values = [v for s, v in zip(selected, values) if s]; sub_weights = [w for s, w in zip(selected, weights) if s]
    chosen = weighted_mean(sub_values, sub_weights)
    ordered = sorted(values)
    q = lambda p: ordered[min(len(ordered) - 1, int((len(ordered) - 1) * p))] if ordered else None
    return {
        "baselineWeightedMean": base, "selectedWeightedMean": chosen,
        "meanDifference": (chosen - base) if chosen is not None and base is not None else None,
        "median": median(values) if values else None, "q25": q(.25), "q75": q(.75),
        "coverage": sum(w for s, w in zip(selected, weights) if s) / sum(weights) if sum(weights) else None,
    }


def bootstrap_effect(rows: Sequence[Mapping[str, Any]], *, cluster_key: str = "lifecycleId", resamples: int = 2000,
                     seed: int = 0, effect_key: str = "effect", confidence_level: float = .95) -> dict[str, Any]:
    """Bootstrap per-row precomputed effects by lifecycle/symbol cluster, never snapshot."""
    _confidence_indices(1, confidence_level)
    if cluster_key not in {"lifecycleId", "symbol"}:
        raise ValueError("Snapshot bootstrap Stage8'de desteklenmez.")
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        identity = row.get("identity", row)
        groups[str(identity[cluster_key])].append(row)
    keys = sorted(groups)
    if len(keys) < 2:
        return {"ci": None, "reason": "INSUFFICIENT_CLUSTERS", "clusterUnit": cluster_key, "resamples": resamples, "seed": seed, "confidenceLevel": float(confidence_level)}
    rng = random.Random(seed); samples: list[float] = []
    for _ in range(resamples):
        selected = [groups[rng.choice(keys)] for _ in keys]
        values = [float(row[effect_key]) for group in selected for row in group if _finite(row.get(effect_key)) is not None]
        if values: samples.append(sum(values) / len(values))
    if not samples:
        return {"ci": None, "reason": "NO_FINITE_EFFECT", "clusterUnit": cluster_key, "resamples": resamples, "seed": seed, "confidenceLevel": float(confidence_level)}
    samples.sort(); low_index, high_index = _confidence_indices(len(samples), confidence_level)
    return {"ci": [samples[low_index], samples[high_index]], "reason": None, "clusterUnit": cluster_key, "resamples": resamples, "seed": seed, "confidenceLevel": float(confidence_level)}


def bootstrap_binary_risk_difference(*, selected: Sequence[bool], labels: Sequence[bool], weights: Sequence[float], lifecycle_ids: Sequence[str], resamples: int = 2000, seed: int = 0, confidence_level: float = .95) -> dict[str, Any]:
    """Recompute the actual binary risk-difference in every lifecycle resample."""
    _confidence_indices(1, confidence_level)
    if not (len(selected) == len(labels) == len(weights) == len(lifecycle_ids)):
        raise ValueError("bootstrap binary arrays aynı uzunlukta olmalıdır.")
    groups: dict[str, list[int]] = defaultdict(list)
    for index, lifecycle_id in enumerate(lifecycle_ids): groups[str(lifecycle_id)].append(index)
    keys = sorted(groups)
    if len(keys) < 2:
        return {"ci": None, "reason": "INSUFFICIENT_CLUSTERS", "clusterUnit": "lifecycleId", "resamples": resamples, "seed": seed, "metric": "riskDifference", "confidenceLevel": float(confidence_level)}
    rng = random.Random(seed); values: list[float] = []
    for _ in range(resamples):
        indices = [index for key in (rng.choice(keys) for _ in keys) for index in groups[key]]
        metrics = binary_metrics(selected=[selected[i] for i in indices], labels=[labels[i] for i in indices], weights=[weights[i] for i in indices])
        value = metrics["riskDifference"]
        if value is not None: values.append(float(value))
    if not values:
        return {"ci": None, "reason": "NO_FINITE_EFFECT", "clusterUnit": "lifecycleId", "resamples": resamples, "seed": seed, "metric": "riskDifference", "confidenceLevel": float(confidence_level)}
    values.sort()
    low_index, high_index = _confidence_indices(len(values), confidence_level)
    return {"ci": [values[low_index], values[high_index]], "reason": None, "clusterUnit": "lifecycleId", "resamples": resamples, "seed": seed, "metric": "riskDifference", "confidenceLevel": float(confidence_level)}


def bootstrap_continuous_mean_difference(*, selected: Sequence[bool], values: Sequence[float],
                                         weights: Sequence[float], lifecycle_ids: Sequence[str],
                                         resamples: int = 2000, seed: int = 0,
                                         confidence_level: float = .95) -> dict[str, Any]:
    """Recompute continuous_metrics.meanDifference per lifecycle resample."""
    _confidence_indices(1, confidence_level)
    if not (len(selected) == len(values) == len(weights) == len(lifecycle_ids)):
        raise ValueError("bootstrap continuous arrays aynı uzunlukta olmalıdır.")
    groups: dict[str, list[int]] = defaultdict(list)
    for index, lifecycle_id in enumerate(lifecycle_ids):
        groups[str(lifecycle_id)].append(index)
    keys = sorted(groups)
    if len(keys) < 2:
        return {"ci": None, "reason": "INSUFFICIENT_CLUSTERS", "clusterUnit": "lifecycleId", "resamples": resamples, "seed": seed, "metric": "meanDifference", "confidenceLevel": float(confidence_level)}
    rng = random.Random(seed); effects: list[float] = []
    for _ in range(resamples):
        indices = [index for key in (rng.choice(keys) for _ in keys) for index in groups[key]]
        metric = continuous_metrics(
            selected=[selected[i] for i in indices], values=[values[i] for i in indices],
            weights=[weights[i] for i in indices],
        )["meanDifference"]
        if metric is not None:
            effects.append(float(metric))
    if not effects:
        return {"ci": None, "reason": "NO_FINITE_EFFECT", "clusterUnit": "lifecycleId", "resamples": resamples, "seed": seed, "metric": "meanDifference", "confidenceLevel": float(confidence_level)}
    effects.sort()
    low_index, high_index = _confidence_indices(len(effects), confidence_level)
    return {"ci": [effects[low_index], effects[high_index]], "reason": None, "clusterUnit": "lifecycleId", "resamples": resamples, "seed": seed, "metric": "meanDifference", "confidenceLevel": float(confidence_level)}
