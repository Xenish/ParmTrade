"""Pre-registered Stage-4 liquidity incremental-information protocol.

This module freezes comparison/target/split boundaries.  Model fitting lives in
``liquidity_oof`` and remains an offline research operation.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from typing import Any, Mapping, Sequence

from .dataset import value_at
from .registry import FEATURE_REGISTRY, LABEL_REGISTRY


LIQUIDITY_PROTOCOL_VERSION = "1.1"

COHORT_PREDICATE_PATHS = (
    "feature.scannerEligibilityAtTime.passesPriceGate",
    "feature.scannerEligibilityAtTime.passesAtrPctGate",
    "feature.scannerEligibilityAtTime.passesRvolGate",
    "feature.scannerEligibilityAtTime.passesNormalizedMoveGate",
)

MODEL_FEATURE_SETS: dict[str, tuple[str, ...]] = {
    "MODEL_A": (
        "priceChange1hPct", "atrPct1h", "relativeVolume15m", "normalizedMove1h",
    ),
    "MODEL_B": (
        "priceChange1hPct", "atrPct1h", "relativeVolume15m", "normalizedMove1h",
        "resistanceDistanceAtr15m", "supportDistanceAtr15m",
        "insideResistance15m", "insideSupport15m",
        "resistanceDistanceAtr1h", "supportDistanceAtr1h",
    ),
    "MODEL_C": (
        "priceChange1hPct", "atrPct1h", "relativeVolume15m", "normalizedMove1h",
        "resistanceDistanceAtr15m", "supportDistanceAtr15m",
        "insideResistance15m", "insideSupport15m",
        "resistanceDistanceAtr1h", "supportDistanceAtr1h",
        "insideBearishFvg15m", "insideBullishFvg15m",
        "actionableBullishFvgCount15m", "actionableBearishFvgCount15m",
    ),
    "MODEL_D": (
        "priceChange1hPct", "atrPct1h", "relativeVolume15m", "normalizedMove1h",
        "resistanceDistanceAtr15m", "supportDistanceAtr15m",
        "insideResistance15m", "insideSupport15m",
        "resistanceDistanceAtr1h", "supportDistanceAtr1h",
        "insideBearishFvg15m", "insideBullishFvg15m",
        "actionableBullishFvgCount15m", "actionableBearishFvgCount15m",
        "liquidity.buySideDistanceAtr15m", "liquidity.sellSideDistanceAtr15m",
        "liquidity.buySideSweep15m", "liquidity.sellSideSweep15m",
        "liquidity.buySideReclaim15m", "liquidity.sellSideReclaim15m",
        "liquidity.barsSinceBuySideSweep15m", "liquidity.barsSinceSellSideSweep15m",
        "liquidity.buySideDistanceAtr1h", "liquidity.sellSideDistanceAtr1h",
        "liquidity.buySideSweep1h", "liquidity.sellSideSweep1h",
        "liquidity.buySideReclaim1h", "liquidity.sellSideReclaim1h",
        "liquidity.barsSinceBuySideSweep1h", "liquidity.barsSinceSellSideSweep1h",
        "liquidity.buySideTaken15m", "liquidity.sellSideTaken15m",
        "liquidity.buySideTaken1h", "liquidity.sellSideTaken1h",
    ),
}

TARGET_SPECS: dict[str, dict[str, Any]] = {
    "MFE_GE_1": {"source": "longThresholdHits.1pct.hit", "operator": "IDENTITY_BOOL"},
    "MFE_GE_3": {"source": "longThresholdHits.3pct.hit", "operator": "IDENTITY_BOOL"},
    "TP3_BEFORE_SL3": {
        "sources": (
            "longThresholdHits.3pct.firstHitObservedAtMs",
            "shortThresholdHits.3pct.firstHitObservedAtMs",
        ),
        "operator": "FIRST_HIT_ORDER",
        "takeProfitPct": 3.0, "stopLossPct": 3.0, "ambiguityPolicy": "EXCLUDE_SAME_BAR",
    },
    "SL3_BEFORE_TP3": {
        "sources": (
            "longThresholdHits.3pct.firstHitObservedAtMs",
            "shortThresholdHits.3pct.firstHitObservedAtMs",
        ),
        "operator": "FIRST_HIT_ORDER_INVERSE",
        "takeProfitPct": 3.0, "stopLossPct": 3.0, "ambiguityPolicy": "EXCLUDE_SAME_BAR",
    },
    "MAE_LE_NEG_5": {
        "source": "remainingTrackedPath.remainingLongMaePct", "operator": "LE", "threshold": -5.0,
    },
    "MAE_LE_NEG_10": {
        "source": "remainingTrackedPath.remainingLongMaePct", "operator": "LE", "threshold": -10.0,
    },
}

PRE_REGISTERED_HYPOTHESES = (
    {
        "hypothesisId": "LIQ-H1", "productionRule": False,
        "context": ("liquidity.buySideReclaim1h", "resistanceDistanceAtr1h"),
        "expectedEffect": "LOWER_LONG_CONTINUATION_QUALITY",
    },
    {
        "hypothesisId": "LIQ-H2", "productionRule": False,
        "context": ("liquidity.sellSideReclaim1h", "supportDistanceAtr1h"),
        "expectedEffect": "HIGHER_LONG_CONTINUATION_QUALITY",
    },
    {
        "hypothesisId": "LIQ-H3", "productionRule": False,
        "context": ("liquidity.buySideDistanceAtr1h",),
        "expectedEffect": "NEARER_BUY_SIDE_REDUCES_MOVEMENT_ROOM",
    },
    {
        "hypothesisId": "LIQ-H4", "productionRule": False,
        "context": ("LIQUIDITY_TAKEN", "LIQUIDITY_SWEPT_AND_RECLAIMED"),
        "features": (
            "liquidity.buySideTaken15m", "liquidity.sellSideTaken15m",
            "liquidity.buySideTaken1h", "liquidity.sellSideTaken1h",
            "liquidity.buySideReclaim15m", "liquidity.sellSideReclaim15m",
            "liquidity.buySideReclaim1h", "liquidity.sellSideReclaim1h",
        ),
        "expectedEffect": "OUTCOME_DISTRIBUTIONS_DIFFER",
    },
)


def _identity(row: Mapping[str, Any], field: str) -> Any:
    nested = row.get("identity")
    if isinstance(nested, Mapping) and field in nested:
        return nested[field]
    return row.get(field)


def _quality_ok(row: Mapping[str, Any], dependency: str | None) -> bool:
    if dependency is None:
        return True
    family, expected = dependency.split("=", 1)
    candidates = (
        f"label.labelQuality.{family}", f"label.{family}.quality",
        f"derived.derivedQuality.{family}", f"derived.{family}.quality",
    )
    return any(value_at(row, path) == expected for path in candidates)


def materialize_target(row: Mapping[str, Any], target_name: str) -> bool | None:
    """Return a pre-registered binary target, excluding unavailable/ambiguous labels."""
    spec = TARGET_SPECS[target_name]
    sources = spec.get("sources", (spec.get("source"),))
    for source in sources:
        item = LABEL_REGISTRY[source]
        if not _quality_ok(row, item.quality_dependency):
            return None
    values = [value_at(row, LABEL_REGISTRY[source].path) for source in sources]
    operator = spec["operator"]
    if operator == "IDENTITY_BOOL":
        return values[0] if isinstance(values[0], bool) else None
    if operator == "LE":
        value = values[0]
        return bool(float(value) <= float(spec["threshold"])) if isinstance(value, (int, float)) else None
    if operator in {"FIRST_HIT_ORDER", "FIRST_HIT_ORDER_INVERSE"}:
        take_profit_ms, stop_loss_ms = values
        if take_profit_ms is None and stop_loss_ms is None:
            return False
        if take_profit_ms is not None and stop_loss_ms is not None:
            if int(take_profit_ms) == int(stop_loss_ms):
                return None
            tp_first = int(take_profit_ms) < int(stop_loss_ms)
        else:
            tp_first = take_profit_ms is not None
        return tp_first if operator == "FIRST_HIT_ORDER" else not tp_first
    raise ValueError(f"Desteklenmeyen liquidity target operator: {operator}")


def select_four_filter_lifecycle_rows(
    snapshot_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Select exactly one causal entry snapshot per lifecycle, then apply the four gates."""
    by_lifecycle: dict[str, list[Mapping[str, Any]]] = {}
    for row in snapshot_rows:
        lifecycle = _identity(row, "lifecycleId")
        if isinstance(lifecycle, str) and lifecycle:
            by_lifecycle.setdefault(lifecycle, []).append(row)
    entry_rows = []
    for lifecycle in sorted(by_lifecycle):
        entry_rows.append(min(
            by_lifecycle[lifecycle],
            key=lambda row: (
                int(_identity(row, "minutesSinceEntry") or 0),
                int(_identity(row, "analysisTimeMs") or 0),
                str(_identity(row, "pathSnapshotId") or ""),
            ),
        ))
    predicates_materialized = [
        row for row in entry_rows
        if all(isinstance(value_at(row, path), bool) for path in COHORT_PREDICATE_PATHS)
    ]
    cohort = [
        row for row in predicates_materialized
        if row.get("sourceQuality", "COMPLETE") == "COMPLETE"
        and all(value_at(row, path) is True for path in COHORT_PREDICATE_PATHS)
    ]
    return {
        "entryRows": entry_rows,
        "predicatesMaterializedRows": predicates_materialized,
        "cohortRows": cohort,
    }


