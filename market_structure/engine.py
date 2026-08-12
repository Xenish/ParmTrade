from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from .candles import normalize_candles
from .config import MarketStructureConfig
from .fvg import (
    actionable_fvgs,
    active_bearish_fvgs,
    active_bullish_fvgs,
    assess_raw_imbalance,
    detect_imbalances,
    detect_fvgs,
    dormant_imbalances,
    liquidity_voids,
    micro_imbalances,
    nearest_actionable_bearish_fvg,
    nearest_actionable_bullish_fvg,
    nearest_bearish_above,
    nearest_bearish_remaining_above,
    nearest_bullish_below,
    nearest_bullish_remaining_below,
    observe_imbalance_candidates,
    update_relevance,
)
from .indicators import atr_sma
from .liquidity import (
    buy_side_pools,
    latest_liquidity_event,
    liquidity_event_sort_key,
    liquidity_events,
    nearest_pool,
    replay_liquidity_pools,
    sell_side_pools,
)
from .models import (
    Candle,
    FVGDirection,
    LiquidityEventType,
    LiquidityPoolStatus,
    LiquiditySide,
    MarketStructureSnapshot,
)
from .pivots import detect_pivots
from .support_resistance import (
    active_resistances,
    active_supports,
    build_support_resistance_zones,
    contested_levels,
    crossed_unconfirmed_resistances,
    crossed_unconfirmed_supports,
    decision_exclusion_reasons,
    decision_resistances,
    decision_supports,
    directional_resistances,
    directional_supports,
    historical_key_levels,
    key_levels,
    legacy_crossed_unconfirmed_resistances,
    legacy_crossed_unconfirmed_supports,
    nearest_directional_resistance,
    nearest_directional_support,
    nearest_active_resistance,
    nearest_active_support,
    relevant_key_levels,
    structural_relevance_map,
)
from .version import ENGINE_VERSION, SCHEMA_VERSION


EXPECTED_INTERVAL_MS = {"15m": 15 * 60_000, "1h": 60 * 60_000}


