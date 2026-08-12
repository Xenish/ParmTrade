from __future__ import annotations

from collections.abc import Sequence

from .config import TimeframeConfig
from .indicators import atr_at_index, candle_rvol
from .models import (
    Candle,
    FVGDirection,
    FVGStatus,
    FairValueGap,
    ImbalanceObservation,
    ImbalanceRelevanceStatus,
    ImbalanceType,
    Pivot,
    PivotKind,
    RawImbalanceCandidate,
)
from .pivots import detect_pivots


FORMATION_LOOKBACK_BARS = 20


def _percentile_rank(value: float | None, population: list[float | None]) -> float | None:
    if value is None or not population or any(item is None for item in population):
        return None
    resolved = [float(item) for item in population if item is not None]
    return sum(item <= float(value) for item in resolved) / len(resolved) * 100.0


def _b_candle_formation_context(
    candles: Sequence[Candle], b_index: int
) -> dict[str, float | bool | None]:
    start = b_index - FORMATION_LOOKBACK_BARS
    if start < 0:
        return {
            "b_candle_previous_20_high": None,
            "b_candle_previous_20_low": None,
            "b_candle_range_percentile_20": None,
            "b_candle_volume_percentile_20": None,
            "b_candle_breaks_previous_20_high": None,
            "b_candle_breaks_previous_20_low": None,
            "b_candle_closes_through_previous_20_high": None,
            "b_candle_closes_through_previous_20_low": None,
        }
    previous = candles[start:b_index]
    b = candles[b_index]
    previous_high = max(item.high for item in previous)
    previous_low = min(item.low for item in previous)
    return {
        "b_candle_previous_20_high": previous_high,
        "b_candle_previous_20_low": previous_low,
        "b_candle_range_percentile_20": _percentile_rank(
            b.high - b.low,
            [item.high - item.low for item in previous],
        ),
        "b_candle_volume_percentile_20": _percentile_rank(
            b.quote_volume,
            [item.quote_volume for item in previous],
        ),
        "b_candle_breaks_previous_20_high": b.high > previous_high,
        "b_candle_breaks_previous_20_low": b.low < previous_low,
        "b_candle_closes_through_previous_20_high": b.close > previous_high,
        "b_candle_closes_through_previous_20_low": b.close < previous_low,
    }


def _interval_union_length(intervals: list[tuple[float, float]]) -> float:
    """Return the union length of positive-width intervals."""

    cleaned = sorted((low, high) for low, high in intervals if high > low)
    if not cleaned:
        return 0.0
    total = 0.0
    current_low, current_high = cleaned[0]
    for low, high in cleaned[1:]:
        if low <= current_high:
            current_high = max(current_high, high)
        else:
            total += current_high - current_low
            current_low, current_high = low, high
    return total + (current_high - current_low)


