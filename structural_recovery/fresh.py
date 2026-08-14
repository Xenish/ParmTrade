"""FRESH_SR_V1 causal reconstruction from pre-entry 15-minute candles.

The historical implementation was unavailable.  This module freezes the
deterministic behavior reconstructed from the outcome-free Block A golden
artifact.  Only completed candles strictly before signal decision time,
signal price, and signal-time ATR are accepted as inputs.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


FRESH_RECOVERY_VERSION = "FRESH_SR_V1"

FRESH_RECOVERY_OUTPUT_FIELDS = (
    "freshRecoveryVersion",
    "searchFresh_pattern",
    "searchFresh_idx",
    "searchFresh_age",
    "searchFresh_low",
    "searchFresh_priorlow",
    "searchFresh_recoveryPct",
    "searchFresh_depthAtr",
    "searchFresh_recoveryFraction",
    "searchFresh_prePeak",
    "searchPivot_pattern",
    "searchPivot_idx",
    "searchPivot_age",
    "searchPivot_low",
    "searchPivot_depthAtr",
    "freshGeometry",
    "freshRecoveryDataQuality",
    "freshRecoveryMissingReason",
)

_CANDLE_INTERVAL_MS = 15 * 60 * 1000
_PRIOR_WINDOW_BARS = 5


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _empty_result(*, quality: str, reason: str) -> dict[str, Any]:
    return {
        "freshRecoveryVersion": FRESH_RECOVERY_VERSION,
        "searchFresh_pattern": False,
        "searchFresh_idx": None,
        "searchFresh_age": None,
        "searchFresh_low": None,
        "searchFresh_priorlow": None,
        "searchFresh_recoveryPct": None,
        "searchFresh_depthAtr": None,
        "searchFresh_recoveryFraction": None,
        "searchFresh_prePeak": None,
        "searchPivot_pattern": False,
        "searchPivot_idx": None,
        "searchPivot_age": None,
        "searchPivot_low": None,
        "searchPivot_depthAtr": None,
        "freshGeometry": None,
        "freshRecoveryDataQuality": quality,
        "freshRecoveryMissingReason": reason,
    }


def _validated_candles(
    candles: Sequence[Mapping[str, Any]],
    *,
    signal_time_ms: int,
) -> tuple[list[dict[str, float]], str | None]:
    if not isinstance(candles, Sequence) or isinstance(candles, (str, bytes)):
        return [], "CANDLES_NOT_A_SEQUENCE"
    if len(candles) < _PRIOR_WINDOW_BARS + 2:
        return [], "INSUFFICIENT_CANDLE_HISTORY"

    normalized: list[dict[str, float]] = []
    for index, candle in enumerate(candles):
        if not isinstance(candle, Mapping):
            return [], f"INVALID_CANDLE_ROW:{index}"
        values = {
            field: _finite_number(candle.get(field))
            for field in ("openTime", "closeTime", "low", "close")
        }
        missing = next((field for field, value in values.items() if value is None), None)
        if missing is not None:
            return [], f"INVALID_CANDLE_FIELD:{index}:{missing}"
        if values["low"] <= 0.0 or values["close"] <= 0.0:
            return [], f"NON_POSITIVE_CANDLE_PRICE:{index}"
        open_time = int(values["openTime"])
        close_time = int(values["closeTime"])
        if close_time - open_time + 1 != _CANDLE_INTERVAL_MS:
            return [], f"NON_15M_CANDLE:{index}"
        if close_time >= signal_time_ms:
            return [], f"NON_CAUSAL_CANDLE:{index}"
        if normalized and open_time != int(normalized[-1]["closeTime"]) + 1:
            return [], f"CANDLE_GAP_OR_REORDER:{index}"
        normalized.append(
            {
                "openTime": float(open_time),
                "closeTime": float(close_time),
                "low": values["low"],
                "close": values["close"],
            }
        )
    return normalized, None


def _age_minutes(*, signal_time_ms: int, close_time_ms: float) -> float:
    # Binance candle close times are inclusive, hence the +1 boundary.
    return (signal_time_ms - (int(close_time_ms) + 1)) / 60_000.0


def _latest_fresh_index(lows: Sequence[float]) -> int | None:
    candidates = [
        index
        for index in range(_PRIOR_WINDOW_BARS, len(lows) - 1)
        if lows[index] < min(lows[index - _PRIOR_WINDOW_BARS : index])
        and lows[index] <= lows[index + 1]
        # The fresh low must survive through T0.  Equal later lows preserve
        # the candidate; only a strictly lower later low invalidates it.
        and lows[index] <= min(lows[index + 1 :])
    ]
    return candidates[-1] if candidates else None


def _latest_local_pivot_index(lows: Sequence[float]) -> int | None:
    """Return the optional one-bar local-pivot diagnostic.

    This diagnostic is deliberately independent of the frozen searchFresh
    selector.  It is retained for historical comparison and never affects
    freshGeometry or data quality.
    """

    candidates = [
        index
        for index in range(_PRIOR_WINDOW_BARS, len(lows) - 1)
        if lows[index] < lows[index - 1] and lows[index] <= lows[index + 1]
    ]
    return candidates[-1] if candidates else None


def reconstruct_fresh_structural_recovery(
    candles15m: Sequence[Mapping[str, Any]],
    *,
    signal_price: Any,
    atr14_1h: Any,
    signal_time_ms: Any,
) -> dict[str, Any]:
    """Reconstruct one FRESH_SR_V1 observation from causal inputs only."""

    signal_price_value = _finite_number(signal_price)
    if signal_price_value is None or signal_price_value <= 0.0:
        return _empty_result(quality="UNAVAILABLE", reason="INVALID_SIGNAL_PRICE")

    atr_value = _finite_number(atr14_1h)
    if atr_value is None or atr_value <= 0.0:
        return _empty_result(quality="UNAVAILABLE", reason="INVALID_ATR14_1H")

    signal_time_value = _finite_number(signal_time_ms)
    if signal_time_value is None or signal_time_value <= 0.0:
        return _empty_result(quality="UNAVAILABLE", reason="INVALID_SIGNAL_TIME")
    signal_time = int(signal_time_value)

    candles, candle_error = _validated_candles(
        candles15m,
        signal_time_ms=signal_time,
    )
    if candle_error is not None:
        return _empty_result(quality="UNAVAILABLE", reason=candle_error)

    lows = [candle["low"] for candle in candles]
    closes = [candle["close"] for candle in candles]
    fresh_index = _latest_fresh_index(lows)
    pivot_index = _latest_local_pivot_index(lows)

    result = _empty_result(
        quality="UNAVAILABLE",
        reason="SEARCH_FRESH_PIVOT_NOT_FOUND",
    )

    if pivot_index is not None:
        pivot_pre_peak = max(
            closes[pivot_index - _PRIOR_WINDOW_BARS : pivot_index]
        )
        result.update(
            {
                "searchPivot_pattern": True,
                "searchPivot_idx": pivot_index,
                "searchPivot_age": _age_minutes(
                    signal_time_ms=signal_time,
                    close_time_ms=candles[pivot_index]["closeTime"],
                ),
                "searchPivot_low": lows[pivot_index],
                "searchPivot_depthAtr": (
                    pivot_pre_peak - lows[pivot_index]
                ) / atr_value,
            }
        )

    if fresh_index is None:
        return result

    prior_lows = lows[fresh_index - _PRIOR_WINDOW_BARS : fresh_index]
    prior_closes = closes[fresh_index - _PRIOR_WINDOW_BARS : fresh_index]
    fresh_low = lows[fresh_index]
    prior_low = min(prior_lows)
    pre_peak = max(prior_closes)
    recovery_depth = pre_peak - fresh_low
    if recovery_depth <= 0.0:
        result["freshRecoveryMissingReason"] = "NON_POSITIVE_PIVOT_DEPTH"
        return result

    age = _age_minutes(
        signal_time_ms=signal_time,
        close_time_ms=candles[fresh_index]["closeTime"],
    )
    recovery_pct = (signal_price_value / fresh_low - 1.0) * 100.0
    result.update(
        {
            "searchFresh_pattern": True,
            "searchFresh_idx": fresh_index,
            "searchFresh_age": age,
            "searchFresh_low": fresh_low,
            "searchFresh_priorlow": prior_low,
            "searchFresh_recoveryPct": recovery_pct,
            "searchFresh_depthAtr": recovery_depth / atr_value,
            "searchFresh_recoveryFraction": (
                signal_price_value - fresh_low
            ) / recovery_depth,
            "searchFresh_prePeak": pre_peak,
            "freshGeometry": age <= 120.0 and recovery_pct <= 6.0,
            "freshRecoveryDataQuality": "COMPLETE",
            "freshRecoveryMissingReason": None,
        }
    )
    return result
