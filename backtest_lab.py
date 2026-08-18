"""Read-only backtest analysis laboratory for ParmTrade artifacts.

The lab never changes scanner thresholds or source run artifacts. Lifecycle,
snapshot, and TP/SL universes are loaded and summarized independently.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import itertools
import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from artifact_catalog import artifact_exists, logical_artifact_sha256, open_artifact_text

LAB_VERSION = "1.1"
DEFAULT_SPLIT_RATIOS = {"DEVELOPMENT": 60, "VALIDATION": 20, "HOLDOUT": 20}
SAMPLE_SIZE_LEVELS = ((10, "VERY_LOW"), (30, "LOW"), (100, "MEDIUM"))
SCORE_NAMES = ("opportunity", "setupQuality", "risk", "confidence")
OUTCOME_HORIZONS = ("15m", "30m", "1h", "2h", "4h")
EXCURSION_HORIZONS = ("1h", "4h")
VERSION_FIELDS = (
    "schemaVersion", "modelVersion", "scoreVersion", "configHash",
    "snapshotOutcomeVersion", "tpSlSimulationVersion",
    "entryModelVersion", "costModelVersion",
)
BASE_VERSION_FIELDS = ("schemaVersion", "modelVersion", "scoreVersion", "configHash")
TP_SL_METADATA_FALLBACKS = {
    "1.0": {"entryModelVersion": "1.0", "costModelVersion": "NONE"},
}
MIXED_TP_SL_AGGREGATE_POLICY = "MIXED_STRATEGIES_DESCRIPTIVE_ONLY"
LOOKAHEAD_SENSITIVE_DIMENSIONS = ("latestBreakoutStatus",)

CALIBRATION_VERSION = "1.1"
CALIBRATION_POLICY_VERSION = "1.1-report-only"
CALIBRATION_DEFAULT_HORIZON = "1h"
CALIBRATION_MIN_UNIQUE_LIFECYCLES = 100
CALIBRATION_MIN_TRADING_DAYS = 5
CALIBRATION_MIN_SOURCE_EVALUATED_BY_SPLIT = {
    "DEVELOPMENT": 30, "VALIDATION": 10, "HOLDOUT": 10,
}
CALIBRATION_MIN_V2_SELECTED_BY_SPLIT = {
    "DEVELOPMENT": 30, "VALIDATION": 10, "HOLDOUT": 10,
}
CALIBRATION_SCORE_MISSING_RATE_MAX_PCT = 10.0
CALIBRATION_SCORE_SATURATION_MAX_PCT = 80.0
CALIBRATION_CORRELATION_WARNING_THRESHOLD = 0.85
CALIBRATION_SYMBOL_CONCENTRATION_MAX_PCT = 70.0
CALIBRATION_DAY_CONCENTRATION_MAX_PCT = 80.0
CALIBRATION_MIN_SCORE_UNIQUE_VALUES = 3
CALIBRATION_VALIDATION_POSITIVE_RATE_MAX_DECLINE_PP = 10.0
CALIBRATION_VALIDATION_MEDIAN_MAX_DECLINE_PCT = 0.50
CALIBRATION_HOLDOUT_POSITIVE_RATE_MAX_DECLINE_PP = 15.0
CALIBRATION_HOLDOUT_MEDIAN_MAX_DECLINE_PCT = 1.00
CALIBRATION_SETUP_THRESHOLDS = (40, 50, 60, 70, 80)
CALIBRATION_CONFIDENCE_THRESHOLDS = (40, 50, 60, 70, 80)
CALIBRATION_RISK_THRESHOLDS = (20, 30, 40, 50, 60, 70)
CALIBRATION_CANDIDATE_OBJECTIVE_ORDER = (
    "MAX_MEDIAN_RETURN",
    "MAX_POSITIVE_RATE",
    "MAX_AVERAGE_RETURN",
    "MIN_SYMBOL_CONCENTRATION",
    "MAX_EVALUATED_COUNT",
)
CALIBRATION_CANDIDATE_TIE_BREAK_ORDER = (
    "HIGHER_SETUP_MINIMUM",
    "HIGHER_CONFIDENCE_MINIMUM",
    "LOWER_RISK_MAXIMUM",
)
CALIBRATION_CANDIDATE_ELIGIBILITY_POPULATION = (
    "V2_SELECTED_EVALUATED_LIFECYCLES"
)
CALIBRATION_NO_ELIGIBLE_DEVELOPMENT_POLICY_BEHAVIOR = (
    "NO_V2_VALIDATION_OR_HOLDOUT_EVALUATION"
)
# Backward-compatible name for readers of early Stage 18 reports.
CALIBRATION_NO_ELIGIBLE_POLICY_BEHAVIOR = (
    CALIBRATION_NO_ELIGIBLE_DEVELOPMENT_POLICY_BEHAVIOR
)
CALIBRATION_SAMPLE_GATE_POPULATION = "V2_SELECTED_EVALUATED_LIFECYCLES"
CALIBRATION_FALLBACK_POLICY_ALLOWED = False
CALIBRATION_CONFIRMABLE_TYPES = (
    "QUALITY_BREAKOUT", "SPOT_LED_BREAKOUT", "BREAKOUT_RETEST", "SQUEEZE_SETUP",
)
CALIBRATION_BLOCKER_TAGS = (
    "OVEREXTENDED_MOVE", "OVEREXTENDED_FROM_BREAKOUT",
    "BUYER_ABSORPTION_RISK", "OVEREXTENDED_FROM_MEAN",
    "LONG_CROWDING", "FAILED_BREAKOUT", "DATA_INCOMPLETE",
    "FAILED_SETUP", "EXHAUSTION_RISK", "ABSORPTION_RISK",
)
CALIBRATION_OUTPUT_FILES = (
    "calibration_report.json", "migration_recommendation.json",
    "score_diagnostics.json", "legacy_vs_v2.json",
)
INPUT_FILES = (
    "run_metadata.json", "lifecycle_history.json", "outcome_results.json",
    "timeline.jsonl", "scan_results.json", "snapshot_outcomes.jsonl",
    "lifecycle_tp_sl_simulations.jsonl", "snapshot_tp_sl_simulations.jsonl",
)
GROUP_DIMENSIONS = (
    "opportunityScoreBucket", "setupQualityScoreBucket", "riskScoreBucket",
    "confidenceScoreBucket", "predictionOpportunityType",
    "effectiveOpportunityType", "marketPhaseCandidate", "effectiveMarketPhase",
    "opportunityType", "opportunityTags", "marketPhase", "setupType",
    "initialBreakoutStatus", "latestBreakoutStatus", "signalEvent",
    "entryModel", "tpSlScenario", "ambiguityPolicy", "tpSlStrategyKey",
    "hour", "symbol", "tradingDay", "snapshotPosition",
)


class LabError(RuntimeError):
    """Base error for invalid or incompatible analysis artifacts."""


class VersionIsolationError(LabError):
    """Raised when incompatible model/config contracts would be aggregated."""


def build_calibration_config(
        horizon: str, ratios: dict[str, int],
        correlation_threshold: float = CALIBRATION_CORRELATION_WARNING_THRESHOLD
        ) -> dict[str, Any]:
    """Return the versioned, report-only Stage 18 calibration policy."""
    minimum_v2 = copy.deepcopy(CALIBRATION_MIN_V2_SELECTED_BY_SPLIT)
    return {
        "calibrationVersion": CALIBRATION_VERSION,
        "candidatePolicyVersion": CALIBRATION_POLICY_VERSION,
        "horizon": horizon,
        "splitRatios": dict(ratios),
        "minimumSample": {
            "uniqueLifecycleCount": CALIBRATION_MIN_UNIQUE_LIFECYCLES,
            "uniqueTradingDayCount": CALIBRATION_MIN_TRADING_DAYS,
            "sourceOutcomeCoverageReferenceBySplit": copy.deepcopy(
                CALIBRATION_MIN_SOURCE_EVALUATED_BY_SPLIT
            ),
            "minimumV2SelectedEvaluatedBySplit": minimum_v2,
            "sampleGatePopulation": CALIBRATION_SAMPLE_GATE_POPULATION,
            "sourceOutcomeCoverage": {
                "reportedSeparately": True,
                "usedForV2SampleGate": False,
            },
        },
        "scoreQualityGates": {
            "maximumMissingRatePct": CALIBRATION_SCORE_MISSING_RATE_MAX_PCT,
            "maximumSaturationRatePct": CALIBRATION_SCORE_SATURATION_MAX_PCT,
            "minimumUniqueValues": CALIBRATION_MIN_SCORE_UNIQUE_VALUES,
            "correlationWarningThresholdAbs": correlation_threshold,
            "confidenceInterpretation": "DATA_RELIABILITY_NOT_WIN_PROBABILITY",
        },
        "performanceGates": {
            "maximumHoldoutBestSymbolContributionPct": (
                CALIBRATION_SYMBOL_CONCENTRATION_MAX_PCT
            ),
            "maximumHoldoutBestDayContributionPct": (
                CALIBRATION_DAY_CONCENTRATION_MAX_PCT
            ),
            "validationPositiveRateMaximumDeclinePctPoints": (
                CALIBRATION_VALIDATION_POSITIVE_RATE_MAX_DECLINE_PP
            ),
            "validationMedianReturnMaximumDeclinePct": (
                CALIBRATION_VALIDATION_MEDIAN_MAX_DECLINE_PCT
            ),
            "holdoutPositiveRateMaximumDeclinePctPoints": (
                CALIBRATION_HOLDOUT_POSITIVE_RATE_MAX_DECLINE_PP
            ),
            "holdoutMedianReturnMaximumDeclinePct": (
                CALIBRATION_HOLDOUT_MEDIAN_MAX_DECLINE_PCT
            ),
        },
        "candidateSearch": {
            "setupQualityThresholds": list(CALIBRATION_SETUP_THRESHOLDS),
            "confidenceThresholds": list(CALIBRATION_CONFIDENCE_THRESHOLDS),
            "riskThresholds": list(CALIBRATION_RISK_THRESHOLDS),
            "confirmableOpportunityTypes": list(CALIBRATION_CONFIRMABLE_TYPES),
            "blockerTags": list(CALIBRATION_BLOCKER_TAGS),
            "requiredDataQuality": "COMPLETE",
            "usesTotalScore": False,
            "optimizedOn": "DEVELOPMENT_ONLY",
            "validationUsedForSearch": False,
            "holdoutUsedForSearch": False,
            "objectiveOrder": list(CALIBRATION_CANDIDATE_OBJECTIVE_ORDER),
            "tieBreakOrder": list(CALIBRATION_CANDIDATE_TIE_BREAK_ORDER),
            "minimumV2SelectedEvaluatedBySplit": minimum_v2,
            "candidateEligibilityPopulation": (
                CALIBRATION_CANDIDATE_ELIGIBILITY_POPULATION
            ),
            "noEligibleDevelopmentPolicyBehavior": (
                CALIBRATION_NO_ELIGIBLE_DEVELOPMENT_POLICY_BEHAVIOR
            ),
            "fallbackPolicyAllowed": CALIBRATION_FALLBACK_POLICY_ALLOWED,
        },
        "migration": {
            "sampleGatePopulation": CALIBRATION_SAMPLE_GATE_POPULATION,
            "minimumV2SelectedEvaluatedBySplit": minimum_v2,
        },
        # Backward-compatible name used by early Stage 18 draft reports.
        "migrationGates": {
            "sampleGatePopulation": CALIBRATION_SAMPLE_GATE_POPULATION,
            "minimumV2SelectedEvaluatedBySplit": minimum_v2,
        },
        "productionDecisionImpact": "NONE_REPORT_ONLY",
    }


def build_calibration_config_hash(
        config_or_horizon: dict[str, Any] | str,
        split_ratios: dict[str, int] | None = None,
        correlation_threshold: float = CALIBRATION_CORRELATION_WARNING_THRESHOLD
        ) -> str:
    """Hash a calibration config; legacy horizon/ratio calls remain supported."""
    if isinstance(config_or_horizon, dict):
        if split_ratios is not None:
            raise TypeError("split_ratios, config dict ile birlikte verilemez.")
        config = config_or_horizon
    else:
        if split_ratios is None:
            raise TypeError("split_ratios, horizon ile birlikte zorunludur.")
        config = build_calibration_config(
            config_or_horizon, split_ratios, correlation_threshold
        )
    rendered = json.dumps(
        config, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()

def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return copy.deepcopy(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise LabError(f"{path.name} okunamadı: {error}") from error


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not artifact_exists(path):
        return []
    records: list[dict[str, Any]] = []
    try:
        with open_artifact_text(path) as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise LabError(f"{path.name}:{line_number} JSON object değil.")
                records.append(value)
    except (OSError, json.JSONDecodeError, RuntimeError) as error:
        raise LabError(f"{path.name} okunamadı: {error}") from error
    return records


def sha256_file(path: Path) -> str:
    return logical_artifact_sha256(path)


def input_file_digests(run_dir: Path) -> dict[str, str]:
    return {
        name: sha256_file(run_dir / name)
        for name in INPUT_FILES if artifact_exists(run_dir / name)
    }


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def parse_split_ratios(value: str | None) -> dict[str, int]:
    if value is None:
        return dict(DEFAULT_SPLIT_RATIOS)
    try:
        parts = [int(item.strip()) for item in value.split(",")]
    except ValueError as error:
        raise LabError("--split üç integer içermelidir; örn. 60,20,20.") from error
    if len(parts) != 3 or any(item < 0 for item in parts) or sum(parts) != 100:
        raise LabError("--split DEVELOPMENT,VALIDATION,HOLDOUT toplamı 100 olmalıdır.")
    return dict(zip(("DEVELOPMENT", "VALIDATION", "HOLDOUT"), parts))


def day_from_value(value: Any) -> str | None:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            return value[:10] if len(value) >= 10 else None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()
    return None


def hour_from_value(value: Any) -> str | None:
    if isinstance(value, str) and value:
        try:
            hour = datetime.fromisoformat(value.replace("Z", "+00:00")).hour
            return f"{hour:02d}:00"
        except ValueError:
            return None
    if isinstance(value, (int, float)):
        return f"{datetime.fromtimestamp(value / 1000, timezone.utc).hour:02d}:00"
    return None


def score_bucket(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "UNKNOWN"
    numeric = max(0.0, min(100.0, float(value)))
    if numeric < 20:
        return "00-19"
    if numeric < 40:
        return "20-39"
    if numeric < 60:
        return "40-59"
    if numeric < 80:
        return "60-79"
    return "80-100"


def sample_size_level(n: float) -> str:
    for upper, label in SAMPLE_SIZE_LEVELS:
        if n < upper:
            return label
    return "MORE_MEANINGFUL"


def trimmed_mean(values: list[float], proportion: float = 0.10) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    trim = int(len(ordered) * proportion)
    usable = ordered[trim:len(ordered) - trim] if trim and len(ordered) > trim * 2 else ordered
    return statistics.mean(usable) if usable else None


def weighted_mean(values: list[tuple[float, float]]) -> float | None:
    usable = [(float(value), float(weight)) for value, weight in values if weight > 0]
    total_weight = sum(weight for _, weight in usable)
    if total_weight <= 0:
        return None
    return sum(value * weight for value, weight in usable) / total_weight


def weighted_median(values_and_weights: list[tuple[float, float]]) -> float | None:
    """Return a deterministic weighted median.

    If cumulative weight lands exactly on 50%, the midpoint between that value
    and the next weighted observation is returned. This preserves ordinary
    median semantics for two equally weighted values.
    """
    usable = sorted(
        (float(value), float(weight))
        for value, weight in values_and_weights if weight > 0
    )
    if not usable:
        return None
    total_weight = sum(weight for _, weight in usable)
    midpoint = total_weight / 2
    cumulative = 0.0
    for index, (value, weight) in enumerate(usable):
        cumulative += weight
        if cumulative > midpoint:
            return value
        if math.isclose(cumulative, midpoint, rel_tol=1e-12, abs_tol=1e-12):
            if index + 1 < len(usable):
                return (value + usable[index + 1][0]) / 2
            return value
    return usable[-1][0]


def weighted_trimmed_mean(values_and_weights: list[tuple[float, float]],
                          proportion: float = 0.10) -> float | None:
    """Trim a proportion of total weight from both tails, then average."""
    if not 0 <= proportion < 0.5:
        raise ValueError("weighted trim proportion 0 ile 0.5 arasında olmalıdır.")
    usable = [
        [float(value), float(weight)]
        for value, weight in sorted(values_and_weights) if weight > 0
    ]
    if not usable:
        return None
    total_weight = sum(weight for _, weight in usable)
    trim_weight = total_weight * proportion

    remaining = trim_weight
    for item in usable:
        if remaining <= 0:
            break
        removed = min(item[1], remaining)
        item[1] -= removed
        remaining -= removed

    remaining = trim_weight
    for item in reversed(usable):
        if remaining <= 0:
            break
        removed = min(item[1], remaining)
        item[1] -= removed
        remaining -= removed

    return weighted_mean([(value, weight) for value, weight in usable if weight > 0])


def profit_factor(values: Iterable[float]) -> float | str | None:
    gains = sum(value for value in values if value > 0)
    losses = abs(sum(value for value in values if value < 0))
    if losses == 0:
        if gains > 0:
            return "INFINITY"
        return None
    return gains / losses


def weighted_profit_factor(values_and_weights: list[tuple[float, float]]) -> float | str | None:
    gains = sum(value * weight for value, weight in values_and_weights if weight > 0 and value > 0)
    losses = abs(sum(value * weight for value, weight in values_and_weights if weight > 0 and value < 0))
    if losses == 0:
        if gains > 0:
            return "INFINITY"
        return None
    return gains / losses


def _group_contributions(rows: list[dict[str, Any]], key: str, *,
                         positive_rows_only: bool) -> dict[str, float]:
    grouped: dict[str, float] = {}
    for row in rows:
        value = row.get("returnPct")
        group = row.get(key)
        if not isinstance(value, (int, float)) or group is None:
            continue
        numeric = float(value)
        if positive_rows_only and numeric <= 0:
            continue
        grouped[str(group)] = grouped.get(str(group), 0.0) + numeric
    return grouped


def concentration_metrics(rows: list[dict[str, Any]], *, weighted: bool = False) -> dict[str, Any]:
    contribution_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row.get("returnPct"), (int, float)):
            continue
        item = copy.deepcopy(row)
        weight = float(item.get("weight", 1.0)) if weighted else 1.0
        item["returnPct"] = float(item["returnPct"]) * weight
        contribution_rows.append(item)

    by_symbol_net = _group_contributions(
        contribution_rows, "symbol", positive_rows_only=False
    )
    by_lifecycle_net = _group_contributions(
        contribution_rows, "lifecycleId", positive_rows_only=False
    )
    positive_symbol_net = {key: value for key, value in by_symbol_net.items() if value > 0}
    positive_lifecycle_net = {key: value for key, value in by_lifecycle_net.items() if value > 0}
    net_positive_total = sum(positive_symbol_net.values())
    symbol_net_values = sorted(positive_symbol_net.values(), reverse=True)
    lifecycle_net_values = sorted(positive_lifecycle_net.values(), reverse=True)

    by_symbol_gross = _group_contributions(
        contribution_rows, "symbol", positive_rows_only=True
    )
    by_lifecycle_gross = _group_contributions(
        contribution_rows, "lifecycleId", positive_rows_only=True
    )
    gross_positive_total = sum(by_symbol_gross.values())
    symbol_gross_values = sorted(by_symbol_gross.values(), reverse=True)
    lifecycle_gross_values = sorted(by_lifecycle_gross.values(), reverse=True)

    def share(value: float, total: float) -> float | None:
        return value / total * 100 if total > 0 else None

    return {
        "netPositiveContributionTotalPctPoints": net_positive_total,
        "bestSymbolContributionPct": (
            share(symbol_net_values[0], net_positive_total) if symbol_net_values else None
        ),
        "top3SymbolContributionPct": (
            share(sum(symbol_net_values[:3]), net_positive_total) if symbol_net_values else None
        ),
        "maxLifecycleContributionPct": (
            share(lifecycle_net_values[0], sum(positive_lifecycle_net.values()))
            if lifecycle_net_values else None
        ),
        "symbolNetContributions": {
            key: value for key, value in sorted(
                by_symbol_net.items(), key=lambda item: (-item[1], item[0])
            )
        },
        "lifecycleNetContributions": {
            key: value for key, value in sorted(
                by_lifecycle_net.items(), key=lambda item: (-item[1], item[0])
            )
        },
        # Backward-compatible gross-positive row fields are kept under explicit names.
        "positiveReturnTotalPctPoints": gross_positive_total,
        "grossPositiveReturnTotalPctPoints": gross_positive_total,
        "grossPositiveBestSymbolContributionPct": (
            share(symbol_gross_values[0], gross_positive_total) if symbol_gross_values else None
        ),
        "grossPositiveTop3SymbolContributionPct": (
            share(sum(symbol_gross_values[:3]), gross_positive_total)
            if symbol_gross_values else None
        ),
        "grossPositiveMaxLifecycleContributionPct": (
            share(lifecycle_gross_values[0], sum(by_lifecycle_gross.values()))
            if lifecycle_gross_values else None
        ),
        "symbolPositiveContributions": {
            key: value for key, value in sorted(
                by_symbol_gross.items(), key=lambda item: (-item[1], item[0])
            )
        },
    }


def metric_summary(rows: list[dict[str, Any]], *, weighted: bool = False) -> dict[str, Any]:
    included = [
        row for row in rows
        if isinstance(row.get("returnPct"), (int, float))
        and not row.get("excludedFromStatistics")
    ]
    values = [float(row["returnPct"]) for row in included]
    weighted_values = [
        (float(row["returnPct"]), float(row.get("weight", 1.0)))
        for row in included
    ]
    total_weight = sum(weight for _, weight in weighted_values if weight > 0)
    positive_weight = sum(
        weight for value, weight in weighted_values if weight > 0 and value > 0
    )

    record_lifecycles = {row.get("lifecycleId") for row in rows if row.get("lifecycleId")}
    record_symbols = {row.get("symbol") for row in rows if row.get("symbol")}
    record_days = {row.get("tradingDay") for row in rows if row.get("tradingDay")}
    evaluated_lifecycles = {
        row.get("lifecycleId") for row in included if row.get("lifecycleId")
    }
    evaluated_symbols = {row.get("symbol") for row in included if row.get("symbol")}
    evaluated_days = {row.get("tradingDay") for row in included if row.get("tradingDay")}

    mfe_rows = [row for row in rows if isinstance(row.get("mfePct"), (int, float))]
    mae_rows = [row for row in rows if isinstance(row.get("maePct"), (int, float))]
    mfe_values = [float(row["mfePct"]) for row in mfe_rows]
    mae_values = [float(row["maePct"]) for row in mae_rows]
    weighted_mfe_values = [
        (float(row["mfePct"]), float(row.get("weight", 1.0))) for row in mfe_rows
    ]
    weighted_mae_values = [
        (float(row["maePct"]), float(row.get("weight", 1.0))) for row in mae_rows
    ]

    ambiguous_count = sum(row.get("ambiguousBothHit") is True for row in rows)
    unavailable_count = sum(row.get("dataUnavailable") is True for row in rows)

    unweighted_average = statistics.mean(values) if values else None
    unweighted_median = statistics.median(values) if values else None
    unweighted_trimmed = trimmed_mean(values)
    unweighted_profit_factor = profit_factor(values)
    unweighted_average_mfe = statistics.mean(mfe_values) if mfe_values else None
    unweighted_average_mae = statistics.mean(mae_values) if mae_values else None

    weighted_average = weighted_mean(weighted_values)
    weighted_median_value = weighted_median(weighted_values)
    weighted_trimmed = weighted_trimmed_mean(weighted_values)
    weighted_pf = weighted_profit_factor(weighted_values)
    weighted_average_mfe = weighted_mean(weighted_mfe_values)
    weighted_average_mae = weighted_mean(weighted_mae_values)

    sample_basis = (
        min(total_weight, float(len(evaluated_lifecycles)))
        if weighted else float(len(included))
    )
    warnings: list[str] = []
    level = sample_size_level(sample_basis)
    if len(evaluated_lifecycles) < 10:
        warnings.append("UNIQUE_LIFECYCLE_LOW")
    if len(evaluated_days) < 3:
        warnings.append("UNIQUE_TRADING_DAY_LOW")
    if not values:
        warnings.append("NO_EVALUATED_RETURN")

    result = {
        "recordCount": len(rows),
        "recordUniqueLifecycleCount": len(record_lifecycles),
        "recordUniqueSymbolCount": len(record_symbols),
        "recordUniqueTradingDayCount": len(record_days),
        "n": len(included),
        "weightedN": total_weight if weighted else float(len(included)),
        "uniqueLifecycleCount": len(evaluated_lifecycles),
        "uniqueSymbolCount": len(evaluated_symbols),
        "uniqueTradingDayCount": len(evaluated_days),
        "mfeEvaluatedCount": len(mfe_rows),
        "maeEvaluatedCount": len(mae_rows),
        "mfeWeightedN": sum(weight for _, weight in weighted_mfe_values if weight > 0),
        "maeWeightedN": sum(weight for _, weight in weighted_mae_values if weight > 0),
        "positiveRatePct": (
            sum(value > 0 for value in values) / len(values) * 100 if values else None
        ),
        "weightedPositiveRatePct": (
            positive_weight / total_weight * 100 if total_weight > 0 else None
        ),
        "averageReturnPct": weighted_average if weighted else unweighted_average,
        "medianReturnPct": weighted_median_value if weighted else unweighted_median,
        "trimmedMeanReturnPct": weighted_trimmed if weighted else unweighted_trimmed,
        "profitFactor": weighted_pf if weighted else unweighted_profit_factor,
        "profitFactorZeroLossPolicy": "INFINITY_WHEN_GAINS_EXIST_ELSE_NULL",
        "averageMfePct": weighted_average_mfe if weighted else unweighted_average_mfe,
        "averageMaePct": weighted_average_mae if weighted else unweighted_average_mae,
        "unweightedAverageReturnPct": unweighted_average,
        "unweightedMedianReturnPct": unweighted_median,
        "unweightedTrimmedMeanReturnPct": unweighted_trimmed,
        "unweightedProfitFactor": unweighted_profit_factor,
        "unweightedAverageMfePct": unweighted_average_mfe,
        "unweightedAverageMaePct": unweighted_average_mae,
        "ambiguousCount": ambiguous_count,
        "ambiguousRatioPct": ambiguous_count / len(rows) * 100 if rows else None,
        "dataUnavailableCount": unavailable_count,
        "dataUnavailableRatioPct": unavailable_count / len(rows) * 100 if rows else None,
        "repeatedSymbolRatioPct": (
            (len(included) - len(evaluated_symbols)) / len(included) * 100
            if included else None
        ),
        "recordRepeatedSymbolRatioPct": (
            (len(rows) - len(record_symbols)) / len(rows) * 100 if rows else None
        ),
        "sampleSizeBasis": sample_basis,
        "sampleSizeLevel": level,
        "sampleWarnings": warnings,
        "concentration": concentration_metrics(included, weighted=weighted),
    }
    if weighted:
        result.update({
            "weightedAverageReturnPct": weighted_average,
            "weightedMedianReturnPct": weighted_median_value,
            "weightedTrimmedMeanReturnPct": weighted_trimmed,
            "weightedProfitFactor": weighted_pf,
            "weightedAverageMfePct": weighted_average_mfe,
            "weightedAverageMaePct": weighted_average_mae,
        })
    return result


def group_values(row: dict[str, Any], dimension: str) -> list[str]:
    value = row.get(dimension)
    if dimension == "opportunityTags":
        if isinstance(value, list) and value:
            return [str(item) for item in value]
        return ["NONE"]
    return [str(value) if value not in (None, "") else "UNKNOWN"]


def grouped_metrics(rows: list[dict[str, Any]], *, weighted: bool = False,
                    dimensions: Iterable[str] = GROUP_DIMENSIONS) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for dimension in dimensions:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            for value in group_values(row, dimension):
                buckets.setdefault(value, []).append(row)
        output[dimension] = {
            value: metric_summary(bucket_rows, weighted=weighted)
            for value, bucket_rows in sorted(buckets.items())
        }
    return output


def _score_version(reference: dict[str, Any]) -> Any:
    return reference.get("shadowScoreVersion") or reference.get("scoreVersion")


def _required_version(value: Any, field: str, context: str) -> Any:
    if value in (None, ""):
        raise VersionIsolationError(f"{context} zorunlu {field} alanını içermiyor.")
    return value


def build_run_version_contract(run_metadata: dict[str, Any]) -> dict[str, Any]:
    model_metadata = run_metadata.get("modelMetadata")
    if not isinstance(model_metadata, dict):
        raise VersionIsolationError("run_metadata.modelMetadata zorunludur.")
    contract = {
        "schemaVersion": _required_version(
            model_metadata.get("schemaVersion"), "schemaVersion", "run metadata"
        ),
        "modelVersion": _required_version(
            model_metadata.get("modelVersion"), "modelVersion", "run metadata"
        ),
        "scoreVersion": _required_version(
            _score_version(model_metadata), "scoreVersion", "run metadata"
        ),
        "configHash": _required_version(
            model_metadata.get("configHash"), "configHash", "run metadata"
        ),
        "snapshotOutcomeVersion": _required_version(
            model_metadata.get("snapshotOutcomeVersion"),
            "snapshotOutcomeVersion", "run metadata",
        ),
        "tpSlSimulationVersion": _required_version(
            model_metadata.get("tpSlSimulationVersion"),
            "tpSlSimulationVersion", "run metadata",
        ),
    }
    fallback_policy: dict[str, str] = {}
    for field in ("entryModelVersion", "costModelVersion"):
        value = model_metadata.get(field)
        if value in (None, ""):
            fallback = TP_SL_METADATA_FALLBACKS.get(
                str(contract["tpSlSimulationVersion"]), {}
            ).get(field)
            if fallback in (None, ""):
                raise VersionIsolationError(
                    f"run metadata {field} içermiyor ve "
                    f"tpSlSimulationVersion={contract['tpSlSimulationVersion']} için "
                    "desteklenen açık fallback yok."
                )
            value = fallback
            fallback_policy[field] = (
                "INFERRED_FROM_EXPLICIT_TP_SL_SIMULATION_VERSION_POLICY"
            )
        contract[field] = value
    contract["metadataFallbackPolicy"] = fallback_policy
    return contract


def _record_metadata_reference(record: dict[str, Any], universe: str) -> dict[str, Any]:
    reference = record.get("modelMetadataRef")
    if not isinstance(reference, dict):
        initial_snapshot = record.get("initialSnapshot")
        if isinstance(initial_snapshot, dict):
            reference = initial_snapshot.get("modelMetadataRef")
    if not isinstance(reference, dict):
        raise VersionIsolationError(
            f"{universe} kaydı modelMetadataRef içermiyor."
        )
    return reference


def model_ref(record: dict[str, Any], run_contract: dict[str, Any], universe: str,
              *, tp_sl: bool = False, snapshot: bool = False) -> dict[str, Any]:
    reference = _record_metadata_reference(record, universe)
    result = {
        "schemaVersion": _required_version(
            reference.get("schemaVersion"), "schemaVersion", universe
        ),
        "modelVersion": _required_version(
            reference.get("modelVersion"), "modelVersion", universe
        ),
        "scoreVersion": _required_version(
            _score_version(reference), "scoreVersion", universe
        ),
        "configHash": _required_version(
            reference.get("configHash"), "configHash", universe
        ),
        "snapshotOutcomeVersion": run_contract["snapshotOutcomeVersion"],
        "tpSlSimulationVersion": run_contract["tpSlSimulationVersion"],
        "entryModelVersion": run_contract["entryModelVersion"],
        "costModelVersion": run_contract["costModelVersion"],
    }
    for field in BASE_VERSION_FIELDS:
        if result[field] != run_contract[field]:
            raise VersionIsolationError(
                f"{universe} {field}={result[field]!r}, run metadata "
                f"{field}={run_contract[field]!r} ile uyuşmuyor."
            )
    reference_snapshot_version = _required_version(
        reference.get("snapshotOutcomeVersion"),
        "modelMetadataRef.snapshotOutcomeVersion", universe,
    )
    reference_tp_sl_version = _required_version(
        reference.get("tpSlSimulationVersion"),
        "modelMetadataRef.tpSlSimulationVersion", universe,
    )
    if reference_snapshot_version != run_contract["snapshotOutcomeVersion"]:
        raise VersionIsolationError(
            f"{universe} modelMetadataRef.snapshotOutcomeVersion="
            f"{reference_snapshot_version!r}, run metadata "
            f"snapshotOutcomeVersion={run_contract['snapshotOutcomeVersion']!r} ile uyuşmuyor."
        )
    if reference_tp_sl_version != run_contract["tpSlSimulationVersion"]:
        raise VersionIsolationError(
            f"{universe} modelMetadataRef.tpSlSimulationVersion="
            f"{reference_tp_sl_version!r}, run metadata "
            f"tpSlSimulationVersion={run_contract['tpSlSimulationVersion']!r} ile uyuşmuyor."
        )
    if snapshot:
        record_version = _required_version(
            record.get("snapshotOutcomeVersion"), "snapshotOutcomeVersion", universe
        )
        reference_version = _required_version(
            reference.get("snapshotOutcomeVersion"),
            "modelMetadataRef.snapshotOutcomeVersion", universe,
        )
        if record_version != reference_version or record_version != run_contract["snapshotOutcomeVersion"]:
            raise VersionIsolationError(
                f"{universe} snapshotOutcomeVersion uyuşmazlığı: "
                f"record={record_version!r}, ref={reference_version!r}, "
                f"run={run_contract['snapshotOutcomeVersion']!r}."
            )
        result["snapshotOutcomeVersion"] = record_version
    if tp_sl:
        record_version = _required_version(
            record.get("tpSlSimulationVersion"), "tpSlSimulationVersion", universe
        )
        reference_version = _required_version(
            reference.get("tpSlSimulationVersion"),
            "modelMetadataRef.tpSlSimulationVersion", universe,
        )
        entry_version = _required_version(
            record.get("entryModelVersion"), "entryModelVersion", universe
        )
        cost_version = _required_version(
            record.get("costModelVersion"), "costModelVersion", universe
        )
        expected = (
            run_contract["tpSlSimulationVersion"],
            run_contract["entryModelVersion"],
            run_contract["costModelVersion"],
        )
        actual = (record_version, entry_version, cost_version)
        if record_version != reference_version or actual != expected:
            raise VersionIsolationError(
                f"{universe} TP/SL version uyuşmazlığı: record={actual!r}, "
                f"ref={reference_version!r}, run={expected!r}."
            )
        result.update({
            "tpSlSimulationVersion": record_version,
            "entryModelVersion": entry_version,
            "costModelVersion": cost_version,
        })
    return result


def version_key(reference: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(reference.get(field) for field in VERSION_FIELDS)


def validate_version_isolation(records: list[dict[str, Any]],
                               run_contract: dict[str, Any], universe: str,
                               *, tp_sl: bool = False,
                               snapshot: bool = False) -> dict[str, Any]:
    if not records:
        return {
            "universe": universe,
            "versions": {field: run_contract[field] for field in VERSION_FIELDS},
            "recordCount": 0,
        }
    references = [
        model_ref(
            record, run_contract, universe, tp_sl=tp_sl, snapshot=snapshot
        )
        for record in records
    ]
    keys = {version_key(reference) for reference in references}
    if len(keys) != 1:
        rendered = [dict(zip(VERSION_FIELDS, key)) for key in sorted(keys, key=str)]
        raise VersionIsolationError(
            f"{universe} farklı model/config sözleşmeleri içeriyor: {rendered}"
        )
    return {
        "universe": universe,
        "versions": references[0],
        "recordCount": len(records),
    }


def load_lifecycle_records(run_dir: Path) -> list[dict[str, Any]]:
    history = read_json(run_dir / "lifecycle_history.json")
    if isinstance(history, dict) and isinstance(history.get("signals"), list):
        return history["signals"]
    outcomes = read_json(run_dir / "outcome_results.json")
    if isinstance(outcomes, dict) and isinstance(outcomes.get("signals"), list):
        return outcomes["signals"]
    return []


def load_run_artifacts(run_dir: Path) -> dict[str, Any]:
    if not run_dir.is_dir():
        raise LabError(f"Run klasörü bulunamadı: {run_dir}")
    metadata = read_json(run_dir / "run_metadata.json")
    if not isinstance(metadata, dict):
        raise LabError("run_metadata.json zorunludur ve JSON object olmalıdır.")
    return {
        "metadata": metadata,
        "lifecycle": load_lifecycle_records(run_dir),
        "timeline": read_jsonl(run_dir / "timeline.jsonl"),
        "scanResults": read_json(run_dir / "scan_results.json", {}),
        "snapshot": read_jsonl(run_dir / "snapshot_outcomes.jsonl"),
        "lifecycleTpSl": read_jsonl(run_dir / "lifecycle_tp_sl_simulations.jsonl"),
        "snapshotTpSl": read_jsonl(run_dir / "snapshot_tp_sl_simulations.jsonl"),
    }




def snapshot_raw_source_lookup(artifacts: dict[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
    lookup: dict[tuple[str, int], dict[str, Any]] = {}
    for point in artifacts.get("timeline", []):
        if point.get("status") != "COMPLETED":
            continue
        effective = point.get("effectiveTimeUtc")
        try:
            effective_ms = int(datetime.fromisoformat(str(effective).replace("Z", "+00:00")).timestamp() * 1000)
        except (TypeError, ValueError):
            continue
        for item in point.get("matchedResults", []):
            if isinstance(item, dict) and item.get("symbol"):
                lookup[(str(item["symbol"]), effective_ms)] = item
    scan_results = artifacts.get("scanResults")
    if isinstance(scan_results, dict):
        context = scan_results.get("analysisContext")
        effective_ms = context.get("effectiveTimeMs") if isinstance(context, dict) else None
        if isinstance(effective_ms, int):
            for item in scan_results.get("results", []):
                if isinstance(item, dict) and item.get("symbol"):
                    lookup[(str(item["symbol"]), effective_ms)] = item
    return lookup


def attach_snapshot_raw_sources(records: list[dict[str, Any]], lookup: dict[tuple[str, int], dict[str, Any]]) -> None:
    for record in records:
        key = (str(record.get("symbol")), int(record.get("effectiveTimeMs") or 0))
        source = lookup.get(key)
        if isinstance(source, dict):
            record["_labRawSource"] = copy.deepcopy(source)


def attempt_status(value: Any) -> str:
    return str(value.get("status")) if isinstance(value, dict) and value.get("status") else "UNKNOWN"


def extract_state(record: dict[str, Any], *, snapshot: bool = False) -> dict[str, Any]:
    if snapshot:
        prediction = record.get("prediction") if isinstance(record.get("prediction"), dict) else {}
        lifecycle_context = (
            record.get("lifecycleContext")
            if isinstance(record.get("lifecycleContext"), dict) else {}
        )
        scores = (
            prediction.get("scores")
            if isinstance(prediction.get("scores"), dict) else record.get("scores", {})
        )
        features = record.get("features") if isinstance(record.get("features"), dict) else {}
        raw_source = (
            record.get("_labRawSource")
            if isinstance(record.get("_labRawSource"), dict) else {}
        )

        # v1.1 uses explicit prediction/lifecycle state. v1.0 fallback is
        # documented: stateful fields in features are raw when available;
        # top-level opportunityType/marketPhase are the best effective values.
        prediction_opportunity_type = (
            prediction.get("opportunityType")
            or features.get("opportunityType")
            or record.get("opportunityType")
        )
        effective_opportunity_type = (
            lifecycle_context.get("effectiveOpportunityType")
            or record.get("effectiveOpportunityType")
            or record.get("opportunityType")
            or prediction_opportunity_type
        )
        market_phase_candidate = (
            prediction.get("marketPhaseCandidate")
            or features.get("marketPhaseCandidate")
            or record.get("marketPhaseCandidate")
            or features.get("marketPhase")
            or record.get("marketPhase")
        )
        effective_market_phase = (
            lifecycle_context.get("effectiveMarketPhase")
            or record.get("effectiveMarketPhase")
            or record.get("marketPhase")
            or features.get("marketPhase")
            or market_phase_candidate
        )
        opportunity_tags = prediction.get("opportunityTags")
        if not isinstance(opportunity_tags, list):
            opportunity_tags = record.get("opportunityTags")
        if not isinstance(opportunity_tags, list):
            opportunity_tags = features.get("opportunityTags", [])
        setup_type = (
            raw_source.get("setupType") or features.get("setupType")
            or record.get("setupType") or "UNKNOWN"
        )
        signal_event = lifecycle_context.get("signalEvent", record.get("signalEvent"))
        initial_attempt = (
            raw_source.get("initialVisibleBreakoutAttempt")
            or raw_source.get("initialBreakoutAttempt")
        )
        latest_attempt = raw_source.get("latestBreakoutAttempt")
        if not isinstance(initial_attempt, dict):
            initial_holding = features.get("initialSetupHolding")
            initial_attempt = (
                {"status": "HOLDING" if initial_holding else "FAILED"}
                if isinstance(initial_holding, bool) else None
            )
        if not isinstance(latest_attempt, dict):
            latest_holding = features.get("latestBreakoutAttemptHolding")
            latest_attempt = (
                {"status": "HOLDING" if latest_holding else "FAILED"}
                if isinstance(latest_holding, bool) else None
            )
        time_value = record.get("effectiveTimeUtc") or record.get("effectiveTimeMs")
        lifecycle_id = record.get("lifecycleId")
        position = "INITIAL" if record.get("snapshotSequenceInLifecycle") == 1 else "REPEAT"
    else:
        initial = (
            record.get("initialSnapshot")
            if isinstance(record.get("initialSnapshot"), dict) else record
        )
        scores = (
            initial.get("scores")
            if isinstance(initial.get("scores"), dict)
            else record.get("initialScores", {})
        )
        prediction_opportunity_type = (
            record.get("initialOpportunityType") or initial.get("opportunityType")
        )
        effective_opportunity_type = prediction_opportunity_type
        opportunity_tags = initial.get("opportunityTags", [])
        market_phase_candidate = (
            record.get("initialMarketPhase") or initial.get("marketPhase")
        )
        effective_market_phase = market_phase_candidate
        setup_type = record.get("initialSetupType") or initial.get("setupType")
        signal_event = "NEW"
        initial_attempt = (
            record.get("initialBreakoutAttempt") or initial.get("initialBreakoutAttempt")
        )
        latest_attempt = (
            record.get("latestBreakoutAttempt") or initial.get("latestBreakoutAttempt")
        )
        time_value = (
            record.get("firstSeenAt") or initial.get("scannedAt")
            or record.get("signalTimeMs")
        )
        lifecycle_id = record.get("signalId")
        position = "INITIAL"
    scores = scores if isinstance(scores, dict) else {}
    trading_day = record.get("tradingDay") or day_from_value(time_value)
    return {
        "opportunityScoreBucket": score_bucket(scores.get("opportunity")),
        "setupQualityScoreBucket": score_bucket(scores.get("setupQuality")),
        "riskScoreBucket": score_bucket(scores.get("risk")),
        "confidenceScoreBucket": score_bucket(scores.get("confidence")),
        "predictionOpportunityType": prediction_opportunity_type or "UNKNOWN",
        "effectiveOpportunityType": effective_opportunity_type or "UNKNOWN",
        "marketPhaseCandidate": market_phase_candidate or "UNKNOWN",
        "effectiveMarketPhase": effective_market_phase or "UNKNOWN",
        # Backward-compatible aliases with explicit manifest policy.
        "opportunityType": prediction_opportunity_type or "UNKNOWN",
        "opportunityTags": (
            copy.deepcopy(opportunity_tags) if isinstance(opportunity_tags, list) else []
        ),
        "marketPhase": effective_market_phase or "UNKNOWN",
        "setupType": setup_type or "UNKNOWN",
        "initialBreakoutStatus": attempt_status(initial_attempt),
        "latestBreakoutStatus": attempt_status(latest_attempt),
        "signalEvent": signal_event or "UNKNOWN",
        "entryModel": "NOT_APPLICABLE",
        "tpSlScenario": "NOT_APPLICABLE",
        "ambiguityPolicy": "NOT_APPLICABLE",
        "tpSlStrategyKey": "NOT_APPLICABLE",
        "hour": hour_from_value(time_value) or "UNKNOWN",
        "symbol": record.get("symbol") or "UNKNOWN",
        "tradingDay": trading_day or "UNKNOWN",
        "snapshotPosition": position,
        "lifecycleId": lifecycle_id,
    }


def outcome_rows(records: list[dict[str, Any]], horizon: str, *, snapshot: bool = False,
                 weighted: bool = False) -> list[dict[str, Any]]:
    rows = []
    for record in records:
        state = extract_state(record, snapshot=snapshot)
        outcome = record.get("outcomes", {}).get(horizon, {})
        excursion = record.get("excursions", {}).get(horizon, {})
        row = {
            **state,
            "returnPct": outcome.get("returnPct") if outcome.get("status") == "EVALUATED" else None,
            "mfePct": excursion.get("mfePct") if excursion.get("status") == "EVALUATED" else None,
            "maePct": excursion.get("maePct") if excursion.get("status") == "EVALUATED" else None,
            "dataUnavailable": (
                record.get("outcomeTrackingStatus") == "DATA_UNAVAILABLE"
                or record.get("historicalOutcomeDataUnavailable") is True
            ),
            "ambiguousBothHit": False,
            "excludedFromStatistics": False,
            "weight": (
                1.0 / record.get("lifecycleSnapshotCount")
                if weighted and isinstance(record.get("lifecycleSnapshotCount"), int)
                and record.get("lifecycleSnapshotCount") > 0 else 1.0
            ),
        }
        rows.append(row)
    return rows


def tp_sl_strategy_key(entry_model: Any, scenario_id: Any, ambiguity_policy: Any) -> str:
    return "|".join(
        str(value or "UNKNOWN")
        for value in (entry_model, scenario_id, ambiguity_policy)
    )


def tp_sl_rows(records: list[dict[str, Any]], source_lookup: dict[str, dict[str, Any]],
               *, snapshot_source: bool) -> list[dict[str, Any]]:
    rows = []
    for record in records:
        source = source_lookup.get(record.get("sourceId"), {})
        state = extract_state(source, snapshot=snapshot_source) if source else {
            "opportunityScoreBucket": "UNKNOWN",
            "setupQualityScoreBucket": "UNKNOWN",
            "riskScoreBucket": "UNKNOWN",
            "confidenceScoreBucket": "UNKNOWN",
            "predictionOpportunityType": "UNKNOWN",
            "effectiveOpportunityType": "UNKNOWN",
            "marketPhaseCandidate": "UNKNOWN",
            "effectiveMarketPhase": "UNKNOWN",
            "opportunityType": "UNKNOWN",
            "opportunityTags": [],
            "marketPhase": "UNKNOWN",
            "setupType": "UNKNOWN",
            "initialBreakoutStatus": "UNKNOWN",
            "latestBreakoutStatus": "UNKNOWN",
            "signalEvent": "UNKNOWN",
            "hour": hour_from_value(record.get("signalTimeMs")) or "UNKNOWN",
            "symbol": record.get("symbol") or "UNKNOWN",
            "tradingDay": day_from_value(record.get("signalTimeMs")) or "UNKNOWN",
            "snapshotPosition": "UNKNOWN",
            "lifecycleId": record.get("lifecycleId"),
        }
        scenario = record.get("scenario") if isinstance(record.get("scenario"), dict) else {}
        entry_model = record.get("entryModel") or "UNKNOWN"
        scenario_id = record.get("scenarioId") or scenario.get("scenarioId") or "UNKNOWN"
        ambiguity_policy = record.get("ambiguousPolicy") or "UNKNOWN"
        strategy_key = tp_sl_strategy_key(entry_model, scenario_id, ambiguity_policy)
        rows.append({
            **state,
            "entryModel": entry_model,
            "tpSlScenario": scenario_id,
            "ambiguityPolicy": ambiguity_policy,
            "tpSlStrategyKey": strategy_key,
            "returnPct": (
                record.get("returnPct")
                if record.get("simulationStatus") == "EVALUATED" else None
            ),
            "mfePct": None,
            "maePct": None,
            "dataUnavailable": record.get("simulationStatus") == "DATA_UNAVAILABLE",
            "ambiguousBothHit": record.get("ambiguousBothHit") is True,
            "excludedFromStatistics": record.get("excludedFromStatistics") is True,
            "weight": 1.0,
        })
    return rows


SPLIT_ORDER = ("DEVELOPMENT", "VALIDATION", "HOLDOUT")


def allocate_split_day_counts(day_count: int, ratios: dict[str, int]) -> tuple[dict[str, int], list[str]]:
    if day_count < 0:
        raise ValueError("day_count negatif olamaz.")
    counts = {split: 0 for split in SPLIT_ORDER}
    if day_count == 0:
        return counts, []
    quotas = {split: day_count * ratios[split] / 100 for split in SPLIT_ORDER}
    for split in SPLIT_ORDER:
        if ratios[split] > 0:
            counts[split] = int(math.floor(quotas[split]))
    remaining = day_count - sum(counts.values())
    eligible = [split for split in SPLIT_ORDER if ratios[split] > 0]
    ranked = sorted(
        eligible,
        key=lambda split: (-(quotas[split] - math.floor(quotas[split])), SPLIT_ORDER.index(split)),
    )
    for index in range(remaining):
        counts[ranked[index % len(ranked)]] += 1
    warnings: list[str] = []
    if day_count < len(eligible):
        warnings.append("TRADING_DAYS_BELOW_NON_ZERO_SPLIT_COUNT")
    return counts, warnings


def split_trading_days(days: Iterable[str], ratios: dict[str, int]) -> dict[str, str]:
    ordered = sorted({day for day in days if day and day != "UNKNOWN"})
    counts, _ = allocate_split_day_counts(len(ordered), ratios)
    assignment: dict[str, str] = {}
    cursor = 0
    for split in SPLIT_ORDER:
        for day in ordered[cursor:cursor + counts[split]]:
            assignment[day] = split
        cursor += counts[split]
    return assignment


def split_metrics(rows: list[dict[str, Any]], ratios: dict[str, int], *, weighted: bool = False) -> dict[str, Any]:
    ordered_days = sorted({
        row.get("tradingDay") for row in rows
        if row.get("tradingDay") not in (None, "", "UNKNOWN")
    })
    actual_counts, split_warnings = allocate_split_day_counts(len(ordered_days), ratios)
    assignment = split_trading_days(ordered_days, ratios)
    output = {
        "ratios": dict(ratios),
        "actualDayCounts": actual_counts,
        "splitWarnings": split_warnings,
        "thresholdOptimizationAllowed": {
            "DEVELOPMENT": True, "VALIDATION": False, "HOLDOUT": False
        },
        "dayAssignment": assignment,
        "splits": {},
    }
    for split in SPLIT_ORDER:
        subset = [row for row in rows if assignment.get(row.get("tradingDay")) == split]
        output["splits"][split] = metric_summary(subset, weighted=weighted)
    return output


def summarize_outcome_universe(records: list[dict[str, Any]], *, snapshot: bool,
                               weighted: bool, ratios: dict[str, int]) -> dict[str, Any]:
    horizons = {}
    for horizon in OUTCOME_HORIZONS:
        rows = outcome_rows(records, horizon, snapshot=snapshot, weighted=weighted)
        horizons[horizon] = {
            "overall": metric_summary(rows, weighted=weighted),
            "groups": grouped_metrics(rows, weighted=weighted),
            "chronologicalSplit": split_metrics(rows, ratios, weighted=weighted),
        }
    return {
        "universe": "SNAPSHOT_WEIGHTED" if snapshot and weighted else "SNAPSHOT" if snapshot else "LIFECYCLE",
        "recordCount": len(records),
        "weightPolicy": "1/lifecycleSnapshotCount" if weighted else "1_PER_RECORD",
        "horizons": horizons,
    }


def summarize_tp_sl_universe(records: list[dict[str, Any]], source_lookup: dict[str, dict[str, Any]],
                             *, snapshot_source: bool, ratios: dict[str, int]) -> dict[str, Any]:
    rows = tp_sl_rows(records, source_lookup, snapshot_source=snapshot_source)
    strategy_rows: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        strategy_rows.setdefault(row["tpSlStrategyKey"], []).append(row)
    strategies = {}
    for key, bucket in sorted(strategy_rows.items()):
        entry_model, scenario_id, ambiguity_policy = key.split("|", 2)
        strategies[key] = {
            "entryModel": entry_model,
            "scenarioId": scenario_id,
            "ambiguityPolicy": ambiguity_policy,
            "overall": metric_summary(bucket),
            "groups": grouped_metrics(bucket),
            "chronologicalSplit": split_metrics(bucket, ratios),
        }
    return {
        "universe": "SNAPSHOT_TP_SL" if snapshot_source else "LIFECYCLE_TP_SL",
        "recordCount": len(records),
        "overallAggregatePolicy": MIXED_TP_SL_AGGREGATE_POLICY,
        "overallStrategyComparisonAllowed": False,
        "overall": metric_summary(rows),
        "groups": grouped_metrics(rows),
        "chronologicalSplit": split_metrics(rows, ratios),
        "strategies": strategies,
    }


def sample_quality_report(lifecycle: dict[str, Any], snapshot: dict[str, Any],
                          weighted: dict[str, Any], tp_sl: dict[str, Any],
                          *, source_warnings: list[str] | None = None) -> dict[str, Any]:
    def horizon_quality(report: dict[str, Any]) -> dict[str, Any]:
        fields = {
            "recordCount", "recordUniqueLifecycleCount", "recordUniqueSymbolCount",
            "recordUniqueTradingDayCount", "n", "weightedN", "uniqueLifecycleCount",
            "uniqueSymbolCount", "uniqueTradingDayCount", "mfeEvaluatedCount",
            "maeEvaluatedCount", "sampleSizeBasis", "sampleSizeLevel", "sampleWarnings",
        }
        return {
            horizon: {
                key: value for key, value in data["overall"].items() if key in fields
            }
            for horizon, data in report.get("horizons", {}).items()
        }

    fields = {
        "recordCount", "recordUniqueLifecycleCount", "recordUniqueSymbolCount",
        "recordUniqueTradingDayCount", "n", "uniqueLifecycleCount",
        "uniqueSymbolCount", "uniqueTradingDayCount", "mfeEvaluatedCount",
        "maeEvaluatedCount", "sampleSizeBasis", "sampleSizeLevel", "sampleWarnings",
    }
    return {
        "sourceWarnings": list(source_warnings or []),
        "lifecycle": horizon_quality(lifecycle),
        "snapshot": horizon_quality(snapshot),
        "snapshotWeighted": horizon_quality(weighted),
        "tpSl": {
            key: {
                field: value for field, value in report.get("overall", {}).items()
                if field in fields
            }
            for key, report in tp_sl.items()
        },
    }


def concentration_report(lifecycle: dict[str, Any], snapshot: dict[str, Any],
                         weighted: dict[str, Any], tp_sl: dict[str, Any]) -> dict[str, Any]:
    def horizons(report: dict[str, Any]) -> dict[str, Any]:
        return {
            horizon: data["overall"].get("concentration", {})
            for horizon, data in report.get("horizons", {}).items()
        }
    return {
        "lifecycle": horizons(lifecycle),
        "snapshot": horizons(snapshot),
        "snapshotWeighted": horizons(weighted),
        "tpSl": {
            key: report.get("overall", {}).get("concentration", {})
            for key, report in tp_sl.items()
        },
    }


def source_run_completion(run_metadata: dict[str, Any], *,
                          allow_incomplete: bool) -> dict[str, Any]:
    status = run_metadata.get("status")
    if status in (None, ""):
        raise LabError("run_metadata.status zorunludur.")
    mode = run_metadata.get("mode")
    if mode == "HISTORICAL":
        point_count = int(run_metadata.get("pointCount", 1))
        processed = int(run_metadata.get(
            "processedPointCount", 1 if status == "COMPLETED" else 0
        ))
        failed = int(run_metadata.get("failedPointCount", 0))
    else:
        required = ("pointCount", "processedPointCount", "failedPointCount")
        missing = [field for field in required if run_metadata.get(field) is None]
        if missing:
            raise LabError(
                f"Batch run metadata completion alanları eksik: {missing}"
            )
        point_count = int(run_metadata["pointCount"])
        processed = int(run_metadata["processedPointCount"])
        failed = int(run_metadata["failedPointCount"])
    if point_count <= 0 or processed < 0 or failed < 0:
        raise LabError("Run completion sayaçları geçersiz.")
    if processed + failed > point_count:
        raise LabError("processedPointCount + failedPointCount pointCount değerini aşıyor.")
    completion_ratio = processed / point_count * 100
    incomplete = (
        status != "COMPLETED" or processed < point_count or failed > 0
    )
    if incomplete and not allow_incomplete:
        raise LabError(
            "Yalnız COMPLETED ve eksiksiz run varsayılan olarak analiz edilir; "
            "--allow-incomplete kullanın."
        )
    warnings = ["INCOMPLETE_SOURCE_RUN"] if incomplete else []
    return {
        "sourceRunStatus": status,
        "pointCount": point_count,
        "processedPointCount": processed,
        "failedPointCount": failed,
        "completionRatioPct": completion_ratio,
        "incomplete": incomplete,
        "warnings": warnings,
    }


def run_lab(run_dir: Path, output_dir: Path | None = None,
            split_ratios: dict[str, int] | None = None,
            *, allow_incomplete: bool = False) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    output_dir = (output_dir or run_dir / "analysis_lab").resolve()
    ratios = dict(split_ratios or DEFAULT_SPLIT_RATIOS)
    if output_dir == run_dir:
        raise LabError("Laboratuvar çıktı klasörü source run köküyle aynı olamaz.")
    before = input_file_digests(run_dir)
    artifacts = load_run_artifacts(run_dir)
    metadata = artifacts["metadata"]
    completion = source_run_completion(
        metadata, allow_incomplete=allow_incomplete
    )
    raw_lookup = snapshot_raw_source_lookup(artifacts)
    attach_snapshot_raw_sources(artifacts["snapshot"], raw_lookup)

    run_contract = build_run_version_contract(metadata)
    version_report = {
        "runContract": copy.deepcopy(run_contract),
        "lifecycle": validate_version_isolation(
            artifacts["lifecycle"], run_contract, "LIFECYCLE"
        ),
        "snapshot": validate_version_isolation(
            artifacts["snapshot"], run_contract, "SNAPSHOT", snapshot=True
        ),
        "lifecycleTpSl": validate_version_isolation(
            artifacts["lifecycleTpSl"], run_contract,
            "LIFECYCLE_TP_SL", tp_sl=True,
        ),
        "snapshotTpSl": validate_version_isolation(
            artifacts["snapshotTpSl"], run_contract,
            "SNAPSHOT_TP_SL", tp_sl=True,
        ),
    }
    lifecycle_summary = summarize_outcome_universe(
        artifacts["lifecycle"], snapshot=False, weighted=False, ratios=ratios
    )
    snapshot_summary = summarize_outcome_universe(
        artifacts["snapshot"], snapshot=True, weighted=False, ratios=ratios
    )
    snapshot_weighted = summarize_outcome_universe(
        artifacts["snapshot"], snapshot=True, weighted=True, ratios=ratios
    )
    lifecycle_lookup = {
        record.get("signalId"): record
        for record in artifacts["lifecycle"] if record.get("signalId")
    }
    snapshot_lookup = {
        record.get("snapshotId"): record
        for record in artifacts["snapshot"] if record.get("snapshotId")
    }
    tp_sl_summary = {
        "lifecycle": summarize_tp_sl_universe(
            artifacts["lifecycleTpSl"], lifecycle_lookup,
            snapshot_source=False, ratios=ratios,
        ),
        "snapshot": summarize_tp_sl_universe(
            artifacts["snapshotTpSl"], snapshot_lookup,
            snapshot_source=True, ratios=ratios,
        ),
    }
    concentration = concentration_report(
        lifecycle_summary, snapshot_summary, snapshot_weighted, tp_sl_summary
    )
    sample_quality = sample_quality_report(
        lifecycle_summary, snapshot_summary, snapshot_weighted, tp_sl_summary,
        source_warnings=completion["warnings"],
    )
    output_names = {
        "lifecycle": "lifecycle_summary.json",
        "snapshot": "snapshot_summary.json",
        "snapshotWeighted": "snapshot_weighted_summary.json",
        "tpSl": "tp_sl_summary.json",
        "concentration": "concentration_report.json",
        "sampleQuality": "sample_quality_report.json",
    }
    manifest = {
        "labVersion": LAB_VERSION,
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sourceRunDirectory": str(run_dir),
        "sourceRunId": metadata.get("runId") or run_dir.name,
        "sourceRunStatus": completion["sourceRunStatus"],
        "pointCount": completion["pointCount"],
        "processedPointCount": completion["processedPointCount"],
        "failedPointCount": completion["failedPointCount"],
        "completionRatioPct": completion["completionRatioPct"],
        "sourceWarnings": completion["warnings"],
        "allowIncomplete": allow_incomplete,
        "readOnlySourceArtifacts": True,
        "automaticThresholdChanges": False,
        "holdoutOptimizationAllowed": False,
        "splitRatios": ratios,
        "inputFileSha256": before,
        "versionIsolation": version_report,
        "snapshotStateDimensionPolicy": {
            "predictionOpportunityType": "prediction.opportunityType",
            "effectiveOpportunityType": "lifecycleContext.effectiveOpportunityType",
            "marketPhaseCandidate": "prediction.marketPhaseCandidate",
            "effectiveMarketPhase": "lifecycleContext.effectiveMarketPhase",
            "opportunityType": "BACKWARD_ALIAS_OF_predictionOpportunityType",
            "marketPhase": "BACKWARD_ALIAS_OF_effectiveMarketPhase",
            "legacyV1Fallback": {
                "predictionOpportunityType": "features.opportunityType_then_topLevel",
                "effectiveOpportunityType": "topLevel.opportunityType",
                "marketPhaseCandidate": "features.marketPhaseCandidate_or_marketPhase_then_topLevel",
                "effectiveMarketPhase": "topLevel.marketPhase",
            },
        },
        "lookaheadSensitiveDimensions": list(LOOKAHEAD_SENSITIVE_DIMENSIONS),
        "lookaheadSensitiveDimensionPolicy": (
            "DESCRIPTIVE_ONLY_NOT_FOR_ENTRY_THRESHOLD_OPTIMIZATION"
        ),
        "outputs": output_names,
    }
    outputs = {
        "manifest.json": manifest,
        output_names["lifecycle"]: lifecycle_summary,
        output_names["snapshot"]: snapshot_summary,
        output_names["snapshotWeighted"]: snapshot_weighted,
        output_names["tpSl"]: tp_sl_summary,
        output_names["concentration"]: concentration,
        output_names["sampleQuality"]: sample_quality,
    }
    for name, value in outputs.items():
        write_json_atomic(output_dir / name, value)
    after = input_file_digests(run_dir)
    if before != after:
        raise LabError("Laboratuvar source scanner artifact'lerini değiştirdi.")
    return {
        "outputDirectory": str(output_dir),
        "manifest": manifest,
        "reports": outputs,
    }




def _numeric(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
        return float(value)
    return None


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    if not 0 <= fraction <= 1:
        raise ValueError("percentile fraction 0 ile 1 arasında olmalıdır.")
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _average_ranks(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda item: (item[1], item[0]))
    ranks = [0.0] * len(values)
    cursor = 0
    while cursor < len(indexed):
        end = cursor + 1
        while end < len(indexed) and indexed[end][1] == indexed[cursor][1]:
            end += 1
        average_rank = ((cursor + 1) + end) / 2
        for index in range(cursor, end):
            ranks[indexed[index][0]] = average_rank
        cursor = end
    return ranks


def pearson_correlation(left: list[float], right: list[float]) -> float | None:
    if len(left) != len(right) or len(left) < 2:
        return None
    mean_left = statistics.mean(left)
    mean_right = statistics.mean(right)
    left_delta = [value - mean_left for value in left]
    right_delta = [value - mean_right for value in right]
    denominator = math.sqrt(
        sum(value * value for value in left_delta)
        * sum(value * value for value in right_delta)
    )
    if denominator == 0:
        return None
    return sum(a * b for a, b in zip(left_delta, right_delta)) / denominator


def spearman_correlation(left: list[float], right: list[float]) -> float | None:
    if len(left) != len(right) or len(left) < 2:
        return None
    return pearson_correlation(_average_ranks(left), _average_ranks(right))


def _data_quality_value(value: Any) -> float | None:
    if value == "COMPLETE":
        return 1.0
    if value == "PARTIAL":
        return 0.0
    return None


def build_lifecycle_calibration_row(record: dict[str, Any], run_id: str,
                                    horizon: str) -> dict[str, Any]:
    initial = record.get("initialSnapshot")
    initial = initial if isinstance(initial, dict) else {}
    scores = record.get("initialScores")
    if not isinstance(scores, dict):
        scores = initial.get("scores") if isinstance(initial.get("scores"), dict) else {}
    outcome_record = record.get("outcomes", {}).get(horizon, {})
    excursion_record = record.get("excursions", {}).get(horizon, {})
    opportunity_type = (
        record.get("initialOpportunityType") or initial.get("opportunityType") or "UNCLASSIFIED"
    )
    tags = initial.get("opportunityTags")
    tags = copy.deepcopy(tags) if isinstance(tags, list) else []
    labels = initial.get("labels")
    labels = copy.deepcopy(labels) if isinstance(labels, list) else []
    warnings = initial.get("warnings")
    warnings = copy.deepcopy(warnings) if isinstance(warnings, list) else []
    data_quality = initial.get("dataQuality") or record.get("dataQuality") or "UNKNOWN"
    classification_quality = initial.get("classificationQuality") or "UNKNOWN"
    first_seen = record.get("firstSeenAt") or record.get("signalTimeUtc") or record.get("signalTimeMs")
    lifecycle_id = record.get("signalId")
    if not lifecycle_id:
        raise LabError("Kalibrasyon lifecycle kaydı signalId içermiyor.")
    reference = _record_metadata_reference(record, "CALIBRATION_LIFECYCLE")
    blocker_sources = set(tags) | set(labels) | set(warnings)
    blockers = sorted(blocker_sources.intersection(CALIBRATION_BLOCKER_TAGS))
    return {
        "runId": run_id,
        "lifecycleId": lifecycle_id,
        "symbol": record.get("symbol") or "UNKNOWN",
        "firstSeenAt": first_seen,
        "tradingDay": day_from_value(first_seen) or "UNKNOWN",
        "legacyStatus": record.get("initialSignalStatus") or initial.get("signalStatus") or "UNKNOWN",
        "legacyConfirmed": (
            record.get("initialSignalStatus") or initial.get("signalStatus")
        ) == "CONFIRMED",
        "legacyScore": _numeric(record.get("initialScore", initial.get("legacyScore", initial.get("score")))),
        "scores": {name: _numeric(scores.get(name)) for name in SCORE_NAMES},
        "opportunityType": opportunity_type,
        "opportunityTags": tags,
        "labels": labels,
        "warnings": warnings,
        "blockers": blockers,
        "dataQuality": data_quality,
        "classificationQuality": classification_quality,
        "returnPct": (
            _numeric(outcome_record.get("returnPct"))
            if outcome_record.get("status") == "EVALUATED" else None
        ),
        "isPositive": (
            outcome_record.get("isPositive")
            if outcome_record.get("status") == "EVALUATED" else None
        ),
        "mfePct": (
            _numeric(excursion_record.get("mfePct"))
            if excursion_record.get("status") == "EVALUATED" else None
        ),
        "maePct": (
            _numeric(excursion_record.get("maePct"))
            if excursion_record.get("status") == "EVALUATED" else None
        ),
        "modelMetadataRef": copy.deepcopy(reference),
    }


def build_snapshot_confidence_row(record: dict[str, Any], run_id: str) -> dict[str, Any]:
    prediction = record.get("prediction")
    prediction = prediction if isinstance(prediction, dict) else {}
    scores = prediction.get("scores")
    if not isinstance(scores, dict):
        scores = record.get("scores") if isinstance(record.get("scores"), dict) else {}
    return {
        "runId": run_id,
        "snapshotId": record.get("snapshotId"),
        "lifecycleId": record.get("lifecycleId"),
        "symbol": record.get("symbol") or "UNKNOWN",
        "tradingDay": (
            record.get("tradingDay")
            or day_from_value(record.get("effectiveTimeUtc"))
            or day_from_value(record.get("effectiveTimeMs"))
            or "UNKNOWN"
        ),
        "confidence": _numeric(scores.get("confidence")),
        "dataQuality": (
            prediction.get("dataQuality")
            or record.get("dataQuality")
            or "UNKNOWN"
        ),
        "modelMetadataRef": copy.deepcopy(
            _record_metadata_reference(record, "CALIBRATION_SNAPSHOT_CONFIDENCE")
        ),
    }


def _calibration_row_signature(row: dict[str, Any]) -> str:
    comparable = {key: value for key, value in row.items() if key != "runId"}
    return json.dumps(comparable, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def load_calibration_source(run_dir: Path, horizon: str) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    before = input_file_digests(run_dir)
    artifacts = load_run_artifacts(run_dir)
    metadata = artifacts["metadata"]
    model_metadata = metadata.get("modelMetadata")
    if not isinstance(model_metadata, dict):
        raise VersionIsolationError("Kalibrasyon run metadata modelMetadata içermiyor.")
    decision_mode = _required_version(
        model_metadata.get("decisionMode"), "decisionMode", "calibration run metadata"
    )
    if decision_mode != "LEGACY":
        raise VersionIsolationError(
            f"Kalibrasyon yalnız LEGACY decision mode shadow verisini destekler: {decision_mode!r}"
        )
    try:
        completion = source_run_completion(metadata, allow_incomplete=False)
    except LabError as error:
        raise LabError(
            "Kalibrasyon yalnız COMPLETED ve eksiksiz shadow run'ları kabul eder."
        ) from error
    run_contract = build_run_version_contract(metadata)
    validation = {
        "lifecycle": validate_version_isolation(
            artifacts["lifecycle"], run_contract, "CALIBRATION_LIFECYCLE"
        ),
        "snapshot": validate_version_isolation(
            artifacts["snapshot"], run_contract, "CALIBRATION_SNAPSHOT", snapshot=True
        ),
        "lifecycleTpSl": validate_version_isolation(
            artifacts["lifecycleTpSl"], run_contract, "CALIBRATION_LIFECYCLE_TP_SL", tp_sl=True
        ),
        "snapshotTpSl": validate_version_isolation(
            artifacts["snapshotTpSl"], run_contract, "CALIBRATION_SNAPSHOT_TP_SL", tp_sl=True
        ),
    }
    run_id = metadata.get("runId") or run_dir.name
    rows = [
        build_lifecycle_calibration_row(record, str(run_id), horizon)
        for record in artifacts["lifecycle"]
    ]
    snapshot_confidence_rows = [
        build_snapshot_confidence_row(record, str(run_id))
        for record in artifacts["snapshot"]
    ]
    model_metadata = metadata.get("modelMetadata")
    model_metadata = model_metadata if isinstance(model_metadata, dict) else {}
    return {
        "runDirectory": str(run_dir),
        "runId": str(run_id),
        "metadata": metadata,
        "completion": completion,
        "runContract": run_contract,
        "decisionMode": decision_mode,
        "versionValidation": validation,
        "rows": rows,
        "snapshotConfidenceRows": snapshot_confidence_rows,
        "inputFileSha256": before,
    }


def validate_calibration_run_contracts(sources: list[dict[str, Any]]) -> dict[str, Any]:
    if not sources:
        raise LabError("Kalibrasyon için en az bir run gereklidir.")
    first = sources[0]["runContract"]
    expected = version_key(first)
    expected_decision_mode = sources[0]["decisionMode"]
    mismatches = []
    for source in sources[1:]:
        actual = version_key(source["runContract"])
        if actual != expected or source["decisionMode"] != expected_decision_mode:
            mismatches.append({
                "runId": source["runId"],
                "versions": dict(zip(VERSION_FIELDS, actual)),
                "decisionMode": source["decisionMode"],
            })
    if mismatches:
        raise VersionIsolationError(
            "Kalibrasyon run'ları aynı model/config sözleşmesini kullanmıyor: "
            f"{mismatches}"
        )
    result = {field: first[field] for field in VERSION_FIELDS}
    result["decisionMode"] = expected_decision_mode
    return result


def deduplicate_calibration_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    signatures: dict[tuple[str, str], str] = {}
    suppressed = 0
    for row in rows:
        config_hash = row.get("modelMetadataRef", {}).get("configHash")
        key = (str(config_hash), str(row["lifecycleId"]))
        signature = _calibration_row_signature(row)
        if key in unique:
            if signatures[key] != signature:
                raise LabError(
                    f"Aynı lifecycle farklı içerikle birden fazla run'da bulundu: {key[1]}"
                )
            suppressed += 1
            continue
        unique[key] = row
        signatures[key] = signature
    ordered = sorted(
        unique.values(),
        key=lambda row: (str(row.get("firstSeenAt")), str(row["lifecycleId"])),
    )
    return ordered, suppressed


def deduplicate_snapshot_confidence_rows(
        rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Suppress identical snapshot diagnostics across runs; reject conflicts."""
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    signatures: dict[tuple[str, str], str] = {}
    suppressed = 0
    for row in rows:
        snapshot_id = row.get("snapshotId")
        if not snapshot_id:
            raise LabError("Kalibrasyon snapshot confidence kaydı snapshotId içermiyor.")
        config_hash = row.get("modelMetadataRef", {}).get("configHash")
        key = (str(config_hash), str(snapshot_id))
        signature = _calibration_row_signature(row)
        if key in unique:
            if signatures[key] != signature:
                raise LabError(
                    "Aynı snapshot farklı confidence içeriğiyle birden fazla "
                    f"run'da bulundu: {snapshot_id}"
                )
            suppressed += 1
            continue
        unique[key] = row
        signatures[key] = signature
    ordered = sorted(
        unique.values(),
        key=lambda row: (
            str(row.get("tradingDay")), str(row.get("lifecycleId")),
            str(row.get("snapshotId")),
        ),
    )
    return ordered, suppressed