def _origin_cleanliness_evidence(
    candles: Sequence[Candle],
    index: int,
    *,
    direction: FVGDirection,
    lower: float,
    upper: float,
    pivots: Sequence[Pivot],
) -> dict[str, object]:
    """Creation-time evidence for whether the gap band was already traded.

    The scope is structural rather than a fitted N-bar lookback: for bullish
    gaps we start at the last *confirmed* swing low before candle A; for
    bearish gaps we use the last confirmed swing high. Only candles strictly
    before A are inspected, so the evidence is knowable when the candidate is
    created and cannot use the formation candles themselves.

    Any strict overlap with the open gap interval marks the leg PRETRADED.
    Boundary-only contact does not count. ``originPriorOverlapPct`` is the
    union coverage of the gap band by those prior candle ranges, not a quality
    threshold and not part of classification.
    """

    a_index = index - 2
    required_kind = PivotKind.LOW if direction is FVGDirection.BULLISH else PivotKind.HIGH
    eligible = [
        pivot for pivot in pivots
        if pivot.kind is required_kind and pivot.pivot_index < a_index
    ]
    if not eligible:
        return {
            "origin_cleanliness": "UNKNOWN",
            "origin_anchor_pivot_id": None,
            "origin_anchor_pivot_time_ms": None,
            "origin_prior_overlap_count": None,
            "origin_prior_wick_overlap_count": None,
            "origin_prior_body_overlap_count": None,
            "origin_prior_overlap_pct": None,
        }

    anchor_pivot = max(
        eligible,
        key=lambda pivot: (pivot.pivot_index, pivot.confirmed_at_ms, pivot.pivot_id),
    )
    overlap_count = 0
    wick_overlap_count = 0
    body_overlap_count = 0
    overlap_intervals: list[tuple[float, float]] = []
    eps = 1e-15

    for candle in candles[anchor_pivot.pivot_index:a_index]:
        range_low = max(lower, candle.low)
        range_high = min(upper, candle.high)
        range_overlap = max(0.0, range_high - range_low)
        if range_overlap <= eps:
            continue
        overlap_count += 1
        overlap_intervals.append((range_low, range_high))

        body_low = min(candle.open, candle.close)
        body_high = max(candle.open, candle.close)
        body_overlap = max(0.0, min(upper, body_high) - max(lower, body_low))
        if body_overlap > eps:
            body_overlap_count += 1
        if range_overlap - body_overlap > eps:
            wick_overlap_count += 1

    width = upper - lower
    overlap_pct = None
    if width > 0:
        overlap_pct = min(100.0, max(0.0, _interval_union_length(overlap_intervals) / width * 100.0))

    return {
        "origin_cleanliness": "CLEAN" if overlap_count == 0 else "PRETRADED",
        "origin_anchor_pivot_id": anchor_pivot.pivot_id,
        "origin_anchor_pivot_time_ms": anchor_pivot.pivot_time_ms,
        "origin_prior_overlap_count": overlap_count,
        "origin_prior_wick_overlap_count": wick_overlap_count,
        "origin_prior_body_overlap_count": body_overlap_count,
        "origin_prior_overlap_pct": overlap_pct,
    }


def _raw_candidate(
    candles: Sequence[Candle],
    index: int,
    *,
    timeframe: str,
    config: TimeframeConfig,
    direction: FVGDirection,
    lower: float,
    upper: float,
    pivots: Sequence[Pivot],
) -> RawImbalanceCandidate:
    a, b, c = candles[index - 2], candles[index - 1], candles[index]
    width = upper - lower
    atr = atr_at_index(candles, index, config.atr_period)
    middle_rvol = candle_rvol(candles, index - 1, config.fvg_rvol_lookback)

    width_atr = None if atr is None or atr <= 0 else width / atr
    body_atr = None if atr is None or atr <= 0 else abs(b.close - b.open) / atr
    range_atr = None if atr is None or atr <= 0 else (b.high - b.low) / atr
    direction_aligned = (
        (direction is FVGDirection.BULLISH and b.close > b.open)
        or (direction is FVGDirection.BEARISH and b.close < b.open)
    )

    if atr is None or atr <= 0:
        displacement_atr = None
    elif direction is FVGDirection.BULLISH:
        displacement_atr = max(0.0, c.close - a.close) / atr
    else:
        displacement_atr = max(0.0, a.close - c.close) / atr

    gap_to_displacement_ratio = None
    if displacement_atr is not None and displacement_atr > 0 and width_atr is not None:
        gap_to_displacement_ratio = width_atr / displacement_atr

    origin_evidence = _origin_cleanliness_evidence(
        candles, index, direction=direction, lower=lower, upper=upper, pivots=pivots
    )
    short = "BULL" if direction is FVGDirection.BULLISH else "BEAR"
    return RawImbalanceCandidate(
        candidate_id=f"{timeframe}:RAW_IMBALANCE:{short}:{a.open_time_ms}:{c.open_time_ms}",
        timeframe=timeframe,
        direction=direction,
        lower=lower,
        upper=upper,
        created_from_a_open_time_ms=a.open_time_ms,
        created_from_b_open_time_ms=b.open_time_ms,
        created_from_c_open_time_ms=c.open_time_ms,
        available_at_ms=c.close_time_ms + 1,
        creation_index=index,
        width_pct=width / c.close * 100,
        width_atr=width_atr,
        atr_at_creation=atr,
        middle_candle_body_atr=body_atr,
        middle_candle_range_atr=range_atr,
        middle_candle_rvol=middle_rvol,
        middle_candle_direction_aligned=direction_aligned,
        displacement_atr=displacement_atr,
        gap_to_displacement_ratio=gap_to_displacement_ratio,
        **_b_candle_formation_context(candles, index - 1),
        **origin_evidence,
    )


