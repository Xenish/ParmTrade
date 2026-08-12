"""Executable, dependency-free nested OOF evaluation for the liquidity protocol.

This is an offline research runner.  It cannot promote a scanner rule and it
never imports into the production scanner path.
"""
from __future__ import annotations

import hashlib
import json
import math
from statistics import median
from typing import Any, Mapping, Sequence

from .dataset import value_at
from .liquidity_protocol import (
    LIQUIDITY_PROTOCOL_VERSION,
    MODEL_FEATURE_SETS,
    TARGET_SPECS,
    _identity,
    assess_model_d_data_readiness,
    build_nested_groupkfold_plan,
    materialize_target,
    protocol_manifest,
    select_four_filter_lifecycle_rows,
)
from .registry import FEATURE_REGISTRY


DEFAULT_L2_CANDIDATES = (0.01, 0.1, 1.0)
DEFAULT_THRESHOLD_CANDIDATES = (0.40, 0.45, 0.50, 0.55, 0.60)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


def _raw_matrix(rows: Sequence[Mapping[str, Any]], features: Sequence[str]) -> list[list[float | None]]:
    return [
        [_number(value_at(row, FEATURE_REGISTRY[name].path)) for name in features]
        for row in rows
    ]


def _fit_transform(
    train_rows: Sequence[Mapping[str, Any]], test_rows: Sequence[Mapping[str, Any]],
    features: Sequence[str],
) -> tuple[list[list[float]], list[list[float]], list[str], dict[str, Any]]:
    train_raw, test_raw = _raw_matrix(train_rows, features), _raw_matrix(test_rows, features)
    selected, medians, means, scales = [], [], [], []
    for index, name in enumerate(features):
        observed = [row[index] for row in train_raw if row[index] is not None]
        if not observed:
            continue
        fill = float(median(observed))
        filled = [fill if row[index] is None else float(row[index]) for row in train_raw]
        mean = sum(filled) / len(filled)
        variance = sum((value - mean) ** 2 for value in filled) / len(filled)
        if variance <= 1e-18:
            continue
        selected.append((index, name)); medians.append(fill); means.append(mean); scales.append(math.sqrt(variance))

    def transform(raw: Sequence[Sequence[float | None]]) -> list[list[float]]:
        output = []
        for row in raw:
            output.append([
                ((medians[position] if row[index] is None else float(row[index])) - means[position])
                / scales[position]
                for position, (index, _name) in enumerate(selected)
            ])
        return output

    metadata = {
        "selectedFeatures": [name for _index, name in selected],
        "droppedNoSignalFeatures": [name for name in features if name not in {item[1] for item in selected}],
        "imputation": "TRAIN_FOLD_MEDIAN", "scaling": "TRAIN_FOLD_ZSCORE",
    }
    return transform(train_raw), transform(test_raw), metadata["selectedFeatures"], metadata


def _sigmoid(value: float) -> float:
    if value >= 0:
        exp = math.exp(-min(value, 709.0))
        return 1.0 / (1.0 + exp)
    exp = math.exp(max(value, -709.0))
    return exp / (1.0 + exp)


def _fit_logistic(x: Sequence[Sequence[float]], y: Sequence[bool], *, l2: float) -> list[float]:
    width = len(x[0]) if x else 0
    weights = [0.0] * (width + 1)
    if not x:
        return weights
    learning_rate = 0.15
    for iteration in range(500):
        gradient = [0.0] * len(weights)
        for row, target in zip(x, y):
            error = _sigmoid(weights[0] + sum(w * v for w, v in zip(weights[1:], row))) - float(target)
            gradient[0] += error
            for index, value in enumerate(row, 1):
                gradient[index] += error * value
        count = float(len(x))
        gradient[0] /= count
        for index in range(1, len(weights)):
            gradient[index] = gradient[index] / count + l2 * weights[index]
        step = learning_rate / math.sqrt(1.0 + iteration / 50.0)
        updated = [weight - step * grad for weight, grad in zip(weights, gradient)]
        if max(abs(left - right) for left, right in zip(updated, weights)) < 1e-9:
            weights = updated
            break
        weights = updated
    return weights


def _predict(x: Sequence[Sequence[float]], weights: Sequence[float]) -> list[float]:
    return [_sigmoid(weights[0] + sum(w * v for w, v in zip(weights[1:], row))) for row in x]


