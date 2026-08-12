from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from statistics import median

from .config import TimeframeConfig
from .indicators import atr_at_index
from .models import (
    Candle,
    DirectionalState,
    Pivot,
    PivotKind,
    ReactionRecord,
    ReactionStatus,
    StructuralEvent,
    StructuralImportance,
    StructuralRelevance,
    SupportResistanceZone,
    ZoneState,
)


def _initial_state(kind: PivotKind) -> ZoneState:
    return ZoneState.ACTIVE_RESISTANCE if kind is PivotKind.HIGH else ZoneState.ACTIVE_SUPPORT


def _role_for_origin(kind: PivotKind) -> str:
    return "RESISTANCE" if kind is PivotKind.HIGH else "SUPPORT"


def _candidate_bounds(pivot: Pivot, config: TimeframeConfig) -> tuple[float, float]:
    half = pivot.atr_at_confirmation * config.zone_half_width_atr
    return pivot.price - half, pivot.price + half


def _append_event(
    zone: SupportResistanceZone,
    event: str,
    candle: Candle,
    **metadata: object,
) -> None:
    """Append a structural event with explicit source/confirmation semantics.

    Binance kline ``close_time_ms`` is inclusive, so the unambiguous bar-close
    boundary and first knowable instant is ``close_time_ms + 1``.
    """

    confirmed_at = candle.close_time_ms + 1
    zone.structural_events.append(
        StructuralEvent(
            event=event,
            source_bar_open_time_ms=candle.open_time_ms,
            source_bar_close_time_ms=confirmed_at,
            confirmed_at_ms=confirmed_at,
            metadata=dict(metadata),
        )
    )
    zone.last_interaction_at_ms = confirmed_at


def _recompute_zone_geometry(zone: SupportResistanceZone, config: TimeframeConfig) -> None:
    """Rebuild current pivot-derived geometry without mutating origin geometry."""

    center = float(median(zone.pivot_prices))
    reference_atr = float(median(zone.pivot_atrs))
    base_half = reference_atr * config.zone_half_width_atr
    deviations = [abs(price - center) for price in zone.pivot_prices]
    robust_spread = float(median(deviations)) if deviations else 0.0
    half = base_half + robust_spread
    zone.center = center
    zone.reference_atr = reference_atr
    zone.low = center - half
    zone.high = center + half


def _recompute_validated_geometry(
    zone: SupportResistanceZone,
    config: TimeframeConfig,
) -> None:
    """Learn reaction geometry from confirmed reaction launch anchors only.

    The anchor is the actual rejection wick extreme observed during the touch
    episode (resistance: highest high, support: lowest low). It is deliberately
    *not* clipped to the origin/current zone, so validated geometry can learn
    that the market repeatedly reacts slightly outside the initially detected
    area (the SR03 case). Median + MAD keeps this causal and robust.
    """

    confirmed = [
        record
        for record in zone.reaction_history
        if record.status is ReactionStatus.REACTION_CONFIRMED
        and record.reaction_anchor_price is not None
    ]
    if not confirmed:
        zone.validated_low = None
        zone.validated_high = None
        return

    anchors = [float(record.reaction_anchor_price) for record in confirmed]
    center = float(median(anchors))
    reference_atr = float(median([record.atr_at_touch for record in confirmed]))
    deviations = [abs(anchor - center) for anchor in anchors]
    robust_spread = float(median(deviations)) if deviations else 0.0
    half = reference_atr * config.zone_half_width_atr + robust_spread
    zone.validated_low = center - half
    zone.validated_high = center + half


def _mergeable(zone: SupportResistanceZone, pivot: Pivot, config: TimeframeConfig) -> bool:
    expected_role = _role_for_origin(pivot.kind)
    if zone.active_role != expected_role:
        return False
    scale = max(zone.reference_atr, pivot.atr_at_confirmation)
    return abs(pivot.price - zone.center) <= config.merge_distance_atr * scale


