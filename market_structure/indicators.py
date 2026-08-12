from __future__ import annotations

from collections.abc import Sequence

from .models import Candle


def true_range(candle: Candle, previous_close: float) -> float:
    return max(
        candle.high - candle.low,
        abs(candle.high - previous_close),
        abs(candle.low - previous_close),
    )


def atr_sma(candles: Sequence[Candle], period: int = 14) -> float | None:
    if period <= 0:
        raise ValueError("ATR period pozitif olmalıdır.")
    if len(candles) < period + 1:
        return None
    trs = [true_range(candles[i], candles[i - 1].close) for i in range(1, len(candles))]
    return sum(trs[-period:]) / period


def atr_at_index(candles: Sequence[Candle], index: int, period: int = 14) -> float | None:
    if index < 0 or index >= len(candles):
        raise IndexError("ATR index candle aralığı dışında.")
    if index < period:
        return None
    start = index - period
    trs = [true_range(candles[i], candles[i - 1].close) for i in range(start + 1, index + 1)]
    if len(trs) != period:
        return None
    return sum(trs) / period


def candle_rvol(candles: Sequence[Candle], index: int, lookback: int = 20) -> float | None:
    if lookback <= 0:
        raise ValueError("RVOL lookback pozitif olmalıdır.")
    if index < lookback:
        return None
    current = candles[index].quote_volume
    previous = [candles[i].quote_volume for i in range(index - lookback, index)]
    if current is None or any(v is None for v in previous):
        return None
    average = sum(float(v) for v in previous) / lookback
    if average <= 0:
        return None
    return float(current) / average
