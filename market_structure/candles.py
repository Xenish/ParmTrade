from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from .models import Candle


def candle_from_binance_kline(raw: Sequence[Any]) -> Candle:
    if len(raw) < 7:
        raise ValueError("Binance kline en az 7 alan içermelidir.")
    quote_volume = float(raw[7]) if len(raw) > 7 and raw[7] is not None else None
    taker_buy_quote = float(raw[10]) if len(raw) > 10 and raw[10] is not None else None
    return Candle(
        open_time_ms=int(raw[0]),
        open=float(raw[1]),
        high=float(raw[2]),
        low=float(raw[3]),
        close=float(raw[4]),
        close_time_ms=int(raw[6]),
        quote_volume=quote_volume,
        taker_buy_quote_volume=taker_buy_quote,
    )


def candle_from_mapping(raw: dict[str, Any]) -> Candle:
    aliases = {
        "open_time_ms": ("open_time_ms", "openTimeMs", "openTime"),
        "close_time_ms": ("close_time_ms", "closeTimeMs", "closeTime"),
        "quote_volume": ("quote_volume", "quoteVolume"),
        "taker_buy_quote_volume": ("taker_buy_quote_volume", "takerBuyQuoteVolume"),
    }

    def get_alias(name: str, *, required: bool = False):
        for key in aliases.get(name, (name,)):
            if key in raw:
                return raw[key]
        if required:
            raise ValueError(f"Eksik candle alanı: {name}")
        return None

    return Candle(
        open_time_ms=int(get_alias("open_time_ms", required=True)),
        close_time_ms=int(get_alias("close_time_ms", required=True)),
        open=float(raw["open"]),
        high=float(raw["high"]),
        low=float(raw["low"]),
        close=float(raw["close"]),
        quote_volume=None if get_alias("quote_volume") is None else float(get_alias("quote_volume")),
        taker_buy_quote_volume=(
            None
            if get_alias("taker_buy_quote_volume") is None
            else float(get_alias("taker_buy_quote_volume"))
        ),
    )


def coerce_candle(raw: Candle | Sequence[Any] | dict[str, Any]) -> Candle:
    if isinstance(raw, Candle):
        return raw
    if isinstance(raw, dict):
        return candle_from_mapping(raw)
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        return candle_from_binance_kline(raw)
    raise TypeError(f"Desteklenmeyen candle tipi: {type(raw).__name__}")


def normalize_candles(
    raw_candles: Iterable[Candle | Sequence[Any] | dict[str, Any]],
    *,
    analysis_time_ms: int | None = None,
) -> tuple[Candle, ...]:
    """Normalize, sort, de-duplicate and enforce the strict close-time cutoff.

    Exact duplicate candles are collapsed. Conflicting candles sharing the same
    open time are rejected because silently picking one would make replay
    nondeterministic.
    """

    by_open_time: dict[int, Candle] = {}
    for raw in raw_candles:
        candle = coerce_candle(raw)
        if analysis_time_ms is not None and candle.close_time_ms >= analysis_time_ms:
            continue
        existing = by_open_time.get(candle.open_time_ms)
        if existing is None:
            by_open_time[candle.open_time_ms] = candle
        elif existing != candle:
            raise ValueError(f"Çelişkili duplicate candle: {candle.open_time_ms}")
    return tuple(by_open_time[key] for key in sorted(by_open_time))