def _new_zone(pivot: Pivot, config: TimeframeConfig) -> SupportResistanceZone:
    low, high = _candidate_bounds(pivot, config)
    short = "R" if pivot.kind is PivotKind.HIGH else "S"
    return SupportResistanceZone(
        zone_id=f"{pivot.timeframe}:{short}:{pivot.pivot_time_ms}",
        timeframe=pivot.timeframe,
        origin_kind=pivot.kind,
        state=_initial_state(pivot.kind),
        low=low,
        high=high,
        center=pivot.price,
        first_confirmed_at_ms=pivot.confirmed_at_ms,
        last_updated_at_ms=pivot.confirmed_at_ms,
        first_confirmation_index=pivot.confirmation_index,
        last_updated_index=pivot.confirmation_index,
        pivot_ids=[pivot.pivot_id],
        pivot_prices=[pivot.price],
        pivot_atrs=[pivot.atr_at_confirmation],
        pivot_kinds=[pivot.kind],
        pivot_is_previous_20_extremes=[pivot.is_previous_20_extreme],
        reference_atr=pivot.atr_at_confirmation,
        previous_20_high=pivot.previous_20_high,
        previous_20_low=pivot.previous_20_low,
        pivot_range_percentile_20=pivot.range_percentile_20,
        pivot_volume_percentile_20=pivot.volume_percentile_20,
        pivot_is_previous_20_extreme=pivot.is_previous_20_extreme,
        pivot_distance_beyond_previous_extreme_atr=(
            pivot.distance_beyond_previous_extreme_atr
        ),
        origin_low=low,
        origin_high=high,
        last_interaction_at_ms=pivot.confirmed_at_ms,
    )


def _merge_pivot(zone: SupportResistanceZone, pivot: Pivot, config: TimeframeConfig) -> None:
    """Merge a newly confirmed pivot without forcing a reaction to finish.

    V1.2 finalized a tracking reaction before geometry changes. V1.3 stores the
    touch-time geometry inside the reaction record, so a later pivot merge can
    update current structural geometry while the reaction remains genuinely
    pending.
    """

    zone.pivot_ids.append(pivot.pivot_id)
    zone.pivot_prices.append(pivot.price)
    zone.pivot_atrs.append(pivot.atr_at_confirmation)
    zone.pivot_kinds.append(pivot.kind)
    zone.pivot_is_previous_20_extremes.append(pivot.is_previous_20_extreme)
    _recompute_zone_geometry(zone, config)
    zone.last_updated_at_ms = pivot.confirmed_at_ms
    zone.last_updated_index = pivot.confirmation_index


def _finalize_first_20_bar_validation(
    zone: SupportResistanceZone,
    candles: Sequence[Candle],
    config: TimeframeConfig,
) -> None:
    """Derive a causal, bounded validation view without changing lifetime state."""

    first_post_index = zone.first_confirmation_index + 1
    if first_post_index >= len(candles):
        return
    last_window_index = min(len(candles) - 1, zone.first_confirmation_index + 20)
    window_end_ms = candles[last_window_index].close_time_ms + 1

    events = [
        event for event in zone.structural_events
        if zone.first_confirmed_at_ms < event.confirmed_at_ms <= window_end_ms
    ]
    touch_events = [event for event in events if event.event.endswith("_TOUCH_STARTED")]
    zone.touch_episode_count_20 = len(touch_events)
    zone.wick_rejection_count_20 = sum(
        event.event.endswith("_WICK_REJECTION") for event in events
    )
    zone.close_rejection_count_20 = sum(
        event.event.endswith("_CLOSE_REJECTION") for event in events
    )
    zone.break_count_20 = sum(event.event.endswith("_BREAK") for event in events)
    zone.reclaim_count_20 = sum(event.event.endswith("_RECLAIM") for event in events)
    zone.role_flip_count_20 = sum(event.event.startswith("ROLE_FLIPPED_TO_") for event in events)

    records = list(zone.reaction_history)
    if zone._current_reaction is not None:
        records.append(zone._current_reaction)
    observations = [
        observation
        for record in records
        for observation in record.reaction_observations
        if zone.first_confirmed_at_ms
        < int(observation["observedAtMs"])
        <= window_end_ms
    ]
    zone.reaction_count_20 = sum(
        event.event == ReactionStatus.REACTION_TRACKING.value for event in events
    )
    zone.max_reaction_atr_20 = max(
        (float(observation["reactionAtr"]) for observation in observations),
        default=0.0,
    )
    threshold_hits = [
        observation for observation in observations
        if float(observation["reactionAtr"]) >= config.reaction_min_atr
    ]
    if threshold_hits:
        zone.validated_at_ms = min(
            int(observation["observedAtMs"]) for observation in threshold_hits
        )
        zone.validation_class = "VALIDATED"
    elif last_window_index >= zone.first_confirmation_index + 20:
        zone.validation_class = "MATURE"
    else:
        zone.validation_class = "RAW"