def validate_liquidity_protocol() -> None:
    names = tuple(MODEL_FEATURE_SETS)
    if names != ("MODEL_A", "MODEL_B", "MODEL_C", "MODEL_D"):
        raise ValueError("Liquidity model comparison sırası bozuk.")
    previous: set[str] = set()
    for name in names:
        current = set(MODEL_FEATURE_SETS[name])
        if not previous.issubset(current):
            raise ValueError(f"{name} önceki model feature set'ini içermiyor.")
        for feature in current:
            if feature not in FEATURE_REGISTRY:
                raise ValueError(f"Protocol registry dışı feature içeriyor: {feature}")
        previous = current
    if set(TARGET_SPECS) != {
        "MFE_GE_1", "MFE_GE_3", "TP3_BEFORE_SL3", "SL3_BEFORE_TP3",
        "MAE_LE_NEG_5", "MAE_LE_NEG_10",
    }:
        raise ValueError("Liquidity target contract bozuk.")
    if any(item.get("productionRule") is not False for item in PRE_REGISTERED_HYPOTHESES):
        raise ValueError("Stage-4 hypotheses production rule olamaz.")
    for target in TARGET_SPECS.values():
        sources = target.get("sources", (target.get("source"),))
        for source in sources:
            if source not in LABEL_REGISTRY:
                raise ValueError(f"Protocol registry dışı label içeriyor: {source}")
    model_d = set(MODEL_FEATURE_SETS["MODEL_D"])
    for hypothesis in PRE_REGISTERED_HYPOTHESES:
        feature_names = hypothesis.get("features", hypothesis.get("context", ()))
        for feature in feature_names:
            if feature in FEATURE_REGISTRY and feature not in model_d:
                raise ValueError(f"{hypothesis['hypothesisId']} Model D dışı feature içeriyor: {feature}")


