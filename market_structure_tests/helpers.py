from __future__ import annotations

from market_structure.models import Candle, Pivot, PivotKind


def candle(
    index: int,
    *,
    high: float = 102.0,
    low: float = 98.0,
    open_: float = 100.0,
    close: float = 100.0,
    interval_ms: int = 900_000,
    quote_volume: float | None = 100.0,
) -> Candle:
    open_time = index * interval_ms
    return Candle(
        open_time_ms=open_time,
        close_time_ms=open_time + interval_ms - 1,
        open=open_,
        high=high,
        low=low,
        close=close,
        quote_volume=quote_volume,
        taker_buy_quote_volume=None if quote_volume is None else quote_volume * 0.5,
    )


def pivot(
    *,
    kind: PivotKind,
    price: float,
    pivot_index: int,
    confirmation_index: int,
    timeframe: str = "15m",
    atr: float = 2.0,
    interval_ms: int = 900_000,
) -> Pivot:
    short = "PH" if kind is PivotKind.HIGH else "PL"
    pivot_time = pivot_index * interval_ms
    confirmed = (confirmation_index + 1) * interval_ms
    return Pivot(
        pivot_id=f"{timeframe}:{short}:{pivot_time}:{confirmed}",
        timeframe=timeframe,
        kind=kind,
        price=price,
        pivot_index=pivot_index,
        pivot_time_ms=pivot_time,
        confirmed_at_ms=confirmed,
        confirmation_index=confirmation_index,
        atr_at_confirmation=atr,
    )