def _overlaps(candle: Candle, zone: SupportResistanceZone) -> bool:
    return candle.high >= zone.low and candle.low <= zone.high


def _reaction_metrics(record: ReactionRecord) -> tuple[float, float]:
    extreme = record.reaction_extreme
    if extreme is None or record.atr_at_touch <= 0:
        return 0.0, 0.0

    # V1.3.1: reaction strength is measured from the *actual rejection
    # anchor*, not from the old zone edge.  The anchor may legitimately sit
    # outside origin/current geometry (SR03), so using zoneLow/zoneHigh at
    # touch can materially understate excursion and even flip CONFIRMED ->
    # FAILED.  Zone edges remain only as a legacy fallback.
    anchor = record.reaction_anchor_price
    if record.role == "RESISTANCE":
        anchor = record.zone_low_at_touch if anchor is None else anchor
        move = max(0.0, anchor - extreme)
    else:
        anchor = record.zone_high_at_touch if anchor is None else anchor
        move = max(0.0, extreme - anchor)
    reaction_atr = move / record.atr_at_touch
    reaction_pct = 0.0 if anchor <= 0 else move / anchor * 100
    return reaction_atr, reaction_pct


def _finish_reaction(
    zone: SupportResistanceZone,
    config: TimeframeConfig,
    *,
    resolved_by: Candle | None = None,
) -> None:
    """Resolve only an existing touch/reaction episode.

    This function is never called merely because snapshot replay ended. A
    snapshot may therefore expose ``currentReaction.status=REACTION_TRACKING``
    without incrementing ``reactionCount``.
    """

    record = zone._current_reaction
    if record is None:
        # Legacy internal fields can still be populated by older callers.
        if zone._reaction_role is None or zone._reaction_atr is None:
            return
        synthetic_time = zone.last_touch_time_ms or zone.last_updated_at_ms
        record = ReactionRecord(
            role=zone._reaction_role,
            status=ReactionStatus.REACTION_TRACKING,
            touch_at_ms=synthetic_time,
            touch_source_bar_open_time_ms=synthetic_time,
            touch_source_bar_close_time_ms=synthetic_time,
            atr_at_touch=zone._reaction_atr,
            zone_low_at_touch=zone.low,
            zone_high_at_touch=zone.high,
            touch_low=zone.low,
            touch_high=zone.high,
            reaction_anchor_price=(zone.high if zone._reaction_role == "RESISTANCE" else zone.low),
            reaction_extreme=zone._reaction_extreme,
        )

    reaction_atr, reaction_pct = _reaction_metrics(record)
    record.reaction_atr = reaction_atr
    record.reaction_pct = reaction_pct
    record.transition(
        ReactionStatus.REACTION_CONFIRMED
        if reaction_atr >= config.reaction_min_atr
        else ReactionStatus.REACTION_FAILED
    )
    if resolved_by is not None:
        resolved_at = resolved_by.close_time_ms + 1
        record.resolved_at_ms = resolved_at
        record.resolution_source_bar_open_time_ms = resolved_by.open_time_ms
        record.resolution_source_bar_close_time_ms = resolved_at
    else:
        record.resolved_at_ms = zone.last_interaction_at_ms

    zone.reaction_history.append(record)
    zone.reaction_count += 1
    zone.max_reaction_atr = max(zone.max_reaction_atr, reaction_atr)
    if record.status is ReactionStatus.REACTION_CONFIRMED:
        zone.successful_reaction_count += 1
        _recompute_validated_geometry(zone, config)
        validation_at = record.resolved_at_ms or zone.last_interaction_at_ms or record.touch_at_ms
        validated_state = (
            DirectionalState.RESISTANCE
            if record.role == "RESISTANCE"
            else DirectionalState.SUPPORT
        )
        zone.last_directional_validation_at_ms = validation_at
        zone.transition_directional_state(
            validated_state,
            at_ms=validation_at,
            reason=f"{record.role}_REACTION_CONFIRMED",
        )

    if resolved_by is not None:
        _append_event(
            zone,
            record.status.value,
            resolved_by,
            role=record.role,
            reactionAtr=reaction_atr,
            reactionPct=reaction_pct,
        )

    zone._current_reaction = None
    zone._reaction_role = None
    zone._reaction_atr = None
    zone._reaction_extreme = None