def _metrics(targets: Sequence[bool], probabilities: Sequence[float], threshold: float) -> dict[str, float | int]:
    if not targets:
        raise ValueError("OOF metric için label yok.")
    predictions = [value >= threshold for value in probabilities]
    tp = sum(pred and truth for pred, truth in zip(predictions, targets))
    tn = sum(not pred and not truth for pred, truth in zip(predictions, targets))
    positives = sum(targets); negatives = len(targets) - positives
    tpr = tp / positives if positives else 0.0
    tnr = tn / negatives if negatives else 0.0
    clipped = [min(max(value, 1e-12), 1.0 - 1e-12) for value in probabilities]
    return {
        "count": len(targets), "positiveCount": positives, "negativeCount": negatives,
        "accuracy": sum(left == right for left, right in zip(predictions, targets)) / len(targets),
        "balancedAccuracy": (tpr + tnr) / 2.0,
        "brierScore": sum((value - float(target)) ** 2 for value, target in zip(probabilities, targets)) / len(targets),
        "logLoss": -sum(
            float(target) * math.log(value) + (1.0 - float(target)) * math.log(1.0 - value)
            for value, target in zip(clipped, targets)
        ) / len(targets),
    }


def _select_hyperparameters(
    rows: Sequence[Mapping[str, Any]], labels: Sequence[bool], features: Sequence[str],
    inner_folds: Sequence[Mapping[str, Any]], l2_candidates: Sequence[float],
    threshold_candidates: Sequence[float],
) -> tuple[float, float, list[dict[str, Any]]]:
    lifecycle_to_index = {str(_identity(row, "lifecycleId")): index for index, row in enumerate(rows)}
    trials = []
    for l2 in l2_candidates:
        fold_targets, fold_probabilities = [], []
        for fold in inner_folds:
            train_indices = [lifecycle_to_index[item] for item in fold["trainLifecycleIds"] if item in lifecycle_to_index]
            test_indices = [lifecycle_to_index[item] for item in fold["testLifecycleIds"] if item in lifecycle_to_index]
            train_rows = [rows[index] for index in train_indices]
            test_rows = [rows[index] for index in test_indices]
            x_train, x_test, _selected, _metadata = _fit_transform(train_rows, test_rows, features)
            weights = _fit_logistic(x_train, [labels[index] for index in train_indices], l2=float(l2))
            fold_targets.extend(labels[index] for index in test_indices)
            fold_probabilities.extend(_predict(x_test, weights))
        for threshold in threshold_candidates:
            score = _metrics(fold_targets, fold_probabilities, float(threshold))
            trials.append({"l2": float(l2), "threshold": float(threshold), "metrics": score})
    best = min(
        trials,
        key=lambda item: (
            -float(item["metrics"]["balancedAccuracy"]),
            float(item["metrics"]["brierScore"]), item["l2"], abs(item["threshold"] - 0.5), item["threshold"],
        ),
    )
    return best["l2"], best["threshold"], trials