def annotate_calibration_splits(rows: list[dict[str, Any]],
                                ratios: dict[str, int]) -> dict[str, Any]:
    days = sorted({row["tradingDay"] for row in rows if row["tradingDay"] != "UNKNOWN"})
    counts, warnings = allocate_split_day_counts(len(days), ratios)
    assignment = split_trading_days(days, ratios)
    for row in rows:
        row["split"] = assignment.get(row["tradingDay"], "UNASSIGNED")
    return {
        "ratios": dict(ratios),
        "actualDayCounts": counts,
        "dayAssignment": assignment,
        "warnings": warnings,
        "thresholdOptimizationAllowed": {
            "DEVELOPMENT": True, "VALIDATION": False, "HOLDOUT": False,
        },
    }


def _bucket_order() -> tuple[str, ...]:
    return ("00-19", "20-39", "40-59", "60-79", "80-100")


def _score_stability(rows: list[dict[str, Any]], score_name: str,
                     group_key: str, expected_direction: str) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get(group_key) or "UNKNOWN"), []).append(row)
    groups = {}
    correlations = []
    expected_sign = (
        -1 if expected_direction == "DECREASING"
        else 1 if expected_direction == "INCREASING"
        else None
    )
    aligned = 0
    for key, bucket in sorted(grouped.items()):
        pairs = [
            (row["scores"].get(score_name), row.get("returnPct"))
            for row in bucket
        ]
        pairs = [
            (float(score), float(value)) for score, value in pairs
            if _numeric(score) is not None and _numeric(value) is not None
        ]
        correlation = spearman_correlation(
            [score for score, _ in pairs], [value for _, value in pairs]
        )
        if correlation is not None:
            correlations.append(correlation)
            if expected_sign is not None and (
                correlation == 0 or correlation * expected_sign > 0
            ):
                aligned += 1
        groups[key] = {
            "n": len(pairs),
            "rankCorrelation": correlation,
            "medianReturnPct": statistics.median([value for _, value in pairs]) if pairs else None,
            "positiveRatePct": (
                sum(value > 0 for _, value in pairs) / len(pairs) * 100 if pairs else None
            ),
        }
    return {
        "groupCount": len(groups),
        "eligibleCorrelationGroupCount": len(correlations),
        "correlationMean": statistics.mean(correlations) if correlations else None,
        "correlationStdDev": statistics.pstdev(correlations) if len(correlations) > 1 else 0.0 if correlations else None,
        "expectedSignConsistencyPct": (
            aligned / len(correlations) * 100
            if correlations and expected_sign is not None else None
        ),
        "groups": groups,
    }