def detect_raw_imbalance_candidates(
    candles: Sequence[Candle],
    *,
    timeframe: str,
    config: TimeframeConfig,
    analysis_time_ms: int,
    pivots: Sequence[Pivot] | None = None,
) -> list[RawImbalanceCandidate]:
    """Detect pure 3-candle mathematical gaps with no quality threshold."""

    candidates: list[RawImbalanceCandidate] = []
    resolved_pivots = pivots if pivots is not None else detect_pivots(
        candles, timeframe=timeframe, config=config, analysis_time_ms=analysis_time_ms
    )
    for index in range(2, len(candles)):
        c = candles[index]
        if c.close_time_ms + 1 > analysis_time_ms:
            continue
        a = candles[index - 2]
        if a.high < c.low:
            candidates.append(
                _raw_candidate(
                    candles,
                    index,
                    timeframe=timeframe,
                    config=config,
                    direction=FVGDirection.BULLISH,
                    lower=a.high,
                    upper=c.low,
                    pivots=resolved_pivots,
                )
            )
        if a.low > c.high:
            candidates.append(
                _raw_candidate(
                    candles,
                    index,
                    timeframe=timeframe,
                    config=config,
                    direction=FVGDirection.BEARISH,
                    lower=c.high,
                    upper=a.low,
                    pivots=resolved_pivots,
                )
            )
    return sorted(candidates, key=lambda item: (item.available_at_ms, item.candidate_id))


def assess_raw_imbalance(
    candidate: RawImbalanceCandidate,
    *,
    config: TimeframeConfig,
) -> dict[str, object]:
    """Return transparent provisional semantic evidence for one raw gap.

    The classifier deliberately avoids fitted ATR/body cutoffs.  Relations such
    as "gap covers at least the residual non-gap displacement" are structural
    geometry statements.  RVOL=1.0 is used only as the definition-level
    participation baseline (above/below its own lookback average), not an
    outcome-optimized threshold.
    """

    _ = config
    width = candidate.width_atr
    body = candidate.middle_candle_body_atr
    range_atr = candidate.middle_candle_range_atr
    displacement = candidate.displacement_atr
    rvol = candidate.middle_candle_rvol

    metrics_available = all(value is not None for value in (width, body, range_atr, displacement))
    direction_aligned = bool(candidate.middle_candle_direction_aligned)
    positive_body = bool(body is not None and body > 0)
    positive_range = bool(range_atr is not None and range_atr > 0)
    positive_displacement = bool(displacement is not None and displacement > 0)
    displacement_covers_gap = bool(
        width is not None and displacement is not None and displacement > width
    )
    body_covers_gap = bool(width is not None and body is not None and body >= width)

    # Decompose the net formation displacement into gap + residual movement.
    # A macro void is gap-dominant when the gap itself is at least as large as
    # the remaining non-gap displacement. This is a scale-free relationship.
    residual_displacement = None
    gap_dominates_residual = False
    if width is not None and displacement is not None:
        residual_displacement = max(0.0, displacement - width)
        gap_dominates_residual = width >= residual_displacement

    participation_above_baseline = None if rvol is None else rvol >= 1.0

    evidence: dict[str, object] = {
        "metricsAvailable": metrics_available,
        "directionAligned": direction_aligned,
        "positiveBody": positive_body,
        "positiveRange": positive_range,
        "positiveDisplacement": positive_displacement,
        "displacementCoversGap": displacement_covers_gap,
        "bodyCoversGap": body_covers_gap,
        "gapDominatesResidualDisplacement": gap_dominates_residual,
        "residualDisplacementAtr": residual_displacement,
        "participationAboveBaseline": participation_above_baseline,
        # Research-only; intentionally excluded from classification below.
        "originCleanliness": candidate.origin_cleanliness,
        "originCleanlinessBasis": candidate.origin_cleanliness_basis,
        "originAnchorPivotId": candidate.origin_anchor_pivot_id,
        "originAnchorPivotTimeMs": candidate.origin_anchor_pivot_time_ms,
        "originPriorOverlapCount": candidate.origin_prior_overlap_count,
        "originPriorWickOverlapCount": candidate.origin_prior_wick_overlap_count,
        "originPriorBodyOverlapCount": candidate.origin_prior_body_overlap_count,
        "originPriorOverlapPct": candidate.origin_prior_overlap_pct,
    }

    classification: ImbalanceType | None = None
    reason = "INSUFFICIENT_OR_AMBIGUOUS_EVIDENCE"
    if not metrics_available:
        reason = "CORE_METRICS_UNAVAILABLE"
    elif not direction_aligned:
        classification = ImbalanceType.MICRO_IMBALANCE
        reason = "COUNTER_DIRECTIONAL_MIDDLE_CANDLE"
    elif not positive_body or not positive_range:
        classification = ImbalanceType.MICRO_IMBALANCE
        reason = "DEGENERATE_IMPULSE_GEOMETRY"
    elif not positive_displacement or not displacement_covers_gap:
        classification = ImbalanceType.MICRO_IMBALANCE
        reason = "GAP_NOT_SUPPORTED_BY_NET_DISPLACEMENT"
    elif candidate.timeframe == "1h" and gap_dominates_residual:
        classification = ImbalanceType.LIQUIDITY_VOID
        reason = "HTF_GAP_DOMINATES_RESIDUAL_DISPLACEMENT"
    elif (
        candidate.timeframe == "15m"
        and body_covers_gap
        and participation_above_baseline is True
    ):
        classification = ImbalanceType.ACTIONABLE_FVG
        reason = "LTF_BODY_SUPPORTED_GAP_WITH_ABOVE_BASELINE_PARTICIPATION"

    return {
        "classification": None if classification is None else classification.value,
        "reason": reason,
        "evidence": evidence,
    }