def _run_one(
    rows: Sequence[Mapping[str, Any]], target_name: str, model_name: str,
    *, outer_splits: int, inner_splits: int, l2_candidates: Sequence[float],
    threshold_candidates: Sequence[float],
) -> dict[str, Any]:
    labeled = [(row, materialize_target(row, target_name)) for row in rows]
    usable = [(row, value) for row, value in labeled if value is not None]
    target_rows = [row for row, _value in usable]
    labels = [bool(value) for _row, value in usable]
    plan = build_nested_groupkfold_plan(target_rows, outer_splits=outer_splits, inner_splits=inner_splits)
    lifecycle_to_index = {str(_identity(row, "lifecycleId")): index for index, row in enumerate(target_rows)}
    oof = []
    folds = []
    features = MODEL_FEATURE_SETS[model_name]
    for item in plan["folds"]:
        outer = item["outerFold"]
        train_indices = [lifecycle_to_index[value] for value in outer["trainLifecycleIds"]]
        test_indices = [lifecycle_to_index[value] for value in outer["testLifecycleIds"]]
        train_rows = [target_rows[index] for index in train_indices]
        test_rows = [target_rows[index] for index in test_indices]
        train_labels = [labels[index] for index in train_indices]
        l2, threshold, trials = _select_hyperparameters(
            train_rows, train_labels, features, item["innerFolds"], l2_candidates, threshold_candidates,
        )
        x_train, x_test, selected, preprocessing = _fit_transform(train_rows, test_rows, features)
        weights = _fit_logistic(x_train, train_labels, l2=l2)
        probabilities = _predict(x_test, weights)
        for index, probability in zip(test_indices, probabilities):
            oof.append({
                "lifecycleId": str(_identity(target_rows[index], "lifecycleId")),
                "symbol": str(_identity(target_rows[index], "symbol")),
                "target": labels[index], "probability": probability, "threshold": threshold,
                "outerFold": outer["fold"],
            })
        folds.append({
            "outerFold": outer["fold"], "trainSymbols": outer["trainSymbols"],
            "testSymbols": outer["testSymbols"], "symbolOverlapCount": outer["symbolOverlapCount"],
            "selectedL2": l2, "selectedThreshold": threshold,
            "selectedFeatures": selected, "preprocessing": preprocessing,
            "innerTrialCount": len(trials),
            "selectionScope": "INNER_GROUP_KFOLD", "evaluationScope": "OUTER_TEST_ONLY",
        })
    oof.sort(key=lambda row: row["lifecycleId"])
    metrics = _metrics(
        [row["target"] for row in oof], [row["probability"] for row in oof], 0.5,
    )
    metrics["classificationThresholdPolicy"] = "PER_OUTER_FOLD_INNER_SELECTED"
    predictions = [row["probability"] >= row["threshold"] for row in oof]
    targets = [row["target"] for row in oof]
    positives, negatives = sum(targets), len(targets) - sum(targets)
    tp = sum(pred and truth for pred, truth in zip(predictions, targets))
    tn = sum(not pred and not truth for pred, truth in zip(predictions, targets))
    metrics["selectedThresholdBalancedAccuracy"] = (
        (tp / positives if positives else 0.0) + (tn / negatives if negatives else 0.0)
    ) / 2.0
    return {"model": model_name, "target": target_name, "metrics": metrics, "folds": folds, "oof": oof}


def run_nested_oof_model_comparison(
    snapshot_rows: Sequence[Mapping[str, Any]], *, targets: Sequence[str] | None = None,
    outer_splits: int = 5, inner_splits: int = 4,
    minimum_lifecycles: int = 30, minimum_positive_count: int = 10,
    minimum_negative_count: int = 10,
    l2_candidates: Sequence[float] = DEFAULT_L2_CANDIDATES,
    threshold_candidates: Sequence[float] = DEFAULT_THRESHOLD_CANDIDATES,
) -> dict[str, Any]:
    """Run A--D nested GroupKFold evaluation after the strict readiness gate."""
    readiness = assess_model_d_data_readiness(
        snapshot_rows, minimum_symbols=outer_splits, minimum_lifecycles=minimum_lifecycles,
        minimum_positive_count=minimum_positive_count, minimum_negative_count=minimum_negative_count,
        outer_splits=outer_splits, inner_splits=inner_splits,
    )
    if readiness["status"] != "READY":
        raise ValueError(f"Liquidity OOF dataset READY değil: {readiness['reasonCodes']}")
    requested = list(TARGET_SPECS if targets is None else targets)
    unknown = sorted(set(requested) - set(TARGET_SPECS))
    if unknown:
        raise ValueError(f"Registry dışı liquidity target: {unknown}")
    cohort = select_four_filter_lifecycle_rows(snapshot_rows)["cohortRows"]
    results = {
        target: {
            model: _run_one(
                cohort, target, model, outer_splits=outer_splits, inner_splits=inner_splits,
                l2_candidates=l2_candidates, threshold_candidates=threshold_candidates,
            )
            for model in MODEL_FEATURE_SETS
        }
        for target in requested
    }
    incremental = {}
    for target, models in results.items():
        c, d = models["MODEL_C"]["metrics"], models["MODEL_D"]["metrics"]
        incremental[target] = {
            "balancedAccuracyDeltaDMinusC": d["selectedThresholdBalancedAccuracy"] - c["selectedThresholdBalancedAccuracy"],
            "brierImprovementCMinusD": c["brierScore"] - d["brierScore"],
            "logLossImprovementCMinusD": c["logLoss"] - d["logLoss"],
        }
    payload = {
        "protocolVersion": LIQUIDITY_PROTOCOL_VERSION,
        "protocolHash": protocol_manifest()["protocolHash"],
        "status": "COMPLETE", "researchOnly": True, "productionPromotionAllowed": False,
        "readiness": readiness, "targets": results, "modelDVsModelC": incremental,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    payload["resultHash"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return payload


__all__ = [
    "DEFAULT_L2_CANDIDATES", "DEFAULT_THRESHOLD_CANDIDATES",
    "run_nested_oof_model_comparison",
]
