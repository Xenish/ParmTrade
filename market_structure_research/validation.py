from __future__ import annotations

import csv
import io
import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any


MACRO_COHORTS = (
    ("Local mapped", "MAPPED_LOCAL"),
    ("Macro re-entry", "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS"),
    ("Old price coverage only", "OLD_PRICE_COVERAGE_ONLY"),
    ("Extended void", "NO_STRUCTURE_IN_SEARCHED_HISTORY"),
    ("Edge of map", "EDGE_OF_KNOWN_HISTORY"),
    ("Price discovery", "TRUE_PRICE_DISCOVERY"),
)

ROLE_COHORTS = (
    ("Fresh unproven", "FRESH_UNPROVEN"),
    (
        "Historical new-role unconfirmed",
        "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
    ),
    ("New-role retested", "HISTORICAL_LEVEL_NEW_ROLE_RETESTED"),
    ("New-role confirmed", "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED"),
    ("Established", "ESTABLISHED_CURRENT_ROLE"),
    ("Heavily contested", "HEAVILY_CONTESTED"),
    ("Failed", "FAILED_CURRENT_ROLE"),
)

FROZEN_HYPOTHESIS_COHORTS = (
    ("H-MS1", "Recent void"),
    ("H-MS2", "Macro resistance re-entry"),
    ("H-MS3", "Old price coverage without macro resistance"),
    ("H-MS4", "No macro structure in sufficiently searched history"),
    ("H-MS5-EDGE", "Edge of known history"),
    ("H-MS5-PRICE_DISCOVERY", "True price discovery"),
    ("H-R1", "Fresh unproven support"),
    ("H-R2", "Historical new-role unconfirmed support"),
    ("H-R3", "Historical new-role retested support"),
    ("H-R4", "Historical new-role confirmed support"),
    ("H-R5", "Legacy-suppressed historical R-to-S support"),
)

MACRO_VALIDATION_COLUMNS = (
    "cohort", "structureCoverageState", "N",
    "downsideRatePct", "downsideEvaluatedN",
    "tp3RatePct", "sl3RatePct", "firstTouchEvaluatedN",
    "mfeAtLeast1RatePct", "mfeAtLeast3RatePct", "mfeEvaluatedN",
    "medianMfePct", "medianMaePct", "maeEvaluatedN",
)

ROLE_VALIDATION_COLUMNS = (
    "cohort", "roleLifecycleClass", "N",
    "mfeAtLeast1RatePct", "mfeAtLeast3RatePct", "mfeEvaluatedN",
    "tp3RatePct", "sl3RatePct", "tpDecisiveRatePct",
    "tpDecisiveEvaluatedN", "firstTouchEvaluatedN",
    "maeAtMostMinus5RatePct", "maeEvaluatedN",
)

HYPOTHESIS_VALIDATION_COLUMNS = (
    "hypothesisId", "cohort", "N", "eligibilityEvaluatedN",
    "eligibilityUnavailableN", "downsideRatePct", "downsideEvaluatedN",
    "tp3RatePct", "sl3RatePct", "firstTouchEvaluatedN",
    "mfeAtLeast1RatePct", "mfeAtLeast3RatePct", "mfeEvaluatedN",
    "medianMfePct", "medianMaePct", "maeEvaluatedN",
)

_TP3 = "TP3_BEFORE_SL3"
_SL3 = "SL3_BEFORE_TP3"
_FIRST_TOUCH_EVALUATED = frozenset({
    _TP3, _SL3, "NEITHER_WITHIN_4H",
})
_MARKET_STRUCTURE_VARIANT = "MARKET_STRUCTURE_RESEARCH_BASELINE"


