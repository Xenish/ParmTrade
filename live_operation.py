"""Shadow-only live scanner visibility for manual T0 review.

Nothing in this module participates in candidate selection, lifecycle state, or
automatic execution.  It only projects frozen research fields into a compact
operational view after the canonical scanner decision has completed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from genesis import classify_genesis
from structural_recovery import reconstruct_fresh_structural_recovery


LIVE_OPERATION_VERSION = "live-operation-visibility-v1.0.0"
MOVEMENT_MODEL_ID = "MOVEMENT_CAPABILITY_V0"
MOVEMENT_MODEL_VERSION = "1.0.0"
MOVEMENT_FEATURES = (
    "priceChange1hPct",
    "atrPct1h",
    "relativeVolume15m",
)
MOVEMENT_SCALER_MEAN = (
    3.476655905169657,
    2.413974145596849,
    3.533104292028918,
)
MOVEMENT_SCALER_SCALE = (
    1.8541490367444242,
    1.1905805965901421,
    6.10660245080915,
)
MOVEMENT_COEFFICIENTS = (
    0.13512035917207693,
    0.6591491257090873,
    0.7002504191318296,
)
MOVEMENT_INTERCEPT = 1.1532449182962565
MOVEMENT_DECISION_CUTOFF = 0.6644250792207538
FIFTEEN_MINUTES_MS = 15 * 60_000
RVOL_LOOKBACK = 20


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _change_pct(latest: float | None, earlier: float | None) -> float | None:
    if latest is None or earlier in (None, 0):
        return None
    return (latest - earlier) / earlier * 100.0


def movement_capability(item: Mapping[str, Any]) -> dict[str, Any]:
    values = [_finite(item.get(field)) for field in MOVEMENT_FEATURES]
    missing = [
        field for field, value in zip(MOVEMENT_FEATURES, values)
        if value is None
    ]
    if missing:
        return {
            "movementModelId": MOVEMENT_MODEL_ID,
            "movementModelVersion": MOVEMENT_MODEL_VERSION,
            "movementCapabilityStatus": "INPUT_UNAVAILABLE",
            "movementCapabilityPass": None,
            "movementScore": None,
            "movementDecisionCutoff": MOVEMENT_DECISION_CUTOFF,
            "movementMissingFeatures": missing,
        }
    linear = MOVEMENT_INTERCEPT + sum(
        coefficient * ((value - center) / scale)
        for value, center, scale, coefficient in zip(
            values,
            MOVEMENT_SCALER_MEAN,
            MOVEMENT_SCALER_SCALE,
            MOVEMENT_COEFFICIENTS,
        )
    )
    if linear >= 0:
        score = 1.0 / (1.0 + math.exp(-linear))
    else:
        exponential = math.exp(linear)
        score = exponential / (1.0 + exponential)
    return {
        "movementModelId": MOVEMENT_MODEL_ID,
        "movementModelVersion": MOVEMENT_MODEL_VERSION,
        "movementCapabilityStatus": "PASS" if score >= MOVEMENT_DECISION_CUTOFF else "FAIL",
        "movementCapabilityPass": score >= MOVEMENT_DECISION_CUTOFF,
        "movementScore": score,
        "movementDecisionCutoff": MOVEMENT_DECISION_CUTOFF,
        "movementMissingFeatures": [],
    }


def current_rvol(candles15m: Sequence[Any]) -> float | None:
    """Return the canonical latest-candle RVOL without raising."""

    try:
        rows = sorted(candles15m, key=lambda row: int(row[0]))
        if len(rows) < RVOL_LOOKBACK + 1:
            return None
        latest = _finite(rows[-1][7])
        baseline = [_finite(row[7]) for row in rows[-(RVOL_LOOKBACK + 1):-1]]
        if latest is None or any(value is None for value in baseline):
            return None
        average = sum(baseline) / RVOL_LOOKBACK
        return None if average <= 0 else latest / average
    except (IndexError, TypeError, ValueError):
        return None


def _point_metrics(
    candles15m: Sequence[Any], oi_records: Sequence[Mapping[str, Any]], point: int,
) -> dict[str, float | None]:
    candle_by_open = {
        int(row[0]): row
        for row in candles15m
        if isinstance(row, Sequence) and not isinstance(row, (str, bytes)) and len(row) > 10
    }

    def candle(offset: int):
        return candle_by_open.get(point - (offset + 1) * FIFTEEN_MINUTES_MS)

    def close(offset: int) -> float | None:
        row = candle(offset)
        return _finite(row[4]) if row is not None else None

    def low(offset: int) -> float | None:
        row = candle(offset)
        return _finite(row[3]) if row is not None else None

    def rvol(offset: int) -> float | None:
        latest = candle(offset)
        prior = [candle(index) for index in range(offset + 1, offset + RVOL_LOOKBACK + 1)]
        if latest is None or any(row is None for row in prior):
            return None
        latest_volume = _finite(latest[7])
        prior_volumes = [_finite(row[7]) for row in prior]
        if latest_volume is None or any(value is None for value in prior_volumes):
            return None
        average = sum(prior_volumes) / RVOL_LOOKBACK
        return None if average <= 0 else latest_volume / average

    def taker_share_1h(offset: int) -> float | None:
        rows = [candle(index) for index in range(offset, offset + 4)]
        if any(row is None for row in rows):
            return None
        quote = [_finite(row[7]) for row in rows]
        buy = [_finite(row[10]) for row in rows]
        if any(value is None for value in quote + buy):
            return None
        total = sum(quote)
        return None if total <= 0 else sum(buy) / total * 100.0

    oi_by_time = {
        int(row["timestamp"]): _finite(row.get("sumOpenInterest"))
        for row in oi_records
        if isinstance(row, Mapping) and row.get("timestamp") is not None
    }

    def oi_change(offset: int) -> float | None:
        time_ms = point - offset * FIFTEEN_MINUTES_MS
        return _change_pct(
            oi_by_time.get(time_ms),
            oi_by_time.get(time_ms - 4 * FIFTEEN_MINUTES_MS),
        )

    closes = [close(offset) for offset in range(5)]
    recent_lows = [low(offset) for offset in range(3)]
    recovery = None
    if close(0) is not None and all(value is not None and value > 0 for value in recent_lows):
        recovery = _change_pct(close(0), min(recent_lows))
    recent_30 = _change_pct(closes[0], closes[2])
    prior_30 = _change_pct(closes[2], closes[4])
    return {
        "candidateReturn1h": _change_pct(closes[0], closes[4]),
        "rvolDelta30m": (
            rvol(0) - rvol(2)
            if rvol(0) is not None and rvol(2) is not None else None
        ),
        "oiDelta30m": (
            oi_change(0) - oi_change(2)
            if oi_change(0) is not None and oi_change(2) is not None else None
        ),
        "takerBuyShareDelta30m": (
            taker_share_1h(0) - taker_share_1h(2)
            if taker_share_1h(0) is not None and taker_share_1h(2) is not None else None
        ),
        "recent30Return": recent_30,
        "prior30Return": prior_30,
        "nonOverlapping30mAccelerationPctPoints": (
            recent_30 - prior_30
            if recent_30 is not None and prior_30 is not None else None
        ),
        "recoveryFromRecentLowPct": recovery,
    }


def _fresh(item: Mapping[str, Any], candles15m: Sequence[Any]) -> dict[str, Any]:
    causal_candles = [
        {
            "openTime": int(row[0]),
            "closeTime": int(row[6]),
            "low": _finite(row[3]),
            "close": _finite(row[4]),
        }
        for row in sorted(candles15m, key=lambda value: int(value[0]))
    ]
    return reconstruct_fresh_structural_recovery(
        causal_candles,
        signal_price=item.get("signalPrice"),
        atr14_1h=item.get("atr14_1h"),
        signal_time_ms=item.get("signalTimeMs") or item.get("analysisTimeMs"),
    )


def _structure_context(
    genesis: Mapping[str, Any],
    target_aware: Mapping[str, Any] | None,
    downside_target_aware: Mapping[str, Any] | None,
) -> dict[str, Any]:
    upper_target = (
        target_aware.get("targets", {}).get("3pct")
        if isinstance(target_aware, Mapping) else None
    )
    upper_burden = (
        upper_target.get("rawObstructionCount")
        if isinstance(upper_target, Mapping) else None
    )
    downside_target = (
        downside_target_aware.get("targets", {}).get("minus3pct")
        if isinstance(downside_target_aware, Mapping) else None
    )
    support = downside_target.get("support") if isinstance(downside_target, Mapping) else None
    support_count = support.get("totalCount") if isinstance(support, Mapping) else None
    levels = support.get("levels") if isinstance(support, Mapping) else None
    directional_support = (
        any(level.get("directionalState") == "SUPPORT" for level in levels)
        if isinstance(levels, list) else None
    )
    impulse = genesis.get("impulseClass")
    capable = None
    if isinstance(support_count, int) and directional_support is not None and impulse is not None:
        capable = support_count >= 2 and impulse == "NORMAL" and directional_support
    return {
        "upperBurdenTP3": upper_burden,
        "downFloorCapable": capable,
        "downFloorSupportCountTP3": support_count,
        "downFloorDirectionalSupportPresent": directional_support,
    }


def _tail_context(item: Mapping[str, Any]) -> dict[str, Any]:
    percentile = _finite(item.get("tailRiskPercentile"))
    state = item.get("tailState") or item.get("tailRiskState")
    if state is None and percentile is not None:
        state = "HIGH" if percentile >= 0.83 else "NORMAL"
    return {
        "tailState": str(state) if state is not None else "UNAVAILABLE",
        "tailRiskPercentile": percentile,
        "tailDataQuality": "AVAILABLE" if state is not None or percentile is not None else "UNAVAILABLE",
    }


def build_live_operation_context(
    item: Mapping[str, Any],
    *,
    candles15m: Sequence[Any],
    oi_records: Sequence[Mapping[str, Any]],
    market_median_rvol15m: float | None,
    target_aware: Mapping[str, Any] | None,
    downside_target_aware: Mapping[str, Any] | None,
) -> dict[str, Any]:
    movement = movement_capability(item)
    point = int(item.get("signalTimeMs") or item.get("analysisTimeMs"))
    genesis_features = _point_metrics(candles15m, oi_records, point)
    genesis_features["marketMedianRvol15m"] = _finite(market_median_rvol15m)
    genesis = classify_genesis(genesis_features)
    fresh = _fresh(item, candles15m)
    structure = _structure_context(genesis, target_aware, downside_target_aware)
    tail = _tail_context(item)
    is_high = (
        genesis.get("genesisState") == "HIGH_OVEREXTENDED"
        if genesis.get("genesisState") is not None else None
    )
    movement_pass = movement["movementCapabilityPass"]
    strict_pass = movement_pass is True and is_high is False
    strict_status = (
        "REJECT_STRICT" if movement_pass is False else
        "UNKNOWN" if movement_pass is None or is_high is None else
        "PASS" if strict_pass else
        "REJECT_STRICT"
    )
    positives = []
    warnings = []
    if fresh.get("freshGeometry") is True:
        positives.append("FRESH")
    elif fresh.get("freshGeometry") is False:
        warnings.append("NOT_FRESH")
    if structure["downFloorCapable"] is True:
        positives.append("DOWN_FLOOR")
    elif structure["downFloorCapable"] is False:
        warnings.append("NO_DOWN_FLOOR")
    if isinstance(structure["upperBurdenTP3"], int):
        if structure["upperBurdenTP3"] <= 2:
            positives.append("LOW_UPPER_BURDEN")
        elif structure["upperBurdenTP3"] >= 4:
            warnings.append("HIGH_UPPER_BURDEN")
    if is_high is True:
        warnings.append("HIGH_OVEREXTENDED")
    if tail["tailState"] == "HIGH":
        warnings.append("TAIL_HIGH")
    elif tail["tailDataQuality"] == "UNAVAILABLE":
        warnings.append("TAIL_UNAVAILABLE")
    return {
        "version": LIVE_OPERATION_VERSION,
        **movement,
        **genesis,
        "isHighOverextended": is_high,
        "fresh": fresh.get("freshGeometry"),
        "freshDataQuality": fresh.get("freshRecoveryDataQuality"),
        **structure,
        **tail,
        "strictT0Candidate": strict_pass,
        "strictT0Status": strict_status,
        "positiveContext": positives,
        "warnings": warnings,
        "decisionImpact": "DISPLAY_ONLY",
    }