def _fold_hash(symbol: str) -> str:
    return hashlib.sha256(symbol.encode("utf-8")).hexdigest()


def build_group_kfold_assignments(
    rows: Sequence[Mapping[str, Any]], *, n_splits: int = 5,
) -> list[dict[str, Any]]:
    """Deterministic GroupKFold equivalent with ``group = symbol``."""
    if n_splits < 2:
        raise ValueError("GroupKFold n_splits >= 2 olmalıdır.")
    by_symbol: dict[str, list[str]] = {}
    for row in rows:
        symbol = _identity(row, "symbol")
        lifecycle = _identity(row, "lifecycleId")
        if not isinstance(symbol, str) or not symbol or not isinstance(lifecycle, str) or not lifecycle:
            raise ValueError("GroupKFold row symbol/lifecycleId gerektirir.")
        by_symbol.setdefault(symbol, []).append(lifecycle)
    if len(by_symbol) < n_splits:
        raise ValueError("GroupKFold için yeterli unique symbol yok.")
    folds = [{"symbols": [], "lifecycleIds": []} for _ in range(n_splits)]
    ordered = sorted(by_symbol, key=lambda symbol: (-len(by_symbol[symbol]), _fold_hash(symbol), symbol))
    for symbol in ordered:
        target = min(
            range(n_splits),
            key=lambda index: (len(folds[index]["lifecycleIds"]), len(folds[index]["symbols"]), index),
        )
        folds[target]["symbols"].append(symbol)
        folds[target]["lifecycleIds"].extend(sorted(set(by_symbol[symbol])))
    all_symbols = set(by_symbol)
    output = []
    for index, fold in enumerate(folds):
        test_symbols = sorted(fold["symbols"])
        train_symbols = sorted(all_symbols - set(test_symbols))
        output.append({
            "fold": index,
            "groupField": "symbol",
            "trainSymbols": train_symbols,
            "testSymbols": test_symbols,
            "trainLifecycleIds": sorted({
                lifecycle for symbol in train_symbols for lifecycle in by_symbol[symbol]
            }),
            "testLifecycleIds": sorted(set(fold["lifecycleIds"])),
            "symbolOverlapCount": len(set(train_symbols) & set(test_symbols)),
        })
    return output


