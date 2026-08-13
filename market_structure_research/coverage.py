from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from market_structure.candles import coerce_candle
from market_structure.models import Candle

from .models import TimeframeCoverage


DAY_MS = 86_400_000
INTERVAL_MS = {"15m": 15 * 60_000, "1h": 60 * 60_000, "4h": 4 * 60 * 60_000}
TARGET_PCTS = (1, 2, 3, 5)
BUCKETS = (
    ("RECENT", 0, 30),
    ("OLDER_30_60", 30, 60),
    ("OLDER_60_90", 60, 90),
    ("OLDER_90_180", 90, 180),
)


def _raw_candles(
    values: Iterable[Candle | Sequence[Any] | Mapping[str, Any]],
) -> tuple[list[Candle], bool]:
    """Coerce deterministically while retaining leakage/data-error evidence."""

    candles: list[Candle] = []
    data_error = False
    by_open: dict[int, Candle] = {}
    for value in values:
        try:
            candle = coerce_candle(value)  # type: ignore[arg-type]
        except (KeyError, TypeError, ValueError):
            data_error = True
            continue
        existing = by_open.get(candle.open_time_ms)
        if existing is not None and existing != candle:
            data_error = True
            continue
        by_open[candle.open_time_ms] = candle
    candles.extend(by_open[key] for key in sorted(by_open))
    return candles, data_error