def classify_raw_imbalance(
    candidate: RawImbalanceCandidate,
    *,
    config: TimeframeConfig,
) -> ImbalanceType | None:
    """Map transparent evidence to a provisional semantic class."""

    assessment = assess_raw_imbalance(candidate, config=config)
    value = assessment["classification"]
    return None if value is None else ImbalanceType(str(value))


def _to_semantic_imbalance(
    candidate: RawImbalanceCandidate,
    imbalance_type: ImbalanceType,
) -> FairValueGap:
    assert candidate.width_atr is not None
    assert candidate.atr_at_creation is not None
    assert candidate.middle_candle_body_atr is not None
    assert candidate.middle_candle_range_atr is not None
    short = "BULL" if candidate.direction is FVGDirection.BULLISH else "BEAR"
    return FairValueGap(
        fvg_id=(
            f"{candidate.timeframe}:FVG:{short}:"
            f"{candidate.created_from_a_open_time_ms}:{candidate.created_from_c_open_time_ms}"
        ),
        timeframe=candidate.timeframe,
        direction=candidate.direction,
        lower=candidate.lower,
        upper=candidate.upper,
        created_from_a_open_time_ms=candidate.created_from_a_open_time_ms,
        created_from_b_open_time_ms=candidate.created_from_b_open_time_ms,
        created_from_c_open_time_ms=candidate.created_from_c_open_time_ms,
        available_at_ms=candidate.available_at_ms,
        creation_index=candidate.creation_index,
        width_pct=candidate.width_pct,
        width_atr=candidate.width_atr,
        atr_at_creation=candidate.atr_at_creation,
        middle_candle_body_atr=candidate.middle_candle_body_atr,
        middle_candle_range_atr=candidate.middle_candle_range_atr,
        middle_candle_rvol=candidate.middle_candle_rvol,
        middle_candle_direction_aligned=candidate.middle_candle_direction_aligned,
        imbalance_type=imbalance_type,
        displacement_atr=candidate.displacement_atr,
        gap_to_displacement_ratio=candidate.gap_to_displacement_ratio,
        raw_candidate_id=candidate.candidate_id,
        b_candle_previous_20_high=candidate.b_candle_previous_20_high,
        b_candle_previous_20_low=candidate.b_candle_previous_20_low,
        b_candle_range_percentile_20=candidate.b_candle_range_percentile_20,
        b_candle_volume_percentile_20=candidate.b_candle_volume_percentile_20,
        b_candle_breaks_previous_20_high=candidate.b_candle_breaks_previous_20_high,
        b_candle_breaks_previous_20_low=candidate.b_candle_breaks_previous_20_low,
        b_candle_closes_through_previous_20_high=(
            candidate.b_candle_closes_through_previous_20_high
        ),
        b_candle_closes_through_previous_20_low=(
            candidate.b_candle_closes_through_previous_20_low
        ),
        origin_cleanliness=candidate.origin_cleanliness,
        origin_cleanliness_basis=candidate.origin_cleanliness_basis,
        origin_anchor_pivot_id=candidate.origin_anchor_pivot_id,
        origin_anchor_pivot_time_ms=candidate.origin_anchor_pivot_time_ms,
        origin_prior_overlap_count=candidate.origin_prior_overlap_count,
        origin_prior_wick_overlap_count=candidate.origin_prior_wick_overlap_count,
        origin_prior_body_overlap_count=candidate.origin_prior_body_overlap_count,
        origin_prior_overlap_pct=candidate.origin_prior_overlap_pct,
    )


