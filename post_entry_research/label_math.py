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

# --- PHASE 3 canonical research-outcome primitives ---
QUALITY_COMPLETE = "COMPLETE"
QUALITY_PARTIAL = "PARTIAL"
QUALITY_UNAVAILABLE = "UNAVAILABLE"


def endpoint_return_on_schedule(
    *, reference_price: float, bars_by_boundary: Mapping[int, Mapping | None],
    horizon_end_ms: int,
) -> dict[str, object]:
    """Exact endpoint return when the horizon-end close is observed.

    Intermediate gaps do not invalidate this endpoint-only metric.
    """
    reference = _finite_positive(reference_price, "reference_price")
    bar = bars_by_boundary.get(horizon_end_ms)
    if not isinstance(bar, Mapping):
        return {"quality": QUALITY_PARTIAL, "closeReturnPct": None}
    close = bar.get("close")
    try:
        value = close_returns(reference, close)["longCloseReturnPct"]
    except (TypeError, ValueError):
        return {"quality": QUALITY_PARTIAL, "closeReturnPct": None}
    return {"quality": QUALITY_COMPLETE, "closeReturnPct": value}


def excursion_on_schedule(
    *, reference_price: float, bars_by_boundary: Mapping[int, Mapping | None],
    expected_boundaries_ms: Sequence[int],
) -> dict[str, object]:
    """Exact LONG MFE/MAE only when every required high/low is observed."""
    usable: list[Mapping] = []
    for boundary in expected_boundaries_ms:
        bar = bars_by_boundary.get(boundary)
        if not isinstance(bar, Mapping):
            return {"quality": QUALITY_PARTIAL, "mfePct": None, "maePct": None}
        try:
            high = _finite_positive(bar.get("high"), f"bar[{boundary}].high")
            low = _finite_positive(bar.get("low"), f"bar[{boundary}].low")
        except (TypeError, ValueError):
            return {"quality": QUALITY_PARTIAL, "mfePct": None, "maePct": None}
        if high < low:
            raise ValueError("outcome bar high >= low olmalıdır.")
        usable.append({"high": high, "low": low})
    result = future_excursion(reference_price, usable)
    return {
        "quality": QUALITY_COMPLETE,
        "mfePct": result["longMfePct"],
        "maePct": result["longMaePct"],
    }


def first_threshold_touch_on_schedule(
    *, reference_price: float, bars_by_boundary: Mapping[int, Mapping | None],
    expected_boundaries_ms: Sequence[int], threshold_pct: float, metric: str,
    entry_time_ms: int,
) -> dict[str, object]:
    """Return first proving closed-bar boundary with prefix-completeness semantics.

    A gap after an already-proven touch cannot invalidate the exact first-touch
    time. A gap before the first observed touch makes the first-touch time
    unknowable. A no-touch conclusion is exact only with full horizon coverage.
    """
    reference = _finite_positive(reference_price, "reference_price")
    if isinstance(threshold_pct, bool) or not isinstance(threshold_pct, (int, float)):
        raise TypeError("threshold_pct numeric olmalıdır.")
    threshold = float(threshold_pct)
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold_pct finite ve > 0 olmalıdır.")
    if metric not in {"MFE", "MAE"}:
        raise ValueError("metric MFE/MAE olmalıdır.")
    if isinstance(entry_time_ms, bool) or not isinstance(entry_time_ms, int) or entry_time_ms < 0:
        raise TypeError("entry_time_ms non-negative int olmalıdır.")
    target = reference * (1.0 + threshold / 100.0) if metric == "MFE" else reference * (1.0 - threshold / 100.0)
    field = "high" if metric == "MFE" else "low"
    prefix_complete = True
    for boundary in expected_boundaries_ms:
        bar = bars_by_boundary.get(boundary)
        if not isinstance(bar, Mapping):
            prefix_complete = False
            continue
        try:
            price = _finite_positive(bar.get(field), f"bar[{boundary}].{field}")
        except (TypeError, ValueError):
            prefix_complete = False
            continue
        hit = price >= target if metric == "MFE" else price <= target
        if hit:
            if not prefix_complete:
                return {
                    "quality": QUALITY_PARTIAL, "hit": None,
                    "firstTouchTimeMs": None, "minutesToFirstTouch": None,
                }
            delta = boundary - entry_time_ms
            if delta <= 0 or delta % 60_000:
                raise ValueError("threshold touch boundary entry sonrasında minute-aligned olmalıdır.")
            return {
                "quality": QUALITY_COMPLETE, "hit": True,
                "firstTouchTimeMs": boundary,
                "minutesToFirstTouch": delta // 60_000,
            }
    if prefix_complete:
        return {
            "quality": QUALITY_COMPLETE, "hit": False,
            "firstTouchTimeMs": None, "minutesToFirstTouch": None,
        }
    return {
        "quality": QUALITY_PARTIAL, "hit": None,
        "firstTouchTimeMs": None, "minutesToFirstTouch": None,
    }