def score_diagnostic(rows: list[dict[str, Any]], score_name: str) -> dict[str, Any]:
    score_values = [row["scores"].get(score_name) for row in rows]
    numeric_scores = [float(value) for value in score_values if _numeric(value) is not None]
    evaluated_pairs = [
        (float(row["scores"][score_name]), float(row["returnPct"]))
        for row in rows
        if _numeric(row["scores"].get(score_name)) is not None
        and _numeric(row.get("returnPct")) is not None
    ]
    bucket_rows: dict[str, list[dict[str, Any]]] = {bucket: [] for bucket in _bucket_order()}
    for row in rows:
        score = row["scores"].get(score_name)
        if _numeric(score) is not None:
            bucket_rows[score_bucket(score)].append(row)
    bucket_outcomes = {
        bucket: metric_summary(bucket_rows[bucket]) for bucket in _bucket_order()
    }
    expected_direction = (
        "DECREASING" if score_name == "risk"
        else "DIAGNOSTIC_ONLY" if score_name == "confidence"
        else "INCREASING"
    )
    ordered_medians = [
        (bucket, bucket_outcomes[bucket]["medianReturnPct"])
        for bucket in _bucket_order()
        if bucket_outcomes[bucket]["medianReturnPct"] is not None
    ]
    violations = 0
    if expected_direction != "DIAGNOSTIC_ONLY":
        for (_, previous), (_, current) in zip(ordered_medians, ordered_medians[1:]):
            if expected_direction == "INCREASING" and current < previous:
                violations += 1
            if expected_direction == "DECREASING" and current > previous:
                violations += 1
    zero_count = sum(math.isclose(value, 0.0) for value in numeric_scores)
    hundred_count = sum(math.isclose(value, 100.0) for value in numeric_scores)
    missing_count = len(rows) - len(numeric_scores)
    correlation = spearman_correlation(
        [score for score, _ in evaluated_pairs],
        [value for _, value in evaluated_pairs],
    )
    return {
        "scoreName": score_name,
        "interpretation": (
            "HIGHER_MEANS_HIGHER_RISK_EXPECTED_INVERSE_OUTCOME_RELATION"
            if score_name == "risk" else
            "DATA_RELIABILITY_NOT_WIN_PROBABILITY" if score_name == "confidence" else
            "HIGHER_EXPECTED_TO_ALIGN_WITH_STRONGER_OUTCOME"
        ),
        "recordCount": len(rows),
        "availableCount": len(numeric_scores),
        "missingCount": missing_count,
        "missingRatePct": missing_count / len(rows) * 100 if rows else None,
        "distribution": {
            "minimum": min(numeric_scores) if numeric_scores else None,
            "maximum": max(numeric_scores) if numeric_scores else None,
            "average": statistics.mean(numeric_scores) if numeric_scores else None,
            "median": statistics.median(numeric_scores) if numeric_scores else None,
            "stdDev": statistics.pstdev(numeric_scores) if len(numeric_scores) > 1 else 0.0 if numeric_scores else None,
            "uniqueValueCount": len(set(numeric_scores)),
            "p10": _percentile(numeric_scores, 0.10),
            "p25": _percentile(numeric_scores, 0.25),
            "p50": _percentile(numeric_scores, 0.50),
            "p75": _percentile(numeric_scores, 0.75),
            "p90": _percentile(numeric_scores, 0.90),
            "collapsed": (
                len(numeric_scores) >= 10
                and (
                    len(set(numeric_scores)) < CALIBRATION_MIN_SCORE_UNIQUE_VALUES
                    or (zero_count + hundred_count) / len(numeric_scores) * 100
                    > CALIBRATION_SCORE_SATURATION_MAX_PCT
                )
            ) if numeric_scores else False,
        },
        "saturation": {
            "zeroCount": zero_count,
            "hundredCount": hundred_count,
            "saturationCount": zero_count + hundred_count,
            "saturationRatePct": (
                (zero_count + hundred_count) / len(numeric_scores) * 100
                if numeric_scores else None
            ),
        },
        "rankCorrelationWithReturn": correlation,
        "expectedCorrelationDirection": expected_direction,
        "bucketOutcomes": bucket_outcomes,
        "monotonicity": {
            "expectedDirection": expected_direction,
            "outcomeMonotonicityInterpretationAllowed": (
                expected_direction != "DIAGNOSTIC_ONLY"
            ),
            "comparableAdjacentBucketCount": (
                max(0, len(ordered_medians) - 1)
                if expected_direction != "DIAGNOSTIC_ONLY" else 0
            ),
            "violationCount": (
                violations if expected_direction != "DIAGNOSTIC_ONLY" else None
            ),
            "isMonotonic": (
                violations == 0 if len(ordered_medians) >= 2 else None
            ) if expected_direction != "DIAGNOSTIC_ONLY" else None,
        },
        "stabilityAcrossTradingDays": _score_stability(
            rows, score_name, "tradingDay", expected_direction
        ),
        "stabilityAcrossSymbols": _score_stability(
            rows, score_name, "symbol", expected_direction
        ),
    }


