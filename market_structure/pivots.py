from __future__ import annotations

from collections.abc import Sequence

from .config import TimeframeConfig
from .indicators import atr_at_index
from .models import Candle, Pivot, PivotKind


FORMATION_LOOKBACK_BARS = 20


def _percentile_rank(value: float | None, population: list[float | None]) -> float | None:
    """Empirical percentile against strictly earlier observations."""

    if value is None or not population or any(item is None for item in population):
        return None
    resolved = [float(item) for item in population if item is not None]
    return sum(item <= float(value) for item in resolved) / len(resolved) * 100.0


def _formation_context(
    candles: Sequence[Candle], index: int, kind: PivotKind, atr: float
) -> dict[str, float | bool | None]:
    start = index - FORMATION_LOOKBACK_BARS
    if start < 0:
        return {
            "previous_20_high": None,
            "previous_20_low": None,
            "range_percentile_20": None,
            "volume_percentile_20": None,
            "is_previous_20_extreme": None,
            "distance_beyond_previous_extreme_atr": None,
        }
    previous = candles[start:index]
    source = candles[index]
    previous_high = max(item.high for item in previous)
    previous_low = min(item.low for item in previous)
    is_extreme = (
        source.high >= previous_high
        if kind is PivotKind.HIGH
        else source.low <= previous_low
    )
    beyond = (
        max(0.0, source.high - previous_high)
        if kind is PivotKind.HIGH
        else max(0.0, previous_low - source.low)
    )
    return {
        "previous_20_high": previous_high,
        "previous_20_low": previous_low,
        "range_percentile_20": _percentile_rank(
            source.high - source.low,
            [item.high - item.low for item in previous],
        ),
        "volume_percentile_20": _percentile_rank(
            source.quote_volume,
            [item.quote_volume for item in previous],
        ),
        "is_previous_20_extreme": is_extreme,
        "distance_beyond_previous_extreme_atr": beyond / atr,
    }


def _plateau_bounds(candles: Sequence[Candle], index: int, attribute: str) -> tuple[int, int]:
    """Return the contiguous equal-price plateau containing index."""

    value = getattr(candles[index], attribute)
    start = index
    end = index
    while start > 0 and getattr(candles[start - 1], attribute) == value:
        start -= 1
    while end + 1 < len(candles) and getattr(candles[end + 1], attribute) == value:
        end += 1
    return start, end


def _is_plateau_pivot(
    candles: Sequence[Candle],
    index: int,
    *,
    attribute: str,
    left: int,
    right: int,
    high: bool,
) -> tuple[bool, int]:
    """Use the right-most member of an equal-price plateau as the pivot.

    The plateau itself may contain multiple equal highs/lows. Confirmation is
    measured from the plateau end, so an equal-high/equal-low cluster cannot be
    declared before the configured right-side candles have closed.
    """

    start, end = _plateau_bounds(candles, index, attribute)
    if index != end or start - left < 0 or end + right >= len(candles):
        return False, end
    value = getattr(candles[index], attribute)
    left_values = [getattr(candles[i], attribute) for i in range(start - left, start)]
    right_values = [getattr(candles[i], attribute) for i in range(end + 1, end + right + 1)]
    if high:
        return all(value > item for item in left_values + right_values), end
    return all(value < item for item in left_values + right_values), end


def detect_pivots(
    candles: Sequence[Candle],
    *,
    timeframe: str,
    config: TimeframeConfig,
    analysis_time_ms: int,
) -> list[Pivot]:
    """Return only pivots that were knowable by analysis_time_ms.

    Equal-high/equal-low plateaus use a deterministic RIGHTMOST policy. For a
    plateau, the confirmation clock starts at the plateau's final candle.
    """

    pivots: list[Pivot] = []
    left, right = config.pivot_left, config.pivot_right
    if len(candles) < left + right + 1:
        return pivots

    for index in range(len(candles)):
        high_ok, high_end = _is_plateau_pivot(
            candles, index, attribute="high", left=left, right=right, high=True
        )
        low_ok, low_end = _is_plateau_pivot(
            candles, index, attribute="low", left=left, right=right, high=False
        )
        for kind, ok, plateau_end in (
            (PivotKind.HIGH, high_ok, high_end),
            (PivotKind.LOW, low_ok, low_end),
        ):
            if not ok:
                continue
            confirmation_index = plateau_end + right
            confirmed_at_ms = candles[confirmation_index].close_time_ms + 1
            if confirmed_at_ms > analysis_time_ms:
                continue
            atr = atr_at_index(candles, confirmation_index, config.atr_period)
            if atr is None or atr <= 0:
                continue
            short = "PH" if kind is PivotKind.HIGH else "PL"
            pivots.append(
                Pivot(
                    pivot_id=f"{timeframe}:{short}:{candles[index].open_time_ms}:{confirmed_at_ms}",
                    timeframe=timeframe,
                    kind=kind,
                    price=candles[index].high if kind is PivotKind.HIGH else candles[index].low,
                    pivot_index=index,
                    pivot_time_ms=candles[index].open_time_ms,
                    confirmed_at_ms=confirmed_at_ms,
                    confirmation_index=confirmation_index,
                    atr_at_confirmation=atr,
                    confirmation_bar_open_time_ms=candles[confirmation_index].open_time_ms,
                    confirmation_bar_close_time_ms=candles[confirmation_index].close_time_ms + 1,
                    **_formation_context(candles, index, kind, atr),
                )
            )
    return sorted(pivots, key=lambda p: (p.confirmation_index, p.pivot_time_ms, p.kind.value))
