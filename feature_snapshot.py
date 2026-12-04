"""Filter-neutral current-time feature calculations for ParmTrade.

Stage 2 contract:
- standard-library only
- no network/filesystem/external runtime side effects
- bounded internal memoization of pure string-key transforms
- no candidate/WATCH/CONFIRMED decisions
- no future outcome, MFE/MAE, TP/SL or post-entry label data
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache

FEATURE_SNAPSHOT_CORE_VERSION = "1.1-pre-entry-context"

# Current-time contract groups.  Grouped input keeps the builder explicit without
# accepting arbitrary **kwargs.  Output is intentionally flat because legacy
# scanner results are flat and Stage 4 will reuse the same observable values.
_GROUP_FIELDS = {
    "identity": frozenset({
        "symbol", "analysisTimeMs", "analysisPrice", "currentPrice",
        "signalCandleOpenTime", "signalCandleCloseTime",
    }),
    "price": frozenset({
        "quoteVolume24h", "priceChange24hPct", "priceChange1hPct",
    }),
    "hourly": frozenset({
        "normalizedMove1h", "atr14_1h", "atrPct1h", "smaAtr14_1h",
        "smaAtrPct1h", "ema20_1h", "ema50_1h", "emaDistanceAtr", "trend1h",
    }),
    "volume_order_flow": frozenset({
        "relativeVolume15m", "rvolBasis", "rvolCandleOpenTime",
        "breakoutCandleRvol15m", "breakoutCandleOpenTime",
        "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
        "cvdDeltaRatio1hPct", "cvdDirection", "takerDeltaDirection",
    }),
    "oi": frozenset({
        "openInterestChange1hPct", "openInterestOldest", "openInterestLatest",
        "openInterestValueOldest", "openInterestValueLatest",
        "openInterestLatestTimestamp", "openInterestCutoffTime",
        "openInterestWindowMinutes", "oiDataAvailable", "oiChangeAvailable",
        "oiSampleCount", "oiNow", "oi15mAgo", "oi30mAgo",
        "oiReturn15m", "absOiReturn15m", "oiDirection",
        "oiAcceleration15",
    }),
    "funding": frozenset({"fundingRatePct", "fundingDataAvailable"}),
    "spot": frozenset({
        "spotSymbol", "spotRvol15m", "spotConfirmation", "spotDataQuality",
        "spotDataAvailable", "timeAlignmentAvailable", "spotPairAvailable",
        "spotObservationAvailable", "spotUnavailableReason", "spotContextState",
        "spotRvol15mNow", "spotRvol15m15mAgo", "futuresRvol15mNow",
        "futuresRvol15m15mAgo", "spotFuturesRvolSpread",
        "spotFuturesRvolSpreadDelta15",
    }),
    "breakout": frozenset({
        "breakout", "breakoutLevel", "breakoutHolding", "barsSinceBreakout",
        "breakoutFreshness", "breakoutObservationWindow", "breakoutAttempts",
        "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
        "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
        "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
        "breakoutExtensionAtr",
    }),
    "candle_shape": frozenset({
        "latestOpen", "latestHigh", "latestLow", "latestClose", "candleRange",
        "upperWickRatio", "lowerWickRatio", "closeLocation",
    }),
    "positioning": frozenset({
        "positioningScenario", "positioningScore", "fundingModifier", "riskModifier",
        "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove",
    }),
    "quality": frozenset({"dataQuality", "missingFeatures"}),
}

FEATURE_SNAPSHOT_PRE_ENTRY_FIELDS = frozenset({
    "oiNow", "oi15mAgo", "oi30mAgo", "oiReturn15m", "absOiReturn15m",
    "oiDirection", "oiAcceleration15", "spotPairAvailable",
    "spotObservationAvailable", "spotUnavailableReason", "spotContextState",
    "spotRvol15mNow", "spotRvol15m15mAgo", "futuresRvol15mNow",
    "futuresRvol15m15mAgo", "spotFuturesRvolSpread",
    "spotFuturesRvolSpreadDelta15",
})
FEATURE_SNAPSHOT_FIELDS = frozenset().union(*_GROUP_FIELDS.values(), {"featureCoreVersion"})

_BOOL_FIELDS = frozenset({
    "oiDataAvailable", "oiChangeAvailable", "fundingDataAvailable", "spotDataAvailable",
    "spotPairAvailable", "spotObservationAvailable",
    "timeAlignmentAvailable", "breakout", "breakoutHolding",
    "initialSetupHolding", "latestBreakoutAttemptHolding", "excessVolatilityRisk",
    "buyerAbsorptionRisk", "leverageOnlyMove",
})

_INT_FIELDS = frozenset({
    "analysisTimeMs", "signalCandleOpenTime", "signalCandleCloseTime",
    "rvolCandleOpenTime", "breakoutCandleOpenTime", "openInterestLatestTimestamp",
    "openInterestCutoffTime", "oiSampleCount", "barsSinceBreakout", "breakoutAttemptCount", "retestCount",
})

_NUMERIC_FIELDS = frozenset({
    "analysisPrice", "currentPrice", "quoteVolume24h", "priceChange24hPct",
    "priceChange1hPct", "normalizedMove1h", "atr14_1h", "atrPct1h",
    "smaAtr14_1h", "smaAtrPct1h", "ema20_1h", "ema50_1h", "emaDistanceAtr",
    "relativeVolume15m", "breakoutCandleRvol15m", "takerBuyShare15mPct",
    "takerBuyShare1hPct", "cvdProxy1hQuote", "cvdDeltaRatio1hPct",
    "openInterestChange1hPct", "openInterestOldest", "openInterestLatest",
    "openInterestValueOldest", "openInterestValueLatest", "openInterestWindowMinutes",
    "oiNow", "oi15mAgo", "oi30mAgo", "oiReturn15m", "absOiReturn15m",
    "oiAcceleration15", "fundingRatePct", "spotRvol15m", "spotRvol15mNow",
    "spotRvol15m15mAgo", "futuresRvol15mNow", "futuresRvol15m15mAgo",
    "spotFuturesRvolSpread", "spotFuturesRvolSpreadDelta15",
    "breakoutLevel", "initialBreakoutLevel",
    "latestBreakoutLevel", "breakoutExtensionAtr", "latestOpen", "latestHigh",
    "latestLow", "latestClose", "candleRange", "upperWickRatio", "lowerWickRatio",
    "closeLocation", "positioningScore", "fundingModifier", "riskModifier",
})

_REQUIRED_FIELDS = frozenset({
    "featureCoreVersion", "symbol", "analysisTimeMs", "analysisPrice", "currentPrice",
    "signalCandleOpenTime", "signalCandleCloseTime", "dataQuality", "missingFeatures",
})

# Future/outcome/decision fields are forbidden recursively.  Exact names are
# retained for readability, while normalized semantic families protect against
# new nested labels such as futureLongMfe4h or tpSlOutcome.
_FORBIDDEN_KEYS = frozenset({
    "outcomes", "excursions", "futureLabels", "remainingLongMfePct",
    "remainingLongMfe", "futureLongMaePct", "futureLongMae", "futureShortMfe4h",
    "futureShortMae4h", "futureGiveback", "futureGivebackFromRunningPeakPct",
    "minutesUntilPeak", "minutesUntilOriginalLongPeak", "mfePct", "maePct",
    "timeToMfeMinutes", "timeToMaeMinutes", "postEntryResearch",
    "postEntryFeaturePath", "LONG_EXIT_GOOD", "SHORT_CONFIRMED", "FLIP_NOW",
    "signalPrice", "signalStatus", "legacyScore", "score", "scoreBreakdown",
    "setupType", "labels", "reasons", "warnings",
})
_FORBIDDEN_NORMALIZED_PREFIXES = (
    "future", "remaining", "outcome", "excursion", "tpsl", "takeprofit", "stoploss",
)
_FORBIDDEN_NORMALIZED_SUBSTRINGS = ("future", "mfe", "mae")
_FORBIDDEN_NORMALIZED_EXACT = frozenset({
    "traderesult", "longexitgood", "shortconfirmed", "flipnow",
})

# A COMPLETE core means the major current-time observation families required for
# research are genuinely present.  Some fields remain conditionally nullable
# (e.g. barsSinceBreakout or spotRvol15m for NO_SPOT_PAIR), so they are not in
# this set.
_COMPLETE_REQUIRED_NON_NULL_FIELDS = frozenset({
    "quoteVolume24h", "priceChange24hPct", "priceChange1hPct",
    "normalizedMove1h", "atr14_1h", "atrPct1h", "smaAtr14_1h",
    "smaAtrPct1h", "ema20_1h", "ema50_1h", "emaDistanceAtr", "trend1h",
    "relativeVolume15m", "rvolBasis", "rvolCandleOpenTime",
    "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
    "cvdDeltaRatio1hPct", "cvdDirection", "takerDeltaDirection",
    "openInterestOldest", "openInterestLatest", "openInterestValueOldest",
    "openInterestValueLatest", "openInterestLatestTimestamp",
    "openInterestCutoffTime", "openInterestWindowMinutes",
    "openInterestChange1hPct", "oiDataAvailable", "oiChangeAvailable",
    "oiSampleCount", "fundingDataAvailable", "fundingRatePct",
    "spotConfirmation", "spotDataQuality", "spotDataAvailable",
    "timeAlignmentAvailable", "breakout", "breakoutLevel", "breakoutHolding",
    "breakoutFreshness", "breakoutObservationWindow", "breakoutAttempts",
    "latestOpen", "latestHigh",
    "latestLow", "latestClose", "candleRange", "positioningScenario",
    "positioningScore", "fundingModifier", "riskModifier",
    "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove",
})


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite_number(value, *, field: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} numeric olmalıdır; bool kabul edilmez.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} finite olmalıdır.")
    return value


def _deep_numeric_safety(value, path="$" ) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{path} finite olmayan sayı içeriyor.")
    if isinstance(value, Mapping):
        for key, item in value.items():
            _deep_numeric_safety(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _deep_numeric_safety(item, f"{path}[{index}]")


_CONTRACT_KEY_CACHE_SIZE = 8192


def _normalized_contract_key_uncached(key) -> str:
    return "".join(character.lower() for character in str(key) if character.isalnum())


@lru_cache(maxsize=_CONTRACT_KEY_CACHE_SIZE)
def _normalized_contract_key_text(key: str) -> str:
    return _normalized_contract_key_uncached(key)


def _normalized_contract_key(key) -> str:
    # Exact text is the cache key: casing and separators affect tokenization.
    # Preserve str() behavior for arbitrary objects and string subclasses.
    if type(key) is str:
        return _normalized_contract_key_text(key)
    return _normalized_contract_key_uncached(key)


def _contract_key_tokens_uncached(key) -> tuple[str, ...]:
    text = str(key)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    return tuple(
        token.lower() for token in re.split(r"[^A-Za-z0-9]+", text) if token
    )


@lru_cache(maxsize=_CONTRACT_KEY_CACHE_SIZE)
def _contract_key_tokens_text(key: str) -> tuple[str, ...]:
    return _contract_key_tokens_uncached(key)


def _contract_key_tokens(key) -> tuple[str, ...]:
    if type(key) is str:
        return _contract_key_tokens_text(key)
    return _contract_key_tokens_uncached(key)


def _is_forbidden_future_key(key) -> bool:
    key_text = str(key)
    normalized = _normalized_contract_key(key_text)
    if normalized in _FORBIDDEN_NORMALIZED_EXACT:
        return True
    tokens = _contract_key_tokens(key_text)
    if any(token == "future" for token in tokens):
        return True
    if any(token == "remaining" for token in tokens):
        return True
    if any(token.startswith("outcome") or token.startswith("excursion") for token in tokens):
        return True
    if normalized.startswith(("tpsl", "takeprofit", "stoploss")):
        return True
    if any(token.startswith("mfe") or token.startswith("mae") for token in tokens):
        return True
    if normalized in {
        "futurelabels", "futuregiveback", "futuregivebackfromrunningpeakpct",
        "minutesuntilpeak", "minutesuntiloriginallongpeak", "traderesult",
        "longexitgood", "shortconfirmed", "flipnow",
    }:
        return True
    return False


def _is_forbidden_contract_key(key) -> bool:
    return str(key) in _FORBIDDEN_KEYS or _is_forbidden_future_key(key)


def _find_forbidden_paths(value, predicate, path="$" ) -> tuple[str, ...]:
    matches: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            child = f"{path}.{key}"
            if predicate(key):
                matches.append(child)
            matches.extend(_find_forbidden_paths(item, predicate, child))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            matches.extend(_find_forbidden_paths(item, predicate, f"{path}[{index}]"))
    return tuple(matches)


def find_forbidden_future_paths(value, path="$" ) -> tuple[str, ...]:
    return _find_forbidden_paths(value, _is_forbidden_future_key, path)


def find_forbidden_feature_paths(value, path="$" ) -> tuple[str, ...]:
    return _find_forbidden_paths(value, _is_forbidden_contract_key, path)


def build_15m_base_feature_context(
    closed_15m: Sequence,
    *,
    price_change_window_candles: int = 4,
) -> dict:
    """Compute threshold-neutral values available from closed 15m candles only."""
    if isinstance(price_change_window_candles, bool) or not isinstance(price_change_window_candles, int):
        raise TypeError("price_change_window_candles int olmalıdır.")
    if price_change_window_candles <= 0:
        raise ValueError("price_change_window_candles pozitif olmalıdır.")
    if len(closed_15m) < price_change_window_candles + 1:
        raise ValueError("15m history price-change penceresi için yetersiz.")

    latest = closed_15m[-1]
    latest_close = float(latest[4])
    latest_volume = float(latest[7])
    close_previous = float(closed_15m[-(price_change_window_candles + 1)][4])
    total_volume_1h = sum(float(candle[7]) for candle in closed_15m[-4:])
    taker_buy_volume_1h = sum(float(candle[10]) for candle in closed_15m[-4:])

    price_change = None if close_previous == 0 else (
        (latest_close - close_previous) / close_previous * 100
    )
    taker_share_15m = None if latest_volume == 0 else float(latest[10]) / latest_volume * 100
    taker_share_1h = None if total_volume_1h == 0 else taker_buy_volume_1h / total_volume_1h * 100
    cvd_proxy = None if total_volume_1h == 0 else 2 * taker_buy_volume_1h - total_volume_1h
    cvd_delta_ratio = None if total_volume_1h == 0 else cvd_proxy / total_volume_1h * 100
    cvd_direction = None
    if taker_share_1h is not None:
        cvd_direction = "POSITIVE" if taker_share_1h >= 52 else "NEGATIVE" if taker_share_1h <= 48 else "NEUTRAL"

    return {
        "closed15m": closed_15m,
        "latest": latest,
        "latestClose": latest_close,
        "close4CandlesAgo": close_previous,
        "totalVolume1h": total_volume_1h,
        "takerBuyVolume1h": taker_buy_volume_1h,
        "latestVolume": latest_volume,
        "priceChange": price_change,
        "takerBuyShare15mPct": taker_share_15m,
        "takerBuyShare1hPct": taker_share_1h,
        "cvdProxy1hQuote": cvd_proxy,
        "cvdDeltaRatio1hPct": cvd_delta_ratio,
        "cvdDirection": cvd_direction,
        "takerDeltaDirection": cvd_direction,
    }


def build_candle_shape_feature_context(latest: Sequence) -> dict:
    """Compute current candle shape after legacy expensive-data gates permit it."""
    latest_open = float(latest[1])
    latest_high = float(latest[2])
    latest_low = float(latest[3])
    latest_close = float(latest[4])
    candle_range = latest_high - latest_low
    upper_wick_ratio = lower_wick_ratio = close_location = None
    if candle_range > 0:
        upper_wick_ratio = (latest_high - max(latest_open, latest_close)) / candle_range
        lower_wick_ratio = (min(latest_open, latest_close) - latest_low) / candle_range
        close_location = (latest_close - latest_low) / candle_range
    return {
        "latestOpen": latest_open,
        "latestHigh": latest_high,
        "latestLow": latest_low,
        "latestClose": latest_close,
        "candleRange": candle_range,
        "upperWickRatio": upper_wick_ratio,
        "lowerWickRatio": lower_wick_ratio,
        "closeLocation": close_location,
    }


def build_breakout_rvol_feature_context(
    closed_15m: Sequence,
    *,
    breakout_level,
    breakout_holding: bool,
    bars_since_breakout,
    breakout_freshness: str,
    breakout_attempts,
    breakout_observation_window,
    breakout_snapshot: Mapping,
    rvol_lookback_candles: int = 20,
) -> dict:
    """Compute RVOL/breakout-observation values without applying scanner thresholds."""
    if isinstance(rvol_lookback_candles, bool) or not isinstance(rvol_lookback_candles, int):
        raise TypeError("rvol_lookback_candles int olmalıdır.")
    if rvol_lookback_candles <= 0 or len(closed_15m) < rvol_lookback_candles + 1:
        raise ValueError("RVOL history yetersiz veya lookback geçersiz.")
    latest = closed_15m[-1]
    latest_volume = float(latest[7])
    average = sum(float(candle[7]) for candle in closed_15m[-(rvol_lookback_candles + 1):-1]) / rvol_lookback_candles
    relative_volume = None if average <= 0 else latest_volume / average

    breakout_candle_rvol = None
    breakout_candle_open_time = None
    if breakout_holding and bars_since_breakout is not None:
        index = len(closed_15m) - 1 - int(bars_since_breakout)
        prior = closed_15m[index - rvol_lookback_candles:index]
        if len(prior) == rvol_lookback_candles:
            breakout_average = sum(float(candle[7]) for candle in prior) / rvol_lookback_candles
            if breakout_average > 0:
                breakout_candle_rvol = float(closed_15m[index][7]) / breakout_average
                breakout_candle_open_time = int(closed_15m[index][0])

    result = {
        "relativeVolume15m": relative_volume,
        "rvolBasis": "LATEST_CANDLE",
        "rvolCandleOpenTime": int(latest[0]),
        "breakoutCandleRvol15m": breakout_candle_rvol,
        "breakoutCandleOpenTime": breakout_candle_open_time,
        "breakout": bool(breakout_holding),
        "breakoutLevel": float(breakout_level) if breakout_level is not None else None,
        "breakoutHolding": bool(breakout_holding),
        "barsSinceBreakout": bars_since_breakout,
        "breakoutFreshness": breakout_freshness,
        "breakoutObservationWindow": copy.deepcopy(breakout_observation_window),
        "breakoutAttempts": copy.deepcopy(breakout_attempts or []),
    }
    result.update(copy.deepcopy(dict(breakout_snapshot)))
    return result


def build_hourly_feature_context(*, latest_close, close_4_candles_ago, hourly: Mapping) -> dict:
    atr = float(hourly["atr14_1h"])
    if atr == 0:
        raise ValueError("atr14_1h sıfır olamaz.")
    latest_close = float(latest_close)
    close_4_candles_ago = float(close_4_candles_ago)
    normalized_move = (latest_close - close_4_candles_ago) / atr
    ema_distance = (latest_close - float(hourly["ema20_1h"])) / atr
    return {
        "normalizedMove1h": normalized_move,
        "atr14_1h": hourly["atr14_1h"],
        "atrPct1h": hourly["atrPct1h"],
        "smaAtr14_1h": hourly["smaAtr14_1h"],
        "smaAtrPct1h": hourly["smaAtrPct1h"],
        "ema20_1h": hourly["ema20_1h"],
        "ema50_1h": hourly["ema50_1h"],
        "emaDistanceAtr": ema_distance,
        "trend1h": hourly["trend1h"],
    }


def build_oi_feature_context(oi_history: Sequence[Mapping], analysis_cutoff_time: int) -> dict:
    if not _is_int(analysis_cutoff_time) or analysis_cutoff_time < 0:
        raise ValueError("analysis_cutoff_time non-negative int olmalıdır.")
    records = [copy.deepcopy(item) for item in oi_history if int(item["timestamp"]) <= analysis_cutoff_time]
    records.sort(key=lambda item: int(item["timestamp"]))
    result = {
        "records": records,
        "sampleCount": len(records),
        "openInterestWindowMinutes": None,
        "openInterestOldest": None,
        "openInterestLatest": None,
        "openInterestValueOldest": None,
        "openInterestValueLatest": None,
        "openInterestLatestTimestamp": None,
        "openInterestCutoffTime": analysis_cutoff_time,
        "openInterestChange1hPct": None,
        "oiDataAvailable": bool(records),
        "oiChangeAvailable": False,
        "oiSampleCount": len(records),
        "oiNow": None,
        "oi15mAgo": None,
        "oi30mAgo": None,
        "oiReturn15m": None,
        "absOiReturn15m": None,
        "oiDirection": None,
        "oiAcceleration15": None,
    }
    if not records:
        return result
    result["openInterestLatestTimestamp"] = int(records[-1]["timestamp"])
    oldest = float(records[0]["sumOpenInterest"])
    latest = float(records[-1]["sumOpenInterest"])
    oldest_value = float(records[0]["sumOpenInterestValue"])
    latest_value = float(records[-1]["sumOpenInterestValue"])
    result.update({
        "openInterestOldest": oldest,
        "openInterestLatest": latest,
        "openInterestValueOldest": oldest_value,
        "openInterestValueLatest": latest_value,
    })
    by_timestamp = {
        int(item["timestamp"]): float(item["sumOpenInterest"])
        for item in records
    }
    oi_now = by_timestamp.get(analysis_cutoff_time)
    oi_15m_ago = by_timestamp.get(analysis_cutoff_time - 15 * 60_000)
    oi_30m_ago = by_timestamp.get(analysis_cutoff_time - 30 * 60_000)
    result.update({
        "oiNow": oi_now,
        "oi15mAgo": oi_15m_ago,
        "oi30mAgo": oi_30m_ago,
    })

    def change_pct(current, previous):
        if current is None or previous in {None, 0}:
            return None
        return (current - previous) / previous * 100

    current_return = change_pct(oi_now, oi_15m_ago)
    previous_return = change_pct(oi_15m_ago, oi_30m_ago)
    result["oiReturn15m"] = current_return
    result["absOiReturn15m"] = (
        None if current_return is None else abs(current_return)
    )
    result["oiDirection"] = (
        None if current_return is None else
        "FLAT" if abs(current_return) <= 1e-9 else
        "EXPANSION" if current_return > 0 else "CONTRACTION"
    )
    result["oiAcceleration15"] = (
        current_return - previous_return
        if current_return is not None and previous_return is not None else None
    )
    if len(records) < 2:
        return result
    result["openInterestWindowMinutes"] = (
        int(records[-1]["timestamp"]) - int(records[0]["timestamp"])
    ) / 60_000
    if oldest != 0:
        result["openInterestChange1hPct"] = (latest - oldest) / oldest * 100
        result["oiChangeAvailable"] = True
    return result


def _merge_group(snapshot: dict, name: str, values: Mapping | None) -> None:
    values = {} if values is None else dict(values)
    unknown = set(values) - _GROUP_FIELDS[name]
    if unknown:
        raise KeyError(f"{name} bilinmeyen feature içeriyor: {sorted(unknown)}")
    snapshot.update(copy.deepcopy(values))


def build_feature_snapshot_core(
    *,
    identity: Mapping,
    price: Mapping | None = None,
    hourly: Mapping | None = None,
    volume_order_flow: Mapping | None = None,
    oi: Mapping | None = None,
    funding: Mapping | None = None,
    spot: Mapping | None = None,
    breakout: Mapping | None = None,
    candle_shape: Mapping | None = None,
    positioning: Mapping | None = None,
    quality: Mapping,
) -> dict:
    snapshot = {field: None for field in FEATURE_SNAPSHOT_FIELDS}
    snapshot["featureCoreVersion"] = FEATURE_SNAPSHOT_CORE_VERSION
    for name, values in (
        ("identity", identity), ("price", price), ("hourly", hourly),
        ("volume_order_flow", volume_order_flow), ("oi", oi), ("funding", funding),
        ("spot", spot), ("breakout", breakout), ("candle_shape", candle_shape),
        ("positioning", positioning), ("quality", quality),
    ):
        _merge_group(snapshot, name, values)
    validate_feature_snapshot_core(snapshot)
    return snapshot


def validate_feature_snapshot_core(snapshot: Mapping) -> None:
    if not isinstance(snapshot, Mapping):
        raise TypeError("feature snapshot mapping olmalıdır.")
    unknown = set(snapshot) - FEATURE_SNAPSHOT_FIELDS
    if unknown:
        raise KeyError(f"Feature core bilinmeyen alan içeriyor: {sorted(unknown)}")
    missing = _REQUIRED_FIELDS - set(snapshot)
    if missing:
        raise ValueError(f"Feature core zorunlu alan eksik: {sorted(missing)}")
    if snapshot.get("featureCoreVersion") != FEATURE_SNAPSHOT_CORE_VERSION:
        raise ValueError("featureCoreVersion uyumsuz.")
    symbol = snapshot.get("symbol")
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol non-empty str olmalıdır.")

    for field in _INT_FIELDS:
        value = snapshot.get(field)
        if value is None:
            continue
        if not _is_int(value):
            raise TypeError(f"{field} int olmalıdır; bool kabul edilmez.")
        if field.endswith("TimeMs") or field.endswith("OpenTime") or field.endswith("CloseTime") or field.endswith("Timestamp") or field.endswith("CutoffTime"):
            if value < 0:
                raise ValueError(f"{field} negatif olamaz.")

    for field in _NUMERIC_FIELDS:
        if field in snapshot:
            _finite_number(snapshot.get(field), field=field)

    for field in _BOOL_FIELDS:
        value = snapshot.get(field)
        if value is not None and not isinstance(value, bool):
            raise TypeError(f"{field} bool veya None olmalıdır.")

    for field in ("analysisPrice", "currentPrice"):
        value = snapshot.get(field)
        if value is None or float(value) <= 0:
            raise ValueError(f"{field} pozitif olmalıdır.")

    if snapshot["signalCandleCloseTime"] < snapshot["signalCandleOpenTime"]:
        raise ValueError("signal candle close open'dan önce olamaz.")
    if snapshot["signalCandleCloseTime"] >= snapshot["analysisTimeMs"]:
        raise ValueError("signal candle analysisTimeMs öncesinde kapanmış olmalıdır.")

    oi_latest_timestamp = snapshot.get("openInterestLatestTimestamp")
    oi_cutoff_time = snapshot.get("openInterestCutoffTime")
    if oi_latest_timestamp is not None and oi_cutoff_time is not None and oi_latest_timestamp > oi_cutoff_time:
        raise ValueError("openInterestLatestTimestamp cutoff'tan ileri olamaz.")
    if oi_cutoff_time is not None and oi_cutoff_time > snapshot["analysisTimeMs"]:
        raise ValueError("openInterestCutoffTime analysisTimeMs'den ileri olamaz.")

    data_quality = snapshot.get("dataQuality")
    if data_quality not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("dataQuality COMPLETE/PARTIAL olmalıdır.")
    missing_features = snapshot.get("missingFeatures")
    if not isinstance(missing_features, (list, tuple)) or any(not isinstance(x, str) or not x for x in missing_features):
        raise TypeError("missingFeatures string list/tuple olmalıdır.")
    if len(set(missing_features)) != len(missing_features):
        raise ValueError("missingFeatures duplicate içeremez.")

    if snapshot.get("oiChangeAvailable") is False and snapshot.get("openInterestChange1hPct") is not None:
        raise ValueError("oiChangeAvailable=false iken OI değişimi numeric olamaz.")
    if snapshot.get("oiChangeAvailable") is True and snapshot.get("openInterestChange1hPct") is None:
        raise ValueError("oiChangeAvailable=true iken OI değişimi mevcut olmalıdır.")
    if snapshot.get("fundingDataAvailable") is False and snapshot.get("fundingRatePct") is not None:
        raise ValueError("fundingDataAvailable=false iken fundingRatePct numeric olamaz.")
    spot_context_state = snapshot.get("spotContextState")
    if spot_context_state not in {
        None, "SPOT_CONFIRMING", "SPOT_NOT_CONFIRMING", "SPOT_UNKNOWN",
    }:
        raise ValueError("spotContextState geçersiz.")
    spot_observation_available = snapshot.get("spotObservationAvailable")
    if spot_observation_available is not None and (
        snapshot.get("spotDataAvailable") != spot_observation_available
    ):
        raise ValueError(
            "spotDataAvailable spotObservationAvailable ile aynı semantiği taşımalıdır."
        )
    if snapshot.get("spotPairAvailable") is False:
        if spot_observation_available is not False:
            raise ValueError("Spot pair yokken spot observation mevcut olamaz.")
        if snapshot.get("spotUnavailableReason") != "NO_SPOT_PAIR":
            raise ValueError("Spot pair yokluğu NO_SPOT_PAIR reason taşımalıdır.")
        if spot_context_state != "SPOT_UNKNOWN":
            raise ValueError("Spot pair yokluğu SPOT_UNKNOWN olmalıdır.")

    if data_quality == "COMPLETE":
        if missing_features:
            raise ValueError("COMPLETE core missingFeatures içeremez.")
        incomplete = sorted(
            field for field in _COMPLETE_REQUIRED_NON_NULL_FIELDS
            if snapshot.get(field) is None
        )
        if incomplete:
            raise ValueError(f"COMPLETE core zorunlu observation eksik: {incomplete}")
        if snapshot.get("oiDataAvailable") is not True or snapshot.get("oiChangeAvailable") is not True:
            raise ValueError("COMPLETE core için OI raw data ve OI change mevcut olmalıdır.")
        if snapshot.get("fundingDataAvailable") is not True:
            raise ValueError("COMPLETE core için funding mevcut olmalıdır.")
        if snapshot.get("timeAlignmentAvailable") is not True:
            raise ValueError("COMPLETE core için zaman hizalaması mevcut olmalıdır.")
    else:
        if not missing_features:
            raise ValueError("PARTIAL core en az bir missingFeatures reason taşımalıdır.")
        if snapshot.get("oiChangeAvailable") is False and "openInterestChange1hPct" not in missing_features:
            raise ValueError("OI change yoksa missingFeatures bunu belirtmelidir.")
        if snapshot.get("fundingDataAvailable") is False and "fundingRatePct" not in missing_features:
            raise ValueError("Funding yoksa missingFeatures bunu belirtmelidir.")
        if (
            snapshot.get("spotDataAvailable") is False
            and snapshot.get("spotPairAvailable") is not False
            and snapshot.get("spotDataQuality") != "NOT_APPLICABLE"
            and "spotRvol15m" not in missing_features
        ):
            raise ValueError("Spot data yoksa missingFeatures bunu belirtmelidir.")
        if snapshot.get("timeAlignmentAvailable") is False and "spotTimeAlignment" not in missing_features:
            raise ValueError("Time alignment yoksa missingFeatures bunu belirtmelidir.")

    forbidden = find_forbidden_feature_paths(snapshot)
    if forbidden:
        raise ValueError(f"Future/decision field feature core'a sızdı: {forbidden}")
    _deep_numeric_safety(snapshot)
    json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False)


def feature_snapshot_json_contract(snapshot: Mapping) -> dict:
    validate_feature_snapshot_core(snapshot)
    result = copy.deepcopy(dict(snapshot))
    # Make external JSON semantics stable even if internal caller used tuples.
    if isinstance(result.get("missingFeatures"), tuple):
        result["missingFeatures"] = list(result["missingFeatures"])
    validate_feature_snapshot_core(result)
    return result


def feature_snapshot_canonical_hash(snapshot: Mapping) -> str:
    payload = feature_snapshot_json_contract(snapshot)
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