def _start_reaction(zone: SupportResistanceZone, role: str, candle: Candle, atr: float) -> None:
    """Transition TOUCH_STARTED -> REACTION_TRACKING.

    Direct calls without a preceding touch are supported for compatibility and
    create a synthetic touch-time record using the current zone geometry.
    """

    record = zone._current_reaction
    if record is None:
        boundary = candle.close_time_ms + 1
        record = ReactionRecord(
            role=role,
            status=ReactionStatus.TOUCH_STARTED,
            touch_at_ms=candle.open_time_ms,
            touch_source_bar_open_time_ms=candle.open_time_ms,
            touch_source_bar_close_time_ms=boundary,
            atr_at_touch=atr,
            zone_low_at_touch=zone.low,
            zone_high_at_touch=zone.high,
            touch_low=zone.low,
            touch_high=zone.high,
            reaction_anchor_price=(zone.high if role == "RESISTANCE" else zone.low),
        )
        zone._current_reaction = record

    record.transition(ReactionStatus.REACTION_TRACKING)
    record.reaction_extreme = candle.low if role == "RESISTANCE" else candle.high
    record.reaction_atr, record.reaction_pct = _reaction_metrics(record)
    record.reaction_observations.append({
        "observedAtMs": candle.close_time_ms + 1,
        "reactionAtr": float(record.reaction_atr or 0.0),
    })
    _append_event(zone, ReactionStatus.REACTION_TRACKING.value, candle, role=role)
    zone._reaction_role = role
    zone._reaction_atr = record.atr_at_touch
    zone._reaction_extreme = record.reaction_extreme


def _update_pending_reaction(
    zone: SupportResistanceZone,
    candle: Candle,
    config: TimeframeConfig,
) -> None:
    """Measure only the first post-touch impulse, causally."""

    record = zone._current_reaction
    if record is None or record.status is not ReactionStatus.REACTION_TRACKING:
        return

    if record.role == "RESISTANCE" and record.reaction_extreme is not None:
        if candle.low < record.reaction_extreme:
            record.reaction_extreme = candle.low
            record.reaction_atr, record.reaction_pct = _reaction_metrics(record)
            record.reaction_observations.append({
                "observedAtMs": candle.close_time_ms + 1,
                "reactionAtr": float(record.reaction_atr or 0.0),
            })
            zone._reaction_extreme = candle.low
        else:
            _finish_reaction(zone, config, resolved_by=candle)
    elif record.role == "SUPPORT" and record.reaction_extreme is not None:
        if candle.high > record.reaction_extreme:
            record.reaction_extreme = candle.high
            record.reaction_atr, record.reaction_pct = _reaction_metrics(record)
            record.reaction_observations.append({
                "observedAtMs": candle.close_time_ms + 1,
                "reactionAtr": float(record.reaction_atr or 0.0),
            })
            zone._reaction_extreme = candle.high
        else:
            _finish_reaction(zone, config, resolved_by=candle)


def _clear_touch_episode(zone: SupportResistanceZone) -> None:
    zone._touch_role = None
    zone._touch_wick_rejected = False
    zone._touch_close_rejected = False
    zone._touch_rejection_event_recorded = False


def _record_touch_evidence(zone: SupportResistanceZone, role: str, candle: Candle) -> None:
    """Count each rejection evidence type at most once per touch episode."""

    body_high = max(candle.open, candle.close)
    body_low = min(candle.open, candle.close)
    if role == "RESISTANCE":
        wick_rejected = candle.high >= zone.low and body_high < zone.low
        close_rejected = candle.high >= zone.low and candle.close < zone.low
    else:
        wick_rejected = candle.low <= zone.high and body_low > zone.high
        close_rejected = candle.low <= zone.high and candle.close > zone.high

    new_wick = wick_rejected and not zone._touch_wick_rejected
    new_close = close_rejected and not zone._touch_close_rejected
    if new_wick:
        zone.wick_rejection_count += 1
        zone._touch_wick_rejected = True
        _append_event(zone, f"{role}_WICK_REJECTION", candle)
    if new_close:
        zone.close_rejection_count += 1
        zone._touch_close_rejected = True
        _append_event(zone, f"{role}_CLOSE_REJECTION", candle)

    if (new_wick or new_close) and not zone._touch_rejection_event_recorded:
        evidence = "WICK_AND_CLOSE" if new_wick and new_close else ("WICK" if new_wick else "CLOSE")
        _append_event(zone, f"{role}_REJECTION", candle, evidenceType=evidence)
        zone._touch_rejection_event_recorded = True