def score_overlap_report(rows: list[dict[str, Any]],
                         threshold: float = CALIBRATION_CORRELATION_WARNING_THRESHOLD) -> dict[str, Any]:
    pairs = (
        ("opportunity", "setupQuality", "SPEARMAN"),
        ("setupQuality", "risk", "SPEARMAN"),
        ("confidence", "dataQuality", "POINT_BISERIAL_PEARSON"),
    )
    output = {}
    warnings = []
    for left, right, method in pairs:
        usable = []
        for row in rows:
            left_value = row["scores"].get(left)
            right_value = (
                _data_quality_value(row.get("dataQuality"))
                if right == "dataQuality" else row["scores"].get(right)
            )
            if _numeric(left_value) is not None and _numeric(right_value) is not None:
                usable.append((float(left_value), float(right_value)))
        correlation = (
            spearman_correlation(
                [left_value for left_value, _ in usable],
                [right_value for _, right_value in usable],
            ) if method == "SPEARMAN" else pearson_correlation(
                [left_value for left_value, _ in usable],
                [right_value for _, right_value in usable],
            )
        )
        key = f"{left}Vs{right[0].upper() + right[1:]}"
        excessive = correlation is not None and abs(correlation) > threshold
        output[key] = {
            "left": left,
            "right": right,
            "method": method,
            "n": len(usable),
            "correlation": correlation,
            "warningThresholdAbs": threshold,
            "excessiveCorrelation": excessive,
        }
        if excessive:
            warnings.append(f"HIGH_CORRELATION_{left.upper()}_{right.upper()}")
    return {"pairs": output, "warnings": warnings}


