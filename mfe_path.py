"""Stage 3 MFE path analytics for ParmTrade candidate variants.

This module is deliberately analysis-only.  It consumes already-created
candidate lifecycle records plus completed 15m candles supplied by the caller.
It never changes scanner eligibility, lifecycle state, scores, or decisions.
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from candidate_variants import CANDIDATE_VARIANTS, SUPPORTED_CANDIDATE_VARIANTS

MFE_PATH_VERSION = "1.1"
PATH_HORIZON_MINUTES = 240
PATH_GRANULARITY = "15m"
FIFTEEN_MINUTES_MS = 15 * 60_000
DEFAULT_MILESTONES_PCT = (1.0, 2.0, 3.0, 5.0)
LONG = "LONG"
SHORT = "SHORT"
PATH_EVALUATED = "EVALUATED"
PATH_PENDING = "PENDING"
PATH_PARTIAL = "PARTIAL"
PATH_DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
PATH_COMPLETE = "COMPLETE"

TIME_TO_MFE_BUCKETS = (
    "NO_FAVORABLE_EXCURSION",
    "0-15m", "16-30m", "31-60m", "61-120m", "121-180m", "181-240m"
)
TIME_TO_1PCT_BUCKETS = ("<=15m", "30m", "45-60m", ">60m")
OI_BUCKETS = ("OI_LT_0", "OI_0_1", "OI_1_3", "OI_3_5", "OI_GTE_5")
RETENTION_CLASSES = (
    "RETAINED_MOST", "PARTIAL_GIVEBACK", "HEAVY_GIVEBACK", "FULL_REVERSAL"
)
CONTINUATION_TRANSITIONS = (
    (1.0, 2.0), (1.0, 3.0), (1.0, 5.0),
    (2.0, 3.0), (2.0, 5.0), (3.0, 5.0),
)
TRANSITION_TIME_PAIRS = ((1.0, 2.0), (1.0, 3.0), (2.0, 3.0), (3.0, 5.0))


def _resolved_variant_ids(
    *,
    histories: Mapping[str, Mapping[str, Any]] | None = None,
    paths: Sequence[Mapping[str, Any]] | None = None,
    variant_ids: Sequence[str] | None = None,
) -> tuple[str, ...]:
    requested = set(variant_ids or ())
    if histories is not None:
        requested.update(histories)
    if paths is not None:
        requested.update(
            str(record["variantId"])
            for record in paths if record.get("variantId")
        )
    if not requested:
        return tuple(CANDIDATE_VARIANTS)
    unknown = requested - set(SUPPORTED_CANDIDATE_VARIANTS)
    if unknown:
        raise ValueError(
            "Desteklenmeyen MFE path candidate variant: "
            + ", ".join(sorted(unknown))
        )
    return tuple(
        variant_id for variant_id in SUPPORTED_CANDIDATE_VARIANTS
        if variant_id in requested
    )


def _numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return statistics.fmean(values) if values else None


def _median(values: Iterable[float]) -> float | None:
    values = list(values)
    return statistics.median(values) if values else None


def _percentile(values: Iterable[float], fraction: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] * (1 - weight) + ordered[upper] * weight)


def _pct(numerator: float, denominator: float) -> float | None:
    if not denominator:
        return None
    return numerator / denominator * 100.0


def _iso_ms(value_ms: int | None) -> str | None:
    if value_ms is None:
        return None
    return datetime.fromtimestamp(value_ms / 1000, timezone.utc).isoformat(timespec="seconds")


def _directional_return(entry_price: float, price: float, direction: str) -> float:
    change = (price - entry_price) / entry_price * 100.0
    return change if direction == LONG else -change


def _milestone_key(pct: float) -> str:
    if float(pct).is_integer():
        return f"{int(pct)}pct"
    return f"{str(pct).replace('.', '_')}pct"


def _expected_open_times(signal_time_ms: int, horizon_minutes: int) -> list[int]:
    count = horizon_minutes // 15
    return [signal_time_ms + index * FIFTEEN_MINUTES_MS for index in range(count)]


def _retention_class(retention_pct: float | None) -> str | None:
    if retention_pct is None:
        return None
    if retention_pct >= 75:
        return "RETAINED_MOST"
    if retention_pct >= 25:
        return "PARTIAL_GIVEBACK"
    if retention_pct >= 0:
        return "HEAVY_GIVEBACK"
    return "FULL_REVERSAL"


def calculate_excursion_path(
        entry_price: float,
        signal_time_ms: int,
        direction: str,
        candles: Iterable[list[Any]],
        horizon_minutes: int = PATH_HORIZON_MINUTES,
        milestones_pct: Iterable[float] = DEFAULT_MILESTONES_PCT,
) -> dict[str, Any]:
    """Calculate direction-aware 15m excursion path without inventing intrabar order."""
    entry_price = float(entry_price)
    signal_time_ms = int(signal_time_ms)
    if entry_price <= 0:
        raise ValueError("entry_price sıfır veya negatif olamaz.")
    if direction not in {LONG, SHORT}:
        raise ValueError(f"Geçersiz yön: {direction}")
    if horizon_minutes <= 0 or horizon_minutes % 15:
        raise ValueError("horizon_minutes pozitif ve 15 dakikanın katı olmalıdır.")

    milestones = tuple(float(value) for value in milestones_pct)
    if any(value <= 0 for value in milestones):
        raise ValueError("Milestone değerleri pozitif olmalıdır.")
    expected_times = _expected_open_times(signal_time_ms, horizon_minutes)
    expected_set = set(expected_times)

    by_open: dict[int, list[Any]] = {}
    duplicate_open_times: list[int] = []
    for candle in candles:
        if not isinstance(candle, (list, tuple)) or len(candle) < 7:
            continue
        try:
            open_time = int(candle[0])
        except (TypeError, ValueError):
            continue
        if open_time not in expected_set:
            continue
        if open_time in by_open:
            duplicate_open_times.append(open_time)
            continue
        by_open[open_time] = list(candle)

    missing = [value for value in expected_times if value not in by_open]
    if missing:
        return {
            "pathStatus": PATH_PARTIAL,
            "pathDataQuality": PATH_PARTIAL,
            "pathGranularity": PATH_GRANULARITY,
            "intrabarOrderKnown": False,
            "intrabarOrderUnknown": True,
            "expectedCandleCount": len(expected_times),
            "candleCount": len(by_open),
            "missingCandleOpenTimes": missing,
            "duplicateCandleOpenTimes": sorted(set(duplicate_open_times)),
            "milestonesPct": list(milestones),
        }

    ordered = [by_open[value] for value in expected_times]
    highs = [float(candle[2]) for candle in ordered]
    lows = [float(candle[3]) for candle in ordered]
    closes = [float(candle[4]) for candle in ordered]

    # The entry itself is an explicit zero-excursion anchor and is earlier than
    # every future candle.  Candle extrema replace the anchor only when they
    # produce a strictly favorable/adverse excursion.
    mfe_source = "ENTRY_ANCHOR"
    mae_source = "ENTRY_ANCHOR"
    mfe_index: int | None = None
    mae_index: int | None = None
    mfe_price = entry_price
    mae_price = entry_price
    mfe_boundary_ms = signal_time_ms
    mae_boundary_ms = signal_time_ms
    mfe_candle = None
    mae_candle = None

    if direction == LONG:
        future_mfe_index = max(range(len(ordered)), key=lambda index: highs[index])
        future_mae_index = min(range(len(ordered)), key=lambda index: lows[index])
        if highs[future_mfe_index] > entry_price:
            mfe_source = "CANDLE"
            mfe_index = future_mfe_index
            mfe_price = highs[mfe_index]
            mfe_candle = ordered[mfe_index]
            mfe_boundary_ms = int(mfe_candle[6]) + 1
        if lows[future_mae_index] < entry_price:
            mae_source = "CANDLE"
            mae_index = future_mae_index
            mae_price = lows[mae_index]
            mae_candle = ordered[mae_index]
            mae_boundary_ms = int(mae_candle[6]) + 1
        raw_mfe = (mfe_price - entry_price) / entry_price * 100.0
        raw_mae = (mae_price - entry_price) / entry_price * 100.0
    else:
        future_mfe_index = min(range(len(ordered)), key=lambda index: lows[index])
        future_mae_index = max(range(len(ordered)), key=lambda index: highs[index])
        if lows[future_mfe_index] < entry_price:
            mfe_source = "CANDLE"
            mfe_index = future_mfe_index
            mfe_price = lows[mfe_index]
            mfe_candle = ordered[mfe_index]
            mfe_boundary_ms = int(mfe_candle[6]) + 1
        if highs[future_mae_index] > entry_price:
            mae_source = "CANDLE"
            mae_index = future_mae_index
            mae_price = highs[mae_index]
            mae_candle = ordered[mae_index]
            mae_boundary_ms = int(mae_candle[6]) + 1
        raw_mfe = (entry_price - mfe_price) / entry_price * 100.0
        raw_mae = (entry_price - mae_price) / entry_price * 100.0

    # Keep the legacy numeric excursion contract exactly unchanged.
    mfe_pct = max(0.0, raw_mfe)
    mae_pct = min(0.0, raw_mae)
    time_to_mfe = (mfe_boundary_ms - signal_time_ms) / 60_000.0
    time_to_mae = (mae_boundary_ms - signal_time_ms) / 60_000.0

    same_entry_anchor_extreme = mfe_source == "ENTRY_ANCHOR" and mae_source == "ENTRY_ANCHOR"
    same_extreme_candle = (
        mfe_source == "CANDLE"
        and mae_source == "CANDLE"
        and mfe_index == mae_index
    )
    if same_entry_anchor_extreme or same_extreme_candle:
        mfe_before_mae = None
        mae_before_mfe = None
    elif mfe_source == "ENTRY_ANCHOR":
        mfe_before_mae = True
        mae_before_mfe = False
    elif mae_source == "ENTRY_ANCHOR":
        mfe_before_mae = False
        mae_before_mfe = True
    else:
        mfe_before_mae = bool(mfe_index < mae_index)
        mae_before_mfe = bool(mae_index < mfe_index)

    movement_milestones: dict[str, dict[str, Any]] = {}
    convenience: dict[str, float | None] = {}
    for milestone in milestones:
        key = _milestone_key(milestone)
        threshold = (
            entry_price * (1.0 + milestone / 100.0)
            if direction == LONG
            else entry_price * (1.0 - milestone / 100.0)
        )
        hit_index = None
        for index, candle in enumerate(ordered):
            extreme = float(candle[2]) if direction == LONG else float(candle[3])
            if (direction == LONG and extreme >= threshold) or (
                    direction == SHORT and extreme <= threshold):
                hit_index = index
                break
        if hit_index is None:
            movement_milestones[key] = {
                "hit": False,
                "firstHitMinutes": None,
                "firstHitAt": None,
                "firstHitCandleOpenTime": None,
                "firstHitCandleCloseTime": None,
            }
            convenience[f"timeTo{key[0:-3].replace('_', '.')}PctMinutes"] = None
        else:
            candle = ordered[hit_index]
            boundary_ms = int(candle[6]) + 1
            first_hit_minutes = (boundary_ms - signal_time_ms) / 60_000.0
            movement_milestones[key] = {
                "hit": True,
                "firstHitMinutes": first_hit_minutes,
                "firstHitAt": _iso_ms(boundary_ms),
                "firstHitCandleOpenTime": int(candle[0]),
                "firstHitCandleCloseTime": int(candle[6]),
            }
            convenience[f"timeTo{key[0:-3].replace('_', '.')}PctMinutes"] = first_hit_minutes

    # Stable convenience names for the required milestones.
    for integer in (1, 2, 3, 5):
        key = f"{integer}pct"
        convenience[f"timeTo{integer}PctMinutes"] = (
            movement_milestones.get(key, {}).get("firstHitMinutes")
        )

    if mfe_source == "ENTRY_ANCHOR":
        pre_mfe_worst_price = entry_price
        pre_mfe_mae = 0.0
        pre_mfe_includes_mfe_candle_intrabar_unknown = False
        post_mfe = ordered
    else:
        # Inclusive/conservative Stage-3 behavior is preserved for candle-based
        # MFE because high/low order inside the MFE candle is unknown at 15m.
        pre_mfe = ordered[:mfe_index + 1]
        pre_mfe_includes_mfe_candle_intrabar_unknown = True
        if direction == LONG:
            pre_mfe_worst_price = min(float(candle[3]) for candle in pre_mfe)
            pre_mfe_mae = min(
                0.0, (pre_mfe_worst_price - entry_price) / entry_price * 100.0
            )
        else:
            pre_mfe_worst_price = max(float(candle[2]) for candle in pre_mfe)
            pre_mfe_mae = min(
                0.0, (entry_price - pre_mfe_worst_price) / entry_price * 100.0
            )
        post_mfe = ordered[mfe_index:]

    if direction == LONG:
        post_mfe_worst_price = min(float(candle[3]) for candle in post_mfe)
        computed_giveback_relative = max(
            0.0, (mfe_price - post_mfe_worst_price) / mfe_price * 100.0
        ) if mfe_price > 0 else None
    else:
        post_mfe_worst_price = max(float(candle[2]) for candle in post_mfe)
        computed_giveback_relative = max(
            0.0, (post_mfe_worst_price - mfe_price) / mfe_price * 100.0
        ) if mfe_price > 0 else None
    post_mfe_worst_directional_return = _directional_return(
        entry_price, post_mfe_worst_price, direction
    )

    giveback_available = mfe_pct > 0
    if giveback_available:
        giveback_pct_points = max(
            0.0, mfe_pct - post_mfe_worst_directional_return
        )
        giveback_relative = computed_giveback_relative
    else:
        giveback_pct_points = None
        giveback_relative = None

    end_return_pct = _directional_return(entry_price, closes[-1], direction)
    retention_pct = (
        end_return_pct / mfe_pct * 100.0 if mfe_pct > 0 else None
    )

    return {
        "pathStatus": PATH_EVALUATED,
        "pathDataQuality": PATH_COMPLETE,
        "pathGranularity": PATH_GRANULARITY,
        "intrabarOrderKnown": False,
        "intrabarOrderUnknown": True,
        "expectedCandleCount": len(expected_times),
        "candleCount": len(ordered),
        "missingCandleOpenTimes": [],
        "duplicateCandleOpenTimes": sorted(set(duplicate_open_times)),
        "mfePct": mfe_pct,
        "mfePrice": mfe_price,
        "mfeReachedAt": _iso_ms(mfe_boundary_ms),
        "mfeCandleOpenTime": int(mfe_candle[0]) if mfe_candle is not None else None,
        "mfeCandleCloseTime": int(mfe_candle[6]) if mfe_candle is not None else None,
        "timeToMfeMinutes": time_to_mfe,
        "mfeSource": mfe_source,
        "maePct": mae_pct,
        "maePrice": mae_price,
        "maeReachedAt": _iso_ms(mae_boundary_ms),
        "maeCandleOpenTime": int(mae_candle[0]) if mae_candle is not None else None,
        "maeCandleCloseTime": int(mae_candle[6]) if mae_candle is not None else None,
        "timeToMaeMinutes": time_to_mae,
        "maeSource": mae_source,
        "mfeBeforeMae": mfe_before_mae,
        "maeBeforeMfe": mae_before_mfe,
        "sameCandleMfeMaeExtreme": same_extreme_candle,
        "sameEntryAnchorMfeMaeExtreme": same_entry_anchor_extreme,
        "movementMilestones": movement_milestones,
        **convenience,
        "preMfeMaePct": pre_mfe_mae,
        "preMfeWorstPrice": pre_mfe_worst_price,
        "preMfeIncludesMfeCandleIntrabarUnknown": pre_mfe_includes_mfe_candle_intrabar_unknown,
        "postMfeWorstPrice": post_mfe_worst_price,
        "postMfeWorstDirectionalReturnPct": post_mfe_worst_directional_return,
        "givebackAvailable": giveback_available,
        "maxGivebackFromMfePctPoints": giveback_pct_points,
        "maxGivebackFromMfeRelativePct": giveback_relative,
        "postMfeIncludesMfeCandleIntrabarUnknown": mfe_source == "CANDLE",
        "endReturnPct": end_return_pct,
        "mfeRetainedAtEndPct": retention_pct,
        "retentionClass": _retention_class(retention_pct),
        "milestonesPct": list(milestones),
    }


def _initial_value(record: Mapping[str, Any], key: str) -> Any:
    initial = record.get("initialSnapshot")
    if isinstance(initial, Mapping) and key in initial:
        return initial.get(key)
    return record.get(key)


def _oi_bucket(value: Any) -> str:
    value = _numeric(value)
    if value is None:
        return "UNAVAILABLE"
    if value < 0:
        return "OI_LT_0"
    if value < 1:
        return "OI_0_1"
    if value < 3:
        return "OI_1_3"
    if value < 5:
        return "OI_3_5"
    return "OI_GTE_5"


def _candidate_artifact_hashes(run_dir: Path | str) -> dict[str, str]:
    root = Path(run_dir) / "candidate_variants"
    result: dict[str, str] = {}
    if not root.exists():
        return result
    for path in sorted(root.rglob("*")):
        if path.is_file():
            result[path.relative_to(Path(run_dir)).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return result


def _pending_path_record(variant_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "variantId": variant_id,
        "variantLifecycleId": record.get("signalId"),
        "symbol": record.get("symbol"),
        "signalTimeUtc": record.get("signalTimeUtc"),
        "signalTimeMs": record.get("signalTimeMs"),
        "signalPrice": record.get("signalPrice"),
        "direction": record.get("signalDirection"),
        "parentBaselineVariantLifecycleId": record.get("parentBaselineVariantLifecycleId"),
        "entryDelayFromBaselineMinutes": record.get("entryDelayFromBaselineMinutes"),
        "baselineLineageStatus": record.get("baselineLineageStatus"),
        "openInterestChange1hPct": _initial_value(record, "openInterestChange1hPct"),
        "pathStatus": PATH_PENDING,
        "pathDataQuality": PATH_PENDING,
        "pathGranularity": PATH_GRANULARITY,
        "intrabarOrderKnown": False,
        "intrabarOrderUnknown": True,
        "outcomeSemantics": "OUTCOME_ONLY",
    }


def build_lifecycle_path_record(
        variant_id: str,
        record: Mapping[str, Any],
        evaluation_cutoff_ms: int,
        candle_resolver: Callable[[str, int, int, int], Iterable[list[Any]]] | None,
) -> dict[str, Any]:
    """Build one immutable path view from a candidate lifecycle record."""
    base = _pending_path_record(variant_id, record)
    signal_time_ms = record.get("signalTimeMs")
    signal_price = _numeric(record.get("signalPrice"))
    direction = record.get("signalDirection")
    if signal_time_ms is None or signal_price is None or direction not in {LONG, SHORT}:
        base.update({
            "pathStatus": PATH_DATA_UNAVAILABLE,
            "pathDataQuality": PATH_DATA_UNAVAILABLE,
            "pathError": "INVALID_SIGNAL_CONTRACT",
        })
        return base

    signal_time_ms = int(signal_time_ms)
    due_time_ms = signal_time_ms + PATH_HORIZON_MINUTES * 60_000
    base["pathDueTimeMs"] = due_time_ms
    base["pathDueTimeUtc"] = _iso_ms(due_time_ms)
    if due_time_ms > int(evaluation_cutoff_ms):
        return base
    if candle_resolver is None:
        base.update({
            "pathStatus": PATH_DATA_UNAVAILABLE,
            "pathDataQuality": PATH_DATA_UNAVAILABLE,
            "pathError": "CANDLE_RESOLVER_UNAVAILABLE",
        })
        return base

    try:
        candles = list(candle_resolver(
            str(record.get("symbol")), signal_time_ms, due_time_ms,
            int(evaluation_cutoff_ms),
        ))
        calculated = calculate_excursion_path(
            signal_price, signal_time_ms, direction, candles,
            horizon_minutes=PATH_HORIZON_MINUTES,
            milestones_pct=DEFAULT_MILESTONES_PCT,
        )
    except Exception as error:  # analysis artifact should surface, not hide, bad data
        base.update({
            "pathStatus": PATH_DATA_UNAVAILABLE,
            "pathDataQuality": PATH_DATA_UNAVAILABLE,
            "pathError": f"{type(error).__name__}: {error}",
        })
        return base

    base.update(calculated)
    if calculated.get("pathStatus") == PATH_EVALUATED:
        excursion = record.get("excursions", {}).get("4h", {})
        legacy_mfe = _numeric(excursion.get("mfePct")) if excursion.get("status") == "EVALUATED" else None
        legacy_mae = _numeric(excursion.get("maePct")) if excursion.get("status") == "EVALUATED" else None
        if legacy_mfe is not None and legacy_mae is not None:
            mfe_match = math.isclose(calculated["mfePct"], legacy_mfe, rel_tol=0.0, abs_tol=1e-9)
            mae_match = math.isclose(calculated["maePct"], legacy_mae, rel_tol=0.0, abs_tol=1e-9)
            base["legacyExcursionMatch"] = mfe_match and mae_match
            base["legacyMfePct"] = legacy_mfe
            base["legacyMaePct"] = legacy_mae
        else:
            base["legacyExcursionMatch"] = None
            base["legacyMfePct"] = legacy_mfe
            base["legacyMaePct"] = legacy_mae
    return base


def build_lifecycle_paths(
        histories: Mapping[str, Mapping[str, Any]],
        evaluation_cutoff_ms: int,
        candle_resolver: Callable[[str, int, int, int], Iterable[list[Any]]] | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for variant_id in _resolved_variant_ids(histories=histories):
        records = histories.get(variant_id, {}).get("signals", [])
        for record in records:
            rows.append(build_lifecycle_path_record(
                variant_id, record, evaluation_cutoff_ms, candle_resolver
            ))
    return rows


def _complete(records: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        record for record in records
        if record.get("pathStatus") == PATH_EVALUATED
        and record.get("pathDataQuality") == PATH_COMPLETE
    ]


def _milestone_minutes(record: Mapping[str, Any], pct: float) -> float | None:
    return _numeric(
        record.get("movementMilestones", {}).get(_milestone_key(pct), {}).get("firstHitMinutes")
    )


def _milestone_hit(record: Mapping[str, Any], pct: float) -> bool:
    return record.get("movementMilestones", {}).get(_milestone_key(pct), {}).get("hit") is True


def summarize_variant_path(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    completed = _complete(records)
    partial = [record for record in records if record.get("pathStatus") == PATH_PARTIAL]
    pending = [record for record in records if record.get("pathStatus") == PATH_PENDING]
    unavailable = [record for record in records if record.get("pathStatus") == PATH_DATA_UNAVAILABLE]
    legacy_matches = [
        record.get("legacyExcursionMatch") for record in completed
        if record.get("legacyExcursionMatch") is not None
    ]
    return {
        "totalLifecyclePathCount": len(records),
        "completedPathCount": len(completed),
        "partialPathCount": len(partial),
        "pendingPathCount": len(pending),
        "dataUnavailablePathCount": len(unavailable),
        "uniqueSymbolCount": len({record.get("symbol") for record in records if record.get("symbol")}),
        "completedUniqueSymbolCount": len({record.get("symbol") for record in completed if record.get("symbol")}),
        "meanMfePct": _mean(_numeric(record.get("mfePct")) for record in completed if _numeric(record.get("mfePct")) is not None),
        "medianMfePct": _median(_numeric(record.get("mfePct")) for record in completed if _numeric(record.get("mfePct")) is not None),
        "meanMaePct": _mean(_numeric(record.get("maePct")) for record in completed if _numeric(record.get("maePct")) is not None),
        "medianMaePct": _median(_numeric(record.get("maePct")) for record in completed if _numeric(record.get("maePct")) is not None),
        "meanTimeToMfeMinutes": _mean(_numeric(record.get("timeToMfeMinutes")) for record in completed if _numeric(record.get("timeToMfeMinutes")) is not None),
        "medianTimeToMfeMinutes": _median(_numeric(record.get("timeToMfeMinutes")) for record in completed if _numeric(record.get("timeToMfeMinutes")) is not None),
        "medianTimeTo1PctMinutes": _median(_milestone_minutes(record, 1.0) for record in completed if _milestone_minutes(record, 1.0) is not None),
        "medianMaxGivebackPctPoints": _median(_numeric(record.get("maxGivebackFromMfePctPoints")) for record in completed if _numeric(record.get("maxGivebackFromMfePctPoints")) is not None),
        "medianPreMfeMaePct": _median(_numeric(record.get("preMfeMaePct")) for record in completed if _numeric(record.get("preMfeMaePct")) is not None),
        "legacyExcursionComparedCount": len(legacy_matches),
        "legacyExcursionMatchCount": sum(value is True for value in legacy_matches),
        "legacyExcursionMismatchCount": sum(value is False for value in legacy_matches),
    }


def build_milestone_hit_rates(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        rates = {}
        for milestone in DEFAULT_MILESTONES_PCT:
            hit_count = sum(_milestone_hit(record, milestone) for record in completed)
            rates[_milestone_key(milestone)] = {
                "N": len(completed),
                "hitCount": hit_count,
                "hitRatePct": _pct(hit_count, len(completed)),
            }
        output[variant_id] = rates
    return output


def _transition_name(source: float, target: float) -> str:
    return f"from{int(source)}To{int(target)}"


def build_milestone_continuation(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        values = {}
        for source, target in CONTINUATION_TRANSITIONS:
            eligible = [record for record in completed if _milestone_hit(record, source)]
            continued = [record for record in eligible if _milestone_hit(record, target)]
            values[_transition_name(source, target)] = {
                "eligibleN": len(eligible),
                "continuedN": len(continued),
                "ratePct": _pct(len(continued), len(eligible)),
            }
        output[variant_id] = values
    return output


def build_milestone_transition_times(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        values = {}
        for source, target in TRANSITION_TIME_PAIRS:
            deltas = []
            for record in completed:
                source_time = _milestone_minutes(record, source)
                target_time = _milestone_minutes(record, target)
                if source_time is None or target_time is None:
                    continue
                deltas.append(target_time - source_time)
            values[_transition_name(source, target)] = {
                "N": len(deltas),
                "meanAdditionalMinutes": _mean(deltas),
                "medianAdditionalMinutes": _median(deltas),
                "p75AdditionalMinutes": _percentile(deltas, 0.75),
            }
        output[variant_id] = values
    return output


def _time_to_mfe_bucket(value: Any, mfe_pct: Any = None) -> str | None:
    mfe_value = _numeric(mfe_pct)
    if mfe_value is not None and mfe_value <= 0:
        return "NO_FAVORABLE_EXCURSION"
    value = _numeric(value)
    if value is None:
        return None
    if value <= 15:
        return "0-15m"
    if value <= 30:
        return "16-30m"
    if value <= 60:
        return "31-60m"
    if value <= 120:
        return "61-120m"
    if value <= 180:
        return "121-180m"
    if value <= 240:
        return "181-240m"
    return None


def _time_to_1pct_bucket(value: Any) -> str | None:
    value = _numeric(value)
    if value is None:
        return None
    if value <= 15:
        return "<=15m"
    if value == 30:
        return "30m"
    if value <= 60:
        return "45-60m"
    return ">60m"


def _bucket_metric_row(variant_id: str, bucket: str, records: list[Mapping[str, Any]]) -> dict[str, Any]:
    has = bool(records)
    return {
        "variantId": variant_id,
        "bucket": bucket,
        "N": len(records),
        "hasCandidates": has,
        "meanMfePct": _mean(_numeric(record.get("mfePct")) for record in records if _numeric(record.get("mfePct")) is not None),
        "medianMfePct": _median(_numeric(record.get("mfePct")) for record in records if _numeric(record.get("mfePct")) is not None),
        "meanMaePct": _mean(_numeric(record.get("maePct")) for record in records if _numeric(record.get("maePct")) is not None),
        "medianMaePct": _median(_numeric(record.get("maePct")) for record in records if _numeric(record.get("maePct")) is not None),
        "meanEndReturnPct": _mean(_numeric(record.get("endReturnPct")) for record in records if _numeric(record.get("endReturnPct")) is not None),
        "medianGivebackPctPoints": _median(_numeric(record.get("maxGivebackFromMfePctPoints")) for record in records if _numeric(record.get("maxGivebackFromMfePctPoints")) is not None),
    }


def build_time_to_mfe_bucket_rows(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        grouped = {bucket: [] for bucket in TIME_TO_MFE_BUCKETS}
        for record in completed:
            bucket = _time_to_mfe_bucket(record.get("timeToMfeMinutes"), record.get("mfePct"))
            if bucket:
                grouped[bucket].append(record)
        for bucket in TIME_TO_MFE_BUCKETS:
            rows.append(_bucket_metric_row(variant_id, bucket, grouped[bucket]))
    return rows


def build_time_to_1pct_bucket_rows(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        grouped = {bucket: [] for bucket in TIME_TO_1PCT_BUCKETS}
        for record in completed:
            value = _milestone_minutes(record, 1.0)
            bucket = _time_to_1pct_bucket(value)
            if bucket:
                grouped[bucket].append(record)
        for bucket in TIME_TO_1PCT_BUCKETS:
            group = grouped[bucket]
            row = _bucket_metric_row(variant_id, bucket, group)
            row.update({
                "hit2PctRatePct": _pct(sum(_milestone_hit(record, 2.0) for record in group), len(group)),
                "hit3PctRatePct": _pct(sum(_milestone_hit(record, 3.0) for record in group), len(group)),
                "hit5PctRatePct": _pct(sum(_milestone_hit(record, 5.0) for record in group), len(group)),
            })
            rows.append(row)
    return rows


def build_giveback_summary(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    output = {}
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        available_records = [
            record for record in completed if record.get("givebackAvailable") is True
        ]
        points = [_numeric(record.get("maxGivebackFromMfePctPoints")) for record in available_records]
        points = [value for value in points if value is not None]
        relative = [_numeric(record.get("maxGivebackFromMfeRelativePct")) for record in available_records]
        relative = [value for value in relative if value is not None]
        output[variant_id] = {
            "N": len(completed),
            "givebackAvailableN": len(available_records),
            "givebackUnavailableN": len(completed) - len(available_records),
            "meanGivebackPctPoints": _mean(points),
            "medianGivebackPctPoints": _median(points),
            "p75GivebackPctPoints": _percentile(points, 0.75),
            "meanGivebackRelativePct": _mean(relative),
            "medianGivebackRelativePct": _median(relative),
        }
    return output


def build_retention_summary(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    output = {}
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        retentions = [_numeric(record.get("mfeRetainedAtEndPct")) for record in completed]
        retentions = [value for value in retentions if value is not None]
        class_counts = {
            name: sum(record.get("retentionClass") == name for record in completed)
            for name in RETENTION_CLASSES
        }
        output[variant_id] = {
            "N": len(completed),
            "retentionAvailableN": len(retentions),
            "meanMfeRetainedAtEndPct": _mean(retentions),
            "medianMfeRetainedAtEndPct": _median(retentions),
            "classes": {
                name: {
                    "count": count,
                    "ratePct": _pct(count, len(retentions)),
                }
                for name, count in class_counts.items()
            },
        }
    return output


def build_oi_path_subgroup_rows(
    paths: list[Mapping[str, Any]], *, variant_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for variant_id in _resolved_variant_ids(paths=paths, variant_ids=variant_ids):
        completed = _complete([record for record in paths if record.get("variantId") == variant_id])
        grouped = {bucket: [] for bucket in OI_BUCKETS}
        unavailable = []
        for record in completed:
            bucket = _oi_bucket(record.get("openInterestChange1hPct"))
            if bucket in grouped:
                grouped[bucket].append(record)
            else:
                unavailable.append(record)
        for bucket in OI_BUCKETS:
            group = grouped[bucket]
            rows.append({
                "variantId": variant_id,
                "oiBucket": bucket,
                "N": len(group),
                "hasCandidates": bool(group),
                "medianTimeTo1PctMinutes": _median(_milestone_minutes(record, 1.0) for record in group if _milestone_minutes(record, 1.0) is not None),
                "medianTimeTo3PctMinutes": _median(_milestone_minutes(record, 3.0) for record in group if _milestone_minutes(record, 3.0) is not None),
                "medianTimeToMfeMinutes": _median(_numeric(record.get("timeToMfeMinutes")) for record in group if _numeric(record.get("timeToMfeMinutes")) is not None),
                "medianMfePct": _median(_numeric(record.get("mfePct")) for record in group if _numeric(record.get("mfePct")) is not None),
                "medianGivebackPctPoints": _median(_numeric(record.get("maxGivebackFromMfePctPoints")) for record in group if _numeric(record.get("maxGivebackFromMfePctPoints")) is not None),
                "medianPreMfeMaePct": _median(_numeric(record.get("preMfeMaePct")) for record in group if _numeric(record.get("preMfeMaePct")) is not None),
            })
        if unavailable:
            rows.append({
                "variantId": variant_id,
                "oiBucket": "UNAVAILABLE",
                "N": len(unavailable),
                "hasCandidates": True,
                "medianTimeTo1PctMinutes": _median(_milestone_minutes(record, 1.0) for record in unavailable if _milestone_minutes(record, 1.0) is not None),
                "medianTimeTo3PctMinutes": _median(_milestone_minutes(record, 3.0) for record in unavailable if _milestone_minutes(record, 3.0) is not None),
                "medianTimeToMfeMinutes": _median(_numeric(record.get("timeToMfeMinutes")) for record in unavailable if _numeric(record.get("timeToMfeMinutes")) is not None),
                "medianMfePct": _median(_numeric(record.get("mfePct")) for record in unavailable if _numeric(record.get("mfePct")) is not None),
                "medianGivebackPctPoints": _median(_numeric(record.get("maxGivebackFromMfePctPoints")) for record in unavailable if _numeric(record.get("maxGivebackFromMfePctPoints")) is not None),
                "medianPreMfeMaePct": _median(_numeric(record.get("preMfeMaePct")) for record in unavailable if _numeric(record.get("preMfeMaePct")) is not None),
            })
    return rows


def build_mfe_path_analysis(
        histories: Mapping[str, Mapping[str, Any]],
        evaluation_cutoff_ms: int,
        candle_resolver: Callable[[str, int, int, int], Iterable[list[Any]]] | None,
) -> dict[str, Any]:
    variant_ids = _resolved_variant_ids(histories=histories)
    paths = build_lifecycle_paths(histories, evaluation_cutoff_ms, candle_resolver)
    variant_summary = {
        variant_id: summarize_variant_path([
            record for record in paths if record.get("variantId") == variant_id
        ])
        for variant_id in variant_ids
    }
    hit_rates = build_milestone_hit_rates(paths, variant_ids=variant_ids)
    continuation = build_milestone_continuation(paths, variant_ids=variant_ids)
    transition_times = build_milestone_transition_times(paths, variant_ids=variant_ids)
    giveback = build_giveback_summary(paths, variant_ids=variant_ids)
    retention = build_retention_summary(paths, variant_ids=variant_ids)
    time_to_mfe_rows = build_time_to_mfe_bucket_rows(paths, variant_ids=variant_ids)
    time_to_1_rows = build_time_to_1pct_bucket_rows(paths, variant_ids=variant_ids)
    oi_rows = build_oi_path_subgroup_rows(paths, variant_ids=variant_ids)
    comparison_rows = []
    for variant_id in variant_ids:
        config = SUPPORTED_CANDIDATE_VARIANTS[variant_id]
        history_metadata = histories.get(variant_id, {})
        summary = variant_summary[variant_id]
        comparison_rows.append({
            "variantId": variant_id,
            "role": history_metadata.get("variantRole", config.get("role")),
            "minPriceChange1hPct": history_metadata.get(
                "minPriceChange1hPct", config.get("minPriceChange1hPct")
            ),
            "N": summary["completedPathCount"],
            "medianTimeTo1PctMinutes": summary["medianTimeTo1PctMinutes"],
            "medianTimeToMfeMinutes": summary["medianTimeToMfeMinutes"],
            "medianMfePct": summary["medianMfePct"],
            "medianMaePct": summary["medianMaePct"],
            "medianPreMfeMaePct": summary["medianPreMfeMaePct"],
            "medianGivebackPctPoints": summary["medianMaxGivebackPctPoints"],
            "legacyExcursionMismatchCount": summary["legacyExcursionMismatchCount"],
        })
    return {
        "lifecyclePaths": paths,
        "variantPathSummary": variant_summary,
        "milestoneHitRates": hit_rates,
        "milestoneContinuation": continuation,
        "milestoneTransitionTimes": transition_times,
        "timeToMfeBucketRows": time_to_mfe_rows,
        "timeTo1PctBucketRows": time_to_1_rows,
        "givebackSummary": giveback,
        "retentionSummary": retention,
        "oiPathSubgroupRows": oi_rows,
        "variantPathComparisonRows": comparison_rows,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, value: Any) -> None:
    _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _write_csv(path: Path, rows: list[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames: list[str] = []
    seen = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                fieldnames.append(key)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        if fieldnames:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        else:
            handle.write("")
    os.replace(temporary, path)


def write_mfe_path_artifacts(
        run_dir: Path | str,
        analysis: Mapping[str, Any],
        *, output_dir: Path | str | None = None,
) -> Path:
    run_dir = Path(run_dir).resolve()
    before = _candidate_artifact_hashes(run_dir)
    root = Path(output_dir).resolve() if output_dir else run_dir / "mfe_path"
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "mfePathVersion": MFE_PATH_VERSION,
        "sourceRun": str(run_dir),
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "horizonMinutes": PATH_HORIZON_MINUTES,
        "milestonesPct": list(DEFAULT_MILESTONES_PCT),
        "pathGranularity": PATH_GRANULARITY,
        "intrabarOrderKnown": False,
        "decisionImpact": "OUTCOME_ONLY",
        "entryAnchorSemantics": "ZERO_EXCURSION_AT_SIGNAL_TIME",
        "sourceCandidateArtifactHashes": before,
        "sourceArtifactsMutated": False,
        "knownLimitations": [
            "15m OHLC intrabar high/low order is unknown",
            "MFE/MAE and milestone times are candle-boundary observations, not tick timestamps",
            "No 1m ambiguity resolution is performed in Stage 3",
        ],
    }
    _atomic_write_json(root / "manifest.json", manifest)
    _atomic_write_text(
        root / "lifecycle_paths.jsonl",
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in analysis["lifecyclePaths"]),
    )
    _atomic_write_json(root / "variant_path_summary.json", analysis["variantPathSummary"])
    _atomic_write_json(root / "milestone_hit_rates.json", analysis["milestoneHitRates"])
    _atomic_write_json(root / "milestone_continuation.json", analysis["milestoneContinuation"])
    _atomic_write_json(root / "milestone_transition_times.json", analysis["milestoneTransitionTimes"])
    _write_csv(root / "time_to_mfe_buckets.csv", analysis["timeToMfeBucketRows"])
    _write_csv(root / "time_to_1pct_buckets.csv", analysis["timeTo1PctBucketRows"])
    _atomic_write_json(root / "giveback_summary.json", analysis["givebackSummary"])
    _atomic_write_json(root / "retention_summary.json", analysis["retentionSummary"])
    _write_csv(root / "oi_path_subgroups.csv", analysis["oiPathSubgroupRows"])
    _write_csv(root / "variant_path_comparison.csv", analysis["variantPathComparisonRows"])

    after = _candidate_artifact_hashes(run_dir)
    if before != after:
        raise RuntimeError("MFE path analizi candidate source artifact'lerini değiştirdi.")
    manifest["sourceCandidateArtifactHashesAfter"] = after
    _atomic_write_json(root / "manifest.json", manifest)
    return root


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ParmTrade Stage 3 MFE path analytics")
    parser.add_argument("--run", required=True, help="Candidate artifact içeren evaluated run klasörü")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # Standalone CLI intentionally does not fetch network data. Stage 3 is integrated
    # into FULL_RUN/EVALUATION_ONLY so it can share the evaluation candle cache.
    args = parse_arguments(argv)
    run_dir = Path(args.run).resolve()
    if not (run_dir / "candidate_variants").exists():
        raise SystemExit("candidate_variants artifact'i bulunamadı.")
    raise SystemExit(
        "Standalone Stage-3 candle fetch desteklenmiyor; FULL_RUN veya EVALUATION_ONLY kullanın."
    )


if __name__ == "__main__":
    main()