def build_pending_market_structure_first_touch_rows(
    lifecycle_history: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Build TP3-vs-SL3 rows without depending on Pareto feature flags."""

    rows = []
    for record in lifecycle_history.get("signals", []):
        if not isinstance(record, Mapping):
            continue
        try:
            signal_id = str(record["signalId"])
            symbol = str(record["symbol"])
            signal_time_ms = int(record["signalTimeMs"])
            signal_price = float(record["signalPrice"])
        except (KeyError, TypeError, ValueError):
            continue
        rows.append({
            "firstTouchId": f"{_MARKET_STRUCTURE_VARIANT}:{signal_id}",
            "variantId": _MARKET_STRUCTURE_VARIANT,
            "lifecycleId": signal_id,
            "parentBaselineLifecycleId": signal_id,
            "symbol": symbol,
            "signalTimeMs": signal_time_ms,
            "signalPrice": signal_price,
            "entryModel": "SIGNAL_CLOSE",
            "horizonMinutes": 240,
            "tpPrice": signal_price * 1.03,
            "slPrice": signal_price * 0.97,
            "status": "PENDING",
            "firstTouchTimeMs": None,
            "evaluatedCandleCount": 0,
            "mfe4hPct": None,
            "mae4hPct": None,
            "dataQualityReason": None,
            "pathDataQualityStatus": "PENDING",
            "pathDataQualityReason": None,
        })
    return sorted(
        rows,
        key=lambda row: (
            row["signalTimeMs"], row["symbol"], row["lifecycleId"]
        ),
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _finite(value: Any) -> float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        return None
    return float(value)


def _rate(count: int, denominator: int) -> float | None:
    return None if denominator == 0 else count / denominator * 100.0


def _signal_key(item: Mapping[str, Any]) -> tuple[str, int] | None:
    symbol = item.get("symbol")
    signal_time = item.get("signalTimeMs")
    if (
        not isinstance(symbol, str)
        or isinstance(signal_time, bool)
        or not isinstance(signal_time, int)
    ):
        return None
    return symbol, signal_time


def _first_touch_by_signal(
    rows: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, int], str]:
    result: dict[tuple[str, int], str] = {}
    for row in rows:
        if row.get("variantId") not in {
            None, "PARETO_BASELINE_V1", _MARKET_STRUCTURE_VARIANT,
        }:
            continue
        key = _signal_key(row)
        status = row.get("status")
        if key is not None and status in _FIRST_TOUCH_EVALUATED:
            if key in result and result[key] != status:
                raise ValueError(
                    "Conflicting baseline TP3/SL3 first-touch result: "
                    f"{key}"
                )
            result[key] = str(status)
    return result


def _research_record(
    record: Mapping[str, Any],
    first_touch: Mapping[tuple[str, int], str],
    downside_by_signal: Mapping[str, bool | None],
) -> dict[str, Any] | None:
    initial = _mapping(record.get("initialSnapshot"))
    research = _mapping(initial.get("marketStructureResearch"))
    if not research:
        return None
    excursion = _mapping(_mapping(record.get("excursions")).get("4h"))
    mfe = (
        _finite(excursion.get("mfePct"))
        if excursion.get("status") == "EVALUATED" else None
    )
    mae = (
        _finite(excursion.get("maePct"))
        if excursion.get("status") == "EVALUATED" else None
    )
    nearest_support = _mapping(
        _mapping(research.get("roleLifecycleContext")).get(
            "nearestGeometricSupport"
        )
    )
    signal_id = record.get("signalId")
    downside = (
        downside_by_signal.get(str(signal_id))
        if signal_id is not None else None
    )
    hypotheses = _mapping(
        _mapping(research.get("frozenHypothesisEligibility")).get(
            "hypotheses"
        )
    )
    return {
        "state": research.get("structureCoverageState"),
        "roleClass": nearest_support.get("roleLifecycleClass"),
        "mfe": mfe,
        "mae": mae,
        "firstTouch": first_touch.get(_signal_key(record)),
        "downside": downside if isinstance(downside, bool) else None,
        "hypothesisEligibility": {
            hypothesis_id: _mapping(hypotheses.get(hypothesis_id)).get(
                "evaluationStatus"
            )
            for hypothesis_id, _ in FROZEN_HYPOTHESIS_COHORTS
        },
    }


def _common_metrics(values: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    mfes = [item["mfe"] for item in values if item.get("mfe") is not None]
    maes = [item["mae"] for item in values if item.get("mae") is not None]
    first_touches = [
        item["firstTouch"] for item in values
        if item.get("firstTouch") in _FIRST_TOUCH_EVALUATED
    ]
    downsides = [
        item["downside"] for item in values
        if isinstance(item.get("downside"), bool)
    ]
    decisive_touches = [
        value for value in first_touches if value in {_TP3, _SL3}
    ]
    return {
        "N": len(values),
        "downsideRatePct": _rate(sum(downsides), len(downsides)),
        "downsideEvaluatedN": len(downsides),
        "tp3RatePct": _rate(first_touches.count(_TP3), len(first_touches)),
        "sl3RatePct": _rate(first_touches.count(_SL3), len(first_touches)),
        "firstTouchEvaluatedN": len(first_touches),
        "mfeAtLeast1RatePct": _rate(sum(value >= 1 for value in mfes), len(mfes)),
        "mfeAtLeast3RatePct": _rate(sum(value >= 3 for value in mfes), len(mfes)),
        "mfeEvaluatedN": len(mfes),
        "medianMfePct": None if not mfes else statistics.median(mfes),
        "medianMaePct": None if not maes else statistics.median(maes),
        "maeEvaluatedN": len(maes),
        "maeAtMostMinus5RatePct": _rate(
            sum(value <= -5 for value in maes), len(maes)
        ),
        "tpDecisiveRatePct": _rate(
            decisive_touches.count(_TP3), len(decisive_touches),
        ),
        "tpDecisiveEvaluatedN": len(decisive_touches),
    }


def build_market_structure_validation(
    lifecycle_history: Mapping[str, Any],
    *,
    first_touch_results: Sequence[Mapping[str, Any]] = (),
    downside_by_signal: Mapping[str, bool | None] | None = None,
    first_touch_source_error: str | None = None,
) -> dict[str, Any] | None:
    """Build fixed semantic cohorts without optimizing any threshold."""

    records = [
        item for item in lifecycle_history.get("signals", [])
        if isinstance(item, Mapping)
    ]
    identities: set[tuple[str, Any]] = set()
    for record in records:
        identity = (
            ("SIGNAL_ID", str(record["signalId"]))
            if record.get("signalId") is not None
            else ("SIGNAL_KEY", _signal_key(record))
        )
        if identity in identities:
            raise ValueError(
                f"Duplicate canonical research lifecycle: {identity}"
            )
        identities.add(identity)
    first_touch = _first_touch_by_signal(first_touch_results)
    first_touch_statuses = [
        str(row.get("status"))
        for row in first_touch_results
        if isinstance(row, Mapping) and row.get("status") is not None
    ]
    first_touch_evaluation_attempted = any(
        status != "PENDING" for status in first_touch_statuses
    )
    normalized = [
        value for value in (
            _research_record(
                record,
                first_touch,
                downside_by_signal or {},
            )
            for record in records
        )
        if value is not None
    ]
    if not normalized:
        return None
    macro_rows = []
    for label, state in MACRO_COHORTS:
        values = [item for item in normalized if item["state"] == state]
        macro_rows.append({
            "cohort": label,
            "structureCoverageState": state,
            **{
                key: value for key, value in _common_metrics(values).items()
                if key in MACRO_VALIDATION_COLUMNS
            },
        })
    role_rows = []
    for label, role_class in ROLE_COHORTS:
        values = [
            item for item in normalized if item["roleClass"] == role_class
        ]
        role_rows.append({
            "cohort": label,
            "roleLifecycleClass": role_class,
            **{
                key: value for key, value in _common_metrics(values).items()
                if key in ROLE_VALIDATION_COLUMNS
            },
        })
    macro_assigned_n = sum(row["N"] for row in macro_rows)
    role_assigned_n = sum(row["N"] for row in role_rows)

    hypothesis_rows = []
    for hypothesis_id, label in FROZEN_HYPOTHESIS_COHORTS:
        eligible = [
            item for item in normalized
            if _mapping(item.get("hypothesisEligibility")).get(
                hypothesis_id
            ) == "ELIGIBLE"
        ]
        eligibility_evaluated_n = sum(
            _mapping(item.get("hypothesisEligibility")).get(hypothesis_id)
            in {"ELIGIBLE", "NOT_ELIGIBLE"}
            for item in normalized
        )
        hypothesis_rows.append({
            "hypothesisId": hypothesis_id,
            "cohort": label,
            "eligibilityEvaluatedN": eligibility_evaluated_n,
            "eligibilityUnavailableN": (
                len(normalized) - eligibility_evaluated_n
            ),
            **{
                key: value for key, value in _common_metrics(eligible).items()
                if key in HYPOTHESIS_VALIDATION_COLUMNS
            },
        })

    def unassigned_counts(field: str, assigned: set[str]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in normalized:
            value = item.get(field)
            if value in assigned:
                continue
            label = "NULL_OR_UNAVAILABLE" if value is None else str(value)
            counts[label] = counts.get(label, 0) + 1
        return dict(sorted(counts.items()))

    return {
        "schemaVersion": "market-structure-memory-validation-v0",
        "decisionImpact": "SHADOW_ONLY",
        "thresholdOptimizationApplied": False,
        "downsideDefinition": {
            "status": (
                "SUPPLIED_EXTERNALLY"
                if downside_by_signal else "UNAVAILABLE_DEFINITION_NOT_FROZEN"
            ),
            "rateFieldsRemainNullWithoutDefinition": True,
        },
        "firstTouchDefinition": "ENTRY_SIGNAL_CLOSE_TP3_VS_SL3_WITHIN_4H",
        "firstTouchSourceStatus": (
            "ERROR_SHADOW_ONLY"
            if first_touch_source_error else (
                "AVAILABLE"
                if first_touch_evaluation_attempted
                else "UNAVAILABLE_NOT_EVALUATED"
            )
        ),
        "firstTouchSourceError": first_touch_source_error,
        "firstTouchRateEligibleN": len(first_touch),
        "firstTouchSameCandleAmbiguousN": first_touch_statuses.count(
            "SAME_CANDLE_AMBIGUOUS"
        ),
        "firstTouchDataUnavailableN": first_touch_statuses.count(
            "DATA_UNAVAILABLE"
        ),
        "excursionHorizon": "4h",
        "roleObservationBasis": "NEAREST_GEOMETRIC_SUPPORT_AT_SIGNAL",
        "coverageRowsBasis": (
            "STRUCTURE_COVERAGE_STATE_NOT_FROZEN_HYPOTHESIS_ELIGIBILITY"
        ),
        "hypothesisRowsBasis": "EXPLICIT_FROZEN_HYPOTHESIS_ELIGIBILITY",
        "unknownHypothesisEligibilityIsFalse": False,
        "tpDecisiveDefinition": (
            "TP3_BEFORE_SL3_SHARE_AMONG_DECISIVE_NON_AMBIGUOUS_PATHS"
        ),
        "researchLifecycleN": len(normalized),
        "validationPopulation": {
            "researchLifecycleN": len(normalized),
            "macroCohortAssignedN": macro_assigned_n,
            "macroCohortUnassignedN": len(normalized) - macro_assigned_n,
            "macroUnassignedStateCounts": unassigned_counts(
                "state", {value for _, value in MACRO_COHORTS}
            ),
            "roleCohortAssignedN": role_assigned_n,
            "roleCohortUnassignedN": len(normalized) - role_assigned_n,
            "roleUnassignedClassCounts": unassigned_counts(
                "roleClass", {value for _, value in ROLE_COHORTS}
            ),
            "frozenHypothesisEligibility": {
                row["hypothesisId"]: {
                    "eligibleN": row["N"],
                    "eligibilityEvaluatedN": row[
                        "eligibilityEvaluatedN"
                    ],
                    "eligibilityUnavailableN": row[
                        "eligibilityUnavailableN"
                    ],
                }
                for row in hypothesis_rows
            },
        },
        "macroRows": macro_rows,
        "roleRows": role_rows,
        "hypothesisRows": hypothesis_rows,
    }


def validation_csv(
    rows: Sequence[Mapping[str, Any]], columns: Sequence[str],
) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output, fieldnames=list(columns), lineterminator="\n",
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column) for column in columns})
    return output.getvalue()