def confidence_data_quality_report(
        rows: list[dict[str, Any]],
        snapshot_rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    grouped: dict[str, list[float]] = {}
    for row in rows:
        value = row["scores"].get("confidence")
        if _numeric(value) is not None:
            grouped.setdefault(str(row.get("dataQuality") or "UNKNOWN"), []).append(float(value))
    by_quality = {
        quality: {
            "n": len(values),
            "averageConfidence": statistics.mean(values),
            "medianConfidence": statistics.median(values),
        }
        for quality, values in sorted(grouped.items())
    }
    snapshots = snapshot_rows or []
    by_bucket: dict[str, list[dict[str, Any]]] = {bucket: [] for bucket in _bucket_order()}
    by_lifecycle: dict[str, list[float]] = {}
    for row in snapshots:
        confidence = _numeric(row.get("confidence"))
        if confidence is None:
            continue
        by_bucket[score_bucket(confidence)].append(row)
        lifecycle_id = row.get("lifecycleId")
        if lifecycle_id:
            by_lifecycle.setdefault(str(lifecycle_id), []).append(confidence)
    complete_by_bucket = {}
    for bucket, bucket_rows in by_bucket.items():
        complete = sum(row.get("dataQuality") == "COMPLETE" for row in bucket_rows)
        complete_by_bucket[bucket] = {
            "n": len(bucket_rows),
            "completeCount": complete,
            "completeRatePct": complete / len(bucket_rows) * 100 if bucket_rows else None,
        }
    lifecycle_stddev = [
        statistics.pstdev(values)
        for values in by_lifecycle.values() if len(values) >= 2
    ]
    lifecycle_ranges = [
        max(values) - min(values)
        for values in by_lifecycle.values() if len(values) >= 2
    ]
    return {
        "interpretation": "DATA_RELIABILITY_NOT_WIN_PROBABILITY",
        "initialLifecycleConfidenceByDataQuality": by_quality,
        "snapshotCompleteRateByConfidenceBucket": complete_by_bucket,
        "snapshotRecordCount": len(snapshots),
        "lifecycleWithMultipleSnapshotsCount": len(lifecycle_stddev),
        "meanWithinLifecycleConfidenceStdDev": (
            statistics.mean(lifecycle_stddev) if lifecycle_stddev else None
        ),
        "medianWithinLifecycleConfidenceRange": (
            statistics.median(lifecycle_ranges) if lifecycle_ranges else None
        ),
    }


def _candidate_policy_dict(setup_threshold: int, confidence_threshold: int,
                           risk_threshold: int) -> dict[str, Any]:
    return {
        "setupQualityMinimum": setup_threshold,
        "confidenceMinimum": confidence_threshold,
        "riskMaximum": risk_threshold,
        "confirmableOpportunityTypes": list(CALIBRATION_CONFIRMABLE_TYPES),
        "blockerTags": list(CALIBRATION_BLOCKER_TAGS),
        "requiredDataQuality": "COMPLETE",
        "usesTotalScore": False,
        "decisionImpact": "REPORT_ONLY",
    }


def candidate_policy_confirms(row: dict[str, Any], policy: dict[str, Any]) -> bool:
    scores = row.get("scores", {})
    setup = _numeric(scores.get("setupQuality"))
    confidence = _numeric(scores.get("confidence"))
    risk = _numeric(scores.get("risk"))
    if setup is None or confidence is None or risk is None:
        return False
    if row.get("dataQuality") != policy["requiredDataQuality"]:
        return False
    if row.get("opportunityType") not in set(policy["confirmableOpportunityTypes"]):
        return False
    row_blockers = set(row.get("blockers", []))
    row_blockers.update(row.get("opportunityTags", []))
    if row_blockers.intersection(policy["blockerTags"]):
        return False
    return (
        setup >= policy["setupQualityMinimum"]
        and confidence >= policy["confidenceMinimum"]
        and risk <= policy["riskMaximum"]
    )


def _selection_rows(rows: list[dict[str, Any]], selector) -> list[dict[str, Any]]:
    selected = []
    for row in rows:
        if selector(row):
            selected.append({
                "returnPct": row.get("returnPct"),
                "mfePct": row.get("mfePct"),
                "maePct": row.get("maePct"),
                "lifecycleId": row.get("lifecycleId"),
                "symbol": row.get("symbol"),
                "tradingDay": row.get("tradingDay"),
                "weight": 1.0,
                "excludedFromStatistics": False,
                "dataUnavailable": row.get("returnPct") is None,
                "ambiguousBothHit": False,
            })
    return selected


def _policy_objective(metrics: dict[str, Any], policy: dict[str, Any]) -> tuple[Any, ...]:
    median = metrics.get("medianReturnPct")
    positive = metrics.get("positiveRatePct")
    average = metrics.get("averageReturnPct")
    concentration = metrics.get("concentration", {}).get("bestSymbolContributionPct")
    objective_values = {
        "MAX_MEDIAN_RETURN": (
            float(median) if median is not None else float("-inf")
        ),
        "MAX_POSITIVE_RATE": (
            float(positive) if positive is not None else float("-inf")
        ),
        "MAX_AVERAGE_RETURN": (
            float(average) if average is not None else float("-inf")
        ),
        "MIN_SYMBOL_CONCENTRATION": -(
            float(concentration) if concentration is not None else 0.0
        ),
        "MAX_EVALUATED_COUNT": int(metrics.get("n") or 0),
    }
    tie_break_values = {
        "HIGHER_SETUP_MINIMUM": int(policy["setupQualityMinimum"]),
        "HIGHER_CONFIDENCE_MINIMUM": int(policy["confidenceMinimum"]),
        "LOWER_RISK_MAXIMUM": -int(policy["riskMaximum"]),
    }
    try:
        return tuple(
            objective_values[name]
            for name in CALIBRATION_CANDIDATE_OBJECTIVE_ORDER
        ) + tuple(
            tie_break_values[name]
            for name in CALIBRATION_CANDIDATE_TIE_BREAK_ORDER
        )
    except KeyError as error:
        raise LabError(
            f"Desteklenmeyen candidate objective/tie-break kuralı: {error.args[0]}"
        ) from error


def search_candidate_policy(development_rows: list[dict[str, Any]]) -> dict[str, Any]:
    if any(row.get("split") not in (None, "DEVELOPMENT") for row in development_rows):
        raise LabError("Threshold araması yalnız DEVELOPMENT kayıtlarıyla yapılabilir.")
    evaluated_count = sum(
        _numeric(row.get("returnPct")) is not None for row in development_rows
    )
    minimum_selected = CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["DEVELOPMENT"]
    candidates: list[dict[str, Any]] = []
    for setup, confidence, risk in itertools.product(
        CALIBRATION_SETUP_THRESHOLDS,
        CALIBRATION_CONFIDENCE_THRESHOLDS,
        CALIBRATION_RISK_THRESHOLDS,
    ):
        policy = _candidate_policy_dict(setup, confidence, risk)
        selected_rows = _selection_rows(
            development_rows,
            lambda row, selected_policy=policy: candidate_policy_confirms(
                row, selected_policy
            ),
        )
        metrics = metric_summary(selected_rows)
        if metrics["n"] <= 0:
            continue
        candidates.append({
            "policy": policy,
            "metrics": metrics,
            "meetsMinimumSelectedEvaluated": metrics["n"] >= minimum_selected,
        })
    eligible = [
        item for item in candidates if item["meetsMinimumSelectedEvaluated"]
    ]
    selected = (
        max(
            eligible,
            key=lambda item: _policy_objective(
                item["metrics"], item["policy"]
            ),
        )
        if eligible else None
    )
    diagnostics = [
        {
            "policy": copy.deepcopy(item["policy"]),
            "selectedEvaluatedCount": item["metrics"]["n"],
            "meetsMinimumSelectedEvaluated": (
                item["meetsMinimumSelectedEvaluated"]
            ),
        }
        for item in candidates
    ]
    return {
        "optimizedOn": "DEVELOPMENT",
        "validationUsedForSearch": False,
        "holdoutUsedForSearch": False,
        "objective": list(CALIBRATION_CANDIDATE_OBJECTIVE_ORDER),
        "objectiveOrder": list(CALIBRATION_CANDIDATE_OBJECTIVE_ORDER),
        "tieBreakOrder": list(CALIBRATION_CANDIDATE_TIE_BREAK_ORDER),
        "searchSpace": {
            "setupQualityMinimum": list(CALIBRATION_SETUP_THRESHOLDS),
            "confidenceMinimum": list(CALIBRATION_CONFIDENCE_THRESHOLDS),
            "riskMaximum": list(CALIBRATION_RISK_THRESHOLDS),
            "confirmableOpportunityTypes": list(CALIBRATION_CONFIRMABLE_TYPES),
            "blockerTags": list(CALIBRATION_BLOCKER_TAGS),
        },
        "developmentRecordCount": len(development_rows),
        "developmentEvaluatedCount": evaluated_count,
        "minimumSelectedEvaluated": minimum_selected,
        "minimumV2SelectedEvaluatedBySplit": copy.deepcopy(
            CALIBRATION_MIN_V2_SELECTED_BY_SPLIT
        ),
        "candidateEligibilityPopulation": (
            CALIBRATION_CANDIDATE_ELIGIBILITY_POPULATION
        ),
        "candidateCount": len(candidates),
        "eligibleCandidateCount": len(eligible),
        "candidateDiagnostics": diagnostics,
        "searchSampleWarning": (
            None if selected is not None else
            "NO_ELIGIBLE_POLICY_WITH_MINIMUM_DEVELOPMENT_SAMPLE"
        ),
        "noEligibleDevelopmentPolicyBehavior": (
            CALIBRATION_NO_ELIGIBLE_DEVELOPMENT_POLICY_BEHAVIOR
        ),
        "fallbackPolicyAllowed": CALIBRATION_FALLBACK_POLICY_ALLOWED,
        "selected": copy.deepcopy(selected),
    }


def _day_performance(rows: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("tradingDay") or "UNKNOWN"), []).append(row)
    days = {}
    positive_days = 0
    evaluated_days = 0
    net_by_day: dict[str, float] = {}
    for day, bucket in sorted(grouped.items()):
        metrics = metric_summary(bucket)
        days[day] = metrics
        evaluated_values = [
            float(row["returnPct"]) for row in bucket
            if _numeric(row.get("returnPct")) is not None
        ]
        if evaluated_values:
            net_by_day[day] = sum(evaluated_values)
        if metrics["medianReturnPct"] is not None:
            evaluated_days += 1
            if metrics["medianReturnPct"] > 0:
                positive_days += 1
    positive_net = {day: value for day, value in net_by_day.items() if value > 0}
    positive_total = sum(positive_net.values())
    return {
        "tradingDayCount": len(grouped),
        "evaluatedTradingDayCount": evaluated_days,
        "positiveMedianTradingDayCount": positive_days,
        "positiveMedianTradingDayRatePct": (
            positive_days / evaluated_days * 100 if evaluated_days else None
        ),
        "bestDayNetContributionPct": (
            max(positive_net.values()) / positive_total * 100
            if positive_total > 0 else None
        ),
        "netReturnByTradingDayPctPoints": {
            key: value for key, value in sorted(net_by_day.items())
        },
        "days": days,
    }