def observe_imbalance_candidates(
    candidates: Sequence[RawImbalanceCandidate],
    candles: Sequence[Candle],
    *,
    analysis_time_ms: int,
) -> list[ImbalanceObservation]:
    """Build causal post-creation observations with explicit availability.

    The raw candidate itself never changes as later candles arrive.  A
    follow-through observation exists only after the immediately following bar
    has closed by the analysis cutoff.
    """

    observations: list[ImbalanceObservation] = []
    for candidate in candidates:
        next_index = candidate.creation_index + 1
        if next_index >= len(candles):
            continue
        next_bar = candles[next_index]
        observed_at = next_bar.close_time_ms + 1
        if observed_at > analysis_time_ms:
            continue

        atr = candidate.atr_at_creation
        follow_through_atr = None
        invalidated_on_next_bar = None
        if atr is not None and atr > 0:
            creation_bar = candles[candidate.creation_index]
            if candidate.direction is FVGDirection.BULLISH:
                follow_through_atr = max(0.0, next_bar.high - creation_bar.close) / atr
                invalidated_on_next_bar = next_bar.close < candidate.lower
            else:
                follow_through_atr = max(0.0, creation_bar.close - next_bar.low) / atr
                invalidated_on_next_bar = next_bar.close > candidate.upper

        observations.append(
            ImbalanceObservation(
                candidate_id=candidate.candidate_id,
                observed_at_ms=observed_at,
                source_bar_open_time_ms=next_bar.open_time_ms,
                source_bar_close_time_ms=observed_at,
                follow_through_atr=follow_through_atr,
                invalidated_on_next_bar=invalidated_on_next_bar,
            )
        )
    return sorted(observations, key=lambda item: (item.observed_at_ms, item.candidate_id))


def _apply_observations(
    gaps: Sequence[FairValueGap],
    observations: Sequence[ImbalanceObservation],
) -> None:
    by_candidate = {item.candidate_id: item for item in observations}
    for gap in gaps:
        if gap.raw_candidate_id is None:
            continue
        observation = by_candidate.get(gap.raw_candidate_id)
        if observation is None:
            continue
        gap.follow_through_atr = observation.follow_through_atr
        gap.follow_through_available_at_ms = observation.observed_at_ms
        gap.invalidated_on_next_bar = observation.invalidated_on_next_bar