def build_nested_groupkfold_plan(
    rows: Sequence[Mapping[str, Any]], *, outer_splits: int = 5, inner_splits: int = 4,
) -> dict[str, Any]:
    outer = build_group_kfold_assignments(rows, n_splits=outer_splits)
    plans = []
    for fold in outer:
        train_lifecycles = set(fold["trainLifecycleIds"])
        outer_train = [row for row in rows if _identity(row, "lifecycleId") in train_lifecycles]
        inner = build_group_kfold_assignments(outer_train, n_splits=inner_splits)
        plans.append({
            "outerFold": fold,
            "innerFolds": inner,
            "featureSelectionScope": "INNER_TRAIN_ONLY",
            "thresholdSelectionScope": "INNER_TRAIN_ONLY",
            "modelEvaluationScope": "OUTER_TEST_ONLY",
        })
    return {
        "protocolVersion": LIQUIDITY_PROTOCOL_VERSION,
        "splitter": "NESTED_GROUP_KFOLD",
        "groupField": "symbol",
        "outerSplits": outer_splits,
        "innerSplits": inner_splits,
        "folds": plans,
    }


def assess_model_d_data_readiness(
    snapshot_rows: Sequence[Mapping[str, Any]], *, minimum_symbols: int = 5,
    minimum_lifecycles: int = 30, minimum_positive_count: int = 10,
    minimum_negative_count: int = 10, outer_splits: int = 5, inner_splits: int = 4,
) -> dict[str, Any]:
    """Hard-gate claims until the full lifecycle dataset contract is usable."""
    selected = select_four_filter_lifecycle_rows(snapshot_rows)
    entry_rows = selected["entryRows"]
    cohort_rows = selected["cohortRows"]
    liquidity_features = sorted(
        set(MODEL_FEATURE_SETS["MODEL_D"]) - set(MODEL_FEATURE_SETS["MODEL_C"])
    )
    all_features = MODEL_FEATURE_SETS["MODEL_D"]
    usable = Counter()
    for row in cohort_rows:
        for feature in all_features:
            item = FEATURE_REGISTRY[feature]
            if value_at(row, item.path) is not None:
                usable[feature] += 1
    symbols = sorted({str(_identity(row, "symbol")) for row in cohort_rows if _identity(row, "symbol")})
    missing = [feature for feature in liquidity_features if usable[feature] == 0]
    missing_model_features = [feature for feature in all_features if usable[feature] == 0]
    target_support = {}
    target_symbols = {}
    for target_name in TARGET_SPECS:
        labeled = [(row, materialize_target(row, target_name)) for row in cohort_rows]
        values = [(row, value) for row, value in labeled if value is not None]
        positives = sum(value is True for _row, value in values)
        negatives = sum(value is False for _row, value in values)
        target_support[target_name] = {
            "usable": len(values), "positive": positives, "negative": negatives,
        }
        target_symbols[target_name] = len({str(_identity(row, "symbol")) for row, _value in values})
    reasons = []
    if len(selected["predicatesMaterializedRows"]) != len(entry_rows):
        reasons.append("COHORT_PREDICATES_NOT_MATERIALIZED")
    if not cohort_rows:
        reasons.append("NO_FOUR_FILTER_COHORT")
    if len(symbols) < minimum_symbols:
        reasons.append("INSUFFICIENT_UNIQUE_SYMBOLS")
    if missing:
        reasons.append("LIQUIDITY_FEATURES_NOT_MATERIALIZED")
    if missing_model_features:
        reasons.append("MODEL_FEATURES_NOT_MATERIALIZED")
    if len(cohort_rows) < minimum_lifecycles:
        reasons.append("INSUFFICIENT_LIFECYCLE_SUPPORT")
    if any(
        support["positive"] < minimum_positive_count
        or support["negative"] < minimum_negative_count
        for support in target_support.values()
    ):
        reasons.append("INSUFFICIENT_TARGET_CLASS_SUPPORT")
    if any(count < outer_splits for count in target_symbols.values()):
        reasons.append("TARGET_GROUP_FOLDS_NOT_FEASIBLE")
    if len(symbols) >= outer_splits:
        try:
            build_nested_groupkfold_plan(
                cohort_rows, outer_splits=outer_splits, inner_splits=inner_splits,
            )
        except ValueError:
            reasons.append("NESTED_GROUP_FOLDS_NOT_FEASIBLE")
    else:
        reasons.append("NESTED_GROUP_FOLDS_NOT_FEASIBLE")
    reasons = list(dict.fromkeys(reasons))
    ready = not reasons
    return {
        "protocolVersion": LIQUIDITY_PROTOCOL_VERSION,
        "status": "READY" if ready else "PENDING_DATA",
        "rowCount": len(snapshot_rows),
        "entryLifecycleCount": len(entry_rows),
        "cohortPredicateMaterializedCount": len(selected["predicatesMaterializedRows"]),
        "fourFilterCohortLifecycleCount": len(cohort_rows),
        "minimumLifecycleCount": minimum_lifecycles,
        "uniqueSymbolCount": len(symbols),
        "minimumUniqueSymbols": minimum_symbols,
        "modelFeatureNonNullCounts": {feature: usable[feature] for feature in all_features},
        "liquidityFeatureNonNullCounts": {feature: usable[feature] for feature in liquidity_features},
        "missingLiquidityFeatures": missing,
        "missingModelFeatures": missing_model_features,
        "targetSupport": target_support,
        "targetUsableSymbolCounts": target_symbols,
        "minimumPositiveCountPerTarget": minimum_positive_count,
        "minimumNegativeCountPerTarget": minimum_negative_count,
        "foldContract": {"outerSplits": outer_splits, "innerSplits": inner_splits, "group": "symbol"},
        "reasonCodes": reasons,
        "modelDVsModelCAllowed": ready,
        "productionPromotionAllowed": False,
    }


