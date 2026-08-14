"""Frozen PROD-4 predicates for the LONG entry consumer.

This module is intentionally pure and network-free.  PROD-4 is *not* a
candidate-universe filter: a hit can only make ``longEligibility.eligible``
false.  Raw visibility, post-entry tracking, and reverse-short visibility stay
true in the returned contract.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any


PROD_4_FILTER_MANIFEST_VERSION = "prod-4-long-entry-v1.3.0"
PROD_4_ENFORCEMENT_SWITCH_VERSION = "prod-4-enforcement-switch-v1.1.0"
_WEAK_SPOT_CONFIRMATIONS = ("NO_SPOT_PAIR", "WEAK", "ABSENT")


def _deep_freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _deep_freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_deep_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return copy.deepcopy(value)


_PROD_4_FILTER_MANIFEST_MUTABLE = {
    "manifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
    "consumerScope": "LONG_ENTRY_ONLY",
    "unionOperator": "OR",
    "unionExpression": (
        "Conservative OR M2 OR PathExtreme OR FastRelMismatch"
    ),
    "missingDataPolicy": "REQUIRED_INPUT_MISSING_MAKES_ONLY_THAT_PATTERN_FALSE",
    "enforcementSwitch": {
        "switchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
        "environmentVariable": "PROD4_LONG_ENTRY_ENABLED",
        "defaultEnabled": False,
        "desiredEvaluationAlwaysComputed": True,
        "enabledEffectiveBehavior": "APPLY_DESIRED_LONG_ELIGIBILITY",
        "disabledEffectiveBehavior": "PASS_THROUGH_LONG_ELIGIBILITY",
        "invalidSwitchValueBehavior": "DISABLED_FAIL_OPEN",
        "canonicalCandidateEffect": "NONE",
        "postEntryEffect": "NONE",
        "reverseShortSourceEffect": "NONE",
    },
    "missingDataRules": {
        "Conservative.P0": "ANY_REQUIRED_INPUT_MISSING_MAKES_P0_FALSE",
        "Conservative.P1": "ANY_REQUIRED_INPUT_MISSING_MAKES_P1_FALSE",
        "M2": "ANY_REQUIRED_INPUT_MISSING_MAKES_FILTER_FALSE",
        "PathExtreme": (
            "PRE_SIGNAL_PATH_OR_REQUIRED_CLOSED_CANDLE_DATA_UNAVAILABLE_MAKES_FILTER_FALSE"
        ),
        "FastRelMismatch": (
            "SPOT_RVOL_OR_FUTURES_RVOL_OR_RATIO_UNAVAILABLE_OR_INVALID_MAKES_FILTER_FALSE"
        ),
    },
    "featureSemantics": {
        "priceChange45mPct": "((close_t / close_t_minus_3x15m) - 1) * 100",
        "last30mPct": "((close_t / close_t_minus_2x15m) - 1) * 100",
        "prior30mPct": "((close_t_minus_2x15m / close_t_minus_4x15m) - 1) * 100",
        "nonOverlapping30mAccelerationPctPoints": "last30mPct - prior30mPct",
        "momentum1hNowPct": (
            "((close_t / close_t_minus_4x15m) - 1) * 100"
        ),
        "momentum1h30mAgoPct": (
            "((close_t_minus_2x15m / close_t_minus_6x15m) - 1) * 100"
        ),
        "rolling1hMomentumDelta30mPctPoints": (
            "momentum1hNowPct - momentum1h30mAgoPct"
        ),
        "pathExtremeRequiredCandleCount": 7,
        "pathExtremeCausalAvailability": (
            "all 7 candles valid, contiguous, fully closed, and tail ends "
            "at signalCandleCloseTime"
        ),
        "recentLow45m": (
            "min(low) of the latest 3 contiguous fully closed 15m candles "
            "ending at the signal candle"
        ),
        "recoveryFromRecentLowAtr": "(signalPrice - recentLow45m) / atr14_1h",
        "recoverySignalPriceField": "signalPrice",
        "recoveryAtrField": "atr14_1h",
        "recoveryRequiredCandleCount": 3,
        "recoveryCausalAvailability": (
            "all 3 candles valid, contiguous, fully closed, and tail ends "
            "at signalCandleCloseTime"
        ),
        "spotToFuturesRvolRatio": "spotRvol15m / futuresRvol15m",
        "spotToFuturesRvolRatioValidity": "positive_and_finite",
    },
    "effects": {
        "filterHitMayAffect": ["longEligibility"],
        "filterHitMustNotAffect": [
            "canonicalCandidateRetention",
            "rawCandidateVisibility",
            "baseCandidateObservation",
            "postEntryTracking",
            "mfeMaeTracking",
            "reverseShortResearch",
            "reverseShortCandidateGeneration",
            "reverseShortEligibility",
            "marketEpisodeIdentity",
            "rawFeatureSnapshots",
            "marketStructureResearchTelemetry",
        ],
    },
    "filters": [
        {
            "filterId": "Conservative",
            "operator": "OR",
            "patterns": [
                {
                    "patternId": "Conservative.P0",
                    "operator": "AND",
                    "predicates": [
                        {"field": "relativeVolume15m", "operator": ">=", "value": 3.0},
                        {
                            "field": "setupType",
                            "operator": "==",
                            "value": "MOMENTUM_BELOW_RESISTANCE",
                        },
                        {
                            "field": "recoveryFromRecentLowAtr",
                            "operator": ">=",
                            "value": 1.0,
                        },
                    ],
                },
                {
                    "patternId": "Conservative.P1",
                    "operator": "AND",
                    "predicates": [
                        {
                            "field": "openInterestChange1hPct",
                            "transform": "abs",
                            "operator": ">=",
                            "value": 2.0,
                        },
                        {
                            "field": "spotConfirmation",
                            "operator": "IN",
                            "value": list(_WEAK_SPOT_CONFIRMATIONS),
                        },
                        {"field": "normalizedMove1h", "operator": ">=", "value": 1.2},
                    ],
                },
            ],
        },
        {
            "filterId": "M2",
            "operator": "AND",
            "predicates": [
                {"field": "priceChange1hPct", "operator": ">=", "value": 5.0},
                {"field": "takerBuyShare1hPct", "operator": "<=", "value": 51.0},
                {
                    "field": "spotConfirmation",
                    "operator": "IN",
                    "value": list(_WEAK_SPOT_CONFIRMATIONS),
                },
            ],
        },
        {
            "filterId": "PathExtreme",
            "operator": "AND",
            "predicates": [
                {"field": "priceChange45mPct", "operator": ">=", "value": 4.0},
                {
                    "field": "rolling1hMomentumDelta30mPctPoints",
                    "operator": "<=",
                    "value": -1.0,
                    "unit": "percentage_points",
                },
            ],
            "definitions": {
                "rolling1hMomentumDelta30mPctPoints": (
                    "momentum1hNowPct - momentum1h30mAgoPct"
                ),
            },
        },
        {
            "filterId": "FastRelMismatch",
            "operator": "AND",
            "predicates": [
                {"field": "priceChange1hPct", "operator": ">=", "value": 6.5},
                {"field": "priceChange45mPct", "operator": ">=", "value": 4.5},
                {"field": "takerBuyShare1hPct", "operator": "<", "value": 51.0},
                {
                    "field": "spotToFuturesRvolRatio",
                    "operator": "<",
                    "value": 1.10,
                },
            ],
            "definitions": {
                "spotToFuturesRvolRatio": "spotRvol15m / futuresRvol15m",
                "futuresRvol15mFallbackField": "relativeVolume15m",
            },
            "forbiddenAlternativeBranches": [
                "openInterestChange1hPct >= 1.0",
                "openInterestChange1hPct >= 1.0 OR spotToFuturesRvolRatio < 1.10",
            ],
        },
    ],
}

PROD_4_FILTER_MANIFEST = _deep_freeze(_PROD_4_FILTER_MANIFEST_MUTABLE)
PROD_4_FILTER_MANIFEST_HASH = hashlib.sha256(
    json.dumps(
        _PROD_4_FILTER_MANIFEST_MUTABLE,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
).hexdigest()


def get_prod4_filter_manifest() -> dict[str, Any]:
    """Return a detached JSON-serializable copy of the frozen manifest."""

    return _thaw(PROD_4_FILTER_MANIFEST)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _required_number(features: Mapping[str, Any], field: str) -> tuple[float | None, str | None]:
    value = _finite_number(features.get(field))
    if value is None:
        return None, field
    return value, None


def _required_enum(features: Mapping[str, Any], field: str) -> tuple[str | None, str | None]:
    value = features.get(field)
    if not isinstance(value, str) or not value.strip():
        return None, field
    return value.strip().upper(), None


def _percentage_return(current: float, previous: float) -> float | None:
    if previous <= 0.0 or current <= 0.0:
        return None
    return ((current / previous) - 1.0) * 100.0


def compute_rolling_1h_momentum_delta_30m_pct_points(
    momentum_1h_now_pct: Any,
    momentum_1h_30m_ago_pct: Any,
) -> float | None:
    """Return the frozen PathExtreme rolling-momentum delta.

    Keeping this arithmetic in one production helper lets the historical
    parity fixture replay the same semantic kernel as the candle-path
    derivation.  It must never be replaced by the adjacent, non-overlapping
    30-minute acceleration metric.
    """

    momentum_now = _finite_number(momentum_1h_now_pct)
    momentum_30m_ago = _finite_number(momentum_1h_30m_ago_pct)
    if momentum_now is None or momentum_30m_ago is None:
        return None
    return momentum_now - momentum_30m_ago


FIFTEEN_MINUTES_MS = 15 * 60_000


def _candle_values(
    candle: Any,
) -> tuple[float | None, float | None, int | None, int | None]:
    if isinstance(candle, Mapping):
        close = _finite_number(candle.get("close"))
        low = _finite_number(candle.get("low"))
        close_time_value = (
            candle.get("closeTimeMs")
            if candle.get("closeTimeMs") is not None
            else candle.get("closeTime")
        )
        open_time_value = (
            candle.get("openTimeMs")
            if candle.get("openTimeMs") is not None
            else candle.get("openTime")
        )
        close_time = _finite_number(close_time_value)
        open_time = _finite_number(open_time_value)
        return (
            close,
            low,
            int(open_time) if open_time is not None else None,
            int(close_time) if close_time is not None else None,
        )
    if isinstance(candle, Sequence) and not isinstance(candle, (str, bytes)):
        if len(candle) < 7:
            return None, None, None, None
        close = _finite_number(candle[4])
        low = _finite_number(candle[3])
        open_time = _finite_number(candle[0])
        close_time = _finite_number(candle[6])
        return (
            close,
            low,
            int(open_time) if open_time is not None else None,
            int(close_time) if close_time is not None else None,
        )
    return None, None, None, None


def derive_path_features_from_closed_15m(
    closed_15m_klines: Sequence[Any],
    *,
    analysis_time_ms: int | None = None,
    signal_candle_close_time_ms: int | None = None,
) -> dict[str, Any]:
    """Derive exact causal 15m path inputs used by PROD-4.

    ``priceChange45mPct`` is ``C[t] / C[t-3] - 1``.  The frozen PathExtreme
    momentum delta is the change in rolling one-hour momentum over 30 minutes:
    ``return(C[t], C[t-4]) - return(C[t-2], C[t-6])``.  The adjacent,
    non-overlapping 30-minute acceleration remains available under its own
    explicit telemetry field and is never used as the rolling one-hour metric.

    The caller must supply closed candles.  If ``analysis_time_ms`` is given,
    rows whose close time is later than that instant are excluded as an extra
    future-leakage guard.  When ``signal_candle_close_time_ms`` is supplied,
    every derived tail must end at that exact signal candle and later rows are
    excluded.
    """

    valid: list[tuple[int, int, float, float]] = []
    invalid_count = 0
    future_excluded_count = 0
    for ordinal, candle in enumerate(closed_15m_klines or ()):
        close, low, open_time_ms, close_time_ms = _candle_values(candle)
        if (
            close is None or close <= 0.0
            or low is None or low <= 0.0
            or open_time_ms is None or close_time_ms is None
            or close_time_ms - open_time_ms + 1 != FIFTEEN_MINUTES_MS
        ):
            invalid_count += 1
            continue
        if analysis_time_ms is not None and close_time_ms >= int(analysis_time_ms):
            future_excluded_count += 1
            continue
        if (
            signal_candle_close_time_ms is not None
            and close_time_ms > int(signal_candle_close_time_ms)
        ):
            future_excluded_count += 1
            continue
        valid.append((close_time_ms, ordinal, close, low))
    valid.sort(key=lambda item: (item[0], item[1]))
    close_times = [item[0] for item in valid]
    closes = [item[2] for item in valid]
    lows = [item[3] for item in valid]
    def contiguous_tail(length: int) -> bool:
        tail_times = close_times[-length:]
        return (
            len(tail_times) == length
            and len(tail_times) == len(set(tail_times))
            and (
                signal_candle_close_time_ms is None
                or tail_times[-1] == int(signal_candle_close_time_ms)
            )
            and all(
                current - previous == FIFTEEN_MINUTES_MS
                for previous, current in zip(tail_times, tail_times[1:])
            )
        )

    output: dict[str, Any] = {
        "sourceInterval": "15m",
        "causalClosedCandleCount": len(closes),
        "invalidCandleCount": invalid_count,
        "futureCandleExcludedCount": future_excluded_count,
        "signalCandleCloseTimeMs": signal_candle_close_time_ms,
        "tailEndsAtSignalCandle": bool(
            close_times
            and (
                signal_candle_close_time_ms is None
                or close_times[-1] == int(signal_candle_close_time_ms)
            )
        ),
        "pathDataQualityStatus": "UNAVAILABLE",
        "pathDataQualityReason": None,
        "priceChange45mPct": None,
        "last30mPct": None,
        "prior30mPct": None,
        "nonOverlapping30mAccelerationPctPoints": None,
        "momentum1hNowPct": None,
        "momentum1h30mAgoPct": None,
        "rolling1hMomentumDelta30mPctPoints": None,
        "recentLow45m": None,
        "recentLow45mDataQualityStatus": "UNAVAILABLE",
        "recentLow45mDataQualityReason": None,
    }
    if contiguous_tail(3):
        output["recentLow45m"] = min(lows[-3:])
        output["recentLow45mDataQualityStatus"] = "AVAILABLE"
    elif signal_candle_close_time_ms is not None and (
        not close_times or close_times[-1] != int(signal_candle_close_time_ms)
    ):
        output["recentLow45mDataQualityReason"] = "SIGNAL_CANDLE_UNAVAILABLE"
    elif len(closes) < 3:
        output["recentLow45mDataQualityReason"] = (
            "INSUFFICIENT_CLOSED_15M_CANDLES"
        )
    else:
        output["recentLow45mDataQualityReason"] = "MISSING_OR_GAPPED_CANDLE"
    if len(closes) < 4:
        output["pathDataQualityReason"] = "INSUFFICIENT_CLOSED_15M_CANDLES"
    elif not contiguous_tail(4):
        trailing_times = close_times[-4:]
        if len(trailing_times) != len(set(trailing_times)):
            output["pathDataQualityReason"] = "DUPLICATE_CANDLE"
        elif invalid_count:
            output["pathDataQualityReason"] = "INVALID_CANDLE_IN_REQUIRED_TAIL"
        else:
            output["pathDataQualityReason"] = "MISSING_OR_GAPPED_CANDLE"
    else:
        output["pathDataQualityStatus"] = "PARTIAL"
        output["priceChange45mPct"] = _percentage_return(closes[-1], closes[-4])
    if contiguous_tail(5):
        last_30m = _percentage_return(closes[-1], closes[-3])
        prior_30m = _percentage_return(closes[-3], closes[-5])
        output["last30mPct"] = last_30m
        output["prior30mPct"] = prior_30m
        if last_30m is not None and prior_30m is not None:
            output["nonOverlapping30mAccelerationPctPoints"] = (
                last_30m - prior_30m
            )
    if contiguous_tail(7):
        momentum_1h_now = _percentage_return(closes[-1], closes[-5])
        momentum_1h_30m_ago = _percentage_return(closes[-3], closes[-7])
        output["momentum1hNowPct"] = momentum_1h_now
        output["momentum1h30mAgoPct"] = momentum_1h_30m_ago
        rolling_momentum_delta_30m = (
            compute_rolling_1h_momentum_delta_30m_pct_points(
                momentum_1h_now,
                momentum_1h_30m_ago,
            )
        )
        if rolling_momentum_delta_30m is not None:
            output["rolling1hMomentumDelta30mPctPoints"] = (
                rolling_momentum_delta_30m
            )
            output["pathDataQualityStatus"] = "COMPLETE"
            output["pathDataQualityReason"] = None
    elif output["priceChange45mPct"] is not None:
        output["pathDataQualityReason"] = (
            "INSUFFICIENT_CLOSED_15M_CANDLES"
            if len(closes) < 7
            else "INVALID_CANDLE_IN_REQUIRED_TAIL"
            if invalid_count
            else "MISSING_OR_GAPPED_CANDLE"
        )
    return output


def derive_prod4_feature_context(
    candidate: Mapping[str, Any],
    closed_15m_klines: Sequence[Any],
    *,
    analysis_time_ms: int | None = None,
) -> dict[str, Any]:
    """Build every causal path-derived PROD-4 input for a scanner candidate."""

    path = derive_path_features_from_closed_15m(
        closed_15m_klines,
        analysis_time_ms=analysis_time_ms,
        signal_candle_close_time_ms=candidate.get("signalCandleCloseTime"),
    )
    recovery = compute_recovery_from_recent_low_atr(
        candidate.get("signalPrice"),
        path.get("recentLow45m"),
        candidate.get("atr14_1h"),
    )
    return {
        **path,
        "recoveryFromRecentLowAtr": recovery,
        "spotToFuturesRvolRatio": _resolve_rvol_ratio(candidate)[0],
    }


def compute_recovery_from_recent_low_atr(
    signal_price: Any,
    recent_low_45m: Any,
    atr14_1h: Any,
) -> float | None:
    """Return exact frozen ``(signalPrice - recentLow45m) / atr14_1h``.

    ``recentLow45m`` must be derived from the latest three contiguous, fully
    closed 15m candles ending at the signal candle.  The causal path helper
    enforces that availability contract; this arithmetic helper rejects any
    missing, non-finite, or non-positive required value.
    """

    price_value = _finite_number(signal_price)
    low_value = _finite_number(recent_low_45m)
    atr_value = _finite_number(atr14_1h)
    if price_value is None or low_value is None or atr_value is None or atr_value <= 0.0:
        return None
    return (price_value - low_value) / atr_value


def _pattern_result(
    pattern_id: str,
    predicates: Mapping[str, bool],
    missing_inputs: Sequence[str],
    values: Mapping[str, Any],
) -> dict[str, Any]:
    missing = sorted(set(missing_inputs))
    matched = not missing and all(predicates.values())
    return {
        "patternId": pattern_id,
        "matched": matched,
        "evaluationStatus": (
            "INPUT_UNAVAILABLE" if missing else ("MATCHED" if matched else "NOT_MATCHED")
        ),
        "missingInputs": missing,
        "predicates": dict(predicates),
        "values": dict(values),
    }


def _conservative(features: Mapping[str, Any]) -> dict[str, Any]:
    rvol, rvol_missing = _required_number(features, "relativeVolume15m")
    setup, setup_missing = _required_enum(features, "setupType")
    recovery, recovery_missing = _required_number(features, "recoveryFromRecentLowAtr")
    p0_missing = [item for item in (rvol_missing, setup_missing, recovery_missing) if item]
    p0 = _pattern_result(
        "Conservative.P0",
        {
            "relativeVolume15mGte3": bool(rvol is not None and rvol >= 3.0),
            "setupTypeIsMomentumBelowResistance": setup == "MOMENTUM_BELOW_RESISTANCE",
            "recoveryFromRecentLowAtrGte1": bool(recovery is not None and recovery >= 1.0),
        },
        p0_missing,
        {
            "relativeVolume15m": rvol,
            "setupType": setup,
            "recoveryFromRecentLowAtr": recovery,
        },
    )

    oi, oi_missing = _required_number(features, "openInterestChange1hPct")
    spot, spot_missing = _required_enum(features, "spotConfirmation")
    normalized_move, move_missing = _required_number(features, "normalizedMove1h")
    p1_missing = [item for item in (oi_missing, spot_missing, move_missing) if item]
    p1 = _pattern_result(
        "Conservative.P1",
        {
            "absOpenInterestChange1hPctGte2": bool(oi is not None and abs(oi) >= 2.0),
            "spotConfirmationWeakOrAbsent": spot in _WEAK_SPOT_CONFIRMATIONS,
            "normalizedMove1hGte1p2": bool(
                normalized_move is not None and normalized_move >= 1.2
            ),
        },
        p1_missing,
        {
            "openInterestChange1hPct": oi,
            "spotConfirmation": spot,
            "normalizedMove1h": normalized_move,
        },
    )
    matched = p0["matched"] or p1["matched"]
    unavailable = sorted(set(p0["missingInputs"] + p1["missingInputs"]))
    return {
        "filterId": "Conservative",
        "matched": matched,
        "evaluationStatus": (
            "MATCHED" if matched else ("INPUT_UNAVAILABLE" if unavailable else "NOT_MATCHED")
        ),
        "missingInputs": unavailable,
        "patterns": [p0, p1],
    }


def _m2(features: Mapping[str, Any]) -> dict[str, Any]:
    price_1h, price_missing = _required_number(features, "priceChange1hPct")
    taker, taker_missing = _required_number(features, "takerBuyShare1hPct")
    spot, spot_missing = _required_enum(features, "spotConfirmation")
    pattern = _pattern_result(
        "M2",
        {
            "priceChange1hPctGte5": bool(price_1h is not None and price_1h >= 5.0),
            "takerBuyShare1hPctLte51": bool(taker is not None and taker <= 51.0),
            "spotConfirmationWeakOrAbsent": spot in _WEAK_SPOT_CONFIRMATIONS,
        },
        [item for item in (price_missing, taker_missing, spot_missing) if item],
        {
            "priceChange1hPct": price_1h,
            "takerBuyShare1hPct": taker,
            "spotConfirmation": spot,
        },
    )
    return {"filterId": "M2", **{key: value for key, value in pattern.items() if key != "patternId"}}


def _path_extreme(features: Mapping[str, Any]) -> dict[str, Any]:
    price_45m, price_missing = _required_number(features, "priceChange45mPct")
    momentum, momentum_missing = _required_number(
        features, "rolling1hMomentumDelta30mPctPoints"
    )
    pattern = _pattern_result(
        "PathExtreme",
        {
            "priceChange45mPctGte4": bool(price_45m is not None and price_45m >= 4.0),
            "rolling1hMomentumDelta30mPctPointsLteNeg1pp": bool(
                momentum is not None and momentum <= -1.0
            ),
        },
        [item for item in (price_missing, momentum_missing) if item],
        {
            "priceChange45mPct": price_45m,
            "rolling1hMomentumDelta30mPctPoints": momentum,
        },
    )
    return {
        "filterId": "PathExtreme",
        **{key: value for key, value in pattern.items() if key != "patternId"},
    }


def _resolve_rvol_ratio(features: Mapping[str, Any]) -> tuple[float | None, list[str], str]:
    if "spotToFuturesRvolRatio" in features:
        ratio = _finite_number(features.get("spotToFuturesRvolRatio"))
        if ratio is None or ratio <= 0.0:
            return None, ["spotToFuturesRvolRatio"], "EXPLICIT_INVALID"
        return ratio, [], "EXPLICIT"

    spot = _finite_number(features.get("spotRvol15m"))
    futures_field = "futuresRvol15m" if "futuresRvol15m" in features else "relativeVolume15m"
    futures = _finite_number(features.get(futures_field))
    missing: list[str] = []
    if spot is None or spot <= 0.0:
        missing.append("spotRvol15m")
    if futures is None or futures <= 0.0:
        missing.append(futures_field)
    if missing:
        missing.append("spotToFuturesRvolRatio")
        return None, sorted(set(missing)), "DERIVATION_INPUT_UNAVAILABLE"
    ratio = spot / futures
    if not math.isfinite(ratio) or ratio <= 0.0:
        return None, ["spotToFuturesRvolRatio"], "DERIVED_INVALID"
    return ratio, [], f"DERIVED_FROM_spotRvol15m_AND_{futures_field}"


def _fast_rel_mismatch(features: Mapping[str, Any]) -> dict[str, Any]:
    price_1h, price_1h_missing = _required_number(features, "priceChange1hPct")
    price_45m, price_45m_missing = _required_number(features, "priceChange45mPct")
    taker, taker_missing = _required_number(features, "takerBuyShare1hPct")
    ratio, ratio_missing, ratio_source = _resolve_rvol_ratio(features)
    pattern = _pattern_result(
        "FastRelMismatch",
        {
            "priceChange1hPctGte6p5": bool(price_1h is not None and price_1h >= 6.5),
            "priceChange45mPctGte4p5": bool(price_45m is not None and price_45m >= 4.5),
            "takerBuyShare1hPctLt51": bool(taker is not None and taker < 51.0),
            "spotToFuturesRvolRatioLt1p10": bool(ratio is not None and ratio < 1.10),
        },
        [
            item
            for item in (price_1h_missing, price_45m_missing, taker_missing, *ratio_missing)
            if item
        ],
        {
            "priceChange1hPct": price_1h,
            "priceChange45mPct": price_45m,
            "takerBuyShare1hPct": taker,
            "spotToFuturesRvolRatio": ratio,
            "spotToFuturesRvolRatioSource": ratio_source,
        },
    )
    return {
        "filterId": "FastRelMismatch",
        **{key: value for key, value in pattern.items() if key != "patternId"},
    }


def evaluate_prod4(features: Mapping[str, Any] | None) -> dict[str, Any]:
    """Evaluate the frozen four-filter OR without mutating ``features``."""

    source: Mapping[str, Any] = features if isinstance(features, Mapping) else {}
    filters = [
        _conservative(source),
        _m2(source),
        _path_extreme(source),
        _fast_rel_mismatch(source),
    ]
    triggered = [item["filterId"] for item in filters if item["matched"]]
    unavailable = [
        item["filterId"] for item in filters if item["evaluationStatus"] == "INPUT_UNAVAILABLE"
    ]
    return {
        "manifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
        "manifestHash": PROD_4_FILTER_MANIFEST_HASH,
        "consumerScope": "LONG_ENTRY_ONLY",
        "fourFilterFlag": bool(triggered),
        "filtersTriggered": triggered,
        "filtersWithUnavailableInput": unavailable,
        "filters": filters,
    }


def build_prod4_candidate_contract(
    features: Mapping[str, Any] | None,
    *,
    enforcement_enabled: bool = False,
) -> dict[str, Any]:
    """Return PROD-4 evidence plus isolated consumer contracts.

    No candidate object is accepted or returned, which makes candidate deletion
    impossible inside this core.  Integrators attach this sidecar to their
    immutable canonical observation.
    """

    evaluation = evaluate_prod4(features)
    switch_enabled = enforcement_enabled is True
    desired_rejected = evaluation["fourFilterFlag"]
    effective_rejected = desired_rejected and switch_enabled
    triggered = list(evaluation["filtersTriggered"])
    evaluation.update({
        "enforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
        "enforcementEnabled": switch_enabled,
        "desiredDecision": "REJECT" if desired_rejected else "PASS",
        "effectiveDecision": (
            "REJECT"
            if effective_rejected
            else "PASS_THROUGH"
            if desired_rejected
            else "PASS"
        ),
    })
    return {
        "prod4Evaluation": evaluation,
        "longEligibility": {
            "consumerScope": "LONG_ENTRY_ONLY",
            "applicable": True,
            "enforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
            "enforcementEnabled": switch_enabled,
            "desiredEligible": not desired_rejected,
            "desiredDecision": "REJECT" if desired_rejected else "PASS",
            "eligible": not effective_rejected,
            "decision": (
                "REJECT"
                if effective_rejected
                else "PASS_THROUGH"
                if desired_rejected
                else "PASS"
            ),
            "desiredRejectedBy": triggered,
            "rejectedBy": triggered if effective_rejected else [],
            "desiredRejectionReasons": [
                f"PROD_4:{filter_id}" for filter_id in triggered
            ],
            "rejectionReasons": (
                [f"PROD_4:{filter_id}" for filter_id in triggered]
                if effective_rejected else []
            ),
            "manifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
            "manifestHash": PROD_4_FILTER_MANIFEST_HASH,
        },
        "candidateVisibility": {
            "rawCandidate": True,
            "longSignalVisible": not effective_rejected,
            "researchVisible": True,
            "reverseShortVisible": True,
        },
        "reverseShortEligibility": {
            "sourceUniverseEligible": True,
            "decision": "UNAFFECTED_BY_LONG_ENTRY_POLICIES",
        },
        "longSuppressionContext": {
            "desiredLongFiltered": desired_rejected,
            "wasLongFiltered": effective_rejected,
            "filteredByProd4": effective_rejected,
            "filteredByRolePolicy": False,
            "filtersTriggered": triggered,
            "effectiveFiltersTriggered": (
                triggered if effective_rejected else []
            ),
        },
        "isolationInvariants": {
            "canonicalCandidateRetained": True,
            "postEntryTrackingContinues": True,
            "reverseShortInputRetained": True,
            "marketEpisodeIdentityRetained": True,
        },
    }