def _register_touch(
    zone: SupportResistanceZone,
    role: str,
    candle: Candle,
    index: int,
    atr: float,
    config: TimeframeConfig,
) -> None:
    """Register/continue one contiguous visit and open a reaction lifecycle."""

    if zone._touch_role != role:
        # A return to the zone ends a previously tracking first impulse.
        if (
            zone._current_reaction is not None
            and zone._current_reaction.status is ReactionStatus.REACTION_TRACKING
        ):
            _finish_reaction(zone, config, resolved_by=candle)
        elif zone._current_reaction is not None:
            # Defensive cleanup for an unresolved old touch episode.
            _finish_reaction(zone, config, resolved_by=candle)

        _clear_touch_episode(zone)
        zone._touch_role = role
        zone.touch_count += 1

        touch_low = max(candle.low, zone.low)
        touch_high = min(candle.high, zone.high)
        close_boundary = candle.close_time_ms + 1
        zone._current_reaction = ReactionRecord(
            role=role,
            status=ReactionStatus.TOUCH_STARTED,
            touch_at_ms=close_boundary,
            touch_source_bar_open_time_ms=candle.open_time_ms,
            touch_source_bar_close_time_ms=close_boundary,
            atr_at_touch=atr,
            zone_low_at_touch=zone.low,
            zone_high_at_touch=zone.high,
            touch_low=touch_low,
            touch_high=touch_high,
            reaction_anchor_price=(candle.high if role == "RESISTANCE" else candle.low),
        )
        _append_event(zone, f"{role}_TOUCH_STARTED", candle)
    else:
        record = zone._current_reaction
        if record is not None and record.status is ReactionStatus.TOUCH_STARTED:
            record.touch_low = min(record.touch_low, max(candle.low, zone.low))
            record.touch_high = max(record.touch_high, min(candle.high, zone.high))
            if role == "RESISTANCE":
                record.reaction_anchor_price = max(
                    candle.high,
                    record.reaction_anchor_price if record.reaction_anchor_price is not None else candle.high,
                )
            else:
                record.reaction_anchor_price = min(
                    candle.low,
                    record.reaction_anchor_price if record.reaction_anchor_price is not None else candle.low,
                )

    zone.last_touch_index = index
    zone.last_touch_time_ms = candle.close_time_ms + 1
    zone.last_interaction_at_ms = candle.close_time_ms + 1
    _record_touch_evidence(zone, role, candle)


def _leave_touch_episode(
    zone: SupportResistanceZone,
    role: str,
    candle: Candle,
    atr: float,
    config: TimeframeConfig,
) -> None:
    """End a touch episode and begin first-impulse reaction tracking."""

    if zone._touch_role != role:
        _update_pending_reaction(zone, candle, config)
        return

    _clear_touch_episode(zone)
    if role == "RESISTANCE" and candle.high < zone.low:
        _start_reaction(zone, role, candle, atr)
    elif role == "SUPPORT" and candle.low > zone.high:
        _start_reaction(zone, role, candle, atr)
    else:
        # Left the zone in a non-reaction direction without a confirmed break.
        _finish_reaction(zone, config, resolved_by=candle)


def _break_zone(
    zone: SupportResistanceZone,
    role: str,
    candle: Candle,
    index: int,
    config: TimeframeConfig,
) -> None:
    _clear_touch_episode(zone)
    if zone._current_reaction is not None:
        _finish_reaction(zone, config, resolved_by=candle)
    zone.break_count += 1
    zone.last_break_time_ms = candle.close_time_ms + 1
    zone._last_break_index = index
    zone.state = ZoneState.BROKEN_RESISTANCE if role == "RESISTANCE" else ZoneState.BROKEN_SUPPORT
    zone.transition_directional_state(
        DirectionalState.UNRESOLVED,
        at_ms=candle.close_time_ms + 1,
        reason=f"{role}_BREAK",
    )
    _append_event(zone, f"{role}_BREAK", candle)