def build_timeframe_coverage(
    candles: Iterable[Candle | Sequence[Any] | Mapping[str, Any]],
    *,
    timeframe: str,
    analysis_time_ms: int,
    requested_start_ms: int | None,
    listing_start_ms: int | None,
) -> tuple[TimeframeCoverage, tuple[Candle, ...]]:
    if timeframe not in INTERVAL_MS:
        raise ValueError(f"Desteklenmeyen research timeframe: {timeframe}")
    interval_ms = INTERVAL_MS[timeframe]
    values = list(candles)
    resolved, coercion_error = _raw_candles(values)
    duration_errors = sum(
        item.close_time_ms - item.open_time_ms + 1 != interval_ms
        for item in resolved
    )
    alignment_errors = sum(
        item.open_time_ms % interval_ms != 0 for item in resolved
    )
    invalid_listing_boundary = bool(
        listing_start_ms is not None and int(listing_start_ms) > analysis_time_ms
    )
    data_error = bool(
        coercion_error or duration_errors or alignment_errors
        or invalid_listing_boundary
    )
    future_leakage = any(
        item.open_time_ms >= analysis_time_ms
        or item.close_time_ms + 1 > analysis_time_ms
        for item in resolved
    )
    causal_all = tuple(
        item for item in resolved
        if item.open_time_ms < analysis_time_ms
        and item.close_time_ms + 1 <= analysis_time_ms
    )
    requested_start_ms = (
        None if requested_start_ms is None else int(requested_start_ms)
    )
    listing_start_ms = None if listing_start_ms is None else int(listing_start_ms)
    listing_boundary_dominates = bool(
        listing_start_ms is not None
        and (
            requested_start_ms is None
            or listing_start_ms >= requested_start_ms
        )
    )
    raw_effective_start = requested_start_ms
    if listing_boundary_dominates:
        # The first exchange candle may contain the exact onboard timestamp.
        # Include that grid candle; there can be no pre-listing trades for the
        # symbol even though its open time precedes listingStartMs.
        effective_start = (
            int(listing_start_ms) // interval_ms
        ) * interval_ms
    elif raw_effective_start is None:
        effective_start = None
    else:
        # A research-policy boundary must not silently consume an older candle.
        effective_start = (
            (raw_effective_start + interval_ms - 1) // interval_ms
        ) * interval_ms
    expected_end = analysis_time_ms - (analysis_time_ms % interval_ms)
    causal = tuple(
        item for item in causal_all
        if effective_start is None or item.open_time_ms >= effective_start
    )
    actual_start = causal[0].open_time_ms if causal else None
    coverage_end = causal[-1].close_time_ms + 1 if causal else None
    missing_internal = sum(
        max(0, (current.open_time_ms - previous.open_time_ms) // interval_ms - 1)
        for previous, current in zip(causal, causal[1:])
        if current.open_time_ms - previous.open_time_ms != interval_ms
    )
    expected_interval_count = (
        0
        if effective_start is None
        else max(0, (expected_end - effective_start) // interval_ms)
    )
    naturally_empty_requested_range = bool(
        effective_start is not None
        and effective_start >= expected_end
        and not causal
    )
    missing_prefix = (
        expected_interval_count
        if actual_start is None
        else (
            0
            if effective_start is None
            else max(0, (actual_start - effective_start) // interval_ms)
        )
    )
    missing_suffix = (
        0
        if coverage_end is None
        else max(0, (expected_end - coverage_end) // interval_ms)
    )
    missing_intervals = missing_prefix + missing_internal + missing_suffix

    aligned_listing_start = (
        None
        if listing_start_ms is None
        else (listing_start_ms // interval_ms) * interval_ms
    )
    begins_at_listing = bool(
        aligned_listing_start is not None
        and (
            (
                actual_start is not None
                and actual_start == aligned_listing_start
            )
            or (
                naturally_empty_requested_range
                and effective_start == aligned_listing_start
            )
        )
    )
    policy_boundary_applied = bool(
        requested_start_ms is not None
        and requested_start_ms > 0
        and (
            listing_start_ms is None
            or requested_start_ms > listing_start_ms
        )
    )
    truncated_by_policy = policy_boundary_applied
    listing_boundary_applied = bool(
        aligned_listing_start is not None
        and effective_start == aligned_listing_start
    )
    truncated_by_listing = bool(
        requested_start_ms is not None
        and listing_start_ms is not None
        and requested_start_ms < listing_start_ms
    )
    requested_range_complete = bool(
        effective_start is not None
        and (
            naturally_empty_requested_range
            or (
                coverage_end == expected_end
                and actual_start == effective_start
            )
        )
        and missing_intervals == 0
        and not future_leakage
        and not data_error
    )
    truncated_by_data = bool(
        not requested_range_complete
        and effective_start is not None
        and effective_start < expected_end
        and not future_leakage
    )
    exhaustive = bool(
        begins_at_listing
        and not truncated_by_policy
        and requested_range_complete
    )

    if future_leakage:
        status = "ERROR"
    elif data_error:
        status = "ERROR"
    elif not causal and not requested_range_complete:
        status = "MISSING"
    elif not requested_range_complete:
        status = "PARTIAL"
    else:
        status = "AVAILABLE"
    coverage_days = (
        0.0
        if actual_start is None or coverage_end is None
        else max(0.0, (coverage_end - actual_start) / DAY_MS)
    )
    return TimeframeCoverage(
        history_requested_start_ms=requested_start_ms,
        history_effective_requested_start_ms=effective_start,
        history_actual_start_ms=actual_start,
        history_coverage_end_ms=coverage_end,
        history_expected_end_ms=expected_end,
        history_coverage_days=coverage_days,
        history_coverage_bars=len(causal),
        requested_lookback_days=(
            0.0
            if requested_start_ms is None
            else max(0.0, (analysis_time_ms - requested_start_ms) / DAY_MS)
        ),
        listing_start_ms=listing_start_ms,
        history_truncated_by_policy=truncated_by_policy,
        history_truncated_by_listing=truncated_by_listing,
        history_truncated_by_data=truncated_by_data,
        history_policy_boundary_applied=policy_boundary_applied,
        listing_boundary_applied=listing_boundary_applied,
        history_exhaustive_from_listing=exhaustive,
        requested_range_complete=requested_range_complete,
        future_leakage_detected=future_leakage,
        data_error_detected=data_error,
        interval_duration_error_count=duration_errors,
        epoch_alignment_error_count=alignment_errors,
        missing_prefix_interval_count=missing_prefix,
        missing_internal_interval_count=missing_internal,
        missing_suffix_interval_count=missing_suffix,
        missing_interval_count=missing_intervals,
        status=status,
    ), causal


def build_history_coverage_context(
    *,
    candles_by_timeframe: Mapping[str, Iterable[Any]],
    analysis_time_ms: int,
    requested_start_ms_by_timeframe: Mapping[str, int | None],
    listing_start_ms: int | None,
) -> tuple[dict[str, Any], dict[str, tuple[Candle, ...]]]:
    coverages: dict[str, TimeframeCoverage] = {}
    causal: dict[str, tuple[Candle, ...]] = {}
    for timeframe in ("15m", "1h", "4h"):
        coverage, resolved = build_timeframe_coverage(
            candles_by_timeframe.get(timeframe, ()),
            timeframe=timeframe,
            analysis_time_ms=analysis_time_ms,
            requested_start_ms=requested_start_ms_by_timeframe.get(timeframe),
            listing_start_ms=listing_start_ms,
        )
        coverages[timeframe] = coverage
        causal[timeframe] = resolved

    future_leakage = any(item.future_leakage_detected for item in coverages.values())
    any_error = any(item.status == "ERROR" for item in coverages.values())
    partial = any(
        item.status in {"MISSING", "PARTIAL"} for item in coverages.values()
    )
    context = {
        "status": "ERROR" if any_error else ("PARTIAL" if partial else "AVAILABLE"),
        "classificationUsable": not any_error and not future_leakage,
        "futureLeakageDetected": future_leakage,
        "listingStartMs": listing_start_ms,
        "historyExhaustiveFromListing": bool(
            coverages["1h"].history_exhaustive_from_listing
            or (
                coverages["4h"].history_exhaustive_from_listing
                and coverages["1h"].requested_range_complete
            )
        ),
        "requestedRangeCompleteByTimeframe": {
            timeframe: coverages[timeframe].requested_range_complete
            for timeframe in ("15m", "1h", "4h")
        },
        "coverage15m": coverages["15m"].to_dict(),
        "coverage1h": coverages["1h"].to_dict(),
        "coverage4h": coverages["4h"].to_dict(),
    }
    return context, causal


def build_observed_history_range(
    candles: Sequence[Candle],
    *,
    analysis_time_ms: int,
    entry_price: float,
    history_exhaustive_from_listing: bool,
    known_before_ms: int | None = None,
) -> dict[str, Any]:
    known_before_ms = (
        analysis_time_ms if known_before_ms is None else int(known_before_ms)
    )
    candles = tuple(
        item for item in candles
        if item.close_time_ms + 1 <= known_before_ms
    )
    if not candles:
        return {
            "observedHistoryHighBeforeSignal": None,
            "observedHistoryLowBeforeSignal": None,
            "observedHistoryStartMs": None,
            "observedHistoryEndMs": None,
            "knownBeforeSignalMs": known_before_ms,
            "observedHistoryBars": 0,
            "observedHistoryDays": 0.0,
            "allTimeHighKnown": False,
            **{
                field: None
                for pct in TARGET_PCTS
                for field in (
                    f"tp{pct}Price", f"tp{pct}AboveObservedHigh",
                    f"tp{pct}VsObservedHighPct",
                )
            },
            "entryAboveObservedHigh": None,
            "entryVsObservedHighPct": None,
        }
    observed_high = max(item.high for item in candles)
    observed_low = min(item.low for item in candles)

    def relation(price: float) -> tuple[bool, float]:
        return price > observed_high, (price - observed_high) / observed_high * 100.0

    entry_above, entry_pct = relation(entry_price)
    result: dict[str, Any] = {
        "observedHistoryHighBeforeSignal": observed_high,
        "observedHistoryLowBeforeSignal": observed_low,
        # Compact aliases used by the flattened export contract.
        "observedHistoryHigh": observed_high,
        "observedHistoryLow": observed_low,
        "observedHistoryStartMs": candles[0].open_time_ms,
        "observedHistoryEndMs": candles[-1].close_time_ms + 1,
        "knownBeforeSignalMs": known_before_ms,
        "observedHistoryBars": len(candles),
        "observedHistoryDays": max(
            0.0, (known_before_ms - candles[0].open_time_ms) / DAY_MS
        ),
        "allTimeHighKnown": bool(history_exhaustive_from_listing),
        "entryAboveObservedHigh": entry_above,
        "entryVsObservedHighPct": entry_pct,
    }
    for pct in TARGET_PCTS:
        price = entry_price * (1.0 + pct / 100.0)
        above, distance = relation(price)
        result[f"tp{pct}Price"] = price
        result[f"tp{pct}AboveObservedHigh"] = above
        result[f"tp{pct}VsObservedHighPct"] = distance
    return result


def _bucket_interaction(
    candles: Sequence[Candle],
    *,
    analysis_time_ms: int,
    corridor_low: float,
    corridor_high: float,
    minimum_age_days: int,
    maximum_age_days: int,
) -> dict[str, Any]:
    inside_times: list[int] = []
    episodes = 0
    previous_inside = False
    previous_open_time_ms: int | None = None
    bucket_bars = 0
    for candle in candles:
        age_days = (analysis_time_ms - (candle.close_time_ms + 1)) / DAY_MS
        if not (minimum_age_days <= age_days < maximum_age_days):
            continue
        if (
            previous_open_time_ms is not None
            and candle.open_time_ms - previous_open_time_ms != INTERVAL_MS["1h"]
        ):
            previous_inside = False
        bucket_bars += 1
        inside = candle.high >= corridor_low and candle.low <= corridor_high
        if inside:
            inside_times.append(candle.close_time_ms + 1)
            if not previous_inside:
                episodes += 1
        previous_inside = inside
        previous_open_time_ms = candle.open_time_ms
    last_time = inside_times[-1] if inside_times else None
    return {
        "searchedBarCount": bucket_bars,
        "hasTradedInCorridor": bool(inside_times),
        "tradedBarCount": len(inside_times),
        "distinctTradingEpisodes": episodes,
        "firstTradedAtMs": inside_times[0] if inside_times else None,
        "lastTradedAtMs": last_time,
        "lastTradedAgeDays": (
            None if last_time is None else (analysis_time_ms - last_time) / DAY_MS
        ),
    }


def build_historical_price_coverage(
    candles_1h: Sequence[Candle],
    *,
    analysis_time_ms: int,
    entry_price: float,
) -> dict[str, Any]:
    targets: dict[str, Any] = {}
    for pct in TARGET_PCTS:
        target_price = entry_price * (1.0 + pct / 100.0)
        buckets = {
            label: _bucket_interaction(
                candles_1h,
                analysis_time_ms=analysis_time_ms,
                corridor_low=entry_price,
                corridor_high=target_price,
                minimum_age_days=start,
                maximum_age_days=end,
            )
            for label, start, end in BUCKETS
        }
        older = [value for label, value in buckets.items() if label != "RECENT"]
        older_aggregate = _bucket_interaction(
            candles_1h,
            analysis_time_ms=analysis_time_ms,
            corridor_low=entry_price,
            corridor_high=target_price,
            minimum_age_days=30,
            maximum_age_days=180,
        )
        traded_times = [
            value["lastTradedAtMs"] for value in older
            if value["lastTradedAtMs"] is not None
        ]
        targets[f"tp{pct}"] = {
            "targetPct": float(pct),
            "targetPrice": target_price,
            "corridorLow": entry_price,
            "corridorHigh": target_price,
            "buckets": buckets,
            "hasOlderPriceCoverage": any(
                value["hasTradedInCorridor"] for value in older
            ),
            "olderTradedBarCount": sum(value["tradedBarCount"] for value in older),
            # Computed over the whole 30–180d interval so one continuous visit
            # crossing a 60/90d reporting boundary is not double-counted.
            "olderDistinctTradingEpisodes": older_aggregate[
                "distinctTradingEpisodes"
            ],
            "lastOlderTradedAtMs": max(traded_times) if traded_times else None,
        }
    return {
        "basis": "ONE_HOUR_CANDLE_RANGE_INTERSECTION",
        "recentBucketDecisionFacing": False,
        "targets": targets,
    }