def _replay_lifecycle(
    gaps: Sequence[FairValueGap],
    candles: Sequence[Candle],
    *,
    analysis_time_ms: int,
    config: TimeframeConfig | None = None,
) -> None:
    """Replay lifecycle separately from semantic type/relevance."""

    reaction_min_atr = 0.5 if config is None else config.reaction_min_atr
    eligible_indices = [
        index for index, candle in enumerate(candles)
        if candle.close_time_ms + 1 <= analysis_time_ms
    ]
    observed_last_index = eligible_indices[-1] if eligible_indices else -1

    for index, candle in enumerate(candles):
        if candle.close_time_ms + 1 > analysis_time_ms:
            continue
        for gap in gaps:
            if index <= gap.creation_index:
                continue
            if gap.status in {FVGStatus.FULLY_MITIGATED, FVGStatus.INVALIDATED}:
                continue
            width = gap.upper - gap.lower
            # A touch requires actual interval overlap. A candle entirely on
            # the far side may invalidate the gap without ever trading it.
            touched = candle.high >= gap.lower and candle.low <= gap.upper
            penetration = 0.0
            if touched:
                if gap.direction is FVGDirection.BULLISH:
                    penetration = (
                        100.0
                        if candle.low <= gap.lower
                        else max(0.0, (gap.upper - candle.low) / width * 100.0)
                    )
                    anchor = candle.low
                else:
                    penetration = (
                        100.0
                        if candle.high >= gap.upper
                        else max(0.0, (candle.high - gap.lower) / width * 100.0)
                    )
                    anchor = candle.high
                if gap.first_touch_at_ms is None:
                    gap.first_touch_at_ms = candle.close_time_ms + 1
                    gap.bars_to_first_touch = index - gap.creation_index
                    gap.first_touch_mitigation_pct = min(100.0, penetration)
                    gap._first_touch_index = index
                    gap._reaction_anchor_price = anchor
                    gap._reaction_extreme_price = anchor
                gap.max_mitigation_pct = max(
                    gap.max_mitigation_pct, min(100.0, penetration)
                )

            invalidated = (
                candle.close < gap.lower
                if gap.direction is FVGDirection.BULLISH
                else candle.close > gap.upper
            )
            if invalidated:
                gap.status = FVGStatus.INVALIDATED
                gap.invalidated_at_ms = candle.close_time_ms + 1
                gap.bars_to_invalidation = index - gap.creation_index
                # OHLC cannot order an intrabar reaction and invalidation, so
                # this terminal candle is deliberately excluded from reaction.
                continue

            fully_mitigates = touched and penetration >= 100.0
            if (
                not fully_mitigates
                and gap._first_touch_index is not None
                and index > gap._first_touch_index
            ):
                if gap.direction is FVGDirection.BULLISH:
                    gap._reaction_extreme_price = max(
                        float(gap._reaction_extreme_price), candle.high
                    )
                    reaction = max(
                        0.0,
                        float(gap._reaction_extreme_price) - float(gap._reaction_anchor_price),
                    ) / gap.atr_at_creation
                else:
                    gap._reaction_extreme_price = min(
                        float(gap._reaction_extreme_price), candle.low
                    )
                    reaction = max(
                        0.0,
                        float(gap._reaction_anchor_price) - float(gap._reaction_extreme_price),
                    ) / gap.atr_at_creation
                gap.max_reaction_atr_before_invalidation = max(
                    gap.max_reaction_atr_before_invalidation, reaction
                )
                bars_after_touch = index - gap._first_touch_index
                for horizon in (5, 10, 20):
                    if bars_after_touch == horizon:
                        setattr(
                            gap,
                            f"reaction_atr_{horizon}_bars",
                            gap.max_reaction_atr_before_invalidation,
                        )
                if (
                    not gap.reaction_threshold_hit
                    and gap.max_reaction_atr_before_invalidation >= reaction_min_atr
                ):
                    gap.reaction_threshold_hit = True
                    gap.bars_to_reaction_threshold = bars_after_touch

            if gap.direction is FVGDirection.BULLISH:
                if candle.low < gap.upper:
                    if penetration > gap.mitigation_pct:
                        if gap.first_mitigation_time_ms is None:
                            gap.first_mitigation_time_ms = candle.close_time_ms + 1
                        gap.mitigation_pct = min(100.0, penetration)
                        gap.max_mitigation_pct = max(gap.max_mitigation_pct, gap.mitigation_pct)
                    if gap.mitigation_pct >= 100.0:
                        gap.status = FVGStatus.FULLY_MITIGATED
                        gap.fully_mitigated_at_ms = candle.close_time_ms + 1
                        gap.bars_to_full_mitigation = index - gap.creation_index
                    elif gap.mitigation_pct > 0:
                        gap.status = FVGStatus.PARTIALLY_MITIGATED
            else:
                if candle.high > gap.lower:
                    if penetration > gap.mitigation_pct:
                        if gap.first_mitigation_time_ms is None:
                            gap.first_mitigation_time_ms = candle.close_time_ms + 1
                        gap.mitigation_pct = min(100.0, penetration)
                        gap.max_mitigation_pct = max(gap.max_mitigation_pct, gap.mitigation_pct)
                    if gap.mitigation_pct >= 100.0:
                        gap.status = FVGStatus.FULLY_MITIGATED
                        gap.fully_mitigated_at_ms = candle.close_time_ms + 1
                        gap.bars_to_full_mitigation = index - gap.creation_index
                    elif gap.mitigation_pct > 0:
                        gap.status = FVGStatus.PARTIALLY_MITIGATED

    for gap in gaps:
        if gap.reaction_threshold_hit:
            gap.validation_class = "REACTION_VALIDATED"
        elif (
            observed_last_index - gap.creation_index >= 20
            or gap.status in {FVGStatus.FULLY_MITIGATED, FVGStatus.INVALIDATED}
        ):
            gap.validation_class = "MATURE"
        else:
            gap.validation_class = "RAW"


