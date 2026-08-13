"""Pure LONG counterfactual first-touch and excursion outcomes."""

from __future__ import annotations

from math import isfinite
from typing import Any, Iterable, Mapping, Sequence


FOUR_HOURS_MS = 4 * 60 * 60 * 1000
FIFTEEN_MINUTES_MS = 15 * 60 * 1000


def _number(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid candle {name}") from exc
    if not isfinite(result):
        raise ValueError(f"invalid candle {name}")
    return result


def _normalise_candle(raw: Mapping[str, Any] | Sequence[Any]) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        open_ms = raw.get("openTimeMs", raw.get("open_time_ms", raw.get("openTime")))
        close_ms = raw.get(
            "closeTimeMs", raw.get("close_time_ms", raw.get("closeTime"))
        )
        high = raw.get("high")
        low = raw.get("low")
        close = raw.get("close")
    else:
        if len(raw) < 7:
            raise ValueError("candle sequence must use Binance kline layout")
        open_ms, high, low, close, close_ms = raw[0], raw[2], raw[3], raw[4], raw[6]
    return {
        "openTimeMs": int(open_ms),
        "closeTimeMs": int(close_ms),
        "high": _number(high, "high"),
        "low": _number(low, "low"),
        "close": _number(close, "close"),
    }


def _candles_in_range(
    candles: Iterable[Mapping[str, Any] | Sequence[Any]],
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    normalized = sorted((_normalise_candle(item) for item in candles), key=lambda x: x["openTimeMs"])
    # Excluding a candle that opened before entry avoids leaking its pre-entry
    # high/low into a delayed trade.
    return [
        item
        for item in normalized
        if item["openTimeMs"] >= start_ms and item["openTimeMs"] < end_ms
    ]


def evaluate_long_outcome(
    candles: Iterable[Mapping[str, Any] | Sequence[Any]],
    *,
    entry_time_ms: int,
    entry_price: float,
    window_ms: int = FOUR_HOURS_MS,
) -> dict[str, Any]:
    """Evaluate a fixed post-entry window independently of scanner lifecycle."""

    entry_time = int(entry_time_ms)
    price = float(entry_price)
    if entry_time < 0 or not isfinite(price) or price <= 0 or window_ms <= 0:
        raise ValueError("valid entry time, price, and window are required")
    end_ms = entry_time + int(window_ms)
    grid_aligned = entry_time % FIFTEEN_MINUTES_MS == 0
    window = _candles_in_range(candles, entry_time, end_ms)
    covered_to = max((item["closeTimeMs"] for item in window), default=None)
    # Binance close timestamps are inclusive (interval end minus one ms), while
    # some normalized fixtures use the exclusive interval boundary.
    expected_opens = (
        list(range(entry_time, end_ms, FIFTEEN_MINUTES_MS))
        if grid_aligned else []
    )
    actual_opens = [item["openTimeMs"] for item in window]
    unique = len(actual_opens) == len(set(actual_opens))
    complete = bool(
        grid_aligned
        and
        covered_to is not None
        and covered_to >= end_ms - 1
        and unique
        and actual_opens == expected_opens
    )
    if not grid_aligned:
        quality_reason = "NON_GRID_ENTRY_REQUIRES_INTRABAR_MARKET_DATA"
    elif not window:
        quality_reason = "NO_MARKET_DATA"
    elif not unique:
        quality_reason = "DUPLICATE_CANDLE"
    elif actual_opens != expected_opens:
        quality_reason = "MISSING_OR_GAPPED_CANDLE"
    elif covered_to is None or covered_to < end_ms - 1:
        quality_reason = "OUTCOME_WINDOW_INCOMPLETE"
    else:
        quality_reason = None
    outcome = {
        "entryTimeMs": entry_time,
        "entryPrice": price,
        "outcomeWindowEndMs": end_ms,
        "outcomeTrackingStatus": (
            "COMPLETE" if complete else "POLICY_OUTCOME_CENSORED"
        ),
        "coveredThroughMs": covered_to,
        "pathDataQualityStatus": "COMPLETE" if complete else "INCOMPLETE",
        "pathDataQualityReason": quality_reason,
        "causalPathResolutionStatus": (
            "EXACT_15M_CANDLE_PATH"
            if grid_aligned else "INTRABAR_MARKET_DATA_REQUIRED"
        ),
        "entryTimeGridAligned15m": grid_aligned,
        "liveEvidenceEligible": grid_aligned,
        "expectedCandleCount": (
            len(expected_opens) if grid_aligned else None
        ),
        "evaluatedCandleCount": len(window),
        "MFE_FROM_HYPOTHETICAL_ENTRY": None,
        "MAE_FROM_HYPOTHETICAL_ENTRY": None,
        "TP3_BEFORE_SL3_FROM_HYPOTHETICAL_ENTRY": False,
        "SL3_BEFORE_TP3_FROM_HYPOTHETICAL_ENTRY": False,
        "MFE_GE_1_FROM_HYPOTHETICAL_ENTRY": False,
        "MFE_GE_3_FROM_HYPOTHETICAL_ENTRY": False,
        "MAE_LE_NEG_5_FROM_HYPOTHETICAL_ENTRY": False,
        "MAE_LE_NEG_10_FROM_HYPOTHETICAL_ENTRY": False,
        "firstTouchOutcome": None,
    }
    if not grid_aligned or not window:
        return outcome
    mfe = max(0.0, (max(item["high"] for item in window) / price - 1.0) * 100.0)
    mae = min(0.0, (min(item["low"] for item in window) / price - 1.0) * 100.0)
    tp_price = price * 1.03
    sl_price = price * 0.97
    first_touch = None
    for candle in window:
        tp = candle["high"] >= tp_price
        sl = candle["low"] <= sl_price
        if tp and sl:
            first_touch = "AMBIGUOUS_SAME_CANDLE"
            break
        if tp:
            first_touch = "TP3_BEFORE_SL3"
            break
        if sl:
            first_touch = "SL3_BEFORE_TP3"
            break
    outcome.update(
        {
            "MFE_FROM_HYPOTHETICAL_ENTRY": mfe if complete else None,
            "MAE_FROM_HYPOTHETICAL_ENTRY": mae if complete else None,
            "TP3_BEFORE_SL3_FROM_HYPOTHETICAL_ENTRY": first_touch
            == "TP3_BEFORE_SL3",
            "SL3_BEFORE_TP3_FROM_HYPOTHETICAL_ENTRY": first_touch
            == "SL3_BEFORE_TP3",
            "MFE_GE_1_FROM_HYPOTHETICAL_ENTRY": complete and mfe >= 1.0,
            "MFE_GE_3_FROM_HYPOTHETICAL_ENTRY": complete and mfe >= 3.0,
            "MAE_LE_NEG_5_FROM_HYPOTHETICAL_ENTRY": complete and mae <= -5.0,
            "MAE_LE_NEG_10_FROM_HYPOTHETICAL_ENTRY": complete and mae <= -10.0,
            "firstTouchOutcome": first_touch or "NEITHER",
        }
    )
    return outcome


def _rename_as_original(outcome: Mapping[str, Any]) -> dict[str, Any]:
    replacements = {
        "MFE_FROM_HYPOTHETICAL_ENTRY": "MFE_FROM_SIGNAL",
        "MAE_FROM_HYPOTHETICAL_ENTRY": "MAE_FROM_SIGNAL",
        "TP3_BEFORE_SL3_FROM_HYPOTHETICAL_ENTRY": "TP3_BEFORE_SL3_FROM_SIGNAL",
        "SL3_BEFORE_TP3_FROM_HYPOTHETICAL_ENTRY": "SL3_BEFORE_TP3_FROM_SIGNAL",
        "MFE_GE_1_FROM_HYPOTHETICAL_ENTRY": "MFE_GE_1_FROM_SIGNAL",
        "MFE_GE_3_FROM_HYPOTHETICAL_ENTRY": "MFE_GE_3_FROM_SIGNAL",
        "MAE_LE_NEG_5_FROM_HYPOTHETICAL_ENTRY": "MAE_LE_NEG_5_FROM_SIGNAL",
        "MAE_LE_NEG_10_FROM_HYPOTHETICAL_ENTRY": "MAE_LE_NEG_10_FROM_SIGNAL",
    }
    return {replacements.get(key, key): value for key, value in outcome.items()}


def evaluate_original_and_delayed(
    episode: Mapping[str, Any],
    candles: Iterable[Mapping[str, Any] | Sequence[Any]],
) -> dict[str, Any]:
    """Return original-entry, delayed-entry, and missed-before-release outcomes."""

    # Normalize once because callers commonly provide generators.
    candle_list = list(candles)
    original = _rename_as_original(
        evaluate_long_outcome(
            candle_list,
            entry_time_ms=int(episode["signalTimeMs"]),
            entry_price=float(episode["signalPrice"]),
        )
    )
    force_watch_baseline = None
    force_watch_time = episode.get("firstForceWatchBlockAtMs")
    force_watch_price = episode.get("firstForceWatchBlockPrice")
    if force_watch_time is not None and force_watch_price is not None:
        force_watch_baseline = evaluate_long_outcome(
            candle_list,
            entry_time_ms=int(force_watch_time),
            entry_price=float(force_watch_price),
        )
    delayed = None
    delayed_time = episode.get("firstHypotheticalEntryAtMs")
    delayed_price = episode.get("firstHypotheticalEntryPrice")
    if delayed_time is not None and delayed_price is not None:
        delayed = evaluate_long_outcome(
            candle_list,
            entry_time_ms=int(delayed_time),
            entry_price=float(delayed_price),
        )
    pass_time = episode.get("firstPolicyPassAtMs")
    missed_start_time = (
        int(force_watch_time)
        if force_watch_time is not None else int(episode["signalTimeMs"])
    )
    missed_start_price = (
        float(force_watch_price)
        if force_watch_price is not None else float(episode["signalPrice"])
    )
    missed = _pre_release_metrics(
        candle_list,
        signal_time_ms=missed_start_time,
        signal_price=missed_start_price,
        release_time_ms=None if pass_time is None else int(pass_time),
    )
    if (
        pass_time is None
        and episode.get("wouldNeverReleaseWithinLifecycle") is True
        and force_watch_baseline is not None
        and force_watch_baseline.get("outcomeTrackingStatus") == "COMPLETE"
    ):
        # A natural terminal no-release path is fully observable through the
        # frozen 4h FORCE_WATCH baseline.  End-of-data closure never sets the
        # natural flag, so it remains censored rather than looking successful.
        baseline_mfe = force_watch_baseline["MFE_FROM_HYPOTHETICAL_ENTRY"]
        baseline_mae = force_watch_baseline["MAE_FROM_HYPOTHETICAL_ENTRY"]
        missed.update({
            "mfeBeforePolicyPass": baseline_mfe,
            "maeBeforePolicyPass": baseline_mae,
            "tp1TouchedBeforePolicyPass": baseline_mfe >= 1.0,
            "tp2TouchedBeforePolicyPass": baseline_mfe >= 2.0,
            "tp3TouchedBeforePolicyPass": baseline_mfe >= 3.0,
            "prePolicyPassPathStatus": "COMPLETE",
            "prePolicyPassPathReason": (
                "NATURAL_NO_RELEASE_USES_FORCE_WATCH_BASELINE_4H"
            ),
            "prePolicyPassExpectedCandleCount": force_watch_baseline.get(
                "expectedCandleCount"
            ),
            "prePolicyPassEvaluatedCandleCount": force_watch_baseline.get(
                "evaluatedCandleCount"
            ),
        })
    return {
        "originalEntryOutcome": original,
        "forceWatchBaselineOutcome": force_watch_baseline,
        "forceWatchBaselineEntryAnchorValid": (
            force_watch_baseline is not None
            and force_watch_time is not None
            and force_watch_price is not None
            and int(force_watch_baseline["entryTimeMs"])
            == int(force_watch_time)
            and float(force_watch_baseline["entryPrice"])
            == float(force_watch_price)
        ),
        "delayedEntryOutcome": delayed,
        "delayedOutcomeEntryAnchorValid": (
            delayed is None
            or (
                int(delayed["entryTimeMs"]) == int(delayed_time)
                and float(delayed["entryPrice"]) == float(delayed_price)
            )
        ),
        **missed,
    }


def _pre_release_metrics(
    candles: Iterable[Mapping[str, Any] | Sequence[Any]],
    *,
    signal_time_ms: int,
    signal_price: float,
    release_time_ms: int | None,
) -> dict[str, Any]:
    result = {
        "mfeBeforePolicyPass": None,
        "maeBeforePolicyPass": None,
        "tp1TouchedBeforePolicyPass": None,
        "tp2TouchedBeforePolicyPass": None,
        "tp3TouchedBeforePolicyPass": None,
        "prePolicyPassPathStatus": "POLICY_OUTCOME_CENSORED",
        "prePolicyPassPathReason": "NO_POLICY_PASS",
        "prePolicyPassExpectedCandleCount": None,
        "prePolicyPassEvaluatedCandleCount": 0,
    }
    if release_time_ms is None:
        return result
    if release_time_ms <= signal_time_ms:
        result.update({
            "mfeBeforePolicyPass": 0.0,
            "maeBeforePolicyPass": 0.0,
            "tp1TouchedBeforePolicyPass": False,
            "tp2TouchedBeforePolicyPass": False,
            "tp3TouchedBeforePolicyPass": False,
            "prePolicyPassPathStatus": "COMPLETE",
            "prePolicyPassPathReason": None,
            "prePolicyPassExpectedCandleCount": 0,
            "prePolicyPassEvaluatedCandleCount": 0,
        })
        return result
    if (
        signal_time_ms % FIFTEEN_MINUTES_MS != 0
        or release_time_ms % FIFTEEN_MINUTES_MS != 0
    ):
        result.update({
            "prePolicyPassPathReason": (
                "NON_GRID_PATH_REQUIRES_INTRABAR_MARKET_DATA"
            ),
            "prePolicyPassExpectedCandleCount": None,
            "prePolicyPassEvaluatedCandleCount": 0,
        })
        return result
    window = _candles_in_range(candles, signal_time_ms, release_time_ms)
    expected_opens = list(range(
        signal_time_ms, release_time_ms, FIFTEEN_MINUTES_MS
    ))
    actual_opens = [item["openTimeMs"] for item in window]
    result["prePolicyPassExpectedCandleCount"] = len(expected_opens)
    result["prePolicyPassEvaluatedCandleCount"] = len(window)
    if not window or actual_opens != expected_opens:
        result["prePolicyPassPathReason"] = (
            "NO_MARKET_DATA" if not window else "MISSING_OR_GAPPED_CANDLE"
        )
        return result
    mfe = max(
        0.0,
        (max(item["high"] for item in window) / signal_price - 1.0) * 100.0,
    )
    mae = min(
        0.0,
        (min(item["low"] for item in window) / signal_price - 1.0) * 100.0,
    )
    result.update(
        {
            "mfeBeforePolicyPass": mfe,
            "maeBeforePolicyPass": mae,
            "tp1TouchedBeforePolicyPass": mfe >= 1.0,
            "tp2TouchedBeforePolicyPass": mfe >= 2.0,
            "tp3TouchedBeforePolicyPass": mfe >= 3.0,
            "prePolicyPassPathStatus": "COMPLETE",
            "prePolicyPassPathReason": None,
        }
    )
    return result