def _reclaim_zone(zone: SupportResistanceZone, role: str, candle: Candle) -> None:
    _clear_touch_episode(zone)
    zone.reclaim_count += 1
    zone.last_reclaim_time_ms = candle.close_time_ms + 1
    zone.state = ZoneState.RECLAIMED_RESISTANCE if role == "RESISTANCE" else ZoneState.RECLAIMED_SUPPORT
    # A reclaim restores the legacy role but does not immediately grant semantic
    # directional bias. A real confirmed reaction must validate that role.
    zone.transition_directional_state(
        DirectionalState.UNRESOLVED,
        at_ms=candle.close_time_ms + 1,
        reason=f"{role}_RECLAIM_PENDING_VALIDATION",
    )
    _append_event(zone, f"{role}_RECLAIM", candle)


def _try_inactive_transition(
    zone: SupportResistanceZone,
    candle: Candle,
    index: int,
    atr: float,
    config: TimeframeConfig,
) -> bool:
    """Resolve a broken zone into reclaim or role-flip without look-ahead."""

    if zone._last_break_index is None or index <= zone._last_break_index:
        return False
    clearance = config.break_clearance_atr * atr
    if zone.state is ZoneState.BROKEN_RESISTANCE:
        if candle.close < zone.low - clearance:
            _reclaim_zone(zone, "RESISTANCE", candle)
            return True
        if _overlaps(candle, zone) and candle.close > zone.high:
            zone.state = ZoneState.FLIPPED_TO_SUPPORT
            zone.role_flip_count += 1
            zone.last_role_flip_time_ms = candle.close_time_ms + 1
            zone.transition_directional_state(
                DirectionalState.CONTESTED,
                at_ms=candle.close_time_ms + 1,
                reason="ROLE_FLIPPED_TO_SUPPORT_PENDING_VALIDATION",
            )
            _append_event(zone, "ROLE_FLIPPED_TO_SUPPORT", candle)
            _register_touch(zone, "SUPPORT", candle, index, atr, config)
            return True
    if zone.state is ZoneState.BROKEN_SUPPORT:
        if candle.close > zone.high + clearance:
            _reclaim_zone(zone, "SUPPORT", candle)
            return True
        if _overlaps(candle, zone) and candle.close < zone.low:
            zone.state = ZoneState.FLIPPED_TO_RESISTANCE
            zone.role_flip_count += 1
            zone.last_role_flip_time_ms = candle.close_time_ms + 1
            zone.transition_directional_state(
                DirectionalState.CONTESTED,
                at_ms=candle.close_time_ms + 1,
                reason="ROLE_FLIPPED_TO_RESISTANCE_PENDING_VALIDATION",
            )
            _append_event(zone, "ROLE_FLIPPED_TO_RESISTANCE", candle)
            _register_touch(zone, "RESISTANCE", candle, index, atr, config)
            return True
    return False


def build_support_resistance_zones(
    candles: Sequence[Candle],
    pivots: Sequence[Pivot],
    *,
    timeframe: str,
    config: TimeframeConfig,
) -> list[SupportResistanceZone]:
    """Build zones chronologically with causal reaction lifecycle semantics."""

    pivots_by_confirmation: dict[int, list[Pivot]] = defaultdict(list)
    for pivot in pivots:
        pivots_by_confirmation[pivot.confirmation_index].append(pivot)

    zones: list[SupportResistanceZone] = []
    for index, candle in enumerate(candles):
        # New structural information becomes available only after this close.
        for pivot in pivots_by_confirmation.get(index, []):
            candidates = [zone for zone in zones if _mergeable(zone, pivot, config)]
            if candidates:
                zone = min(candidates, key=lambda z: abs(z.center - pivot.price))
                _merge_pivot(zone, pivot, config)
            else:
                zones.append(_new_zone(pivot, config))

        atr = atr_at_index(candles, index, config.atr_period)
        if atr is None or atr <= 0:
            continue
        for zone in zones:
            # Only the zone's *first* confirmation bar is unprocessable: the
            # zone did not exist before that close.  A later pivot merge must
            # not hide that candle from an already-running touch/reaction
            # lifecycle (V1.3 pivot-merge reaction skip bug).
            if index <= zone.first_confirmation_index:
                continue

            role = zone.active_role
            if role is None:
                _try_inactive_transition(zone, candle, index, atr, config)
                continue

            clearance = config.break_clearance_atr * atr
            if role == "RESISTANCE":
                if candle.close > zone.high + clearance:
                    _break_zone(zone, role, candle, index, config)
                elif _overlaps(candle, zone):
                    _register_touch(zone, role, candle, index, atr, config)
                else:
                    _leave_touch_episode(zone, role, candle, atr, config)
            else:
                if candle.close < zone.low - clearance:
                    _break_zone(zone, role, candle, index, config)
                elif _overlaps(candle, zone):
                    _register_touch(zone, role, candle, index, atr, config)
                else:
                    _leave_touch_episode(zone, role, candle, atr, config)

    # IMPORTANT: do not force-finish current reactions at snapshot end.
    for zone in zones:
        _finalize_first_20_bar_validation(zone, candles, config)
    return sorted(zones, key=lambda z: (z.first_confirmed_at_ms, z.zone_id))