def detect_imbalances(
    candles: Sequence[Candle],
    *,
    timeframe: str,
    config: TimeframeConfig,
    analysis_time_ms: int,
    pivots: Sequence[Pivot] | None = None,
) -> tuple[list[RawImbalanceCandidate], list[FairValueGap]]:
    raw = detect_raw_imbalance_candidates(
        candles,
        timeframe=timeframe,
        config=config,
        analysis_time_ms=analysis_time_ms,
        pivots=pivots,
    )
    gaps: list[FairValueGap] = []
    for candidate in raw:
        imbalance_type = classify_raw_imbalance(candidate, config=config)
        if imbalance_type is not None:
            gaps.append(_to_semantic_imbalance(candidate, imbalance_type))
    observations = observe_imbalance_candidates(
        raw,
        candles,
        analysis_time_ms=analysis_time_ms,
    )
    _apply_observations(gaps, observations)
    _replay_lifecycle(
        gaps, candles, analysis_time_ms=analysis_time_ms, config=config
    )
    return raw, sorted(gaps, key=lambda item: (item.available_at_ms, item.fvg_id))


def detect_fvgs(
    candles: Sequence[Candle],
    *,
    timeframe: str,
    config: TimeframeConfig,
    analysis_time_ms: int,
    pivots: Sequence[Pivot] | None = None,
    raw_candidates: Sequence[RawImbalanceCandidate] | None = None,
    observations: Sequence[ImbalanceObservation] | None = None,
) -> list[FairValueGap]:
    """Deprecated V1.2 compatibility detector.

    It preserves the old minimum-width inclusion rule while entities now carry
    V1.3 semantic imbalance fields.
    """

    raw = list(raw_candidates) if raw_candidates is not None else detect_raw_imbalance_candidates(
        candles,
        timeframe=timeframe,
        config=config,
        analysis_time_ms=analysis_time_ms,
        pivots=pivots,
    )
    gaps: list[FairValueGap] = []
    for candidate in raw:
        if candidate.width_atr is None or candidate.width_atr < config.fvg_min_width_atr:
            continue
        semantic_type = classify_raw_imbalance(candidate, config=config)
        # Legacy V1.2 included every mathematical gap above the width floor.
        # If V1.3.1 conservatively leaves it raw-only, expose it only in the
        # deprecated V1.2 view as MICRO so it cannot leak into actionable V1.3
        # decision lists.
        gaps.append(
            _to_semantic_imbalance(
                candidate,
                semantic_type or ImbalanceType.MICRO_IMBALANCE,
            )
        )
    resolved_observations = (
        list(observations) if observations is not None
        else observe_imbalance_candidates(raw, candles, analysis_time_ms=analysis_time_ms)
    )
    _apply_observations(gaps, resolved_observations)
    _replay_lifecycle(
        gaps, candles, analysis_time_ms=analysis_time_ms, config=config
    )
    return sorted(gaps, key=lambda item: (item.available_at_ms, item.fvg_id))


def update_relevance(
    gaps: Sequence[FairValueGap],
    *,
    reference_price: float | None,
    reference_atr: float | None,
    config: TimeframeConfig,
) -> None:
    """Assign RELEVANT/DORMANT without expiring or invalidating an imbalance."""

    for gap in gaps:
        if not gap.is_active:
            gap.relevance_status = ImbalanceRelevanceStatus.DORMANT
            continue
        if reference_price is None or reference_atr is None or reference_atr <= 0:
            gap.relevance_status = ImbalanceRelevanceStatus.RELEVANT
            continue
        _, distance_atr = gap.remaining_distance(
            reference_price=reference_price,
            reference_atr=reference_atr,
        )
        if distance_atr is not None and distance_atr > config.imbalance_relevance_distance_atr:
            gap.relevance_status = ImbalanceRelevanceStatus.DORMANT
        else:
            gap.relevance_status = ImbalanceRelevanceStatus.RELEVANT