def selection_performance(rows: list[dict[str, Any]], selector) -> dict[str, Any]:
    selected = _selection_rows(rows, selector)
    metrics = metric_summary(selected)
    return {
        "signalCount": len(selected),
        "evaluatedSignalCount": metrics["n"],
        "uniqueLifecycleCount": metrics["recordUniqueLifecycleCount"],
        "metrics": metrics,
        "symbolConcentration": metrics.get("concentration", {}),
        "dayStability": _day_performance(selected),
    }


def _not_evaluated_v2_performance(
        rows: list[dict[str, Any]], status: str
        ) -> dict[str, Any]:
    metrics = metric_summary([])
    return {
        "signalCount": 0,
        "evaluatedSignalCount": 0,
        "uniqueLifecycleCount": 0,
        "metrics": metrics,
        "symbolConcentration": metrics.get("concentration", {}),
        "dayStability": _day_performance([]),
        "evaluationStatus": status,
        "sourceRecordCount": len(rows),
    }


def legacy_v2_comparison(
        rows: list[dict[str, Any]],
        policy: dict[str, Any] | None,
        ) -> dict[str, Any]:
    legacy_selector = lambda row: row.get("legacyConfirmed") is True
    legacy = selection_performance(rows, legacy_selector)
    if policy is None:
        status = "NOT_EVALUATED_NO_DEVELOPMENT_POLICY"
        v2 = _not_evaluated_v2_performance(rows, status)
        return {
            "candidatePolicy": None,
            "v2EvaluationStatus": status,
            "legacy": legacy,
            "v2Candidate": v2,
            "legacyStatusCounts": {
                "CONFIRMED": sum(
                    row.get("legacyConfirmed") is True for row in rows
                ),
                "WATCH_OR_OTHER": sum(
                    row.get("legacyConfirmed") is not True for row in rows
                ),
            },
            "v2StatusCounts": {
                "CONFIRMED": 0,
                "WATCH": 0,
                "NOT_EVALUATED": len(rows),
            },
            "confusionMatrix": None,
            "missedLegacyWinners": {
                "count": 0, "lifecycleIds": [],
                "status": "NOT_EVALUATED",
            },
            "removedLegacyLosers": {
                "count": 0, "lifecycleIds": [],
                "status": "NOT_EVALUATED",
            },
            "newV2Signals": {
                "count": 0, "lifecycleIds": [],
                "status": "NOT_EVALUATED",
            },
            "deltaV2MinusLegacy": {
                "positiveRatePctPoints": None,
                "medianReturnPct": None,
                "averageReturnPct": None,
                "averageMfePct": None,
                "averageMaePct": None,
            },
        }

    v2_selector = lambda row: candidate_policy_confirms(row, policy)
    v2 = selection_performance(rows, v2_selector)
    confusion = {
        "legacyConfirmedV2Confirmed": 0,
        "legacyConfirmedV2Rejected": 0,
        "legacyWatchV2Confirmed": 0,
        "legacyWatchV2Rejected": 0,
    }
    missed_winners = []
    removed_losers = []
    new_v2 = []
    for row in rows:
        legacy_confirmed = legacy_selector(row)
        v2_confirmed = v2_selector(row)
        if legacy_confirmed and v2_confirmed:
            confusion["legacyConfirmedV2Confirmed"] += 1
        elif legacy_confirmed:
            confusion["legacyConfirmedV2Rejected"] += 1
        elif v2_confirmed:
            confusion["legacyWatchV2Confirmed"] += 1
        else:
            confusion["legacyWatchV2Rejected"] += 1
        value = _numeric(row.get("returnPct"))
        if legacy_confirmed and not v2_confirmed and value is not None:
            if value > 0:
                missed_winners.append(row["lifecycleId"])
            else:
                removed_losers.append(row["lifecycleId"])
        if not legacy_confirmed and v2_confirmed:
            new_v2.append(row["lifecycleId"])
    legacy_metrics = legacy["metrics"]
    v2_metrics = v2["metrics"]

    def delta(field: str) -> float | None:
        left = _numeric(v2_metrics.get(field))
        right = _numeric(legacy_metrics.get(field))
        return left - right if left is not None and right is not None else None

    return {
        "candidatePolicy": copy.deepcopy(policy),
        "v2EvaluationStatus": "EVALUATED_WITH_DEVELOPMENT_POLICY",
        "legacy": legacy,
        "v2Candidate": v2,
        "legacyStatusCounts": {
            "CONFIRMED": sum(row.get("legacyConfirmed") is True for row in rows),
            "WATCH_OR_OTHER": sum(row.get("legacyConfirmed") is not True for row in rows),
        },
        "v2StatusCounts": {
            "CONFIRMED": sum(v2_selector(row) for row in rows),
            "WATCH": sum(not v2_selector(row) for row in rows),
        },
        "confusionMatrix": confusion,
        "missedLegacyWinners": {
            "count": len(missed_winners),
            "lifecycleIds": sorted(missed_winners),
        },
        "removedLegacyLosers": {
            "count": len(removed_losers),
            "lifecycleIds": sorted(removed_losers),
        },
        "newV2Signals": {
            "count": len(new_v2), "lifecycleIds": sorted(new_v2),
        },
        "deltaV2MinusLegacy": {
            "positiveRatePctPoints": delta("positiveRatePct"),
            "medianReturnPct": delta("medianReturnPct"),
            "averageReturnPct": delta("averageReturnPct"),
            "averageMfePct": delta("averageMfePct"),
            "averageMaePct": delta("averageMaePct"),
        },
    }