def protocol_manifest() -> dict[str, Any]:
    validate_liquidity_protocol()
    manifest = {
        "protocolVersion": LIQUIDITY_PROTOCOL_VERSION,
        "cohort": "FOUR_FILTER_PASSING_LIFECYCLES",
        "cohortPredicate": {
            "scannerEligibilityAtTime.passesPriceGate": True,
            "scannerEligibilityAtTime.passesAtrPctGate": True,
            "scannerEligibilityAtTime.passesRvolGate": True,
            "scannerEligibilityAtTime.passesNormalizedMoveGate": True,
        },
        "observationUnit": "ONE_ENTRY_SNAPSHOT_PER_LIFECYCLE",
        "models": {key: list(value) for key, value in MODEL_FEATURE_SETS.items()},
        "targets": TARGET_SPECS,
        "split": {
            "type": "NESTED_GROUP_KFOLD", "group": "symbol",
            "featureSelection": "INNER_TRAIN_ONLY",
            "thresholdSelection": "INNER_TRAIN_ONLY",
            "evaluation": "OUTER_TEST_ONLY",
        },
        "execution": {
            "runner": "post_entry_research.analysis_lab.liquidity_oof.run_nested_oof_model_comparison",
            "estimator": "DETERMINISTIC_RIDGE_LOGISTIC",
            "missingValuePolicy": "TRAIN_FOLD_MEDIAN",
            "hyperparameterSelection": "INNER_GROUP_KFOLD",
            "probabilityThresholdSelection": "INNER_GROUP_KFOLD",
        },
        "hypotheses": list(PRE_REGISTERED_HYPOTHESES),
        "acceptance": {
            "comparison": "MODEL_D_VS_MODEL_C",
            "evidence": "OUT_OF_FOLD_INCREMENTAL_INFORMATION",
            "minimumImportantTargets": 1,
            "inSampleOnlyAccepted": False,
            "automaticProductionPromotion": False,
        },
    }
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False)
    manifest["protocolHash"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return manifest


__all__ = [
    "LIQUIDITY_PROTOCOL_VERSION", "MODEL_FEATURE_SETS", "TARGET_SPECS",
    "PRE_REGISTERED_HYPOTHESES", "validate_liquidity_protocol",
    "build_group_kfold_assignments", "build_nested_groupkfold_plan",
    "COHORT_PREDICATE_PATHS", "materialize_target", "select_four_filter_lifecycle_rows",
    "assess_model_d_data_readiness", "protocol_manifest",
]
