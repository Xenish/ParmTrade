"""Causal LONG running excursion state for Stage-5 post-entry research."""
from __future__ import annotations

import math
from typing import Mapping

PEAK_SOURCE_ENTRY = "ENTRY_ANCHOR"
PEAK_SOURCE_CANDLE = "CANDLE"
_EPS = 1e-9


def _finite_number(value, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} finite olmalıdır.")
    if positive and number <= 0:
        raise ValueError(f"{name} > 0 olmalıdır.")
    return number


def _non_negative_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError(f"{name} non-negative int olmalıdır.")
    return value


def _elapsed_units(analysis_time_ms: int, observed_at_ms: int, interval_minutes: int) -> tuple[int, int]:
    elapsed_ms = analysis_time_ms - observed_at_ms
    if elapsed_ms < 0 or elapsed_ms % 60_000 != 0:
        raise ValueError("running extreme observedAt zaman contract'ı bozuk.")
    minutes = elapsed_ms // 60_000
    interval_ms = interval_minutes * 60_000
    if elapsed_ms % interval_ms != 0:
        raise ValueError("running extreme elapsed time schedule interval ile hizalı değil.")
    return elapsed_ms // interval_ms, minutes


def initialize_running_state(*, entry_time_ms: int, entry_price: float) -> dict[str, object]:
    _non_negative_int(entry_time_ms, "entry_time_ms")
    price = _finite_number(entry_price, "entry_price", positive=True)
    return {
        "runningStateHistoryComplete": True,
        "runningMfePct": 0.0,
        "runningMaePct": 0.0,
        "runningPeakPrice": price,
        "runningPeakSource": PEAK_SOURCE_ENTRY,
        "runningPeakObservedAtMs": entry_time_ms,
        "runningPeakCandleOpenTimeMs": None,
        "runningPeakCandleCloseTimeMs": None,
        "runningTroughPrice": price,
        "runningTroughSource": PEAK_SOURCE_ENTRY,
        "runningTroughObservedAtMs": entry_time_ms,
        "runningTroughCandleOpenTimeMs": None,
        "runningTroughCandleCloseTimeMs": None,
        "barsSinceRunningPeak": 0,
        "minutesSinceRunningPeak": 0,
        "barsSinceRunningTrough": 0,
        "minutesSinceRunningTrough": 0,
        "givebackFromPeakPctPoints": 0.0,
        "givebackRatio": None,
        "givebackRelativePct": None,
        "peakRetentionRatio": None,
        "newRunningHighThisBar": False,
        "newRunningLowThisBar": False,
    }


def advance_running_state(
    previous: Mapping,
    *,
    entry_time_ms: int,
    entry_price: float,
    analysis_time_ms: int,
    analysis_price: float,
    latest_closed_15m_bar: Mapping,
    interval_minutes: int,
) -> tuple[dict[str, object], float, str]:
    """Advance using only the current newly-closed post-entry bar.

    Returns (state, current_return_pct, quality). Missing high/low preserves the
    previously observed extremes but marks running-state quality PARTIAL.
    """
    if not isinstance(previous, Mapping):
        raise TypeError("previous running state mapping olmalıdır.")
    _non_negative_int(entry_time_ms, "entry_time_ms")
    _non_negative_int(analysis_time_ms, "analysis_time_ms")
    if analysis_time_ms <= entry_time_ms:
        raise ValueError("advance_running_state yalnız T>0 snapshot için kullanılmalıdır.")
    entry = _finite_number(entry_price, "entry_price", positive=True)
    current = _finite_number(analysis_price, "analysis_price", positive=True)
    if not isinstance(latest_closed_15m_bar, Mapping):
        raise TypeError("latest_closed_15m_bar mapping olmalıdır.")

    current_return = (current / entry - 1.0) * 100.0
    previous_peak = _finite_number(previous.get("runningPeakPrice"), "previous runningPeakPrice", positive=True)
    previous_trough = _finite_number(previous.get("runningTroughPrice"), "previous runningTroughPrice", positive=True)
    previous_mfe = _finite_number(previous.get("runningMfePct"), "previous runningMfePct")
    previous_mae = _finite_number(previous.get("runningMaePct"), "previous runningMaePct")
    previous_history_complete = previous.get("runningStateHistoryComplete", True)
    if type(previous_history_complete) is not bool:
        raise TypeError("previous runningStateHistoryComplete bool olmalıdır.")

    high = latest_closed_15m_bar.get("high")
    low = latest_closed_15m_bar.get("low")
    quality = "COMPLETE"
    if high is None or low is None:
        quality = "PARTIAL"
        new_high = False
        new_low = False
        peak = previous_peak
        trough = previous_trough
        mfe = previous_mfe
        mae = previous_mae
        peak_source = previous.get("runningPeakSource")
        peak_observed = previous.get("runningPeakObservedAtMs")
        peak_open = previous.get("runningPeakCandleOpenTimeMs")
        peak_close = previous.get("runningPeakCandleCloseTimeMs")
        trough_source = previous.get("runningTroughSource")
        trough_observed = previous.get("runningTroughObservedAtMs")
        trough_open = previous.get("runningTroughCandleOpenTimeMs")
        trough_close = previous.get("runningTroughCandleCloseTimeMs")
    else:
        high = _finite_number(high, "latest bar high", positive=True)
        low = _finite_number(low, "latest bar low", positive=True)
        new_high = high > previous_peak
        new_low = low < previous_trough
        favorable = (high / entry - 1.0) * 100.0
        adverse = (low / entry - 1.0) * 100.0
        mfe = max(previous_mfe, favorable, 0.0)
        mae = min(previous_mae, adverse, 0.0)
        if new_high:
            peak = high
            peak_source = PEAK_SOURCE_CANDLE
            peak_observed = analysis_time_ms
            peak_open = latest_closed_15m_bar.get("openTimeMs")
            peak_close = latest_closed_15m_bar.get("closeTimeMs")
        else:
            peak = previous_peak
            peak_source = previous.get("runningPeakSource")
            peak_observed = previous.get("runningPeakObservedAtMs")
            peak_open = previous.get("runningPeakCandleOpenTimeMs")
            peak_close = previous.get("runningPeakCandleCloseTimeMs")
        if new_low:
            trough = low
            trough_source = PEAK_SOURCE_CANDLE
            trough_observed = analysis_time_ms
            trough_open = latest_closed_15m_bar.get("openTimeMs")
            trough_close = latest_closed_15m_bar.get("closeTimeMs")
        else:
            trough = previous_trough
            trough_source = previous.get("runningTroughSource")
            trough_observed = previous.get("runningTroughObservedAtMs")
            trough_open = previous.get("runningTroughCandleOpenTimeMs")
            trough_close = previous.get("runningTroughCandleCloseTimeMs")

    peak_bars, peak_minutes = _elapsed_units(analysis_time_ms, int(peak_observed), interval_minutes)
    trough_bars, trough_minutes = _elapsed_units(analysis_time_ms, int(trough_observed), interval_minutes)
    giveback = mfe - current_return
    if giveback < -_EPS:
        raise ValueError("currentReturn running MFE üzerinde olamaz.")
    if abs(giveback) <= _EPS:
        giveback = 0.0
    ratio = None if mfe <= _EPS else giveback / mfe
    relative = None if ratio is None else ratio * 100.0
    retention = None if mfe <= _EPS else current_return / mfe

    history_complete = previous_history_complete and quality == "COMPLETE"

    return {
        "runningStateHistoryComplete": history_complete,
        "runningMfePct": mfe,
        "runningMaePct": mae,
        "runningPeakPrice": peak,
        "runningPeakSource": peak_source,
        "runningPeakObservedAtMs": peak_observed,
        "runningPeakCandleOpenTimeMs": peak_open,
        "runningPeakCandleCloseTimeMs": peak_close,
        "runningTroughPrice": trough,
        "runningTroughSource": trough_source,
        "runningTroughObservedAtMs": trough_observed,
        "runningTroughCandleOpenTimeMs": trough_open,
        "runningTroughCandleCloseTimeMs": trough_close,
        "barsSinceRunningPeak": peak_bars,
        "minutesSinceRunningPeak": peak_minutes,
        "barsSinceRunningTrough": trough_bars,
        "minutesSinceRunningTrough": trough_minutes,
        "givebackFromPeakPctPoints": giveback,
        "givebackRatio": ratio,
        "givebackRelativePct": relative,
        "peakRetentionRatio": retention,
        "newRunningHighThisBar": new_high,
        "newRunningLowThisBar": new_low,
    }, current_return, quality