def _bars_since(timestamp_ms: int | None, analysis_time_ms: int, interval_ms: int) -> int | None:
    if timestamp_ms is None:
        return None
    return max(0, (analysis_time_ms - timestamp_ms) // interval_ms)


def _zone_candidate_telemetry(
    zone: Any,
    *,
    zone_payload: dict[str, Any],
    reference_price: float | None,
    analysis_time_ms: int,
    interval_ms: int,
) -> dict[str, Any]:
    """Decision-neutral eligibility evidence for one S/R zone."""

    active_role = zone.active_role
    directional_state = zone.directional_state.value
    geometric_eligible = False
    if reference_price is not None and reference_price > 0:
        geometric_eligible = bool(
            (active_role == "SUPPORT" and zone.low <= reference_price)
            or (active_role == "RESISTANCE" and zone.high >= reference_price)
        )

    directional_reasons: list[str] = []
    directional_eligible = False
    if reference_price is None or reference_price <= 0:
        directional_reasons.append("REFERENCE_PRICE_UNAVAILABLE")
    elif directional_state == "SUPPORT":
        directional_eligible = zone.low <= reference_price
        if not directional_eligible:
            directional_reasons.append("SUPPORT_ABOVE_REFERENCE_PRICE")
    elif directional_state == "RESISTANCE":
        directional_eligible = zone.high >= reference_price
        if not directional_eligible:
            directional_reasons.append("RESISTANCE_BELOW_REFERENCE_PRICE")
    else:
        directional_reasons.append(f"DIRECTIONAL_STATE_{directional_state}")

    reaction_pcts = [
        float(item.reaction_pct)
        for item in zone.reaction_history
        if item.reaction_pct is not None
    ]
    return {
        "zoneId": zone.zone_id,
        "zoneLow": zone.low,
        "zoneHigh": zone.high,
        "midPrice": zone.center,
        "activeRole": active_role,
        "directionalState": directional_state,
        "distancePct": zone_payload.get("distancePct"),
        "semanticClass": zone.semantic_class.value,
        "historicalImportance": zone.structural_importance.value,
        "ageBars": zone_payload.get("ageBars"),
        "ageMinutes": max(0.0, (analysis_time_ms - zone.first_confirmed_at_ms) / 60_000),
        "touchCount": zone.touch_count,
        "barsSinceLastTouch": zone_payload.get("lastTouchBarsAgo"),
        "roleFlipCount": zone.role_flip_count,
        "barsSinceLastRoleFlip": _bars_since(
            zone.last_role_flip_time_ms, analysis_time_ms, interval_ms
        ),
        "currentRoleAgeBars": _bars_since(
            zone.directional_state_since_ms, analysis_time_ms, interval_ms
        ),
        "reactionCount": zone.reaction_count,
        "lastReactionPct": None if not reaction_pcts else reaction_pcts[-1],
        "maxReactionPct": None if not reaction_pcts else max(reaction_pcts),
        "isActive": active_role is not None,
        "geometricEligible": geometric_eligible,
        "directionalEligible": directional_eligible,
        "directionalExclusionReasons": directional_reasons,
    }


def _corridor_telemetry(levels: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize geometrically eligible S/R density at fixed percent radii."""

    radii = (("0_5", 0.5), ("1", 1.0), ("2", 2.0), ("3", 3.0))
    supports = [
        item for item in levels
        if item["activeRole"] == "SUPPORT" and item["geometricEligible"]
    ]
    resistances = [
        item for item in levels
        if item["activeRole"] == "RESISTANCE" and item["geometricEligible"]
    ]

    def within(items: list[dict[str, Any]], radius: float) -> list[dict[str, Any]]:
        selected = [
            item for item in items
            if item.get("distancePct") is not None and item["distancePct"] <= radius
        ]
        return sorted(selected, key=lambda item: (item["distancePct"], item["zoneId"]))

    result: dict[str, Any] = {}
    for label, radius in radii:
        result[f"supportCountWithin{label}Pct"] = len(within(supports, radius))
        result[f"resistanceCountWithin{label}Pct"] = len(within(resistances, radius))
    for label, radius in (("1", 1.0), ("2", 2.0)):
        result[f"supportsWithin{label}Pct"] = within(supports, radius)
        result[f"resistancesWithin{label}Pct"] = within(resistances, radius)
    return result


def _fvg_candidate_telemetry(
    candidate: Any,
    *,
    assessment: dict[str, Any],
    semantic_gap: Any | None,
    legacy_detected: bool,
    current_index: int | None,
    reference_price: float | None,
) -> dict[str, Any]:
    """Persist the existing classifier decision and its exclusion evidence."""

    classification = assessment.get("classification")
    reasons: list[str] = []
    if classification != "ACTIONABLE_FVG":
        reasons.append(str(assessment.get("reason") or "UNCLASSIFIED"))
        if candidate.timeframe != "15m":
            reasons.append("TIMEFRAME_NOT_ACTIONABLE_15M")
        if classification is not None:
            reasons.append(f"CLASSIFIED_AS_{classification}")
    reasons = list(dict.fromkeys(reasons))

    distance_pct = None
    if reference_price is not None and reference_price > 0:
        if reference_price < candidate.lower:
            distance = candidate.lower - reference_price
        elif reference_price > candidate.upper:
            distance = reference_price - candidate.upper
        else:
            distance = 0.0
        distance_pct = distance / reference_price * 100

    return {
        "fvgId": None if semantic_gap is None else semantic_gap.fvg_id,
        "candidateId": candidate.candidate_id,
        "timeframe": candidate.timeframe,
        "direction": candidate.direction.value,
        "lowerBound": candidate.lower,
        "upperBound": candidate.upper,
        "distancePct": distance_pct,
        "state": None if semantic_gap is None else semantic_gap.lifecycle_status.value,
        "originCleanliness": candidate.origin_cleanliness,
        "widthPct": candidate.width_pct,
        "widthAtr": candidate.width_atr,
        "middleBodyAtr": candidate.middle_candle_body_atr,
        "middleRangeAtr": candidate.middle_candle_range_atr,
        "mitigationPct": None if semantic_gap is None else semantic_gap.mitigation_pct,
        "ageBars": (
            None if current_index is None else max(0, current_index - candidate.creation_index)
        ),
        "isLegacyDetected": legacy_detected,
        "isSemanticCandidate": classification is not None,
        "isActionable": classification == "ACTIONABLE_FVG",
        "isLiquidityVoid": classification == "LIQUIDITY_VOID",
        "classification": classification,
        "classificationReason": assessment.get("reason"),
        "classificationEvidence": assessment.get("evidence"),
        "classificationExclusionReasons": reasons,
    }


def _cross_context_event(
    *,
    zone: Any,
    event: str,
    analysis_time_ms: int,
    reference_price: float,
    reference_source_candle: Candle | None,
    reference_price_is_external: bool,
) -> dict[str, Any]:
    """Serialize an MTF crossed-but-unconfirmed observation unambiguously.

    This is deliberately *not* appended to ``zone.structuralEvents`` because
    an unconfirmed cross is snapshot/reference-price context, not a confirmed
    timeframe structural event.  ``confirmedAtMs`` is therefore explicitly
    null while ``observedAtMs`` records when the context is knowable.
    """

    return {
        "event": event,
        "status": "UNCONFIRMED",
        "zoneId": zone.zone_id,
        "timeframe": zone.timeframe,
        "referencePrice": reference_price,
        "referencePriceSource": (
            "EXTERNAL_REFERENCE_PRICE"
            if reference_price_is_external
            else "LATEST_ELIGIBLE_CANDLE_CLOSE"
        ),
        "observedAtMs": analysis_time_ms,
        "sourceBarOpenTimeMs": (
            None if reference_source_candle is None else reference_source_candle.open_time_ms
        ),
        "sourceBarCloseTimeMs": (
            None
            if reference_source_candle is None
            else reference_source_candle.close_time_ms + 1
        ),
        "confirmedAtMs": None,
    }


def _validate_timeframe_candles(candles: tuple[Candle, ...], timeframe: str) -> dict[str, Any]:
    expected = EXPECTED_INTERVAL_MS[timeframe]
    duration_errors = [
        candle.open_time_ms
        for candle in candles
        if candle.close_time_ms - candle.open_time_ms + 1 != expected
    ]
    gap_pairs = [
        (candles[i - 1].open_time_ms, candles[i].open_time_ms)
        for i in range(1, len(candles))
        if candles[i].open_time_ms - candles[i - 1].open_time_ms != expected
    ]
    epoch_alignment_errors = [
        candle.open_time_ms for candle in candles if candle.open_time_ms % expected != 0
    ]
    if duration_errors or gap_pairs or epoch_alignment_errors:
        raise ValueError(
            f"{timeframe} candle serisi contiguous/aligned değil: "
            f"durationErrors={len(duration_errors)}, gapCount={len(gap_pairs)}, "
            f"epochAlignmentErrors={len(epoch_alignment_errors)}"
        )
    return {
        "expectedIntervalMs": expected,
        "isContiguous": True,
        "isEpochAligned": True,
        "gapCount": 0,
        "durationErrorCount": 0,
        "epochAlignmentErrorCount": 0,
    }


class MarketStructureEngine:
    """Stateless, deterministic market-structure analyzer.

    V1.3 keeps pivot detection and core zone construction intact while splitting
    structural importance from directional state and generalizing FVGs into an
    imbalance model.
    """

    def __init__(self, config: MarketStructureConfig | None = None) -> None:
        self.config = config or MarketStructureConfig()

    def analyze(
        self,
        *,
        candles_15m: Iterable[Candle | Sequence[Any] | dict[str, Any]],
        candles_1h: Iterable[Candle | Sequence[Any] | dict[str, Any]],
        analysis_time_ms: int,
        reference_price: float | None = None,
    ) -> MarketStructureSnapshot:
        if analysis_time_ms <= 0:
            raise ValueError("analysis_time_ms pozitif olmalıdır.")

        raw_15m = list(candles_15m)
        raw_1h = list(candles_1h)
        normalized = {
            "15m": normalize_candles(raw_15m, analysis_time_ms=analysis_time_ms),
            "1h": normalize_candles(raw_1h, analysis_time_ms=analysis_time_ms),
        }
        spacing = {
            timeframe: _validate_timeframe_candles(candles, timeframe)
            for timeframe, candles in normalized.items()
        }
        reference_price_is_external = reference_price is not None
        reference_source_candle: Candle | None = None
        if reference_price is None:
            source = normalized["15m"] or normalized["1h"]
            if source:
                reference_source_candle = source[-1]
                reference_price = reference_source_candle.close
        if reference_price is not None and reference_price <= 0:
            raise ValueError("reference_price pozitif olmalıdır.")

        timeframes: dict[str, Any] = {}
        diagnostics: dict[str, Any] = {"timeframes": {}}
        raw_counts = {"15m": len(raw_15m), "1h": len(raw_1h)}

        for timeframe in ("15m", "1h"):
            candles = normalized[timeframe]
            cfg = self.config.for_timeframe(timeframe)
            latest_atr = atr_sma(candles, cfg.atr_period)
            pivots = detect_pivots(
                candles,
                timeframe=timeframe,
                config=cfg,
                analysis_time_ms=analysis_time_ms,
            )
            liquidity_pools = replay_liquidity_pools(
                candles,
                pivots,
                timeframe=timeframe,
                config=cfg,
            )
            buy_liquidity_pools = buy_side_pools(liquidity_pools)
            sell_liquidity_pools = sell_side_pools(liquidity_pools)
            active_buy_liquidity_pools = [
                pool
                for pool in buy_liquidity_pools
                if pool.status is not LiquidityPoolStatus.TAKEN
            ]
            active_sell_liquidity_pools = [
                pool
                for pool in sell_liquidity_pools
                if pool.status is not LiquidityPoolStatus.TAKEN
            ]
            all_liquidity_events = liquidity_events(liquidity_pools)
            nearest_buy_liquidity = nearest_pool(
                liquidity_pools,
                side=LiquiditySide.BUY_SIDE,
                reference_price=reference_price,
            )
            nearest_sell_liquidity = nearest_pool(
                liquidity_pools,
                side=LiquiditySide.SELL_SIDE,
                reference_price=reference_price,
            )
            latest_buy_sweep = latest_liquidity_event(
                liquidity_pools,
                side=LiquiditySide.BUY_SIDE,
                event_type=LiquidityEventType.SWEEP,
            )
            latest_sell_sweep = latest_liquidity_event(
                liquidity_pools,
                side=LiquiditySide.SELL_SIDE,
                event_type=LiquidityEventType.SWEEP,
            )
            latest_buy_reclaim = latest_liquidity_event(
                liquidity_pools,
                side=LiquiditySide.BUY_SIDE,
                event_type=LiquidityEventType.RECLAIM,
            )
            latest_sell_reclaim = latest_liquidity_event(
                liquidity_pools,
                side=LiquiditySide.SELL_SIDE,
                event_type=LiquidityEventType.RECLAIM,
            )
            zones = build_support_resistance_zones(
                candles,
                pivots,
                timeframe=timeframe,
                config=cfg,
            )
            raw_imbalances, imbalances = detect_imbalances(
                candles,
                timeframe=timeframe,
                config=cfg,
                analysis_time_ms=analysis_time_ms,
                pivots=pivots,
            )
            update_relevance(
                imbalances,
                reference_price=reference_price,
                reference_atr=latest_atr,
                config=cfg,
            )

            raw_observations = observe_imbalance_candidates(
                raw_imbalances,
                candles,
                analysis_time_ms=analysis_time_ms,
            )

            # V1.2 compatibility set is rebuilt with the original width-floor
            # inclusion semantics.  Conservative V1.3.1 raw-only candidates
            # therefore do not silently disappear from deprecated consumers.
            fvgs = detect_fvgs(
                candles,
                timeframe=timeframe,
                config=cfg,
                analysis_time_ms=analysis_time_ms,
                pivots=pivots,
                raw_candidates=raw_imbalances,
                observations=raw_observations,
            )

            current_index = len(candles) - 1 if candles else None

            # S/R legacy + V1.3 semantic views.
            supports = active_supports(zones)
            resistances = active_resistances(zones)
            directional_sup = directional_supports(zones)
            directional_res = directional_resistances(zones)
            decision_sup = decision_supports(zones)
            decision_res = decision_resistances(zones)
            if reference_price is not None and reference_price > 0:
                directional_sup = [
                    zone for zone in directional_sup if zone.low <= reference_price
                ]
                directional_res = [
                    zone for zone in directional_res if zone.high >= reference_price
                ]
                decision_sup = [
                    zone for zone in decision_sup if zone.low <= reference_price
                ]
                decision_res = [
                    zone for zone in decision_res if zone.high >= reference_price
                ]
            contested = contested_levels(zones)
            keys = key_levels(zones)
            historical_keys = historical_key_levels(zones)
            near_support = (
                nearest_active_support(zones, reference_price) if reference_price is not None else None
            )
            near_resistance = (
                nearest_active_resistance(zones, reference_price) if reference_price is not None else None
            )
            near_directional_support = (
                nearest_directional_support(zones, reference_price) if reference_price is not None else None
            )
            near_directional_resistance = (
                nearest_directional_resistance(zones, reference_price) if reference_price is not None else None
            )
            relevance_by_zone = structural_relevance_map(zones, reference_price)
            relevant_keys = relevant_key_levels(zones, relevance_by_zone)
            crossed_supports = (
                crossed_unconfirmed_supports(zones, reference_price) if reference_price is not None else []
            )
            crossed_resistances = (
                crossed_unconfirmed_resistances(zones, reference_price) if reference_price is not None else []
            )
            legacy_crossed_supports = (
                legacy_crossed_unconfirmed_supports(zones, reference_price)
                if reference_price is not None
                else []
            )
            legacy_crossed_resistances = (
                legacy_crossed_unconfirmed_resistances(zones, reference_price)
                if reference_price is not None
                else []
            )
            crossed_unconfirmed_events = []
            if reference_price is not None:
                crossed_unconfirmed_events.extend(
                    _cross_context_event(
                        zone=zone,
                        event="CROSSED_BELOW_UNCONFIRMED",
                        analysis_time_ms=analysis_time_ms,
                        reference_price=reference_price,
                        reference_source_candle=reference_source_candle,
                        reference_price_is_external=reference_price_is_external,
                    )
                    for zone in crossed_supports
                )
                crossed_unconfirmed_events.extend(
                    _cross_context_event(
                        zone=zone,
                        event="CROSSED_ABOVE_UNCONFIRMED",
                        analysis_time_ms=analysis_time_ms,
                        reference_price=reference_price,
                        reference_source_candle=reference_source_candle,
                        reference_price_is_external=reference_price_is_external,
                    )
                    for zone in crossed_resistances
                )

            # Legacy FVG views.
            bullish = active_bullish_fvgs(fvgs)
            bearish = active_bearish_fvgs(fvgs)
            near_bull = nearest_bullish_below(fvgs, reference_price) if reference_price is not None else None
            near_bear = nearest_bearish_above(fvgs, reference_price) if reference_price is not None else None
            near_bull_remaining = (
                nearest_bullish_remaining_below(fvgs, reference_price) if reference_price is not None else None
            )
            near_bear_remaining = (
                nearest_bearish_remaining_above(fvgs, reference_price) if reference_price is not None else None
            )

            # V1.3 imbalance views.
            actionable = actionable_fvgs(imbalances)
            voids = liquidity_voids(imbalances)
            micros = micro_imbalances(imbalances)
            dormant = dormant_imbalances(imbalances)
            nearest_actionable_bull = (
                nearest_actionable_bullish_fvg(imbalances, reference_price)
                if reference_price is not None
                else None
            )
            nearest_actionable_bear = (
                nearest_actionable_bearish_fvg(imbalances, reference_price)
                if reference_price is not None
                else None
            )

            zone_dict = lambda z: z.to_dict(
                current_index=current_index,
                reference_price=reference_price,
                reference_atr=latest_atr,
                structural_relevance=relevance_by_zone.get(z.zone_id),
            )
            imbalance_dict = lambda g: g.to_dict(
                current_index=current_index,
                reference_price=reference_price,
                reference_atr=latest_atr,
            )
            zone_telemetry = [
                _zone_candidate_telemetry(
                    zone,
                    zone_payload=zone_dict(zone),
                    reference_price=reference_price,
                    analysis_time_ms=analysis_time_ms,
                    interval_ms=EXPECTED_INTERVAL_MS[timeframe],
                )
                for zone in zones
            ]
            semantic_by_candidate_id = {
                gap.raw_candidate_id: gap
                for gap in imbalances
                if gap.raw_candidate_id is not None
            }
            legacy_candidate_ids = {
                gap.raw_candidate_id
                for gap in fvgs
                if gap.raw_candidate_id is not None
            }
            candidate_assessments = {
                candidate.candidate_id: assess_raw_imbalance(candidate, config=cfg)
                for candidate in raw_imbalances
            }
            fvg_candidate_telemetry = [
                _fvg_candidate_telemetry(
                    candidate,
                    assessment=candidate_assessments[candidate.candidate_id],
                    semantic_gap=semantic_by_candidate_id.get(candidate.candidate_id),
                    legacy_detected=candidate.candidate_id in legacy_candidate_ids,
                    current_index=current_index,
                    reference_price=reference_price,
                )
                for candidate in raw_imbalances
            ]

            # Decision-facing inside flags must follow the explicit directional
            # state machine.  ``active_role`` is retained as a V1.2 lifecycle
            # compatibility view and can still be SUPPORT/RESISTANCE while the
            # semantic state is CONTESTED; using it here mislabeled churned
            # levels as actionable S/R.
            legacy_inside_support = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in supports)
            )
            legacy_inside_resistance = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in resistances)
            )
            inside_support = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in directional_sup)
            )
            inside_resistance = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in directional_res)
            )
            inside_contested = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in contested)
            )
            inside_decision_support = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in decision_sup)
            )
            inside_decision_resistance = bool(
                reference_price is not None
                and any(z.low <= reference_price <= z.high for z in decision_res)
            )
            decision_exclusions = []
            for zone in zones:
                exclusion_reasons = decision_exclusion_reasons(zone)
                if not exclusion_reasons:
                    continue
                decision_exclusions.append({
                    "zoneId": zone.zone_id,
                    "exclusionReasons": exclusion_reasons,
                    "interactionStatus": (
                        "DEPLETED"
                        if "REPEATED_BREAK_ROLE_FLIP_CHURN"
                        in exclusion_reasons
                        else zone.directional_state.value
                    ),
                })
            depleted_zone_ids = {
                item["zoneId"]
                for item in decision_exclusions
                if item["interactionStatus"] == "DEPLETED"
            }
            inside_bullish_fvg = bool(
                reference_price is not None
                and any(g.lower <= reference_price <= g.upper for g in bullish)
            )
            inside_bearish_fvg = bool(
                reference_price is not None
                and any(g.lower <= reference_price <= g.upper for g in bearish)
            )

            support_resistance_payload = {
                "zones": [zone_dict(z) for z in zones],
                # V1.3.4: lifetime importance is separate from snapshot relevance.
                # keyLevels remains a deprecated/research alias of the complete
                # historical KEY population for compatibility. Decision selection
                # must start from directional/contextual views instead.
                "keyLevels": [zone_dict(z) for z in keys],
                "historicalKeyLevels": [zone_dict(z) for z in historical_keys],
                "relevantKeyLevels": [zone_dict(z) for z in relevant_keys],
                "keyLevelsPolicy": {
                    "keyLevelsStatus": "DEPRECATED_RESEARCH_ONLY",
                    "decisionFacing": False,
                    "selectionBasis": "DIRECTIONAL_FIRST_THEN_STRUCTURAL_ENRICHMENT",
                    "relevanceModel": "SNAPSHOT_TOPOLOGICAL_RELEVANCE_V1",
                    "calibratedDistanceThreshold": None,
                },
                "directionalSupports": [zone_dict(z) for z in directional_sup],
                "directionalResistances": [zone_dict(z) for z in directional_res],
                "decisionSupportIds": [z.zone_id for z in decision_sup],
                "decisionResistanceIds": [z.zone_id for z in decision_res],
                "depletedLevelIds": sorted(depleted_zone_ids),
                "decisionExclusions": decision_exclusions,
                "activeSupports": [zone_dict(z) for z in supports],
                "activeResistances": [zone_dict(z) for z in resistances],
                "contestedLevels": [zone_dict(z) for z in contested],
                "nearestActiveSupport": None if near_support is None else zone_dict(near_support),
                "nearestActiveResistance": None if near_resistance is None else zone_dict(near_resistance),
                "nearestDirectionalSupport": (
                    None if near_directional_support is None else zone_dict(near_directional_support)
                ),
                "nearestDirectionalResistance": (
                    None if near_directional_resistance is None else zone_dict(near_directional_resistance)
                ),
                "crossedUnconfirmedSupports": [zone_dict(z) for z in crossed_supports],
                "crossedUnconfirmedResistances": [zone_dict(z) for z in crossed_resistances],
                "crossedUnconfirmedEvents": crossed_unconfirmed_events,
                "levelTelemetry": zone_telemetry,
                "corridorTelemetry": _corridor_telemetry(zone_telemetry),
                # Explicit legacy crossed context preserves old activeRole behavior
                # without leaking contested/unresolved zones into V1.3 semantics.
                "legacyCrossedUnconfirmedSupports": [zone_dict(z) for z in legacy_crossed_supports],
                "legacyCrossedUnconfirmedResistances": [zone_dict(z) for z in legacy_crossed_resistances],
                # V1.2 compatibility fields.
                "supports": [zone_dict(z) for z in supports],
                "resistances": [zone_dict(z) for z in resistances],
                "nearestSupport": None if near_support is None else zone_dict(near_support),
                "nearestResistance": None if near_resistance is None else zone_dict(near_resistance),
                # Preserve the long-lived compatibility flags for downstream
                # artifacts. New decision-facing consumers must use the
                # explicit directional fields below.
                "insideSupportZone": legacy_inside_support,
                "insideResistanceZone": legacy_inside_resistance,
                "insideDirectionalSupportZone": inside_support,
                "insideDirectionalResistanceZone": inside_resistance,
                "insideDecisionSupportZone": inside_decision_support,
                "insideDecisionResistanceZone": inside_decision_resistance,
                "insideContestedZone": inside_contested,
                "legacyInsideSupportZone": legacy_inside_support,
                "legacyInsideResistanceZone": legacy_inside_resistance,
                "semantic": {
                    "historicalKeyLevels": [zone_dict(z) for z in historical_keys],
                    "relevantKeyLevels": [zone_dict(z) for z in relevant_keys],
                    "directionalSupports": [zone_dict(z) for z in directional_sup],
                    "directionalResistances": [zone_dict(z) for z in directional_res],
                    "decisionSupportIds": [z.zone_id for z in decision_sup],
                    "decisionResistanceIds": [z.zone_id for z in decision_res],
                    "depletedLevelIds": sorted(depleted_zone_ids),
                    "decisionExclusions": decision_exclusions,
                    "activeSupports": [zone_dict(z) for z in supports],
                    "activeResistances": [zone_dict(z) for z in resistances],
                    "nearestActiveSupport": None if near_support is None else zone_dict(near_support),
                    "nearestActiveResistance": None if near_resistance is None else zone_dict(near_resistance),
                    "nearestDirectionalSupport": (
                        None if near_directional_support is None else zone_dict(near_directional_support)
                    ),
                    "nearestDirectionalResistance": (
                        None if near_directional_resistance is None else zone_dict(near_directional_resistance)
                    ),
                    "insideDirectionalSupportZone": inside_support,
                    "insideDirectionalResistanceZone": inside_resistance,
                    "insideDecisionSupportZone": inside_decision_support,
                    "insideDecisionResistanceZone": inside_decision_resistance,
                    "insideContestedZone": inside_contested,
                    "crossedUnconfirmedSupports": [zone_dict(z) for z in crossed_supports],
                    "crossedUnconfirmedResistances": [zone_dict(z) for z in crossed_resistances],
                    "crossedUnconfirmedEvents": crossed_unconfirmed_events,
                    "levelTelemetry": zone_telemetry,
                    "corridorTelemetry": _corridor_telemetry(zone_telemetry),
                },
            }

            imbalance_payload = {
                "semanticPolicy": {
                    "status": "RESEARCH_PROVISIONAL",
                    # Classification mathematics is deliberately unchanged in
                    # V1.3.5. Origin cleanliness is independent research
                    # evidence and must not masquerade as a classifier change.
                    "classifierVersion": "1.3.2-evidence",
                    "originCleanlinessEvidenceVersion": "1.0-research",
                    "originCleanlinessDecisionImpact": "NONE_RESEARCH_ONLY",
                },
                "relevancePolicy": {
                    "status": "RESEARCH_DEFAULT_NOT_CALIBRATED",
                    "distanceAtrThreshold": cfg.imbalance_relevance_distance_atr,
                },
                "rawCandidates": [candidate.to_dict() for candidate in raw_imbalances],
                "semanticAssessments": [
                    {
                        "candidateId": candidate.candidate_id,
                        **candidate_assessments[candidate.candidate_id],
                    }
                    for candidate in raw_imbalances
                ],
                "candidateTelemetry": fvg_candidate_telemetry,
                "rawObservations": [observation.to_dict() for observation in raw_observations],
                "all": [imbalance_dict(gap) for gap in imbalances],
                "actionableFvgs": [imbalance_dict(gap) for gap in actionable],
                "liquidityVoids": [imbalance_dict(gap) for gap in voids],
                "microImbalances": [imbalance_dict(gap) for gap in micros],
                "dormantImbalances": [imbalance_dict(gap) for gap in dormant],
                "nearestBullishFvg": (
                    None if nearest_actionable_bull is None else imbalance_dict(nearest_actionable_bull)
                ),
                "nearestBearishFvg": (
                    None if nearest_actionable_bear is None else imbalance_dict(nearest_actionable_bear)
                ),
            }

            legacy_fvg_payload = {
                "all": [imbalance_dict(g) for g in fvgs],
                "bullishActive": [imbalance_dict(g) for g in bullish],
                "bearishActive": [imbalance_dict(g) for g in bearish],
                "nearestBullishBelow": None if near_bull is None else imbalance_dict(near_bull),
                "nearestBearishAbove": None if near_bear is None else imbalance_dict(near_bear),
                "insideBullishFvg": inside_bullish_fvg,
                "insideBearishFvg": inside_bearish_fvg,
                "semantic": {
                    "nearestBullishRemainingBelow": (
                        None if near_bull_remaining is None else imbalance_dict(near_bull_remaining)
                    ),
                    "nearestBearishRemainingAbove": (
                        None if near_bear_remaining is None else imbalance_dict(near_bear_remaining)
                    ),
                    "directionAlignedBullishActive": [
                        imbalance_dict(g) for g in bullish if g.middle_candle_direction_aligned
                    ],
                    "directionAlignedBearishActive": [
                        imbalance_dict(g) for g in bearish if g.middle_candle_direction_aligned
                    ],
                },
            }

            pool_dict = lambda pool: pool.to_dict(
                reference_price=reference_price,
                reference_atr=latest_atr,
            )
            latest_liquidity_events = [
                event
                for event in (
                    latest_buy_sweep,
                    latest_sell_sweep,
                    latest_buy_reclaim,
                    latest_sell_reclaim,
                )
                if event is not None
            ]
            recent_liquidity_events = list(all_liquidity_events[-50:])
            recent_ids = {event.event_id for event in recent_liquidity_events}
            recent_liquidity_events.extend(
                event for event in latest_liquidity_events if event.event_id not in recent_ids
            )
            recent_liquidity_events.sort(key=liquidity_event_sort_key)
            nearest_buy_dict = (
                None if nearest_buy_liquidity is None else pool_dict(nearest_buy_liquidity)
            )
            nearest_sell_dict = (
                None if nearest_sell_liquidity is None else pool_dict(nearest_sell_liquidity)
            )
            liquidity_payload = {
                "pools": [pool_dict(pool) for pool in liquidity_pools],
                "buySidePools": [pool_dict(pool) for pool in buy_liquidity_pools],
                "sellSidePools": [pool_dict(pool) for pool in sell_liquidity_pools],
                "recentEvents": [event.to_dict() for event in recent_liquidity_events],
                "nearestBuySideLiquidity": nearest_buy_dict,
                "nearestSellSideLiquidity": nearest_sell_dict,
                "nearestBuySideLiquidityDistancePct": (
                    None if nearest_buy_dict is None else nearest_buy_dict["distancePct"]
                ),
                "nearestBuySideLiquidityDistanceAtr": (
                    None if nearest_buy_dict is None else nearest_buy_dict["distanceAtr"]
                ),
                "nearestSellSideLiquidityDistancePct": (
                    None if nearest_sell_dict is None else nearest_sell_dict["distancePct"]
                ),
                "nearestSellSideLiquidityDistanceAtr": (
                    None if nearest_sell_dict is None else nearest_sell_dict["distanceAtr"]
                ),
                "latestBuySideSweep": (
                    None if latest_buy_sweep is None else latest_buy_sweep.to_dict()
                ),
                "latestSellSideSweep": (
                    None if latest_sell_sweep is None else latest_sell_sweep.to_dict()
                ),
                "latestBuySideSweepReclaim": (
                    None if latest_buy_reclaim is None else latest_buy_reclaim.to_dict()
                ),
                "latestSellSideSweepReclaim": (
                    None if latest_sell_reclaim is None else latest_sell_reclaim.to_dict()
                ),
            }

            timeframes[timeframe] = {
                "referenceAtr": latest_atr,
                "pivots": [pivot.to_dict() for pivot in pivots],
                "supportResistance": support_resistance_payload,
                "imbalance": imbalance_payload,
                "liquidity": liquidity_payload,
                # Deprecated V1.2 namespace.
                "fvg": legacy_fvg_payload,
            }

            diagnostics["timeframes"][timeframe] = {
                "inputCandleCount": raw_counts[timeframe],
                **spacing[timeframe],
                "eligibleCandleCount": len(candles),
                "droppedByCutoffOrDuplicateCount": raw_counts[timeframe] - len(candles),
                "requiredHistoryBarsHint": cfg.required_history_bars,
                "historyRequirementMet": len(candles) >= cfg.required_history_bars,
                "atrAvailable": latest_atr is not None,
                "pivotCount": len(pivots),
                "liquidityPoolCount": len(liquidity_pools),
                "buySideLiquidityPoolCount": len(buy_liquidity_pools),
                "sellSideLiquidityPoolCount": len(sell_liquidity_pools),
                "activeBuySidePoolCount": len(active_buy_liquidity_pools),
                "activeSellSidePoolCount": len(active_sell_liquidity_pools),
                "buySideSweepCount": sum(pool.sweep_count for pool in buy_liquidity_pools),
                "sellSideSweepCount": sum(pool.sweep_count for pool in sell_liquidity_pools),
                "buySideReclaimCount": sum(
                    pool.reclaim_count for pool in buy_liquidity_pools
                ),
                "sellSideReclaimCount": sum(
                    pool.reclaim_count for pool in sell_liquidity_pools
                ),
                "takenPoolCount": sum(
                    pool.status is LiquidityPoolStatus.TAKEN for pool in liquidity_pools
                ),
                "zoneCount": len(zones),
                "activeSupportCount": len(supports),
                "activeResistanceCount": len(resistances),
                "directionalSupportCount": len(directional_sup),
                "directionalResistanceCount": len(directional_res),
                "contestedLevelCount": len(contested),
                "keyLevelCount": len(keys),
                # Deprecated V1.2 metric: CHOP semantic no longer emitted.
                "chopZoneCount": 0,
                "crossedUnconfirmedSupportCount": len(crossed_supports),
                "crossedUnconfirmedResistanceCount": len(crossed_resistances),
                "rawImbalanceCandidateCount": len(raw_imbalances),
                "rawImbalanceObservationCount": len(raw_observations),
                "rawOnlyImbalanceCandidateCount": max(0, len(raw_imbalances) - len(imbalances)),
                "semanticCoveragePct": (
                    0.0 if not raw_imbalances else len(imbalances) / len(raw_imbalances) * 100.0
                ),
                "imbalanceCount": len(imbalances),
                "actionableFvgCount": len(actionable),
                "liquidityVoidCount": len(voids),
                "microImbalanceCount": len(micros),
                "dormantImbalanceCount": len(dormant),
                # Legacy FVG diagnostics.
                "fvgCount": len(fvgs),
                "activeBullishFvgCount": len(bullish),
                "activeBearishFvgCount": len(bearish),
                "directionAlignedBullishFvgCount": len(
                    [g for g in bullish if g.middle_candle_direction_aligned]
                ),
                "directionAlignedBearishFvgCount": len(
                    [g for g in bearish if g.middle_candle_direction_aligned]
                ),
                "activeActionableBullishCount": len(
                    [g for g in actionable if g.direction is FVGDirection.BULLISH]
                ),
                "activeActionableBearishCount": len(
                    [g for g in actionable if g.direction is FVGDirection.BEARISH]
                ),
            }

        return MarketStructureSnapshot(
            schema_version=SCHEMA_VERSION,
            engine_version=ENGINE_VERSION,
            config_hash=self.config.config_hash(),
            config=self.config.to_dict(),
            analysis_time_ms=analysis_time_ms,
            reference_price=reference_price,
            timeframes=timeframes,
            diagnostics=diagnostics,
        )