def barrier_first_touch_on_schedule(
    *, reference_price: float, bars_by_boundary: Mapping[int, Mapping | None],
    expected_boundaries_ms: Sequence[int], entry_time_ms: int,
    tp_pct: float, sl_pct: float, tp_label: str, sl_label: str,
) -> dict[str, object]:
    """Raw LONG TP/SL ordering without any intrabar ordering assumption."""
    reference = _finite_positive(reference_price, "reference_price")
    for name, value in (("tp_pct", tp_pct), ("sl_pct", sl_pct)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} numeric olmalıdır.")
        if not math.isfinite(float(value)) or float(value) <= 0:
            raise ValueError(f"{name} finite ve > 0 olmalıdır.")
    if not isinstance(tp_label, str) or not tp_label or not isinstance(sl_label, str) or not sl_label:
        raise ValueError("barrier labels non-empty str olmalıdır.")
    tp_price = reference * (1.0 + float(tp_pct) / 100.0)
    sl_price = reference * (1.0 - float(sl_pct) / 100.0)

    first_tp = None
    first_sl = None
    tp_prefix_complete = True
    sl_prefix_complete = True
    ordering_prefix_complete = True
    ordering_quality = None
    first_ordering_bar = None
    label = None

    for boundary in expected_boundaries_ms:
        bar = bars_by_boundary.get(boundary)
        high = low = None
        if isinstance(bar, Mapping):
            try:
                high = _finite_positive(bar.get("high"), f"bar[{boundary}].high")
            except (TypeError, ValueError):
                tp_prefix_complete = False
                ordering_prefix_complete = False
            try:
                low = _finite_positive(bar.get("low"), f"bar[{boundary}].low")
            except (TypeError, ValueError):
                sl_prefix_complete = False
                ordering_prefix_complete = False
            if high is not None and low is not None and high < low:
                raise ValueError("outcome bar high >= low olmalıdır.")
        else:
            tp_prefix_complete = sl_prefix_complete = ordering_prefix_complete = False

        tp_hit = high is not None and high >= tp_price
        sl_hit = low is not None and low <= sl_price

        if first_tp is None and tp_hit and tp_prefix_complete:
            first_tp = boundary
        if first_sl is None and sl_hit and sl_prefix_complete:
            first_sl = boundary

        if label is None and ordering_quality is None and (tp_hit or sl_hit):
            if not ordering_prefix_complete or high is None or low is None:
                ordering_quality = QUALITY_PARTIAL
            else:
                ordering_quality = QUALITY_COMPLETE
                first_ordering_bar = boundary
                if tp_hit and sl_hit:
                    label = "AMBIGUOUS_SAME_BAR"
                elif tp_hit:
                    label = tp_label
                else:
                    label = sl_label

    if ordering_quality is None:
        if ordering_prefix_complete:
            ordering_quality = QUALITY_COMPLETE
            label = "NEITHER_WITHIN_HORIZON"
        else:
            ordering_quality = QUALITY_PARTIAL
            label = None

    return {
        "quality": ordering_quality,
        "tpPrice": tp_price, "slPrice": sl_price,
        "label": label,
        "firstTpTouchTimeMs": first_tp,
        "firstSlTouchTimeMs": first_sl,
        "firstTouchBarOpenTimeMs": None,  # adapter fills resolution-specific open boundary
        "firstTouchBarCloseBoundaryMs": first_ordering_bar,
    }