def active_supports(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    """All live support-role zones, without semantic/quality filtering."""

    return [zone for zone in zones if zone.active_role == "SUPPORT"]


def active_resistances(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    """All live resistance-role zones, without semantic/quality filtering."""

    return [zone for zone in zones if zone.active_role == "RESISTANCE"]


def current_supports(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    """Deprecated compatibility alias for :func:`active_supports`."""

    return active_supports(zones)


def current_resistances(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    """Deprecated compatibility alias for :func:`active_resistances`."""

    return active_resistances(zones)


def directional_supports(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    return [zone for zone in zones if zone.directional_state is DirectionalState.SUPPORT]


def directional_resistances(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    return [zone for zone in zones if zone.directional_state is DirectionalState.RESISTANCE]


def decision_exclusion_reasons(zone: SupportResistanceZone) -> list[str]:
    """Conservative, additive decision-surface exclusions for one zone.

    The underlying lifecycle and directional state remain untouched.  A level
    that has completed several break/role-flip cycles is still retained as
    historical structure, but it is no longer presented as a clean decision
    support/resistance.  This prevents lifetime activity from being mistaken
    for freshness without deleting the evidence or changing replay events.
    """

    reasons: list[str] = []
    if zone.directional_state not in {
        DirectionalState.SUPPORT,
        DirectionalState.RESISTANCE,
    }:
        reasons.append(f"DIRECTIONAL_STATE_{zone.directional_state.value}")

    # Three breaks plus at least two polarity flips means the market has
    # completed repeated failure/re-role cycles through the same band.  Keep
    # the level in active/directional research views, but treat it as depleted
    # on the conservative decision surface.
    if zone.break_count >= 3 and zone.role_flip_count >= 2:
        reasons.append("REPEATED_BREAK_ROLE_FLIP_CHURN")
    return reasons


def decision_supports(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    return [
        zone for zone in directional_supports(zones)
        if not decision_exclusion_reasons(zone)
    ]


def decision_resistances(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    return [
        zone for zone in directional_resistances(zones)
        if not decision_exclusion_reasons(zone)
    ]


def contested_levels(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    return [zone for zone in zones if zone.directional_state is DirectionalState.CONTESTED]


def key_levels(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    """Deprecated/research view of all historical KEY_LEVEL zones."""

    return [zone for zone in zones if zone.structural_importance is StructuralImportance.KEY_LEVEL]


def historical_key_levels(zones: Sequence[SupportResistanceZone]) -> list[SupportResistanceZone]:
    return key_levels(zones)


def structural_relevance_map(
    zones: Sequence[SupportResistanceZone],
    price: float | None,
) -> dict[str, StructuralRelevance]:
    """Derive current S/R relevance without a calibrated distance threshold.

    ACTIVE is reserved for a live interaction (inside zone, semantic
    crossed-but-unconfirmed context, or a reaction lifecycle in progress).
    CONTEXTUAL is reserved for the nearest unambiguous directional support and
    resistance when they are not already ACTIVE. Everything else is DORMANT.

    This keeps lifetime importance separate from the current decision surface
    and avoids inventing an ATR/time-decay threshold before replay calibration.
    """

    result = {zone.zone_id: StructuralRelevance.DORMANT for zone in zones}
    if not zones:
        return result

    if price is not None and price > 0:
        for zone in zones:
            context = zone.current_price_context(price)
            if zone.current_reaction is not None or context in {
                "INSIDE_ZONE",
                "CROSSED_ABOVE_UNCONFIRMED",
                "CROSSED_BELOW_UNCONFIRMED",
            }:
                result[zone.zone_id] = StructuralRelevance.ACTIVE

        nearest_sup = nearest_directional_support(zones, price)
        nearest_res = nearest_directional_resistance(zones, price)
        for zone in (nearest_sup, nearest_res):
            if zone is not None and result[zone.zone_id] is StructuralRelevance.DORMANT:
                result[zone.zone_id] = StructuralRelevance.CONTEXTUAL
    else:
        # A pending reaction is active even if the caller omitted a reference
        # price; nearest/topological context cannot be inferred in that case.
        for zone in zones:
            if zone.current_reaction is not None:
                result[zone.zone_id] = StructuralRelevance.ACTIVE

    return result


def relevant_key_levels(
    zones: Sequence[SupportResistanceZone],
    relevance_by_zone: dict[str, StructuralRelevance],
) -> list[SupportResistanceZone]:
    return [
        zone
        for zone in zones
        if zone.structural_importance is StructuralImportance.KEY_LEVEL
        and relevance_by_zone.get(zone.zone_id, StructuralRelevance.DORMANT)
        in {StructuralRelevance.ACTIVE, StructuralRelevance.CONTEXTUAL}
    ]


def crossed_unconfirmed_supports(
    zones: Sequence[SupportResistanceZone], price: float
) -> list[SupportResistanceZone]:
    """V1.3 semantic cross context: directional supports only."""

    return [zone for zone in directional_supports(zones) if price < zone.low]


def crossed_unconfirmed_resistances(
    zones: Sequence[SupportResistanceZone], price: float
) -> list[SupportResistanceZone]:
    """V1.3 semantic cross context: directional resistances only."""

    return [zone for zone in directional_resistances(zones) if price > zone.high]


def legacy_crossed_unconfirmed_supports(
    zones: Sequence[SupportResistanceZone], price: float
) -> list[SupportResistanceZone]:
    return [zone for zone in current_supports(zones) if price < zone.low]


def legacy_crossed_unconfirmed_resistances(
    zones: Sequence[SupportResistanceZone], price: float
) -> list[SupportResistanceZone]:
    return [zone for zone in current_resistances(zones) if price > zone.high]


def nearest_active_support(
    zones: Sequence[SupportResistanceZone], price: float
) -> SupportResistanceZone | None:
    """Nearest active support by zone edge; quality never affects eligibility."""

    eligible = [z for z in active_supports(zones) if z.low <= price]
    if not eligible:
        return None
    return min(eligible, key=lambda z: 0.0 if z.low <= price <= z.high else price - z.high)


def nearest_active_resistance(
    zones: Sequence[SupportResistanceZone], price: float
) -> SupportResistanceZone | None:
    """Nearest active resistance by zone edge; quality never affects eligibility."""

    eligible = [z for z in active_resistances(zones) if z.high >= price]
    if not eligible:
        return None
    return min(eligible, key=lambda z: 0.0 if z.low <= price <= z.high else z.low - price)


def nearest_support(zones: Sequence[SupportResistanceZone], price: float) -> SupportResistanceZone | None:
    """Deprecated compatibility alias for :func:`nearest_active_support`."""

    return nearest_active_support(zones, price)


def nearest_resistance(zones: Sequence[SupportResistanceZone], price: float) -> SupportResistanceZone | None:
    """Deprecated compatibility alias for :func:`nearest_active_resistance`."""

    return nearest_active_resistance(zones, price)


def nearest_directional_support(
    zones: Sequence[SupportResistanceZone], price: float
) -> SupportResistanceZone | None:
    eligible = [z for z in directional_supports(zones) if z.low <= price]
    if not eligible:
        return None
    return min(eligible, key=lambda z: 0.0 if z.low <= price <= z.high else price - z.high)


def nearest_directional_resistance(
    zones: Sequence[SupportResistanceZone], price: float
) -> SupportResistanceZone | None:
    eligible = [z for z in directional_resistances(zones) if z.high >= price]
    if not eligible:
        return None
    return min(eligible, key=lambda z: 0.0 if z.low <= price <= z.high else z.low - price)