def active_bullish_fvgs(gaps: Sequence[FairValueGap]) -> list[FairValueGap]:
    return [g for g in gaps if g.direction is FVGDirection.BULLISH and g.is_active]


def active_bearish_fvgs(gaps: Sequence[FairValueGap]) -> list[FairValueGap]:
    return [g for g in gaps if g.direction is FVGDirection.BEARISH and g.is_active]


def actionable_fvgs(gaps: Sequence[FairValueGap]) -> list[FairValueGap]:
    """Return only relevant active entities classified ACTIONABLE_FVG.

    Liquidity voids use a mutually exclusive selector namespace.  This keeps
    persisted actionable and liquidity-void ID sets disjoint.
    """
    return [
        gap
        for gap in gaps
        if gap.imbalance_type is ImbalanceType.ACTIONABLE_FVG
        and gap.is_active
        and gap.relevance_status is ImbalanceRelevanceStatus.RELEVANT
    ]


def liquidity_voids(gaps: Sequence[FairValueGap]) -> list[FairValueGap]:
    return [gap for gap in gaps if gap.imbalance_type is ImbalanceType.LIQUIDITY_VOID and gap.is_active]


def micro_imbalances(gaps: Sequence[FairValueGap]) -> list[FairValueGap]:
    return [gap for gap in gaps if gap.imbalance_type is ImbalanceType.MICRO_IMBALANCE]


def dormant_imbalances(gaps: Sequence[FairValueGap]) -> list[FairValueGap]:
    return [
        gap
        for gap in gaps
        if gap.is_active and gap.relevance_status is ImbalanceRelevanceStatus.DORMANT
    ]


def nearest_bullish_below(gaps: Sequence[FairValueGap], price: float) -> FairValueGap | None:
    eligible = [g for g in active_bullish_fvgs(gaps) if g.lower <= price]
    if not eligible:
        return None
    return min(eligible, key=lambda g: 0.0 if g.lower <= price <= g.upper else price - g.upper)


def nearest_bearish_above(gaps: Sequence[FairValueGap], price: float) -> FairValueGap | None:
    eligible = [g for g in active_bearish_fvgs(gaps) if g.upper >= price]
    if not eligible:
        return None
    return min(eligible, key=lambda g: 0.0 if g.lower <= price <= g.upper else g.lower - price)


def nearest_bullish_remaining_below(gaps: Sequence[FairValueGap], price: float) -> FairValueGap | None:
    eligible: list[FairValueGap] = []
    for gap in active_bullish_fvgs(gaps):
        bounds = gap.remaining_bounds
        if bounds is None:
            continue
        lower, _ = bounds
        if lower <= price:
            eligible.append(gap)
    if not eligible:
        return None

    def distance(gap: FairValueGap) -> float:
        lower, upper = gap.remaining_bounds or (gap.lower, gap.upper)
        return 0.0 if lower <= price <= upper else price - upper

    return min(eligible, key=distance)


def nearest_bearish_remaining_above(gaps: Sequence[FairValueGap], price: float) -> FairValueGap | None:
    eligible: list[FairValueGap] = []
    for gap in active_bearish_fvgs(gaps):
        bounds = gap.remaining_bounds
        if bounds is None:
            continue
        _, upper = bounds
        if upper >= price:
            eligible.append(gap)
    if not eligible:
        return None

    def distance(gap: FairValueGap) -> float:
        lower, upper = gap.remaining_bounds or (gap.lower, gap.upper)
        return 0.0 if lower <= price <= upper else lower - price

    return min(eligible, key=distance)


def nearest_actionable_bullish_fvg(
    gaps: Sequence[FairValueGap], price: float
) -> FairValueGap | None:
    bullish = [gap for gap in actionable_fvgs(gaps) if gap.direction is FVGDirection.BULLISH]
    return nearest_bullish_remaining_below(bullish, price)


def nearest_actionable_bearish_fvg(
    gaps: Sequence[FairValueGap], price: float
) -> FairValueGap | None:
    bearish = [gap for gap in actionable_fvgs(gaps) if gap.direction is FVGDirection.BEARISH]
    return nearest_bearish_remaining_above(bearish, price)