def calibration_sample_populations(
        rows: list[dict[str, Any]],
        selected_policy: dict[str, Any] | None,
        ) -> dict[str, dict[str, int]]:
    source = {}
    legacy = {}
    v2 = {}
    for split in SPLIT_ORDER:
        split_rows = [row for row in rows if row.get("split") == split]
        source[split] = sum(
            _numeric(row.get("returnPct")) is not None for row in split_rows
        )
        legacy[split] = sum(
            row.get("legacyConfirmed") is True
            and _numeric(row.get("returnPct")) is not None
            for row in split_rows
        )
        v2[split] = (
            sum(
                candidate_policy_confirms(row, selected_policy)
                and _numeric(row.get("returnPct")) is not None
                for row in split_rows
            )
            if selected_policy is not None else 0
        )
    return {
        "sourceEvaluatedBySplit": source,
        "legacySelectedEvaluatedBySplit": legacy,
        "v2CandidateEvaluatedBySplit": v2,
    }


def _comparison_gate(
        comparison: dict[str, Any], *, positive_decline: float,
        median_decline: float, minimum_v2_evaluated: int = 1,
        ) -> tuple[bool, list[str]]:
    reasons = []
    legacy = comparison["legacy"]["metrics"]
    v2 = comparison["v2Candidate"]["metrics"]
    if int(v2.get("n") or 0) < minimum_v2_evaluated:
        return False, [f"V2_EVALUATED_COUNT_BELOW_{minimum_v2_evaluated}"]
    if int(legacy.get("n") or 0) <= 0:
        return False, ["LEGACY_HAS_NO_EVALUATED_SIGNALS"]
    legacy_positive = _numeric(legacy.get("positiveRatePct"))
    v2_positive = _numeric(v2.get("positiveRatePct"))
    legacy_median = _numeric(legacy.get("medianReturnPct"))
    v2_median = _numeric(v2.get("medianReturnPct"))
    if (
        legacy_positive is not None and v2_positive is not None
        and v2_positive < legacy_positive - positive_decline
    ):
        reasons.append("POSITIVE_RATE_MATERIALLY_WORSE_THAN_LEGACY")
    if (
        legacy_median is not None and v2_median is not None
        and v2_median < legacy_median - median_decline
    ):
        reasons.append("MEDIAN_RETURN_MATERIALLY_WORSE_THAN_LEGACY")
    return not reasons, reasons


def migration_recommendation(
        rows: list[dict[str, Any]], split_report: dict[str, Any],
        score_report: dict[str, Any], comparisons: dict[str, Any],
        candidate_search: dict[str, Any], *,
        legacy_regression_preserved: bool = True,
        source_artifacts_immutable: bool = True) -> dict[str, Any]:
    unique_lifecycles = len({row["lifecycleId"] for row in rows})
    unique_days = len({
        row["tradingDay"] for row in rows if row["tradingDay"] != "UNKNOWN"
    })
    selected_policy = (
        candidate_search["selected"]["policy"]
        if candidate_search.get("selected") else None
    )
    populations = calibration_sample_populations(rows, selected_policy)
    source_evaluated_by_split = populations["sourceEvaluatedBySplit"]
    legacy_selected_evaluated_by_split = (
        populations["legacySelectedEvaluatedBySplit"]
    )
    v2_candidate_evaluated_by_split = (
        populations["v2CandidateEvaluatedBySplit"]
    )

    sample_reasons = []
    if unique_lifecycles < CALIBRATION_MIN_UNIQUE_LIFECYCLES:
        sample_reasons.append("UNIQUE_LIFECYCLE_COUNT_BELOW_100")
    if unique_days < CALIBRATION_MIN_TRADING_DAYS:
        sample_reasons.append("TRADING_DAY_COUNT_TOO_LOW")
    actual_day_counts = split_report.get("actualDayCounts")
    if not isinstance(actual_day_counts, dict):
        actual_day_counts = {
            split: len({
                row.get("tradingDay") for row in rows
                if row.get("split") == split
                and row.get("tradingDay") != "UNKNOWN"
            }) for split in SPLIT_ORDER
        }
    if any(actual_day_counts.get(split, 0) <= 0 for split in SPLIT_ORDER):
        sample_reasons.append("DEVELOPMENT_VALIDATION_HOLDOUT_NOT_ALL_PRESENT")
    for split, minimum in CALIBRATION_MIN_V2_SELECTED_BY_SPLIT.items():
        if v2_candidate_evaluated_by_split[split] < minimum:
            sample_reasons.append(
                f"V2_{split}_EVALUATED_COUNT_BELOW_{minimum}"
            )
    if selected_policy is None:
        sample_reasons.append(
            "NO_ELIGIBLE_POLICY_WITH_MINIMUM_DEVELOPMENT_SAMPLE"
        )

    model_reasons = []
    for name, report in score_report["scores"].items():
        missing = report.get("missingRatePct")
        saturation = report.get("saturation", {}).get("saturationRatePct")
        collapsed = report.get("distribution", {}).get("collapsed") is True
        if missing is not None and missing > CALIBRATION_SCORE_MISSING_RATE_MAX_PCT:
            model_reasons.append(f"{name.upper()}_MISSING_RATE_TOO_HIGH")
        if (
            saturation is not None
            and saturation > CALIBRATION_SCORE_SATURATION_MAX_PCT
        ):
            model_reasons.append(f"{name.upper()}_SATURATION_TOO_HIGH")
        if collapsed:
            model_reasons.append(f"{name.upper()}_DISTRIBUTION_COLLAPSED")

    validation_ok = False
    holdout_ok = False
    performance_reasons: list[str] = []
    if selected_policy is not None:
        validation_minimum = CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["VALIDATION"]
        holdout_minimum = CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["HOLDOUT"]
        validation_ok, validation_reasons = _comparison_gate(
            comparisons["splits"]["VALIDATION"],
            positive_decline=CALIBRATION_VALIDATION_POSITIVE_RATE_MAX_DECLINE_PP,
            median_decline=CALIBRATION_VALIDATION_MEDIAN_MAX_DECLINE_PCT,
            minimum_v2_evaluated=validation_minimum,
        )
        holdout_ok, holdout_reasons = _comparison_gate(
            comparisons["splits"]["HOLDOUT"],
            positive_decline=CALIBRATION_HOLDOUT_POSITIVE_RATE_MAX_DECLINE_PP,
            median_decline=CALIBRATION_HOLDOUT_MEDIAN_MAX_DECLINE_PCT,
            minimum_v2_evaluated=holdout_minimum,
        )
        performance_reasons.extend(
            f"VALIDATION_{reason}" for reason in validation_reasons
            if not reason.startswith("V2_EVALUATED_COUNT_BELOW_")
        )
        performance_reasons.extend(
            f"HOLDOUT_{reason}" for reason in holdout_reasons
            if not reason.startswith("V2_EVALUATED_COUNT_BELOW_")
        )

    holdout_sample_adequate = (
        selected_policy is not None
        and v2_candidate_evaluated_by_split["HOLDOUT"]
        >= CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["HOLDOUT"]
    )
    holdout_candidate = comparisons["splits"]["HOLDOUT"]["v2Candidate"]
    holdout_concentration = holdout_candidate["metrics"].get(
        "concentration", {}
    ).get("bestSymbolContributionPct")
    concentration_ok = (
        holdout_sample_adequate
        and holdout_concentration is not None
        and holdout_concentration <= CALIBRATION_SYMBOL_CONCENTRATION_MAX_PCT
    )
    if holdout_sample_adequate and not concentration_ok:
        performance_reasons.append(
            "HOLDOUT_SYMBOL_CONCENTRATION_TOO_HIGH_OR_UNAVAILABLE"
        )
    best_day_contribution = holdout_candidate.get("dayStability", {}).get(
        "bestDayNetContributionPct"
    )
    day_concentration_ok = (
        holdout_sample_adequate
        and best_day_contribution is not None
        and best_day_contribution <= CALIBRATION_DAY_CONCENTRATION_MAX_PCT
    )
    if holdout_sample_adequate and not day_concentration_ok:
        performance_reasons.append(
            "HOLDOUT_DAY_CONCENTRATION_TOO_HIGH_OR_UNAVAILABLE"
        )
    v2_evaluated_days = holdout_candidate.get("dayStability", {}).get(
        "evaluatedTradingDayCount", 0
    )
    multiple_v2_days = holdout_sample_adequate and v2_evaluated_days >= 2
    if holdout_sample_adequate and not multiple_v2_days:
        performance_reasons.append("V2_RESULT_DEPENDS_ON_TOO_FEW_TRADING_DAYS")

    legacy_reasons = []
    if not legacy_regression_preserved:
        legacy_reasons.append("LEGACY_DECISION_MODE_NOT_PRESERVED")
    if not source_artifacts_immutable:
        legacy_reasons.append("SOURCE_ARTIFACT_IMMUTABILITY_FAILED")

    gates = {
        "legacyRegressionPreserved": legacy_regression_preserved,
        "sourceArtifactsImmutable": source_artifacts_immutable,
        "sampleAdequate": not sample_reasons,
        "v2DevelopmentSampleAdequate": (
            v2_candidate_evaluated_by_split["DEVELOPMENT"]
            >= CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["DEVELOPMENT"]
        ),
        "v2ValidationSampleAdequate": (
            v2_candidate_evaluated_by_split["VALIDATION"]
            >= CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["VALIDATION"]
        ),
        "v2HoldoutSampleAdequate": (
            v2_candidate_evaluated_by_split["HOLDOUT"]
            >= CALIBRATION_MIN_V2_SELECTED_BY_SPLIT["HOLDOUT"]
        ),
        "shadowMissingAcceptable": not any(
            "MISSING_RATE" in reason for reason in model_reasons
        ),
        "scoreDistributionsNotCollapsed": not any(
            "SATURATION" in reason or "DISTRIBUTION_COLLAPSED" in reason
            for reason in model_reasons
        ),
        "validationNotMateriallyWorse": validation_ok,
        "holdoutNotMateriallyWorse": holdout_ok,
        "holdoutSymbolConcentrationAcceptable": concentration_ok,
        "dayConcentrationAcceptable": day_concentration_ok,
        "multipleTradingDaysPresent": unique_days >= CALIBRATION_MIN_TRADING_DAYS,
        "v2ResultsSpanMultipleTradingDays": multiple_v2_days,
        "holdoutNotUsedForOptimization": True,
    }
    if sample_reasons:
        recommendation = "COLLECT_MORE_DATA"
        reasons = sample_reasons + legacy_reasons + model_reasons + performance_reasons
    elif legacy_reasons or model_reasons or performance_reasons:
        recommendation = "DO_NOT_MIGRATE"
        reasons = legacy_reasons + model_reasons + performance_reasons
    else:
        recommendation = "READY_FOR_CONTROLLED_TRIAL"
        reasons = ["ALL_CALIBRATION_GATES_PASSED"]
    return {
        "calibrationVersion": CALIBRATION_VERSION,
        "migrationRecommendation": recommendation,
        "reasons": reasons,
        "gates": gates,
        "sample": {
            "uniqueLifecycleCount": unique_lifecycles,
            "uniqueTradingDayCount": unique_days,
            "sourceEvaluatedBySplit": source_evaluated_by_split,
            "legacySelectedEvaluatedBySplit": (
                legacy_selected_evaluated_by_split
            ),
            "v2CandidateEvaluatedBySplit": (
                v2_candidate_evaluated_by_split
            ),
            # Backward-compatible alias with an explicit population label.
            "evaluatedBySplit": source_evaluated_by_split,
            "evaluatedBySplitPopulation": "SOURCE_EVALUATED_LIFECYCLES",
            "minimumPolicy": {
                "uniqueLifecycleCount": CALIBRATION_MIN_UNIQUE_LIFECYCLES,
                "uniqueTradingDayCount": CALIBRATION_MIN_TRADING_DAYS,
                "minimumV2SelectedEvaluatedBySplit": copy.deepcopy(
                    CALIBRATION_MIN_V2_SELECTED_BY_SPLIT
                ),
                "sampleGatePopulation": CALIBRATION_SAMPLE_GATE_POPULATION,
            },
        },
        "development": comparisons["splits"]["DEVELOPMENT"],
        "validation": comparisons["splits"]["VALIDATION"],
        "holdout": comparisons["splits"]["HOLDOUT"],
        "candidatePolicy": copy.deepcopy(selected_policy),
        "v2EvaluationStatus": comparisons.get(
            "v2EvaluationStatus",
            "EVALUATED_WITH_DEVELOPMENT_POLICY" if selected_policy else
            "NOT_EVALUATED_NO_DEVELOPMENT_POLICY",
        ),
        "productionConfigChanged": False,
        "automaticThresholdChanges": False,
    }


