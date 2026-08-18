"""Stage 21 pre-entry Pareto shadow-selection engine.

The module is deliberately network-free.  It consumes completed historical
scanner timeline rows and delegates only the existing lifecycle state machine.
No production eligibility, score, or feature contract is mutated.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, MutableMapping, Sequence

from market_structure_research.lifecycle_storage import normalize_lifecycle_tree


PARETO_SELECTION_ENGINE_VERSION = "1.1"
PARETO_SELECTION_SCHEMA_VERSION = "1.1"

PARETO_BASELINE_V1 = "PARETO_BASELINE_V1"
PARETO_CONSERVATIVE_V1 = "PARETO_CONSERVATIVE_V1"
PARETO_BALANCED_V1 = "PARETO_BALANCED_V1"
PARETO_VARIANT_IDS = (
    PARETO_BASELINE_V1,
    PARETO_CONSERVATIVE_V1,
    PARETO_BALANCED_V1,
)

P0 = "P0"
P1 = "P1"
P2 = "P2"
PATTERN_IDS = (P0, P1, P2)

MATCHED = "MATCHED"
NOT_MATCHED = "NOT_MATCHED"
UNCERTAIN = "UNCERTAIN"
PATTERN_STATUSES = frozenset({MATCHED, NOT_MATCHED, UNCERTAIN})

TP3_BEFORE_SL3 = "TP3_BEFORE_SL3"
SL3_BEFORE_TP3 = "SL3_BEFORE_TP3"
SAME_CANDLE_AMBIGUOUS = "SAME_CANDLE_AMBIGUOUS"
NEITHER_WITHIN_4H = "NEITHER_WITHIN_4H"
PENDING = "PENDING"
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
FIRST_TOUCH_STATUSES = frozenset({
    TP3_BEFORE_SL3,
    SL3_BEFORE_TP3,
    SAME_CANDLE_AMBIGUOUS,
    NEITHER_WITHIN_4H,
    PENDING,
    DATA_UNAVAILABLE,
})

FIFTEEN_MINUTES_MS = 15 * 60_000
HORIZON_MINUTES = 240
HORIZON_MS = HORIZON_MINUTES * 60_000
TP_THRESHOLD_PCT = 3.0
SL_THRESHOLD_PCT = 3.0
WINNER_MFE_THRESHOLD_PCT = 5.0

PARETO_SELECTION_CONFIG = {
    "patterns": {
        P0: {
            "minimumRelativeVolume15m": 3.0,
            "setupType": "MOMENTUM_BELOW_RESISTANCE",
            "minimumRecoveryFromRecentLowAtr": 1.0,
        },
        P1: {
            "minimumAbsoluteOpenInterestChange1hPct": 2.0,
            "spotConfirmation": ["NO_SPOT_PAIR", "WEAK", "ABSENT"],
            "minimumNormalizedMove1h": 1.2,
        },
        P2: {
            "minimumRecoveryFromRecentLowAtr": 1.5,
            "minimumPriceChange1hPct": 5.5,
            "spotConfirmation": [
                "MODERATE", "WEAK", "ABSENT", "NO_SPOT_PAIR",
            ],
        },
    },
    "spotFailOpenStatuses": ["UNAVAILABLE", "TIME_MISMATCH"],
    "variants": {
        PARETO_BASELINE_V1: {"rejectPatterns": []},
        PARETO_CONSERVATIVE_V1: {"rejectPatterns": [P0, P1]},
        PARETO_BALANCED_V1: {"rejectPatterns": [P0, P1, P2]},
    },
    "recovery": {
        "candleCount": 3,
        "intervalMinutes": 15,
        "priceBasis": "SIGNAL_PRICE",
        "atrBasis": "ATR14_1H",
    },
    "firstTouch": {
        "entryModel": "SIGNAL_CLOSE",
        "horizonMinutes": HORIZON_MINUTES,
        "takeProfitPct": TP_THRESHOLD_PCT,
        "stopLossPct": SL_THRESHOLD_PCT,
        "sameCandlePolicy": SAME_CANDLE_AMBIGUOUS,
    },
    "decisionImpact": "SHADOW_ONLY",
}


class ParetoSelectionError(RuntimeError):
    """Base error for corrupt or incompatible Stage 21 artifacts."""


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def pareto_selection_config_hash() -> str:
    return _hash({
        "engineVersion": PARETO_SELECTION_ENGINE_VERSION,
        "config": PARETO_SELECTION_CONFIG,
    })


def build_pareto_manifest(*, artifact_mode: str = "BATCH_HISTORICAL",
                          source_run_id: str | None = None,
                          artifact_hashes: Mapping[str, str] | None = None,
                          ) -> dict[str, Any]:
    result = {
        "schemaVersion": PARETO_SELECTION_SCHEMA_VERSION,
        "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
        "paretoSelectionConfigHash": pareto_selection_config_hash(),
        "artifactMode": artifact_mode,
        "decisionImpact": "SHADOW_ONLY",
        "productionModelConfigHashChanged": False,
        "entryModel": "SIGNAL_CLOSE",
        "horizonMinutes": HORIZON_MINUTES,
        "takeProfitPct": TP_THRESHOLD_PCT,
        "stopLossPct": SL_THRESHOLD_PCT,
        "patterns": copy.deepcopy(PARETO_SELECTION_CONFIG["patterns"]),
        "variants": [
            {
                "id": variant_id,
                "rejectPatterns": copy.deepcopy(
                    PARETO_SELECTION_CONFIG["variants"][variant_id]["rejectPatterns"]
                ),
            }
            for variant_id in PARETO_VARIANT_IDS
        ],
        "automaticDecision": None,
    }
    if artifact_hashes is not None:
        result["artifactHashes"] = {
            name: artifact_hashes[name] for name in sorted(artifact_hashes)
        }
    if source_run_id is not None:
        result["sourceRunId"] = source_run_id
    return result


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def calculate_recovery_from_recent_low_atr(item: Mapping[str, Any]) -> dict[str, Any]:
    """Calculate recovery from exactly three closed contiguous 15m observations."""
    output: dict[str, Any] = {
        "status": UNCERTAIN,
        "recoveryFromRecentLowAtr": None,
        "recentLow45m": None,
        "signalPrice": _finite(item.get("signalPrice")),
        "atr14_1h": _finite(item.get("atr14_1h")),
        "candleCount": 0,
        "candleOpenTimesMs": [],
        "candleCloseTimesMs": [],
        "reason": None,
    }
    window = item.get("breakoutObservationWindow")
    if not isinstance(window, Sequence) or isinstance(window, (str, bytes)):
        output["reason"] = "OBSERVATION_WINDOW_UNAVAILABLE"
        return output
    if len(window) < 3:
        output["reason"] = "INSUFFICIENT_CLOSED_15M_CANDLES"
        return output
    observations = list(window)[-3:]
    normalized = []
    for observation in observations:
        if not isinstance(observation, Mapping):
            output["reason"] = "INVALID_OBSERVATION"
            return output
        open_time = _int(observation.get("openTime"))
        close_time = _int(observation.get("closeTime"))
        low = _finite(observation.get("low"))
        if open_time is None or close_time is None or low is None or low <= 0:
            output["reason"] = "INVALID_OBSERVATION"
            return output
        if close_time - open_time + 1 != FIFTEEN_MINUTES_MS:
            output["reason"] = "INVALID_CANDLE_DURATION"
            return output
        normalized.append((open_time, close_time, low))

    if any(
        normalized[index][0] != normalized[index - 1][1] + 1
        for index in range(1, len(normalized))
    ):
        output["reason"] = "CANDLE_GAP"
        return output

    signal_close = _int(item.get("signalCandleCloseTime"))
    if signal_close is None or normalized[-1][1] != signal_close:
        output["reason"] = "SIGNAL_CANDLE_CLOSE_MISMATCH"
        return output
    if any(close_time > signal_close for _, close_time, _ in normalized):
        output["reason"] = "FUTURE_CANDLE_IN_WINDOW"
        return output

    signal_price = output["signalPrice"]
    atr = output["atr14_1h"]
    if signal_price is None or signal_price <= 0:
        output["reason"] = "INVALID_SIGNAL_PRICE"
        return output
    if atr is None or atr <= 0:
        output["reason"] = "INVALID_ATR14_1H"
        return output

    recent_low = min(row[2] for row in normalized)
    recovery = (signal_price - recent_low) / atr
    if not math.isfinite(recovery):
        output["reason"] = "NON_FINITE_RECOVERY"
        return output
    output.update({
        "status": "AVAILABLE",
        "recoveryFromRecentLowAtr": recovery,
        "recentLow45m": recent_low,
        "candleCount": 3,
        "candleOpenTimesMs": [row[0] for row in normalized],
        "candleCloseTimesMs": [row[1] for row in normalized],
        "reason": None,
    })
    return output


def _and_pattern(conditions: Sequence[tuple[str, bool | None]]) -> dict[str, Any]:
    """Three-valued AND: a known false dominates unknown inputs."""
    if any(value is False for _, value in conditions):
        return {"status": NOT_MATCHED, "uncertainFields": []}
    missing = [name for name, value in conditions if value is None]
    if missing:
        return {"status": UNCERTAIN, "uncertainFields": missing}
    return {"status": MATCHED, "uncertainFields": []}


def evaluate_pareto_patterns(item: Mapping[str, Any]) -> dict[str, Any]:
    recovery = calculate_recovery_from_recent_low_atr(item)
    recovery_value = (
        recovery["recoveryFromRecentLowAtr"]
        if recovery["status"] == "AVAILABLE" else None
    )
    rvol = _finite(item.get("relativeVolume15m"))
    setup = item.get("setupType")
    p0 = _and_pattern((
        ("relativeVolume15m", None if rvol is None else rvol >= 3.0),
        ("setupType", None if not isinstance(setup, str)
         else setup == "MOMENTUM_BELOW_RESISTANCE"),
        ("recoveryFromRecentLowAtr", None if recovery_value is None
         else recovery_value >= 1.0),
    ))

    oi = _finite(item.get("openInterestChange1hPct"))
    normalized_move = _finite(item.get("normalizedMove1h"))
    spot = item.get("spotConfirmation")
    if spot in {"UNAVAILABLE", "TIME_MISMATCH"}:
        p1 = {"status": UNCERTAIN, "uncertainFields": ["spotConfirmation"]}
    else:
        p1 = _and_pattern((
            ("openInterestChange1hPct", None if oi is None else abs(oi) >= 2.0),
            ("spotConfirmation", None if not isinstance(spot, str)
             else spot in {"NO_SPOT_PAIR", "WEAK", "ABSENT"}),
            ("normalizedMove1h", None if normalized_move is None
             else normalized_move >= 1.2),
        ))

    price_change = _finite(item.get("priceChange1hPct"))
    if spot in {"UNAVAILABLE", "TIME_MISMATCH"}:
        p2 = {"status": UNCERTAIN, "uncertainFields": ["spotConfirmation"]}
    else:
        p2 = _and_pattern((
            ("recoveryFromRecentLowAtr", None if recovery_value is None
             else recovery_value >= 1.5),
            ("priceChange1hPct", None if price_change is None
             else price_change >= 5.5),
            ("spotConfirmation", None if not isinstance(spot, str)
             else spot in {"MODERATE", "WEAK", "ABSENT", "NO_SPOT_PAIR"}),
        ))

    raw_inputs = {
        "relativeVolume15m": rvol,
        "setupType": setup,
        "openInterestChange1hPct": oi,
        "normalizedMove1h": normalized_move,
        "priceChange1hPct": price_change,
        "spotConfirmation": spot,
    }
    patterns = {P0: p0, P1: p1, P2: p2}
    for pattern_id, detail in patterns.items():
        detail["patternId"] = pattern_id
        detail["reject"] = detail["status"] == MATCHED
    return {
        "patterns": patterns,
        "recovery": recovery,
        "inputs": raw_inputs,
    }


def pareto_variant_eligibility(evaluation: Mapping[str, Any]) -> dict[str, bool]:
    patterns = evaluation["patterns"]
    return {
        variant_id: not any(
            patterns[pattern_id]["status"] == MATCHED
            for pattern_id in PARETO_SELECTION_CONFIG["variants"][variant_id]["rejectPatterns"]
        )
        for variant_id in PARETO_VARIANT_IDS
    }


def _record_by_id(history: Mapping[str, Any], lifecycle_id: str | None) -> dict | None:
    if lifecycle_id is None:
        return None
    return next((
        record for record in history.get("signals", [])
        if record.get("signalId") == lifecycle_id
    ), None)


def _augment_new_record(record: MutableMapping[str, Any], item: Mapping[str, Any],
                        variant_id: str, parent_id: str | None,
                        baseline_record: Mapping[str, Any] | None) -> None:
    record["paretoVariantId"] = variant_id
    record["paretoSelectionEngineVersion"] = PARETO_SELECTION_ENGINE_VERSION
    record["paretoSelectionConfigHash"] = pareto_selection_config_hash()
    record["paretoEntryEvaluation"] = copy.deepcopy(item["paretoEvaluation"])
    record["parentBaselineLifecycleId"] = parent_id
    if variant_id == PARETO_BASELINE_V1:
        record["parentBaselineLifecycleId"] = record["signalId"]
        record["entryDelayFromBaselineMinutes"] = 0
        record["baselineLineageStatus"] = "SAME_TIME"
    elif baseline_record is None or parent_id is None:
        record["entryDelayFromBaselineMinutes"] = None
        record["baselineLineageStatus"] = "UNRESOLVED"
    else:
        delay = max(
            0,
            (int(record["signalTimeMs"]) - int(baseline_record["signalTimeMs"]))
            // 60_000,
        )
        record["entryDelayFromBaselineMinutes"] = int(delay)
        record["baselineLineageStatus"] = "SAME_TIME" if delay == 0 else "DELAYED"


def rebuild_pareto_lifecycles(
    timeline: Iterable[Mapping[str, Any]],
    apply_lifecycle_step: Callable[..., list],
    *,
    continuity_grace_steps: int,
) -> dict[str, Any]:
    states = {variant_id: {} for variant_id in PARETO_VARIANT_IDS}
    histories = {
        variant_id: {
            "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
            "paretoSelectionConfigHash": pareto_selection_config_hash(),
            "variantId": variant_id,
            "signals": [],
        }
        for variant_id in PARETO_VARIANT_IDS
    }
    pareto_timeline = []

    for row in sorted(timeline, key=lambda value: value.get("effectiveTimeUtc") or ""):
        point_view: dict[str, Any] = {
            "effectiveTimeUtc": row.get("effectiveTimeUtc"),
            "status": row.get("status"),
            "candidates": [],
            "variants": {},
        }
        if row.get("status") != "COMPLETED":
            pareto_timeline.append(point_view)
            continue

        evaluated = []
        for source_item in sorted(
            row.get("matchedResults", []), key=lambda value: value.get("symbol") or ""
        ):
            evaluation = evaluate_pareto_patterns(source_item)
            eligibility = pareto_variant_eligibility(evaluation)
            evaluated.append((source_item, evaluation, eligibility))
            point_view["candidates"].append({
                "symbol": source_item.get("symbol"),
                "signalTimeMs": source_item.get("signalTimeMs"),
                "signalPrice": source_item.get("signalPrice"),
                "patterns": copy.deepcopy(evaluation["patterns"]),
                "recovery": copy.deepcopy(evaluation["recovery"]),
                "inputs": copy.deepcopy(evaluation["inputs"]),
                "variantEligibility": eligibility,
            })

        point = datetime.fromisoformat(row["effectiveTimeUtc"])
        raw_uncertain = set(row.get("uncertainSymbols", []))
        for variant_id in PARETO_VARIANT_IDS:
            lifecycle_results = []
            eligible_symbols = []
            for source_item, evaluation, eligibility in evaluated:
                if not eligibility[variant_id]:
                    continue
                copied = copy.deepcopy(source_item)
                copied["paretoVariantId"] = variant_id
                copied["paretoEvaluation"] = copy.deepcopy(evaluation)
                lifecycle_results.append(copied)
                eligible_symbols.append(copied["symbol"])

            events = apply_lifecycle_step(
                states[variant_id], histories[variant_id], lifecycle_results,
                point, raw_uncertain,
                continuity_grace_steps=continuity_grace_steps,
                model_metadata_ref=row.get("modelMetadataRef"),
                signal_id_prefix=variant_id,
            )
            item_by_id = {
                item.get("signalId"): item for item in lifecycle_results
                if item.get("signalId")
            }
            baseline_history = histories[PARETO_BASELINE_V1]
            baseline_state = states[PARETO_BASELINE_V1]
            for event in events:
                if event.get("event") != "NEW":
                    continue
                lifecycle_id = event.get("signalId")
                record = _record_by_id(histories[variant_id], lifecycle_id)
                item = item_by_id.get(lifecycle_id)
                if record is None or item is None:
                    continue
                if variant_id == PARETO_BASELINE_V1:
                    parent_id = lifecycle_id
                    baseline_record = record
                else:
                    parent_id = baseline_state.get(item["symbol"], {}).get("signalId")
                    baseline_record = _record_by_id(baseline_history, parent_id)
                _augment_new_record(
                    record, item, variant_id, parent_id, baseline_record
                )

            event_counts = Counter(event.get("event") for event in events)
            point_view["variants"][variant_id] = {
                "eligibleSnapshotCount": len(lifecycle_results),
                "activeLifecycleCount": len(states[variant_id]),
                "symbols": sorted(eligible_symbols),
                "new": event_counts["NEW"],
                "updated": event_counts["UPDATED"],
                "upgraded": event_counts["UPGRADED"],
                "downgraded": event_counts["DOWNGRADED"],
                "unchanged": event_counts["UNCHANGED"],
                "expired": event_counts["EXPIRED"],
            }
        pareto_timeline.append(point_view)

    return {
        "states": states,
        "histories": histories,
        "timeline": pareto_timeline,
        "manifest": build_pareto_manifest(),
    }


def mark_active_at_range_end(result: MutableMapping[str, Any]) -> None:
    for variant_id, state in result.get("states", {}).items():
        active = {entry.get("signalId") for entry in state.values()}
        for record in result.get("histories", {}).get(variant_id, {}).get("signals", []):
            if record.get("signalId") in active:
                record["lifecycleStatus"] = "ACTIVE_AT_RANGE_END"


def build_pending_first_touch_results(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for variant_id in PARETO_VARIANT_IDS:
        records = result.get("histories", {}).get(variant_id, {}).get("signals", [])
        for record in records:
            rows.append({
                "firstTouchId": f"{variant_id}:{record['signalId']}",
                "variantId": variant_id,
                "lifecycleId": record["signalId"],
                "parentBaselineLifecycleId": record.get("parentBaselineLifecycleId"),
                "symbol": record["symbol"],
                "signalTimeMs": int(record["signalTimeMs"]),
                "signalPrice": float(record["signalPrice"]),
                "entryModel": "SIGNAL_CLOSE",
                "horizonMinutes": HORIZON_MINUTES,
                "tpPrice": float(record["signalPrice"]) * 1.03,
                "slPrice": float(record["signalPrice"]) * 0.97,
                "status": PENDING,
                "firstTouchTimeMs": None,
                "evaluatedCandleCount": 0,
                "mfe4hPct": None,
                "mae4hPct": None,
                "dataQualityReason": None,
                "pathDataQualityStatus": "PENDING",
                "pathDataQualityReason": None,
            })
    return sorted(rows, key=lambda row: (
        row["signalTimeMs"], row["symbol"], row["variantId"], row["lifecycleId"]
    ))


def _normalize_evaluation_candle(candle: Any) -> tuple[int, int, float, float] | None:
    try:
        if isinstance(candle, Mapping):
            open_time = _int(candle.get("openTime", candle.get("openTimeMs")))
            close_time = _int(candle.get("closeTime", candle.get("closeTimeMs")))
            high = _finite(candle.get("high"))
            low = _finite(candle.get("low"))
        else:
            open_time = _int(candle[0])
            close_time = _int(candle[6])
            high = _finite(candle[2])
            low = _finite(candle[3])
    except (IndexError, KeyError, TypeError):
        return None
    if None in {open_time, close_time, high, low}:
        return None
    if close_time - open_time + 1 != FIFTEEN_MINUTES_MS or low <= 0 or high < low:
        return None
    return int(open_time), int(close_time), float(high), float(low)


def _evaluation_candle_open_time(candle: Any) -> int | None:
    try:
        if isinstance(candle, Mapping):
            return _int(candle.get("openTime", candle.get("openTimeMs")))
        return _int(candle[0])
    except (IndexError, KeyError, TypeError):
        return None


def evaluate_first_touch_record(record: Mapping[str, Any], candles: Sequence[Any],
                                server_time_ms: int) -> dict[str, Any]:
    row = copy.deepcopy(record)
    signal_time = int(row["signalTimeMs"])
    end_time = signal_time + HORIZON_MS
    mature = int(server_time_ms) >= end_time
    expected_count = HORIZON_MINUTES // 15 if mature else max(
        0, (min(int(server_time_ms), end_time) - signal_time) // FIFTEEN_MINUTES_MS
    )
    expected_opens = [
        signal_time + index * FIFTEEN_MINUTES_MS for index in range(expected_count)
    ]
    expected_end = signal_time + expected_count * FIFTEEN_MINUTES_MS
    ordered_raw = []
    unknown_open_indices = []
    for source_index, candle in enumerate(candles):
        open_time = _evaluation_candle_open_time(candle)
        if open_time is None:
            unknown_open_indices.append(source_index)
            continue
        if signal_time <= open_time < expected_end:
            ordered_raw.append((open_time, source_index, candle))
    ordered_raw.sort(key=lambda value: (value[0], value[1]))

    entry = float(row["signalPrice"])
    tp_price = float(row["tpPrice"])
    sl_price = float(row["slPrice"])
    status = None
    touch_time = None
    touch_source_index = None
    expected_open = signal_time
    open_counts = Counter(value[0] for value in ordered_raw)
    for open_time, source_index, candle in ordered_raw:
        value = _normalize_evaluation_candle(candle)
        if value is None:
            row.update(
                status=DATA_UNAVAILABLE,
                dataQualityReason="INVALID_CANDLE",
                pathDataQualityStatus="INCOMPLETE",
                pathDataQualityReason="INVALID_CANDLE",
            )
            return row
        _, close_time, high, low = value
        if open_counts[open_time] > 1:
            row.update({
                "status": DATA_UNAVAILABLE,
                "dataQualityReason": "DUPLICATE_CANDLE",
                "pathDataQualityStatus": "INCOMPLETE",
                "pathDataQualityReason": "DUPLICATE_CANDLE",
            })
            return row
        if open_time != expected_open:
            row.update({
                "status": DATA_UNAVAILABLE,
                "dataQualityReason": (
                    "DUPLICATE_CANDLE" if open_time < expected_open
                    else "MISSING_OR_GAPPED_CANDLE"
                ),
                "pathDataQualityStatus": "INCOMPLETE",
                "pathDataQualityReason": "MISSING_OR_GAPPED_CANDLE",
            })
            return row
        tp_hit = high >= tp_price
        sl_hit = low <= sl_price
        if tp_hit and sl_hit:
            status, touch_time = SAME_CANDLE_AMBIGUOUS, close_time + 1
            touch_source_index = source_index
            break
        if tp_hit:
            status, touch_time = TP3_BEFORE_SL3, close_time + 1
            touch_source_index = source_index
            break
        if sl_hit:
            status, touch_time = SL3_BEFORE_TP3, close_time + 1
            touch_source_index = source_index
            break
        expected_open += FIFTEEN_MINUTES_MS

    unknown_before_touch = bool(
        status is not None
        and any(index <= touch_source_index for index in unknown_open_indices)
    )
    if unknown_before_touch:
        row.update(
            status=DATA_UNAVAILABLE,
            firstTouchTimeMs=None,
            dataQualityReason="INVALID_CANDLE",
            pathDataQualityStatus="INCOMPLETE",
            pathDataQualityReason="INVALID_CANDLE",
        )
        return row

    normalized = []
    path_reason = "INVALID_CANDLE" if unknown_open_indices else None
    for _, _, candle in ordered_raw:
        value = _normalize_evaluation_candle(candle)
        if value is None:
            path_reason = "INVALID_CANDLE"
            continue
        normalized.append(value)
    actual_opens = [value[0] for value in normalized]
    unique_actual_opens = len(actual_opens) == len(set(actual_opens))
    if path_reason is None and not unique_actual_opens:
        path_reason = "DUPLICATE_CANDLE"
    valid_prefix = (
        path_reason is None
        and unique_actual_opens
        and actual_opens == expected_opens[:len(actual_opens)]
    )
    complete_path = mature and valid_prefix and actual_opens == expected_opens
    if path_reason is None and not valid_prefix:
        path_reason = "MISSING_OR_GAPPED_CANDLE"
    path_status = "COMPLETE" if complete_path else (
        "PENDING" if not mature and valid_prefix else "INCOMPLETE"
    )
    if path_status != "INCOMPLETE":
        path_reason = None

    if status is None:
        if mature and not complete_path:
            status = DATA_UNAVAILABLE
        elif not mature and not valid_prefix:
            status = DATA_UNAVAILABLE
        else:
            status = NEITHER_WITHIN_4H if mature else PENDING
    max_high = max([entry, *[value[2] for value in normalized]])
    min_low = min([entry, *[value[3] for value in normalized]])
    row.update({
        "status": status,
        "firstTouchTimeMs": touch_time,
        "evaluatedCandleCount": len(normalized),
        "mfe4hPct": (
            (max_high - entry) / entry * 100 if complete_path else None
        ),
        "mae4hPct": (
            (min_low - entry) / entry * 100 if complete_path else None
        ),
        "dataQualityReason": (
            path_reason if status == DATA_UNAVAILABLE else None
        ),
        "pathDataQualityStatus": path_status,
        "pathDataQualityReason": path_reason,
    })
    return row


def evaluate_first_touch_results(
    rows: Sequence[Mapping[str, Any]],
    server_time_ms: int,
    candle_provider: Callable[[str, int, int, int], Sequence[Any]],
) -> list[dict[str, Any]]:
    output = []
    for source in sorted(rows, key=lambda row: (
        row["symbol"], row["signalTimeMs"], row["variantId"], row["lifecycleId"]
    )):
        row = copy.deepcopy(source)
        try:
            candles = candle_provider(
                row["symbol"], row["signalTimeMs"],
                row["signalTimeMs"] + HORIZON_MS, server_time_ms,
            )
            row = evaluate_first_touch_record(row, candles, server_time_ms)
        except Exception as error:  # network/provider errors are durable data quality
            if type(error).__name__ == "QuotaEmergencyError":
                raise
            row.update({
                "status": DATA_UNAVAILABLE,
                "dataQualityReason": f"{type(error).__name__}: {error}",
                "pathDataQualityStatus": "INCOMPLETE",
                "pathDataQualityReason": f"{type(error).__name__}: {error}",
            })
        output.append(row)
    return sorted(output, key=lambda row: (
        row["signalTimeMs"], row["symbol"], row["variantId"], row["lifecycleId"]
    ))


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator * 100 if denominator else None


def _distribution(values: Sequence[int]) -> dict[str, Any]:
    ordered = sorted(values)
    if not ordered:
        return {"count": 0, "min": None, "median": None, "max": None, "values": []}
    middle = len(ordered) // 2
    median = (
        ordered[middle] if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / 2
    )
    return {
        "count": len(ordered), "min": ordered[0], "median": median,
        "max": ordered[-1], "values": ordered,
    }


def _outcome_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts = Counter(row.get("status") for row in rows)
    good = counts[TP3_BEFORE_SL3]
    bad = counts[SL3_BEFORE_TP3]
    denominator = good + bad
    return {
        "lifecycleCount": len(rows),
        "tp3FirstCount": good,
        "sl3FirstCount": bad,
        "tp3FirstRatePct": _rate(good, denominator),
        "badGoodDenominatorCount": denominator,
        "ambiguousCount": counts[SAME_CANDLE_AMBIGUOUS],
        "neitherCount": counts[NEITHER_WITHIN_4H],
        "pendingCount": counts[PENDING],
        "unavailableCount": counts[DATA_UNAVAILABLE],
        "mfe5WinnerCount": sum(
            row.get("status") == TP3_BEFORE_SL3
            and _finite(row.get("mfe4hPct")) is not None
            and float(row["mfe4hPct"]) >= WINNER_MFE_THRESHOLD_PCT
            for row in rows
        ),
    }


def build_pareto_summary(result: Mapping[str, Any],
                         first_touch_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_variant = {
        variant_id: [row for row in first_touch_rows if row.get("variantId") == variant_id]
        for variant_id in PARETO_VARIANT_IDS
    }
    baseline_rows = by_variant[PARETO_BASELINE_V1]
    baseline_by_id = {row["lifecycleId"]: row for row in baseline_rows}
    baseline_records = result.get("histories", {}).get(
        PARETO_BASELINE_V1, {}
    ).get("signals", [])
    baseline_tp3_count = sum(
        row.get("status") == TP3_BEFORE_SL3 for row in baseline_rows
    )
    baseline_sl3_count = sum(
        row.get("status") == SL3_BEFORE_TP3 for row in baseline_rows
    )
    baseline_mfe5_winner_count = sum(
        row.get("status") == TP3_BEFORE_SL3
        and _finite(row.get("mfe4hPct")) is not None
        and float(row["mfe4hPct"]) >= WINNER_MFE_THRESHOLD_PCT
        for row in baseline_rows
    )

    def selection_metrics(flagged_ids: set[str]) -> dict[str, Any]:
        flagged_rows = [
            baseline_by_id[value] for value in flagged_ids
            if value in baseline_by_id
        ]
        retained_rows = [
            row for row in baseline_rows if row.get("lifecycleId") not in flagged_ids
        ]
        retained_good = sum(
            row.get("status") == TP3_BEFORE_SL3 for row in retained_rows
        )
        retained_bad = sum(
            row.get("status") == SL3_BEFORE_TP3 for row in retained_rows
        )
        bad = sum(row.get("status") == SL3_BEFORE_TP3 for row in flagged_rows)
        good = sum(row.get("status") == TP3_BEFORE_SL3 for row in flagged_rows)
        mfe5_sacrifice = sum(
            row.get("status") == TP3_BEFORE_SL3
            and _finite(row.get("mfe4hPct")) is not None
            and float(row["mfe4hPct"]) >= WINNER_MFE_THRESHOLD_PCT
            for row in flagged_rows
        )
        return {
            "flaggedLifecycleCount": len(flagged_ids),
            "badCaptureCount": bad,
            "badCaptureRatePct": _rate(bad, baseline_sl3_count),
            "goodSacrificeCount": good,
            "goodSacrificeRatePct": _rate(good, baseline_tp3_count),
            "precisionPct": _rate(bad, bad + good),
            "badGoodRatio": bad / good if good else ("INF" if bad else None),
            "postSelectionTp3FirstRatePct": _rate(
                retained_good, retained_good + retained_bad
            ),
            "tp3FirstWinnerSacrificeCount": good,
            "mfe5WinnerSacrificeCount": mfe5_sacrifice,
            "mfe5WinnerSacrificeRatePct": _rate(
                mfe5_sacrifice, baseline_mfe5_winner_count
            ),
        }

    pattern_summary = {}
    for pattern_id in PATTERN_IDS:
        flagged_ids = {
            record["signalId"] for record in baseline_records
            if record.get("paretoEntryEvaluation", {}).get("patterns", {}).get(
                pattern_id, {}
            ).get("status") == MATCHED
        }
        pattern_summary[pattern_id] = selection_metrics(flagged_ids)

    variant_summary = {}
    baseline_ids = set(baseline_by_id)
    for variant_id in PARETO_VARIANT_IDS:
        rows = by_variant[variant_id]
        records = result.get("histories", {}).get(variant_id, {}).get("signals", [])
        parent_ids = {
            record.get("parentBaselineLifecycleId") for record in records
            if record.get("parentBaselineLifecycleId")
        }
        lost_ids = baseline_ids - parent_ids
        rejected_patterns = PARETO_SELECTION_CONFIG["variants"][variant_id][
            "rejectPatterns"
        ]
        flagged_ids = {
            record["signalId"] for record in baseline_records
            if any(
                record.get("paretoEntryEvaluation", {}).get("patterns", {}).get(
                    pattern_id, {}
                ).get("status") == MATCHED
                for pattern_id in rejected_patterns
            )
        }
        delayed = [
            int(record["entryDelayFromBaselineMinutes"])
            for record in records
            if record.get("baselineLineageStatus") == "DELAYED"
            and record.get("entryDelayFromBaselineMinutes") is not None
        ]
        metrics = _outcome_counts(rows)
        metrics.update({
            **selection_metrics(flagged_ids),
            "lostEntryCount": len(lost_ids),
            "delayedEntryCount": len(delayed),
            "unresolvedLineageCount": sum(
                record.get("baselineLineageStatus") == "UNRESOLVED"
                for record in records
            ),
            "entryDelayMinutes": _distribution(delayed),
        })
        variant_summary[variant_id] = metrics

    def breakdown(key: str) -> dict[str, Any]:
        groups: dict[str, list[Mapping[str, Any]]] = {}
        for row in first_touch_rows:
            if key == "symbol":
                value = row.get("symbol") or "UNKNOWN"
            else:
                value = datetime.fromtimestamp(
                    int(row["signalTimeMs"]) / 1000, timezone.utc
                ).date().isoformat()
            groups.setdefault(str(value), []).append(row)
        output = {}
        for name in sorted(groups):
            metrics = _outcome_counts(groups[name])
            metrics["lifecycleSharePct"] = _rate(
                len(groups[name]), len(first_touch_rows)
            )
            metrics["variants"] = {
                variant_id: _outcome_counts([
                    row for row in groups[name]
                    if row.get("variantId") == variant_id
                ])
                for variant_id in PARETO_VARIANT_IDS
            }
            output[name] = metrics
        return output

    return {
        "schemaVersion": PARETO_SELECTION_SCHEMA_VERSION,
        "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
        "paretoSelectionConfigHash": pareto_selection_config_hash(),
        "decisionImpact": "SHADOW_ONLY",
        "automaticDecision": None,
        "patterns": pattern_summary,
        "variants": variant_summary,
        "aggregate": {
            "baseline": _outcome_counts(baseline_rows),
            "allVariantRecords": _outcome_counts(first_touch_rows),
        },
        "byUtcDay": breakdown("utcDay"),
        "bySymbol": breakdown("symbol"),
    }


def _atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(value, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_json(path: Path, value: Any) -> None:
    _atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_pareto_artifacts(run_dir: str | Path, result: Mapping[str, Any],
                           first_touch_rows: Sequence[Mapping[str, Any]], *,
                           artifact_mode: str = "BATCH_HISTORICAL",
                           source_run_id: str | None = None,
                           payload_store=None) -> dict[str, Any]:
    root = Path(run_dir) / "pareto_selection"
    root.mkdir(parents=True, exist_ok=True)
    timeline_rows = sorted(
        result.get("timeline", []), key=lambda row: row.get("effectiveTimeUtc") or ""
    )
    if payload_store is not None:
        timeline_rows = [
            payload_store.compact_copy(
                normalize_lifecycle_tree(row, payload_store)
            )
            for row in timeline_rows
        ]
    _atomic_text(root / "timeline.jsonl", "".join(
        json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
        for row in timeline_rows
    ))
    ordered_first_touch = sorted(first_touch_rows, key=lambda row: (
        row["signalTimeMs"], row["symbol"], row["variantId"], row["lifecycleId"]
    ))
    _atomic_text(root / "first_touch_results.jsonl", "".join(
        json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
        for row in ordered_first_touch
    ))
    for variant_id in PARETO_VARIANT_IDS:
        history = copy.deepcopy(
            result.get("histories", {}).get(variant_id, {"signals": []})
        )
        if payload_store is not None:
            history = payload_store.compact_copy(
                normalize_lifecycle_tree(history, payload_store)
            )
        _atomic_json(root / variant_id / "lifecycle_history.json", history)
    summary = build_pareto_summary(result, ordered_first_touch)
    _atomic_json(root / "summary.json", summary)
    hashed_paths = {
        Path("timeline.jsonl"), Path("first_touch_results.jsonl"),
        Path("summary.json"),
        *{
            Path(variant_id) / "lifecycle_history.json"
            for variant_id in PARETO_VARIANT_IDS
        },
    }
    artifact_hashes = {
        path.as_posix(): _file_sha256(root / path)
        for path in sorted(hashed_paths)
    }
    _atomic_json(root / "manifest.json", build_pareto_manifest(
        artifact_mode=artifact_mode, source_run_id=source_run_id,
        artifact_hashes=artifact_hashes,
    ))
    return summary


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ParetoSelectionError(f"Pareto artifact okunamadı: {path}: {error}") from error


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    try:
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ParetoSelectionError(f"Pareto JSONL row object değil: {path}:{line_number}")
            rows.append(value)
    except (OSError, json.JSONDecodeError) as error:
        raise ParetoSelectionError(f"Pareto JSONL okunamadı: {path}: {error}") from error
    return rows


def validate_pareto_metadata(metadata: Mapping[str, Any]) -> bool:
    version = metadata.get("paretoSelectionEngineVersion")
    config_hash = metadata.get("paretoSelectionConfigHash")
    if version is None and config_hash is None:
        return False
    if version != PARETO_SELECTION_ENGINE_VERSION:
        raise ParetoSelectionError(
            f"Pareto engine version uyuşmazlığı: {version} != {PARETO_SELECTION_ENGINE_VERSION}"
        )
    if config_hash != pareto_selection_config_hash():
        raise ParetoSelectionError("Pareto selection config hash uyuşmazlığı.")
    return True


def load_pareto_artifacts(run_dir: str | Path) -> dict[str, Any] | None:
    root = Path(run_dir) / "pareto_selection"
    if not root.exists():
        return None
    required = {
        Path("manifest.json"), Path("timeline.jsonl"),
        Path("first_touch_results.jsonl"), Path("summary.json"),
        *{
            Path(variant_id) / "lifecycle_history.json"
            for variant_id in PARETO_VARIANT_IDS
        },
    }
    actual = {
        path.relative_to(root) for path in root.rglob("*") if path.is_file()
    }
    if actual != required:
        raise ParetoSelectionError(
            "Pareto artifact file set uyuşmuyor: "
            f"missing={sorted(map(str, required - actual))}, "
            f"extra={sorted(map(str, actual - required))}"
        )
    manifest = _read_json(root / "manifest.json")
    if not isinstance(manifest, dict):
        raise ParetoSelectionError("Pareto manifest object olmalıdır.")
    if manifest.get("schemaVersion") != PARETO_SELECTION_SCHEMA_VERSION:
        raise ParetoSelectionError("Pareto manifest schema version uyuşmuyor.")
    if manifest.get("paretoSelectionEngineVersion") != PARETO_SELECTION_ENGINE_VERSION:
        raise ParetoSelectionError("Pareto manifest engine version uyuşmuyor.")
    if manifest.get("paretoSelectionConfigHash") != pareto_selection_config_hash():
        raise ParetoSelectionError("Pareto manifest config hash uyuşmuyor.")
    expected_hashed_paths = required - {Path("manifest.json")}
    artifact_hashes = manifest.get("artifactHashes")
    if not isinstance(artifact_hashes, Mapping) or set(artifact_hashes) != {
        path.as_posix() for path in expected_hashed_paths
    }:
        raise ParetoSelectionError("Pareto manifest artifact hash seti geçersiz.")
    for relative in sorted(expected_hashed_paths):
        expected_hash = artifact_hashes.get(relative.as_posix())
        if not isinstance(expected_hash, str) or _file_sha256(root / relative) != expected_hash:
            raise ParetoSelectionError(
                f"Pareto artifact hash uyuşmuyor: {relative.as_posix()}"
            )
    timeline = _read_jsonl(root / "timeline.jsonl")
    times = [row.get("effectiveTimeUtc") for row in timeline]
    if (
        any(not isinstance(value, str) or not value for value in times)
        or times != sorted(times)
        or len(times) != len(set(times))
    ):
        raise ParetoSelectionError("Pareto timeline sırası/tekilliği geçersiz.")
    first_touch = _read_jsonl(root / "first_touch_results.jsonl")
    ids = [row.get("firstTouchId") for row in first_touch]
    if len(ids) != len(set(ids)) or any(
        row.get("status") not in FIRST_TOUCH_STATUSES for row in first_touch
    ):
        raise ParetoSelectionError("Pareto first-touch identity/status geçersiz.")
    histories = {}
    for variant_id in PARETO_VARIANT_IDS:
        history = _read_json(root / variant_id / "lifecycle_history.json")
        if not isinstance(history, dict) or not isinstance(history.get("signals"), list):
            raise ParetoSelectionError(f"Pareto lifecycle history geçersiz: {variant_id}")
        if history.get("paretoSelectionEngineVersion") != PARETO_SELECTION_ENGINE_VERSION:
            raise ParetoSelectionError(f"Pareto lifecycle engine version geçersiz: {variant_id}")
        if history.get("paretoSelectionConfigHash") != pareto_selection_config_hash():
            raise ParetoSelectionError(f"Pareto lifecycle config hash geçersiz: {variant_id}")
        if history.get("variantId") != variant_id:
            raise ParetoSelectionError(f"Pareto lifecycle variant kimliği geçersiz: {variant_id}")
        histories[variant_id] = history

    baseline_ids = {
        record.get("signalId")
        for record in histories[PARETO_BASELINE_V1]["signals"]
    }
    lifecycle_by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    for variant_id in PARETO_VARIANT_IDS:
        for record in histories[variant_id]["signals"]:
            lifecycle_id = record.get("signalId")
            key = (variant_id, lifecycle_id)
            expected_lifecycle_id = (
                f"{variant_id}:{record.get('symbol')}:{record.get('signalTimeMs')}"
            )
            if (
                not isinstance(lifecycle_id, str) or not lifecycle_id
                or lifecycle_id != expected_lifecycle_id
                or key in lifecycle_by_key
                or record.get("paretoVariantId") != variant_id
                or record.get("paretoSelectionEngineVersion") != PARETO_SELECTION_ENGINE_VERSION
                or record.get("paretoSelectionConfigHash") != pareto_selection_config_hash()
                or not isinstance(record.get("symbol"), str)
                or not record.get("symbol")
                or not isinstance(record.get("signalTimeMs"), int)
                or isinstance(record.get("signalTimeMs"), bool)
                or _finite(record.get("signalPrice")) is None
                or float(record["signalPrice"]) <= 0
            ):
                raise ParetoSelectionError(
                    f"Pareto lifecycle identity/content geçersiz: {variant_id}"
                )
            parent_id = record.get("parentBaselineLifecycleId")
            lineage_status = record.get("baselineLineageStatus")
            if variant_id == PARETO_BASELINE_V1:
                lineage_valid = (
                    parent_id == lifecycle_id
                    and record.get("entryDelayFromBaselineMinutes") == 0
                    and lineage_status == "SAME_TIME"
                )
            else:
                lineage_valid = (
                    lineage_status in {"SAME_TIME", "DELAYED", "UNRESOLVED"}
                    and (
                        (lineage_status == "UNRESOLVED" and parent_id is None)
                        or (lineage_status != "UNRESOLVED" and parent_id in baseline_ids)
                    )
                )
            if not lineage_valid:
                raise ParetoSelectionError(
                    f"Pareto lifecycle lineage geçersiz: {variant_id}:{lifecycle_id}"
                )
            lifecycle_by_key[key] = record

    first_touch_by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in first_touch:
        key = (row.get("variantId"), row.get("lifecycleId"))
        record = lifecycle_by_key.get(key)
        signal_price = _finite(row.get("signalPrice"))
        tp_price = _finite(row.get("tpPrice"))
        sl_price = _finite(row.get("slPrice"))
        status = row.get("status")
        touch_time = row.get("firstTouchTimeMs")
        definitive_status = status in {
            TP3_BEFORE_SL3, SL3_BEFORE_TP3, SAME_CANDLE_AMBIGUOUS,
        }
        touch_time_valid = (
            isinstance(touch_time, int)
            and not isinstance(touch_time, bool)
            and isinstance(row.get("signalTimeMs"), int)
            and row["signalTimeMs"] < touch_time <= row["signalTimeMs"] + HORIZON_MS
        )
        if (
            record is None or key in first_touch_by_key
            or row.get("firstTouchId") != f"{key[0]}:{key[1]}"
            or row.get("symbol") != record.get("symbol")
            or row.get("signalTimeMs") != record.get("signalTimeMs")
            or signal_price is None
            or signal_price != _finite(record.get("signalPrice"))
            or row.get("parentBaselineLifecycleId") != record.get("parentBaselineLifecycleId")
            or row.get("entryModel") != "SIGNAL_CLOSE"
            or row.get("horizonMinutes") != HORIZON_MINUTES
            or tp_price is None
            or sl_price is None
            or not math.isclose(tp_price, signal_price * 1.03)
            or not math.isclose(sl_price, signal_price * 0.97)
            or row.get("pathDataQualityStatus") not in {
                "COMPLETE", "PENDING", "INCOMPLETE"
            }
            or (definitive_status and not touch_time_valid)
            or (not definitive_status and touch_time is not None)
        ):
            raise ParetoSelectionError("Pareto first-touch lifecycle bağlantısı geçersiz.")
        first_touch_by_key[key] = row
    if set(first_touch_by_key) != set(lifecycle_by_key):
        raise ParetoSelectionError("Pareto lifecycle/first-touch kapsamı eşleşmiyor.")

    summary = _read_json(root / "summary.json")
    if (
        not isinstance(summary, dict)
        or summary.get("automaticDecision", "missing") is not None
        or summary.get("schemaVersion") != PARETO_SELECTION_SCHEMA_VERSION
        or summary.get("paretoSelectionEngineVersion") != PARETO_SELECTION_ENGINE_VERSION
        or summary.get("paretoSelectionConfigHash") != pareto_selection_config_hash()
    ):
        raise ParetoSelectionError("Pareto summary contract geçersiz.")
    rebuilt_summary = build_pareto_summary(
        {"histories": histories, "timeline": timeline}, first_touch
    )
    if _canonical_json(summary) != _canonical_json(rebuilt_summary):
        raise ParetoSelectionError("Pareto summary lifecycle sonuçlarıyla tutarsız.")
    return {
        "root": root, "manifest": manifest, "timeline": timeline,
        "firstTouchResults": first_touch, "histories": histories,
        "summary": summary,
    }


def result_from_loaded_bundle(bundle: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "states": {variant_id: {} for variant_id in PARETO_VARIANT_IDS},
        "histories": copy.deepcopy(bundle["histories"]),
        "timeline": copy.deepcopy(bundle["timeline"]),
        "manifest": copy.deepcopy(bundle["manifest"]),
    }


__all__ = [
    "DATA_UNAVAILABLE", "FIRST_TOUCH_STATUSES", "HORIZON_MINUTES", "MATCHED",
    "NEITHER_WITHIN_4H", "NOT_MATCHED", "P0", "P1", "P2",
    "PARETO_BALANCED_V1", "PARETO_BASELINE_V1", "PARETO_CONSERVATIVE_V1",
    "PARETO_SELECTION_CONFIG", "PARETO_SELECTION_ENGINE_VERSION",
    "PARETO_VARIANT_IDS", "PENDING", "SAME_CANDLE_AMBIGUOUS",
    "SL3_BEFORE_TP3", "TP3_BEFORE_SL3", "UNCERTAIN",
    "ParetoSelectionError", "build_pareto_manifest", "build_pareto_summary",
    "build_pending_first_touch_results", "calculate_recovery_from_recent_low_atr",
    "evaluate_first_touch_record", "evaluate_first_touch_results",
    "evaluate_pareto_patterns", "load_pareto_artifacts", "mark_active_at_range_end",
    "pareto_selection_config_hash", "pareto_variant_eligibility",
    "rebuild_pareto_lifecycles", "result_from_loaded_bundle",
    "validate_pareto_metadata", "write_pareto_artifacts",
]