def mark_running_state_gap(
    previous: Mapping,
    *,
    analysis_time_ms: int,
    interval_minutes: int,
) -> dict[str, object]:
    """Advance only schedule age across an unobserved interval.

    Observed extrema are retained, but history completeness becomes permanently
    false. Current-price dependent giveback/retention metrics are unknown for the
    missing row and therefore become ``None`` rather than being carried forward.
    """
    if not isinstance(previous, Mapping):
        raise TypeError("previous running state mapping olmalıdır.")
    _non_negative_int(analysis_time_ms, "analysis_time_ms")
    if isinstance(interval_minutes, bool) or not isinstance(interval_minutes, int) or interval_minutes <= 0:
        raise TypeError("interval_minutes positive int olmalıdır.")
    peak_observed = _non_negative_int(int(previous.get("runningPeakObservedAtMs")), "runningPeakObservedAtMs")
    trough_observed = _non_negative_int(int(previous.get("runningTroughObservedAtMs")), "runningTroughObservedAtMs")
    peak_bars, peak_minutes = _elapsed_units(analysis_time_ms, peak_observed, interval_minutes)
    trough_bars, trough_minutes = _elapsed_units(analysis_time_ms, trough_observed, interval_minutes)
    state = dict(previous)
    state.update({
        "runningStateHistoryComplete": False,
        "barsSinceRunningPeak": peak_bars,
        "minutesSinceRunningPeak": peak_minutes,
        "barsSinceRunningTrough": trough_bars,
        "minutesSinceRunningTrough": trough_minutes,
        "givebackFromPeakPctPoints": None,
        "givebackRatio": None,
        "givebackRelativePct": None,
        "peakRetentionRatio": None,
        "newRunningHighThisBar": False,
        "newRunningLowThisBar": False,
    })
    return state


def running_recovery_metrics(
    state: Mapping, current_return_pct: float | None,
) -> dict[str, float | None]:
    """Derive LONG recovery from the observed running trough."""
    if current_return_pct is None:
        return {
            "recoveryFromRunningTroughPctPoints": None,
            "recoveryRatio": None,
        }
    current = _finite_number(current_return_pct, "current_return_pct")
    mae = _finite_number(state.get("runningMaePct"), "runningMaePct")
    recovery = current - mae
    if recovery < -_EPS:
        raise ValueError("currentReturn running MAE altında olamaz.")
    if abs(recovery) <= _EPS:
        recovery = 0.0
    denominator = abs(mae)
    return {
        "recoveryFromRunningTroughPctPoints": recovery,
        "recoveryRatio": None if denominator <= _EPS else recovery / denominator,
    }