def run_calibration(
        run_dirs: list[Path], output_dir: Path | None = None,
        split_ratios: dict[str, int] | None = None, *,
        horizon: str = CALIBRATION_DEFAULT_HORIZON,
        correlation_warning_threshold: float = (
            CALIBRATION_CORRELATION_WARNING_THRESHOLD
        )) -> dict[str, Any]:
    if horizon not in OUTCOME_HORIZONS:
        raise LabError(f"Desteklenmeyen kalibrasyon horizon'u: {horizon}")
    if not 0 <= correlation_warning_threshold <= 1:
        raise LabError("Korelasyon uyarı eşiği 0 ile 1 arasında olmalıdır.")
    resolved_runs = [Path(path).resolve() for path in run_dirs]
    if not resolved_runs:
        raise LabError("--calibrate en az bir run klasörü gerektirir.")
    if len(set(resolved_runs)) != len(resolved_runs):
        raise LabError("Aynı run klasörü kalibrasyona iki kez verilemez.")
    ratios = dict(split_ratios or DEFAULT_SPLIT_RATIOS)
    output_dir = (
        output_dir or resolved_runs[0].parent / "calibration_report"
    ).resolve()
    for run_dir in resolved_runs:
        try:
            output_dir.relative_to(run_dir)
            raise LabError(
                "Kalibrasyon çıktı klasörü source run klasörü içine yazılamaz."
            )
        except ValueError:
            pass

    calibration_policy = build_calibration_config(
        horizon, ratios, correlation_warning_threshold
    )
    calibration_config_hash = build_calibration_config_hash(calibration_policy)
    sources = [load_calibration_source(run_dir, horizon) for run_dir in resolved_runs]
    contract = validate_calibration_run_contracts(sources)
    source_digests = {
        source["runDirectory"]: source["inputFileSha256"] for source in sources
    }
    rows, duplicate_count = deduplicate_calibration_rows([
        row for source in sources for row in source["rows"]
    ])
    raw_snapshot_confidence_rows = [
        row for source in sources for row in source["snapshotConfidenceRows"]
    ]
    snapshot_confidence_rows, snapshot_confidence_duplicate_count = (
        deduplicate_snapshot_confidence_rows(raw_snapshot_confidence_rows)
    )
    split_report = annotate_calibration_splits(rows, ratios)
    development_rows = [
        row for row in rows if row.get("split") == "DEVELOPMENT"
    ]
    candidate_search = search_candidate_policy(development_rows)
    selected_policy = (
        candidate_search["selected"]["policy"]
        if candidate_search.get("selected") else None
    )

    diagnostics = {
        "calibrationVersion": CALIBRATION_VERSION,
        "horizon": horizon,
        "scores": {name: score_diagnostic(rows, name) for name in SCORE_NAMES},
        "overlapAndDoubleCounting": score_overlap_report(
            rows, correlation_warning_threshold
        ),
        "confidenceDataQuality": confidence_data_quality_report(
            rows, snapshot_confidence_rows
        ),
        "interpretationPolicy": {
            "risk": "HIGHER_IS_MORE_RISK_EXPECTED_INVERSE_OUTCOME_RELATION",
            "confidence": "DATA_RELIABILITY_NOT_WIN_PROBABILITY",
            "correlationWarningsDoNotAutomaticallyRemoveScores": True,
        },
    }
    diagnostics["calibrationConfigHash"] = calibration_config_hash
    diagnostics["sourceRunVersionContract"] = copy.deepcopy(contract)
    diagnostics["decisionModeAfterReport"] = "LEGACY"
    diagnostics["productionDecisionModeChanged"] = False
    v2_evaluation_status = (
        "EVALUATED_WITH_DEVELOPMENT_POLICY"
        if selected_policy is not None
        else "NOT_EVALUATED_NO_DEVELOPMENT_POLICY"
    )
    sample_populations = calibration_sample_populations(rows, selected_policy)
    comparisons = {
        "calibrationVersion": CALIBRATION_VERSION,
        "calibrationConfigHash": calibration_config_hash,
        "sourceRunVersionContract": copy.deepcopy(contract),
        "decisionModeAfterReport": "LEGACY",
        "productionDecisionModeChanged": False,
        "horizon": horizon,
        "candidatePolicy": copy.deepcopy(selected_policy),
        "v2EvaluationStatus": v2_evaluation_status,
        "samplePopulations": copy.deepcopy(sample_populations),
        "policySelection": {
            "optimizedOn": "DEVELOPMENT",
            "validationUsedForSearch": False,
            "holdoutUsedForSearch": False,
            "validationEvaluationPerformed": selected_policy is not None,
            "holdoutEvaluationPerformed": selected_policy is not None,
            "noEligibleDevelopmentPolicyBehavior": (
                CALIBRATION_NO_ELIGIBLE_DEVELOPMENT_POLICY_BEHAVIOR
            ),
            "fallbackPolicyAllowed": CALIBRATION_FALLBACK_POLICY_ALLOWED,
        },
        "overall": legacy_v2_comparison(rows, selected_policy),
        "splits": {
            split: legacy_v2_comparison(
                [row for row in rows if row.get("split") == split],
                selected_policy,
            ) for split in SPLIT_ORDER
        },
    }
    current_source_digests = {
        source["runDirectory"]: input_file_digests(
            Path(source["runDirectory"])
        ) for source in sources
    }
    source_immutable = source_digests == current_source_digests
    decision_modes = {source.get("decisionMode") for source in sources}
    legacy_regression_preserved = decision_modes == {"LEGACY"}
    recommendation = migration_recommendation(
        rows, split_report, diagnostics, comparisons, candidate_search,
        legacy_regression_preserved=legacy_regression_preserved,
        source_artifacts_immutable=source_immutable,
    )
    recommendation["calibrationConfigHash"] = calibration_config_hash
    recommendation["sourceRunVersionContract"] = copy.deepcopy(contract)
    recommendation["decisionModeAfterReport"] = "LEGACY"
    calibration_report = {
        "calibrationVersion": CALIBRATION_VERSION,
        "calibrationConfigHash": calibration_config_hash,
        "calibrationConfig": calibration_policy,
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reportOnly": True,
        "decisionModeAfterReport": "LEGACY",
        "productionDecisionModeChanged": False,
        "automaticThresholdChanges": False,
        "thresholdOptimizationPolicy": {
            "DEVELOPMENT": "SEARCH_ALLOWED",
            "VALIDATION": "EVALUATION_ONLY_NO_SEARCH",
            "HOLDOUT": "ONE_FINAL_EVALUATION_NOT_FOR_THRESHOLD_RETUNING",
        },
        "holdoutPolicy": "ONE_FINAL_EVALUATION_NOT_FOR_THRESHOLD_RETUNING",
        "sourceArtifactsImmutable": source_immutable,
        "sourceRuns": [
            {
                "runId": source["runId"],
                "runDirectory": source["runDirectory"],
                "decisionMode": source["decisionMode"],
                "completion": source["completion"],
                "versionValidation": source["versionValidation"],
                "inputFileSha256": source["inputFileSha256"],
            } for source in sources
        ],
        "runVersionContract": contract,
        "sourceRunVersionContract": copy.deepcopy(contract),
        "horizon": horizon,
        "split": split_report,
        "recordCountBeforeDeduplication": sum(
            len(source["rows"]) for source in sources
        ),
        "uniqueLifecycleCount": len(rows),
        "snapshotConfidenceRecordCountBeforeDeduplication": len(
            raw_snapshot_confidence_rows
        ),
        "snapshotConfidenceRecordCount": len(snapshot_confidence_rows),
        "duplicateSnapshotConfidenceRecordsSuppressed": (
            snapshot_confidence_duplicate_count
        ),
        "duplicateLifecycleRecordsSuppressed": duplicate_count,
        "candidatePolicySearch": candidate_search,
        "candidatePolicy": copy.deepcopy(selected_policy),
        "v2EvaluationStatus": v2_evaluation_status,
        "samplePopulations": copy.deepcopy(sample_populations),
        "outputFiles": list(CALIBRATION_OUTPUT_FILES),
    }
    outputs = {
        "calibration_report.json": calibration_report,
        "migration_recommendation.json": recommendation,
        "score_diagnostics.json": diagnostics,
        "legacy_vs_v2.json": comparisons,
    }
    for name, value in outputs.items():
        write_json_atomic(output_dir / name, value)
    after_digests = {
        source["runDirectory"]: input_file_digests(
            Path(source["runDirectory"])
        ) for source in sources
    }
    if source_digests != after_digests:
        raise LabError("Kalibrasyon source scanner artifact'lerini değiştirdi.")
    return {
        "outputDirectory": str(output_dir),
        "reports": outputs,
        "migrationRecommendation": recommendation["migrationRecommendation"],
    }


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ParmTrade backtest analiz ve kalibrasyon laboratuvarı"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", help="Tek run için lifecycle/snapshot/TP-SL analiz raporu")
    mode.add_argument(
        "--calibrate", nargs="+", metavar="RUN",
        help="Bir veya daha fazla tamamlanmış run üzerinde shadow-score kalibrasyonu",
    )
    parser.add_argument("--output", help="Çıktı klasörü")
    parser.add_argument("--split", help="Development,validation,holdout oranları; örn. 60,20,20")
    parser.add_argument(
        "--horizon", choices=OUTCOME_HORIZONS, default=CALIBRATION_DEFAULT_HORIZON,
        help="Kalibrasyon outcome horizon'u; varsayılan 1h",
    )
    parser.add_argument(
        "--correlation-warning-threshold", type=float,
        default=CALIBRATION_CORRELATION_WARNING_THRESHOLD,
        help="Kalibrasyon için mutlak korelasyon uyarı eşiği; varsayılan 0.85",
    )
    parser.add_argument(
        "--allow-incomplete", action="store_true",
        help="Yalnız --run modunda incomplete source run analizine izin ver",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    try:
        if args.calibrate:
            if args.allow_incomplete:
                raise LabError("--allow-incomplete kalibrasyon modunda desteklenmez.")
            result = run_calibration(
                [Path(value) for value in args.calibrate],
                Path(args.output) if args.output else None,
                parse_split_ratios(args.split),
                horizon=args.horizon,
                correlation_warning_threshold=(
                    args.correlation_warning_threshold
                ),
            )
            print(
                "Kalibrasyon raporu tamamlandı: "
                f"{result['outputDirectory']} "
                f"({result['migrationRecommendation']})"
            )
            return 0
        result = run_lab(
            Path(args.run), Path(args.output) if args.output else None,
            parse_split_ratios(args.split), allow_incomplete=args.allow_incomplete,
        )
    except (LabError, OSError, ValueError) as error:
        print(f"Analiz laboratuvarı hatası: {error}", file=sys.stderr)
        return 1
    print(f"Analiz laboratuvarı tamamlandı: {result['outputDirectory']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
