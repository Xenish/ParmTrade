"""Pure Stage-6 future-outcome math. No filesystem/network/global scanner state."""
from __future__ import annotations

import math
from typing import Iterable, Mapping, Sequence


def _finite_positive(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır; bool kabul edilmez.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{name} finite ve > 0 olmalıdır.")
    return numeric


def future_excursion(reference_price: float, future_bars: Sequence[Mapping]) -> dict[str, float]:
    """Return LONG/SHORT MFE/MAE for future bars only; no intrabar ordering claim."""
    reference = _finite_positive(reference_price, "reference_price")
    if not future_bars:
        return {
            "longMfePct": 0.0, "longMaePct": 0.0,
            "shortMfePct": 0.0, "shortMaePct": 0.0,
        }
    highs: list[float] = []
    lows: list[float] = []
    for index, bar in enumerate(future_bars):
        if not isinstance(bar, Mapping):
            raise TypeError(f"future_bars[{index}] mapping olmalıdır.")
        high = _finite_positive(bar.get("high"), f"future_bars[{index}].high")
        low = _finite_positive(bar.get("low"), f"future_bars[{index}].low")
        if high < low:
            raise ValueError("future bar high >= low olmalıdır.")
        highs.append(high); lows.append(low)
    max_high = max(highs); min_low = min(lows)
    long_mfe = max(0.0, (max_high / reference - 1.0) * 100.0)
    long_mae = min(0.0, (min_low / reference - 1.0) * 100.0)
    short_mfe = max(0.0, (reference - min_low) / reference * 100.0)
    short_mae = min(0.0, (reference - max_high) / reference * 100.0)
    return {
        "longMfePct": long_mfe,
        "longMaePct": long_mae,
        "shortMfePct": short_mfe,
        "shortMaePct": short_mae,
    }


def close_returns(reference_price: float, future_price: float) -> dict[str, float]:
    reference = _finite_positive(reference_price, "reference_price")
    future = _finite_positive(future_price, "future_price")
    long_ret = (future / reference - 1.0) * 100.0
    return {"longCloseReturnPct": long_ret, "shortCloseReturnPct": -long_ret}


def first_threshold_hit(
    *, reference_price: float, future_rows: Iterable[Mapping], threshold_pct: float,
    side: str, current_analysis_time_ms: int,
) -> dict[str, object]:
    reference = _finite_positive(reference_price, "reference_price")
    if isinstance(threshold_pct, bool) or not isinstance(threshold_pct, (int, float)) or float(threshold_pct) <= 0:
        raise ValueError("threshold_pct > 0 numeric olmalıdır.")
    if side not in {"LONG", "SHORT"}:
        raise ValueError("side LONG/SHORT olmalıdır.")
    threshold = float(threshold_pct)
    target = reference * (1.0 + threshold / 100.0) if side == "LONG" else reference * (1.0 - threshold / 100.0)
    ordered = sorted(future_rows, key=lambda row: row["analysisTimeMs"])
    for row in ordered:
        analysis = row.get("analysisTimeMs")
        if isinstance(analysis, bool) or not isinstance(analysis, int) or analysis <= current_analysis_time_ms:
            raise ValueError("threshold future row analysisTime current'tan büyük olmalıdır.")
        bar = row.get("latestClosed15mBar")
        if not isinstance(bar, Mapping):
            raise ValueError("threshold future row latestClosed15mBar gerektirir.")
        price = _finite_positive(bar.get("high" if side == "LONG" else "low"), "threshold price")
        hit = price >= target if side == "LONG" else price <= target
        if hit:
            delta = analysis - current_analysis_time_ms
            if delta % 60_000 != 0:
                raise ValueError("threshold observation minute aligned olmalıdır.")
            return {
                "hit": True,
                "firstHitObservedAtMs": analysis,
                "minutesToFirstHitObservation": delta // 60_000,
            }
    return {"hit": False, "firstHitObservedAtMs": None, "minutesToFirstHitObservation": None}
