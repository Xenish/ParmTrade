"""Canonical Universal 5m causal base for every Stage-4 lifecycle.

Phase-1 is deliberately a projection over the existing PostEntryTrackerRepository
and Stage-4 durable feature path.  It owns no lifecycle engine, no new HTTP
provider, no MarketPhase/S-R/Genesis semantics and no future outcome labels.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Callable, Mapping, Sequence

from artifact_catalog import artifact_exists, logical_artifact_sha256, open_artifact_text

from .artifacts import _JsonlIdentityStore
from .collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from .derived import find_forbidden_derived_paths, load_and_validate_stage4_inputs
from .derived_artifacts import write_json_atomic
from .micro_reversal import Closed5mCandle, FIVE_MINUTES_MS
from .models import build_path_snapshot_id
from .running_state import (
    advance_running_state,
    initialize_running_state,
    mark_running_state_gap,
    running_recovery_metrics,
)
from .tracker import PostEntryTrackerRepository

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
UNIVERSAL_5M_INTERVAL_MINUTES = 5
UNIVERSAL_5M_HORIZON_MINUTES = 240
UNIVERSAL_5M_LOOKBACK_MINUTES = 65
UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE = 49
UNIVERSAL_5M_PATH_RELATIVE = Path("universal_5m") / "universal_5m_path.jsonl"
UNIVERSAL_5M_SUMMARY_RELATIVE = Path("universal_5m") / "universal_5m_summary.json"
UNIVERSAL_5M_SCHEMA_VERSION = "1.0"
UNIVERSAL_5M_ENGINE_VERSION = "1.0-closed-bar-causal"

QUALITY_COMPLETE = "COMPLETE"
QUALITY_PARTIAL = "PARTIAL"
QUALITY_UNAVAILABLE = "UNAVAILABLE"
QUALITY_VALUES = frozenset({QUALITY_COMPLETE, QUALITY_PARTIAL, QUALITY_UNAVAILABLE})

EXACT_PATH_EXTREMA = "EXACT_PATH_EXTREMA"
OBSERVED_PATH_EXTREMA_WITH_GAPS = "OBSERVED_PATH_EXTREMA_WITH_GAPS"
NO_NATIVE_5M_OI_SOURCE = "NO_NATIVE_5M_OI_SOURCE"
NO_NATIVE_5M_RVOL_SOURCE = "NO_NATIVE_5M_RVOL_SOURCE"
STAGE4_EXPECTED_MAX_AGE_MINUTES = 10

Stage5mProvider = Callable[[str, int, int, int], Sequence[Mapping | Sequence]]

_CONTEXT_FIELDS = (
    "normalizedMove1h", "relativeVolume15m",
    "takerBuyShare15mPct", "takerBuyShare1hPct",
    "cvdProxy1hQuote", "cvdDeltaRatio1hPct",
    "openInterestChange1hPct", "openInterestValueLatest",
    "openInterestLatestTimestamp", "openInterestWindowMinutes",
    "breakoutLevel", "breakoutHolding",
    "initialBreakoutLevel", "latestBreakoutLevel",
    "initialSetupHolding", "latestBreakoutAttemptHolding",
    "breakoutAttemptCount", "retestCount",
)

_TOP_KEYS = frozenset({
    "schemaVersion", "engineVersion", "pathSnapshotId", "lifecycleId", "symbol",
    "sourceDirection", "entryTimeMs", "entryPrice", "analysisTimeMs",
    "featureCutoffTimeMs", "minutesSinceEntry", "barsSinceEntry5m",
    "isEntrySnapshot", "closed5mBar", "analysisPrice", "currentReturnPct",
    "return5mPct", "return10mPct", "return15mPct", "rollingReturn1hPct",
    "momentumDelta5mPctPoints", "momentumDelta10mPctPoints",
    "momentumDelta15mPctPoints", "takerBuyShare5mPct",
    "takerBuyShare5mDelta5mPctPoints", "takerBuyShare5mDelta10mPctPoints",
    "takerBuyShare5mDelta15mPctPoints", "signedTakerFlow5mQuote",
    "cumulativeSignedTakerFlowQuoteSinceEntry", "oiDelta5m", "oiDelta10m",
    "oiDelta15m", "rvolDelta5m", "rvolDelta10m", "rvolDelta15m",
    "runningState", "latestKnown15mContext", "breakout5m", "dataQuality",
    "qualityByFamily", "qualityReasons", "missingFeatures",
})
_CANDLE_KEYS = frozenset({
    "openTimeMs", "rawCloseTimeMs", "closeBoundaryMs", "open", "high", "low",
    "close", "volume", "quoteVolume", "tradeCount", "takerBuyBaseVolume",
    "takerBuyQuoteVolume", "source",
})


class Universal5mError(RuntimeError):
    pass


class Universal5mIntegrityError(Universal5mError):
    pass


class Universal5mArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="pathSnapshotId", validator=validate_universal_5m_row)


def _finite(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} finite olmalıdır.")
    if positive and number <= 0:
        raise ValueError(f"{name} > 0 olmalıdır.")
    return number


def _optional_finite(value: object, name: str, *, positive: bool = False) -> float | None:
    if value is None:
        return None
    return _finite(value, name, positive=positive)


def _non_negative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError(f"{name} non-negative int olmalıdır.")
    return value


def universal_5m_schedule(entry_time_ms: int) -> tuple[int, ...]:
    entry = _non_negative_int(entry_time_ms, "entry_time_ms")
    if entry % FIVE_MINUTES_MS:
        raise Universal5mIntegrityError("ENTRY_NOT_5M_ALIGNED")
    return tuple(
        entry + minutes * MINUTE_MS
        for minutes in range(0, UNIVERSAL_5M_HORIZON_MINUTES + 1, UNIVERSAL_5M_INTERVAL_MINUTES)
    )


def lifecycle_universe_hash(lifecycle_ids) -> str:
    ids = sorted(str(value) for value in lifecycle_ids)
    encoded = ("\n".join(ids) + ("\n" if ids else "")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _candle_projection(candle: Closed5mCandle) -> dict[str, object]:
    return {
        "openTimeMs": candle.open_time_ms,
        "rawCloseTimeMs": candle.close_time_ms,
        "closeBoundaryMs": candle.close_boundary_ms,
        "open": candle.open,
        "high": candle.high,
        "low": candle.low,
        "close": candle.close,
        "volume": candle.volume,
        "quoteVolume": candle.quote_volume,
        "tradeCount": candle.trade_count,
        "takerBuyBaseVolume": candle.taker_buy_base_volume,
        "takerBuyQuoteVolume": candle.taker_buy_quote_volume,
        "source": "BINANCE_FUTURES_KLINE_5M",
    }


def _normalize_candles(raw_rows: Sequence[Mapping | Sequence]) -> dict[int, Closed5mCandle]:
    by_boundary: dict[int, Closed5mCandle] = {}
    for raw in raw_rows:
        candle = Closed5mCandle.from_raw(raw)
        boundary = candle.close_boundary_ms
        previous = by_boundary.get(boundary)
        if previous is not None:
            if previous != candle:
                raise Universal5mIntegrityError(
                    f"Aynı 5m close boundary farklı candle içeriyor: {boundary}"
                )
            raise Universal5mIntegrityError(f"Duplicate 5m candle: {boundary}")
        by_boundary[boundary] = candle
    return by_boundary


def _pct_return(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    if previous <= 0:
        raise Universal5mIntegrityError("Return denominator <= 0 olamaz.")
    return (current / previous - 1.0) * 100.0


def _close_at(candles: Mapping[int, Closed5mCandle], boundary_ms: int) -> float | None:
    candle = candles.get(boundary_ms)
    return None if candle is None else candle.close


def _rolling_return_1h(candles: Mapping[int, Closed5mCandle], boundary_ms: int) -> float | None:
    return _pct_return(_close_at(candles, boundary_ms), _close_at(candles, boundary_ms - HOUR_MS))


def _momentum_delta(candles: Mapping[int, Closed5mCandle], boundary_ms: int, minutes: int) -> float | None:
    current = _rolling_return_1h(candles, boundary_ms)
    previous = _rolling_return_1h(candles, boundary_ms - minutes * MINUTE_MS)
    if current is None or previous is None:
        return None
    return current - previous


def _taker_share(candle: Closed5mCandle | None) -> float | None:
    if candle is None or candle.quote_volume is None or candle.taker_buy_quote_volume is None:
        return None
    if candle.quote_volume <= 0:
        return None
    if candle.taker_buy_quote_volume > candle.quote_volume + 1e-9:
        raise Universal5mIntegrityError("5m taker buy quote volume quote volume üzerinde.")
    return 100.0 * candle.taker_buy_quote_volume / candle.quote_volume


def _signed_taker_flow(candle: Closed5mCandle | None) -> float | None:
    if candle is None or candle.quote_volume is None or candle.taker_buy_quote_volume is None:
        return None
    if candle.taker_buy_quote_volume > candle.quote_volume + 1e-9:
        raise Universal5mIntegrityError("5m taker buy quote volume quote volume üzerinde.")
    return 2.0 * candle.taker_buy_quote_volume - candle.quote_volume


def _taker_delta(candles: Mapping[int, Closed5mCandle], boundary_ms: int, minutes: int) -> float | None:
    current = _taker_share(candles.get(boundary_ms))
    previous = _taker_share(candles.get(boundary_ms - minutes * MINUTE_MS))
    if current is None or previous is None:
        return None
    return current - previous


def _stage4_index(stage4_rows: Sequence[Mapping]) -> tuple[dict[str, list[Mapping]], set[str]]:
    by_lifecycle: dict[str, list[Mapping]] = defaultdict(list)
    for row in stage4_rows:
        lifecycle_id = row.get("lifecycleId")
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            raise Universal5mIntegrityError("Stage4 lifecycleId eksik.")
        by_lifecycle[lifecycle_id].append(row)
    for lifecycle_id, rows in by_lifecycle.items():
        rows.sort(key=lambda item: int(item["analysisTimeMs"]))
        immutable = ("symbol", "sourceDirection", "entryTimeMs", "entryPrice")
        first = rows[0]
        for row in rows[1:]:
            for key in immutable:
                if row.get(key) != first.get(key):
                    raise Universal5mIntegrityError(
                        f"Stage4 lifecycle identity drift: {lifecycle_id}.{key}"
                    )
    return dict(by_lifecycle), set(by_lifecycle)


def _latest_stage4_row(rows: Sequence[Mapping], cutoff_ms: int) -> Mapping | None:
    eligible = [row for row in rows if int(row["analysisTimeMs"]) <= cutoff_ms]
    return eligible[-1] if eligible else None


def _context_projection(source: Mapping | None, cutoff_ms: int) -> tuple[dict[str, object], str, list[str]]:
    if source is None:
        return ({
            "sourcePathSnapshotId": None,
            "sourceAnalysisTimeMs": None,
            "sourceAgeMinutes": None,
            "sourceDataQuality": None,
            "sourceQualityByFamily": {},
            **{field: None for field in _CONTEXT_FIELDS},
            "oiObservedAtMs": None,
            "oiAgeMinutes": None,
        }, QUALITY_UNAVAILABLE, ["STAGE4_CONTEXT_UNAVAILABLE"])

    source_time = _non_negative_int(source.get("analysisTimeMs"), "stage4.analysisTimeMs")
    if source_time > cutoff_ms:
        raise Universal5mIntegrityError("Stage4 context featureCutoffTimeMs sonrasından gelemez.")
    age_ms = cutoff_ms - source_time
    if age_ms % MINUTE_MS:
        raise Universal5mIntegrityError("Stage4 context age dakika hizalı değil.")
    age_minutes = age_ms // MINUTE_MS
    features = source.get("features")
    if not isinstance(features, Mapping):
        raise Universal5mIntegrityError("Stage4 features mapping eksik.")
    quality_by_family = source.get("qualityByFamily") or {}
    if not isinstance(quality_by_family, Mapping):
        raise Universal5mIntegrityError("Stage4 qualityByFamily mapping değil.")
    output = {
        "sourcePathSnapshotId": source.get("pathSnapshotId"),
        "sourceAnalysisTimeMs": source_time,
        "sourceAgeMinutes": age_minutes,
        "sourceDataQuality": source.get("dataQuality"),
        "sourceQualityByFamily": copy.deepcopy(dict(quality_by_family)),
        **{field: copy.deepcopy(features.get(field)) for field in _CONTEXT_FIELDS},
    }
    oi_observed = features.get("openInterestLatestTimestamp")
    if oi_observed is not None:
        oi_observed = _non_negative_int(oi_observed, "openInterestLatestTimestamp")
        if oi_observed > cutoff_ms:
            raise Universal5mIntegrityError("oiObservedAtMs featureCutoffTimeMs sonrasında olamaz.")
        oi_age_ms = cutoff_ms - oi_observed
        oi_age = oi_age_ms / MINUTE_MS
    else:
        oi_age = None
    output["oiObservedAtMs"] = oi_observed
    output["oiAgeMinutes"] = oi_age

    reasons: list[str] = []
    quality = QUALITY_COMPLETE
    if source.get("dataQuality") != QUALITY_COMPLETE:
        quality = QUALITY_PARTIAL
        reasons.append("STAGE4_CONTEXT_SOURCE_PARTIAL")
    if age_minutes > STAGE4_EXPECTED_MAX_AGE_MINUTES:
        quality = QUALITY_PARTIAL
        reasons.append("STAGE4_CONTEXT_STALE")
    return output, quality, reasons


def _source_family_quality(context: Mapping, context_quality: str, family: str, *, required_value: str) -> str:
    if context.get("sourceAnalysisTimeMs") is None or context.get(required_value) is None:
        return QUALITY_UNAVAILABLE
    source_quality = (context.get("sourceQualityByFamily") or {}).get(family)
    if source_quality == QUALITY_UNAVAILABLE:
        return QUALITY_UNAVAILABLE
    if context_quality != QUALITY_COMPLETE or source_quality != QUALITY_COMPLETE:
        return QUALITY_PARTIAL
    return QUALITY_COMPLETE


def _breakout_projection(
    *, context: Mapping, cutoff_ms: int, candle: Closed5mCandle | None,
    previous_row: Mapping | None,
) -> tuple[dict[str, object], str, list[str]]:
    reference = context.get("latestBreakoutLevel")
    if reference is None:
        reference = context.get("breakoutLevel")
    source_time = context.get("sourceAnalysisTimeMs")
    if source_time is not None and source_time > cutoff_ms:
        raise Universal5mIntegrityError("breakoutReferenceSourceAnalysisTimeMs future olamaz.")
    if reference is None:
        return ({
            "referenceLevel": None,
            "breakoutReferenceSourceAnalysisTimeMs": source_time,
            "closeAboveReference": None, "lowBelowReference": None,
            "highAboveReference": None, "closeDistancePct": None,
            "lostOnCloseThisBar": None, "reclaimedOnCloseThisBar": None,
            "transitionAvailable": False,
            "missingReason": "NO_BREAKOUT_REFERENCE",
        }, QUALITY_UNAVAILABLE, ["NO_BREAKOUT_REFERENCE"])
    reference = _finite(reference, "breakout reference", positive=True)
    if candle is None:
        return ({
            "referenceLevel": reference,
            "breakoutReferenceSourceAnalysisTimeMs": source_time,
            "closeAboveReference": None, "lowBelowReference": None,
            "highAboveReference": None, "closeDistancePct": None,
            "lostOnCloseThisBar": None, "reclaimedOnCloseThisBar": None,
            "transitionAvailable": False,
            "missingReason": "PRICE_5M_UNAVAILABLE",
        }, QUALITY_PARTIAL, ["BREAKOUT_PRICE_5M_UNAVAILABLE"])

    close_above = candle.close >= reference
    low_below = None if candle.low is None else candle.low < reference
    high_above = candle.high >= reference
    close_distance = (candle.close / reference - 1.0) * 100.0
    transition_available = False
    lost = reclaimed = None
    missing_reason = None
    if previous_row is None:
        missing_reason = "NO_PREVIOUS_UNIVERSAL_ROW"
    else:
        previous_breakout = previous_row.get("breakout5m") or {}
        previous_reference = previous_breakout.get("referenceLevel")
        previous_above = previous_breakout.get("closeAboveReference")
        if previous_reference is None or previous_above is None:
            missing_reason = "PREVIOUS_BREAKOUT_STATE_UNAVAILABLE"
        elif abs(float(previous_reference) - reference) > 1e-12:
            missing_reason = "BREAKOUT_REFERENCE_CHANGED"
        else:
            transition_available = True
            lost = bool(previous_above and not close_above)
            reclaimed = bool((not previous_above) and close_above)
    return ({
        "referenceLevel": reference,
        "breakoutReferenceSourceAnalysisTimeMs": source_time,
        "closeAboveReference": close_above,
        "lowBelowReference": low_below,
        "highAboveReference": high_above,
        "closeDistancePct": close_distance,
        "lostOnCloseThisBar": lost,
        "reclaimedOnCloseThisBar": reclaimed,
        "transitionAvailable": transition_available,
        "missingReason": missing_reason,
    }, QUALITY_COMPLETE, ([] if transition_available else ([missing_reason] if missing_reason else [])))


def _quality_for_numeric_set(values: Sequence[object], *, current_available: bool) -> str:
    if not current_available:
        return QUALITY_UNAVAILABLE
    return QUALITY_COMPLETE if all(value is not None for value in values) else QUALITY_PARTIAL


def _build_row(
    tracker,
    *, analysis_time_ms: int, candles: Mapping[int, Closed5mCandle],
    stage4_rows: Sequence[Mapping], previous_row: Mapping | None,
    previous_running_state: Mapping | None,
    cumulative_flow: float | None, cumulative_flow_complete: bool,
) -> tuple[dict[str, object], dict[str, object], float | None, bool]:
    entry_time = tracker.entry_time_ms
    entry_price = _finite(tracker.entry_price, "entryPrice", positive=True)
    feature_cutoff = analysis_time_ms
    minutes = (analysis_time_ms - entry_time) // MINUTE_MS
    is_t0 = analysis_time_ms == entry_time
    candle = candles.get(analysis_time_ms)
    if candle is not None and candle.close_boundary_ms > feature_cutoff:
        raise Universal5mIntegrityError("closed5mBar.closeBoundaryMs feature cutoff sonrasında.")

    closed_bar = None if candle is None else _candle_projection(candle)
    analysis_price = entry_price if is_t0 else (None if candle is None else candle.close)
    current_return = 0.0 if is_t0 else (
        None if analysis_price is None else (analysis_price / entry_price - 1.0) * 100.0
    )

    if is_t0:
        running_state = initialize_running_state(entry_time_ms=entry_time, entry_price=entry_price)
        running_quality = QUALITY_COMPLETE
    elif previous_running_state is None:
        raise Universal5mIntegrityError("Universal running state T0 anchor olmadan ilerleyemez.")
    elif candle is None or candle.low is None:
        running_state = mark_running_state_gap(
            previous_running_state,
            analysis_time_ms=analysis_time_ms,
            interval_minutes=UNIVERSAL_5M_INTERVAL_MINUTES,
        )
        running_quality = QUALITY_PARTIAL
    else:
        running_state, derived_return, bar_quality = advance_running_state(
            previous_running_state,
            entry_time_ms=entry_time,
            entry_price=entry_price,
            analysis_time_ms=analysis_time_ms,
            analysis_price=candle.close,
            latest_closed_15m_bar={
                "openTimeMs": candle.open_time_ms,
                "closeTimeMs": candle.close_boundary_ms,
                "high": candle.high,
                "low": candle.low,
            },
            interval_minutes=UNIVERSAL_5M_INTERVAL_MINUTES,
        )
        if current_return is None or abs(derived_return - current_return) > 1e-9:
            raise Universal5mIntegrityError("running_state currentReturn parity bozuk.")
        running_quality = (
            QUALITY_COMPLETE
            if bar_quality == QUALITY_COMPLETE and running_state["runningStateHistoryComplete"] is True
            else QUALITY_PARTIAL
        )
    running_state = copy.deepcopy(dict(running_state))
    running_state.update(running_recovery_metrics(running_state, current_return))
    running_state["extremaSemantics"] = (
        EXACT_PATH_EXTREMA
        if running_state.get("runningStateHistoryComplete") is True
        else OBSERVED_PATH_EXTREMA_WITH_GAPS
    )

    return5 = _pct_return(_close_at(candles, analysis_time_ms), _close_at(candles, analysis_time_ms - 5 * MINUTE_MS))
    return10 = _pct_return(_close_at(candles, analysis_time_ms), _close_at(candles, analysis_time_ms - 10 * MINUTE_MS))
    return15 = _pct_return(_close_at(candles, analysis_time_ms), _close_at(candles, analysis_time_ms - 15 * MINUTE_MS))
    rolling1h = _rolling_return_1h(candles, analysis_time_ms)
    momentum5 = _momentum_delta(candles, analysis_time_ms, 5)
    momentum10 = _momentum_delta(candles, analysis_time_ms, 10)
    momentum15 = _momentum_delta(candles, analysis_time_ms, 15)

    taker_share = _taker_share(candle)
    taker_delta5 = _taker_delta(candles, analysis_time_ms, 5)
    taker_delta10 = _taker_delta(candles, analysis_time_ms, 10)
    taker_delta15 = _taker_delta(candles, analysis_time_ms, 15)
    signed_flow = _signed_taker_flow(candle)
    if is_t0:
        cumulative_flow = 0.0
        cumulative_flow_complete = True
    else:
        if not cumulative_flow_complete or signed_flow is None:
            cumulative_flow_complete = False
            cumulative_flow = None
        else:
            cumulative_flow = float(cumulative_flow or 0.0) + signed_flow

    context_source = _latest_stage4_row(stage4_rows, feature_cutoff)
    context, context_quality, context_reasons = _context_projection(context_source, feature_cutoff)
    oi_quality = _source_family_quality(
        context, context_quality, "oi", required_value="openInterestValueLatest"
    )
    rvol_quality = _source_family_quality(
        context, context_quality, "volume", required_value="relativeVolume15m"
    )
    breakout, breakout_quality, breakout_reasons = _breakout_projection(
        context=context, cutoff_ms=feature_cutoff, candle=candle, previous_row=previous_row,
    )

    price_quality = QUALITY_COMPLETE if candle is not None else QUALITY_UNAVAILABLE
    momentum_quality = _quality_for_numeric_set(
        (return5, return10, return15, rolling1h, momentum5, momentum10, momentum15),
        current_available=candle is not None,
    )
    taker_quality = _quality_for_numeric_set(
        (taker_share, taker_delta5, taker_delta10, taker_delta15, signed_flow),
        current_available=candle is not None,
    )
    if not cumulative_flow_complete and taker_quality == QUALITY_COMPLETE:
        taker_quality = QUALITY_PARTIAL

    quality_by_family = {
        "price5m": price_quality,
        "momentum": momentum_quality,
        "runningState": running_quality,
        "taker": taker_quality,
        "stage4Context": context_quality,
        "oi": oi_quality,
        "rvol": rvol_quality,
        "oiDelta": QUALITY_UNAVAILABLE,
        "rvolDelta": QUALITY_UNAVAILABLE,
        "breakout": breakout_quality,
    }
    reasons = list(context_reasons) + list(breakout_reasons)
    missing: list[str] = [
        "oiDelta5m", "oiDelta10m", "oiDelta15m",
        "rvolDelta5m", "rvolDelta10m", "rvolDelta15m",
    ]
    reasons.extend([NO_NATIVE_5M_OI_SOURCE, NO_NATIVE_5M_RVOL_SOURCE])
    if candle is None:
        reasons.append("PRICE_5M_CANDLE_UNAVAILABLE")
        missing.extend(["closed5mBar", "analysisPrice", "currentReturnPct"])
    if running_state["runningStateHistoryComplete"] is False:
        reasons.append("RUNNING_STATE_HISTORY_INCOMPLETE_OBSERVED_EXTREMA_ONLY")
    for name, value in (
        ("return5mPct", return5), ("return10mPct", return10), ("return15mPct", return15),
        ("rollingReturn1hPct", rolling1h),
        ("momentumDelta5mPctPoints", momentum5),
        ("momentumDelta10mPctPoints", momentum10),
        ("momentumDelta15mPctPoints", momentum15),
        ("takerBuyShare5mPct", taker_share),
        ("takerBuyShare5mDelta5mPctPoints", taker_delta5),
        ("takerBuyShare5mDelta10mPctPoints", taker_delta10),
        ("takerBuyShare5mDelta15mPctPoints", taker_delta15),
        ("signedTakerFlow5mQuote", signed_flow),
        ("cumulativeSignedTakerFlowQuoteSinceEntry", cumulative_flow),
    ):
        if value is None:
            missing.append(name)
    if momentum_quality != QUALITY_COMPLETE:
        reasons.append("MOMENTUM_5M_HISTORY_PARTIAL")
    if taker_quality != QUALITY_COMPLETE:
        reasons.append("TAKER_5M_HISTORY_PARTIAL")
    if oi_quality != QUALITY_COMPLETE:
        reasons.append(f"OI_CONTEXT_{oi_quality}")
    if rvol_quality != QUALITY_COMPLETE:
        reasons.append(f"RVOL_CONTEXT_{rvol_quality}")

    core_families = (
        "price5m", "runningState", "taker", "stage4Context", "oi", "rvol", "momentum"
    )
    data_quality = (
        QUALITY_COMPLETE
        if all(quality_by_family[name] == QUALITY_COMPLETE for name in core_families)
        else QUALITY_PARTIAL
    )

    row = {
        "schemaVersion": UNIVERSAL_5M_SCHEMA_VERSION,
        "engineVersion": UNIVERSAL_5M_ENGINE_VERSION,
        "pathSnapshotId": build_path_snapshot_id(tracker.lifecycle_id, analysis_time_ms),
        "lifecycleId": tracker.lifecycle_id,
        "symbol": tracker.symbol,
        "sourceDirection": tracker.source_direction,
        "entryTimeMs": entry_time,
        "entryPrice": entry_price,
        "analysisTimeMs": analysis_time_ms,
        "featureCutoffTimeMs": feature_cutoff,
        "minutesSinceEntry": minutes,
        "barsSinceEntry5m": minutes // UNIVERSAL_5M_INTERVAL_MINUTES,
        "isEntrySnapshot": is_t0,
        "closed5mBar": closed_bar,
        "analysisPrice": analysis_price,
        "currentReturnPct": current_return,
        "return5mPct": return5,
        "return10mPct": return10,
        "return15mPct": return15,
        "rollingReturn1hPct": rolling1h,
        "momentumDelta5mPctPoints": momentum5,
        "momentumDelta10mPctPoints": momentum10,
        "momentumDelta15mPctPoints": momentum15,
        "takerBuyShare5mPct": taker_share,
        "takerBuyShare5mDelta5mPctPoints": taker_delta5,
        "takerBuyShare5mDelta10mPctPoints": taker_delta10,
        "takerBuyShare5mDelta15mPctPoints": taker_delta15,
        "signedTakerFlow5mQuote": signed_flow,
        "cumulativeSignedTakerFlowQuoteSinceEntry": cumulative_flow,
        "oiDelta5m": None, "oiDelta10m": None, "oiDelta15m": None,
        "rvolDelta5m": None, "rvolDelta10m": None, "rvolDelta15m": None,
        "runningState": running_state,
        "latestKnown15mContext": context,
        "breakout5m": breakout,
        "dataQuality": data_quality,
        "qualityByFamily": quality_by_family,
        "qualityReasons": list(dict.fromkeys(reason for reason in reasons if reason)),
        "missingFeatures": list(dict.fromkeys(missing)),
    }
    validate_universal_5m_row(row)
    return row, running_state, cumulative_flow, cumulative_flow_complete


def validate_universal_5m_row(row: Mapping) -> None:
    if not isinstance(row, Mapping):
        raise TypeError("Universal 5m row mapping olmalıdır.")
    if set(row) != _TOP_KEYS:
        raise ValueError(f"Universal 5m top-level alan contract bozuk: {sorted(set(row) ^ _TOP_KEYS)}")
    if row["schemaVersion"] != UNIVERSAL_5M_SCHEMA_VERSION:
        raise ValueError("Universal 5m schemaVersion uyuşmuyor.")
    if row["engineVersion"] != UNIVERSAL_5M_ENGINE_VERSION:
        raise ValueError("Universal 5m engineVersion uyuşmuyor.")
    for name in ("lifecycleId", "symbol", "sourceDirection", "pathSnapshotId"):
        if not isinstance(row[name], str) or not row[name]:
            raise ValueError(f"Universal 5m {name} non-empty str olmalıdır.")
    if row["sourceDirection"] != "LONG":
        raise ValueError("Universal 5m V1 yalnız canonical LONG lifecycle kabul eder.")
    entry = _non_negative_int(row["entryTimeMs"], "entryTimeMs")
    analysis = _non_negative_int(row["analysisTimeMs"], "analysisTimeMs")
    cutoff = _non_negative_int(row["featureCutoffTimeMs"], "featureCutoffTimeMs")
    if cutoff != analysis:
        raise ValueError("V1 featureCutoffTimeMs analysisTimeMs ile aynı olmalıdır.")
    if entry % FIVE_MINUTES_MS or analysis not in universal_5m_schedule(entry):
        raise ValueError("Universal 5m schedule contract bozuk.")
    if row["pathSnapshotId"] != build_path_snapshot_id(row["lifecycleId"], analysis):
        raise ValueError("Universal pathSnapshotId deterministic identity ile uyuşmuyor.")
    minutes = (analysis - entry) // MINUTE_MS
    if row["minutesSinceEntry"] != minutes or row["barsSinceEntry5m"] != minutes // 5:
        raise ValueError("Universal elapsed identity uyuşmuyor.")
    if row["isEntrySnapshot"] is not (analysis == entry):
        raise ValueError("Universal isEntrySnapshot uyuşmuyor.")
    _finite(row["entryPrice"], "entryPrice", positive=True)

    candle = row["closed5mBar"]
    if candle is not None:
        if not isinstance(candle, Mapping) or set(candle) != _CANDLE_KEYS:
            raise ValueError("Universal closed5mBar contract bozuk.")
        boundary = _non_negative_int(candle["closeBoundaryMs"], "closed5mBar.closeBoundaryMs")
        if boundary != analysis or boundary > cutoff:
            raise ValueError("closed5mBar close boundary/cutoff contract bozuk.")
        raw_close = _non_negative_int(candle["rawCloseTimeMs"], "closed5mBar.rawCloseTimeMs")
        open_time = _non_negative_int(candle["openTimeMs"], "closed5mBar.openTimeMs")
        if boundary != open_time + FIVE_MINUTES_MS or raw_close not in {boundary - 1, boundary}:
            raise ValueError("closed5mBar timestamp normalization contract bozuk.")

    context = row["latestKnown15mContext"]
    if not isinstance(context, Mapping):
        raise TypeError("latestKnown15mContext mapping olmalıdır.")
    source_time = context.get("sourceAnalysisTimeMs")
    if source_time is not None and _non_negative_int(source_time, "stage4ContextSourceAnalysisTimeMs") > cutoff:
        raise ValueError("stage4ContextSourceAnalysisTimeMs cutoff sonrasında.")
    oi_time = context.get("oiObservedAtMs")
    if oi_time is not None and _non_negative_int(oi_time, "oiObservedAtMs") > cutoff:
        raise ValueError("oiObservedAtMs cutoff sonrasında.")
    breakout = row["breakout5m"]
    if not isinstance(breakout, Mapping):
        raise TypeError("breakout5m mapping olmalıdır.")
    breakout_source = breakout.get("breakoutReferenceSourceAnalysisTimeMs")
    if breakout_source is not None and _non_negative_int(breakout_source, "breakoutReferenceSourceAnalysisTimeMs") > cutoff:
        raise ValueError("breakoutReferenceSourceAnalysisTimeMs cutoff sonrasında.")

    running = row["runningState"]
    if not isinstance(running, Mapping):
        raise TypeError("runningState mapping olmalıdır.")
    history_complete = running.get("runningStateHistoryComplete")
    if type(history_complete) is not bool:
        raise TypeError("runningStateHistoryComplete bool olmalıdır.")
    expected_semantics = EXACT_PATH_EXTREMA if history_complete else OBSERVED_PATH_EXTREMA_WITH_GAPS
    if running.get("extremaSemantics") != expected_semantics:
        raise ValueError("runningState extremaSemantics history completeness ile uyuşmuyor.")
    quality = row["qualityByFamily"]
    if not isinstance(quality, Mapping) or any(value not in QUALITY_VALUES for value in quality.values()):
        raise ValueError("qualityByFamily contract bozuk.")
    if not history_complete and quality.get("runningState") != QUALITY_PARTIAL:
        raise ValueError("Incomplete running history PARTIAL quality taşımalıdır.")
    if row["dataQuality"] not in {QUALITY_COMPLETE, QUALITY_PARTIAL}:
        raise ValueError("Universal dataQuality COMPLETE/PARTIAL olmalıdır.")
    if any(row[name] is not None for name in (
        "oiDelta5m", "oiDelta10m", "oiDelta15m", "rvolDelta5m", "rvolDelta10m", "rvolDelta15m"
    )):
        raise ValueError("Native olmayan 5m OI/RVOL delta üretilemez.")
    if quality.get("oiDelta") != QUALITY_UNAVAILABLE or quality.get("rvolDelta") != QUALITY_UNAVAILABLE:
        raise ValueError("5m OI/RVOL delta quality UNAVAILABLE olmalıdır.")
    if not isinstance(row["qualityReasons"], list) or not isinstance(row["missingFeatures"], list):
        raise TypeError("Universal qualityReasons/missingFeatures list olmalıdır.")
    forbidden = find_forbidden_derived_paths(row)
    if forbidden:
        raise ValueError(f"Future/outcome semantic Universal causal artifact'a sızdı: {forbidden}")
    json.dumps(dict(row), ensure_ascii=False, sort_keys=True, allow_nan=False)


def build_universal_5m_rows(
    *, repository: PostEntryTrackerRepository, stage4_rows: Sequence[Mapping],
    provider: Stage5mProvider, as_of_time_ms: int,
) -> tuple[list[dict], dict[str, object]]:
    if not isinstance(repository, PostEntryTrackerRepository):
        raise TypeError("repository PostEntryTrackerRepository olmalıdır.")
    as_of = _non_negative_int(as_of_time_ms, "as_of_time_ms")
    stage4_by_lifecycle, stage4_ids = _stage4_index(stage4_rows)
    trackers = repository.all()
    tracker_ids = {tracker.lifecycle_id for tracker in trackers}
    if tracker_ids != stage4_ids:
        raise Universal5mIntegrityError(
            "UNIVERSAL_STAGE4_TRACKER_UNIVERSE_MISMATCH "
            f"missingStage4={sorted(tracker_ids-stage4_ids)} unexpectedStage4={sorted(stage4_ids-tracker_ids)}"
        )

    rows: list[dict] = []
    request_count = 0
    for tracker in trackers:
        if tracker.source_direction != "LONG":
            raise Universal5mIntegrityError("Universal V1 canonical tracker universe LONG olmalıdır.")
        schedule = universal_5m_schedule(tracker.entry_time_ms)
        if len(schedule) != UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE:
            raise Universal5mIntegrityError("Universal 5m expected row schedule bozuk.")
        if as_of < schedule[-1]:
            raise Universal5mIntegrityError(
                f"Universal 5m as_of T+240 öncesinde: {tracker.lifecycle_id}"
            )
        fetch_start = tracker.entry_time_ms - UNIVERSAL_5M_LOOKBACK_MINUTES * MINUTE_MS
        if fetch_start < 0:
            raise Universal5mIntegrityError("Universal 5m lookback epoch öncesine taşıyor.")
        fetch_end = tracker.entry_time_ms + UNIVERSAL_5M_HORIZON_MINUTES * MINUTE_MS
        raw = provider(tracker.symbol, fetch_start, fetch_end, as_of)
        request_count += 1
        candles = _normalize_candles(raw or [])
        candles = {
            boundary: candle for boundary, candle in candles.items()
            if fetch_start < boundary <= fetch_end
        }
        previous_row = None
        running_state = None
        cumulative_flow: float | None = 0.0
        cumulative_flow_complete = True
        for analysis_time in schedule:
            row, running_state, cumulative_flow, cumulative_flow_complete = _build_row(
                tracker,
                analysis_time_ms=analysis_time,
                candles=candles,
                stage4_rows=stage4_by_lifecycle[tracker.lifecycle_id],
                previous_row=previous_row,
                previous_running_state=running_state,
                cumulative_flow=cumulative_flow,
                cumulative_flow_complete=cumulative_flow_complete,
            )
            rows.append(row)
            previous_row = row

    universal_ids = {row["lifecycleId"] for row in rows}
    metadata = {
        "trackerLifecycleIds": sorted(tracker_ids),
        "stage4LifecycleIds": sorted(stage4_ids),
        "universalLifecycleIds": sorted(universal_ids),
        "requestCount": request_count,
    }
    return rows, metadata


def build_universal_5m_summary(
    rows: Sequence[Mapping], *, universe_metadata: Mapping,
    stage4_feature_sha256: str,
) -> dict[str, object]:
    tracker_ids = set(universe_metadata.get("trackerLifecycleIds") or [])
    stage4_ids = set(universe_metadata.get("stage4LifecycleIds") or [])
    universal_ids = {str(row["lifecycleId"]) for row in rows}
    by_lifecycle: dict[str, list[Mapping]] = defaultdict(list)
    for row in rows:
        by_lifecycle[str(row["lifecycleId"])].append(row)
    complete_lifecycles = 0
    gap_lifecycles = 0
    for lifecycle_rows in by_lifecycle.values():
        lifecycle_rows = sorted(lifecycle_rows, key=lambda item: int(item["analysisTimeMs"]))
        zero_gap = (
            len(lifecycle_rows) == UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE
            and all(row.get("closed5mBar") is not None for row in lifecycle_rows)
            and lifecycle_rows[-1]["runningState"].get("runningStateHistoryComplete") is True
        )
        if zero_gap:
            complete_lifecycles += 1
        else:
            gap_lifecycles += 1
    observed_price = sum(1 for row in rows if row.get("closed5mBar") is not None)
    planned = len(tracker_ids) * UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE
    stage4_complete = sum(
        1 for row in rows
        if row["qualityByFamily"].get("stage4Context") == QUALITY_COMPLETE
    )
    stage4_stale = sum(
        1 for row in rows
        if "STAGE4_CONTEXT_STALE" in (row.get("qualityReasons") or [])
    )
    oi_counts = {
        state: sum(1 for row in rows if row["qualityByFamily"].get("oi") == state)
        for state in (QUALITY_COMPLETE, QUALITY_PARTIAL, QUALITY_UNAVAILABLE)
    }
    stage4_ages = [
        row["latestKnown15mContext"].get("sourceAgeMinutes") for row in rows
        if row["latestKnown15mContext"].get("sourceAgeMinutes") is not None
    ]
    oi_ages = [
        row["latestKnown15mContext"].get("oiAgeMinutes") for row in rows
        if row["latestKnown15mContext"].get("oiAgeMinutes") is not None
    ]
    missing_from_universal = sorted(tracker_ids - universal_ids)
    unexpected_in_universal = sorted(universal_ids - tracker_ids)
    summary = {
        "schemaVersion": UNIVERSAL_5M_SCHEMA_VERSION,
        "engineVersion": UNIVERSAL_5M_ENGINE_VERSION,
        "timestampContract": "analysisTimeMs=featureCutoffTimeMs=openTimeMs+300000; rawCloseTimeMs in {boundary-1,boundary}",
        "entryAlignmentContract": "entryTimeMs%300000==0; NO_ROUNDING",
        "horizonMinutes": UNIVERSAL_5M_HORIZON_MINUTES,
        "intervalMinutes": UNIVERSAL_5M_INTERVAL_MINUTES,
        "lookbackMinutes": UNIVERSAL_5M_LOOKBACK_MINUTES,
        "expectedRowsPerLifecycle": UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE,
        "trackerLifecycleCount": len(tracker_ids),
        "stage4LifecycleCount": len(stage4_ids),
        "universalLifecycleCount": len(universal_ids),
        "missingFromUniversal": missing_from_universal,
        "unexpectedInUniversal": unexpected_in_universal,
        "lifecycleUniverseHash": lifecycle_universe_hash(universal_ids),
        "plannedRowCount": planned,
        "persistedRowCount": len(rows),
        "observedPriceBarCount": observed_price,
        "missingPriceBarCount": planned - observed_price,
        "completeLifecycleCount": complete_lifecycles,
        "lifecycleWithGapCount": gap_lifecycles,
        "zeroGapLifecycleRate": (complete_lifecycles / len(tracker_ids) if tracker_ids else None),
        "stage4ContextCompleteRowCount": stage4_complete,
        "stage4ContextStaleRowCount": stage4_stale,
        "oiQualityCounts": oi_counts,
        "maxStage4ContextAgeMinutes": max(stage4_ages) if stage4_ages else None,
        "maxOiAgeMinutes": max(oi_ages) if oi_ages else None,
        "requestCount": int(universe_metadata.get("requestCount") or 0),
        "sourceStage4FeaturePathSha256": stage4_feature_sha256,
        "native5mOiDeltaContract": NO_NATIVE_5M_OI_SOURCE,
        "native5mRvolDeltaContract": NO_NATIVE_5M_RVOL_SOURCE,
        "runningGapSemantics": (
            "runningMfePct/runningMaePct remain OBSERVED-PATH extrema after any historical gap; "
            "runningStateHistoryComplete stays false for lifecycle remainder"
        ),
    }
    if tracker_ids != stage4_ids or missing_from_universal or unexpected_in_universal:
        raise Universal5mIntegrityError("Universal lifecycle universe equality bozuk.")
    if len(rows) != planned:
        raise Universal5mIntegrityError("Universal persistedRowCount plannedRowCount ile uyuşmuyor.")
    return summary


def run_universal_5m_artifacts(
    run_dir: str | Path, *, repository: PostEntryTrackerRepository,
    provider: Stage5mProvider, as_of_time_ms: int,
) -> dict[str, object]:
    root = Path(run_dir)
    feature_path = root / FEATURE_PATH_FILENAME
    raw_path = root / MARKET_STRUCTURE_RAW_FILENAME
    stage4_rows, _ = load_and_validate_stage4_inputs(feature_path, raw_path)
    rows, universe_metadata = build_universal_5m_rows(
        repository=repository,
        stage4_rows=stage4_rows,
        provider=provider,
        as_of_time_ms=as_of_time_ms,
    )
    path = root / UNIVERSAL_5M_PATH_RELATIVE
    store = Universal5mArtifactStore(path)
    store.append_many(rows)
    store.ensure_exists()
    durable_rows = store.payloads_in_file_order()
    if durable_rows != rows:
        raise Universal5mIntegrityError("Universal 5m durable rows generated rows ile byte-semantic eşit değil.")
    summary = build_universal_5m_summary(
        durable_rows,
        universe_metadata=universe_metadata,
        stage4_feature_sha256=logical_artifact_sha256(feature_path),
    )
    summary["universal5mPathSha256"] = logical_artifact_sha256(path)
    write_json_atomic(root / UNIVERSAL_5M_SUMMARY_RELATIVE, summary)
    return summary


def load_and_validate_universal_5m_outputs(run_dir: str | Path) -> tuple[list[dict], dict]:
    """Load the existing canonical Universal5m artifact without refetching market data."""
    root = Path(run_dir)
    path = root / UNIVERSAL_5M_PATH_RELATIVE
    if not artifact_exists(path):
        raise Universal5mIntegrityError("Canonical Universal 5m artifact bulunamadı.")
    store = Universal5mArtifactStore(path)
    rows = store.payloads_in_file_order()
    summary_path = root / UNIVERSAL_5M_SUMMARY_RELATIVE
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Universal5mIntegrityError(f"Universal 5m summary okunamadı: {error}") from error
    if not isinstance(summary, dict):
        raise Universal5mIntegrityError("Universal 5m summary dict olmalıdır.")
    if summary.get("schemaVersion") != UNIVERSAL_5M_SCHEMA_VERSION or summary.get("engineVersion") != UNIVERSAL_5M_ENGINE_VERSION:
        raise Universal5mIntegrityError("Universal 5m summary version contract bozuk.")
    if summary.get("persistedRowCount") != len(rows):
        raise Universal5mIntegrityError("Universal 5m summary row count durable rows ile uyuşmuyor.")
    lifecycle_ids = {str(row["lifecycleId"]) for row in rows}
    if summary.get("universalLifecycleCount") != len(lifecycle_ids):
        raise Universal5mIntegrityError("Universal 5m summary lifecycle count uyuşmuyor.")
    expected_sha = logical_artifact_sha256(path)
    if summary.get("universal5mPathSha256") != expected_sha:
        raise Universal5mIntegrityError("Universal 5m summary source SHA binding uyuşmuyor.")
    return rows, summary
