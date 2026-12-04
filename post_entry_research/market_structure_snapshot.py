"""MarketStructure raw-record and compact projection helpers for Stage 4."""
from __future__ import annotations

import copy
import math
from typing import Mapping

from market_structure_projection import (
    MARKET_STRUCTURE_PROJECTION_VERSION,
    resolve_entity,
    resolve_entity_list,
)

POST_ENTRY_MARKET_STRUCTURE_PROJECTION = "POST_ENTRY_RESEARCH_COMPACT_V2"
LEGACY_POST_ENTRY_MARKET_STRUCTURE_PROJECTION = "POST_ENTRY_RESEARCH_COMPACT_V1"
_POST_ENTRY_MARKET_STRUCTURE_PROJECTIONS = frozenset({
    POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
    LEGACY_POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
})


def build_market_structure_ref(
    config_hash: str, symbol: str, analysis_time_ms: int, *,
    engine_version: str | None = None,
    schema_version: str | None = None,
    projection_version: str | None = None,
    history_scope: str | None = None,
) -> str:
    if not isinstance(config_hash, str) or not config_hash.strip():
        raise ValueError("config_hash non-empty str olmalıdır.")
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol non-empty str olmalıdır.")
    if isinstance(analysis_time_ms, bool) or not isinstance(analysis_time_ms, int) or analysis_time_ms < 0:
        raise ValueError("analysis_time_ms non-negative int olmalıdır.")
    provenance = (engine_version, projection_version, history_scope)
    if all(value is None for value in provenance):
        return f"MS:{config_hash}:{symbol}:{analysis_time_ms}"
    if any(not isinstance(value, str) or not value.strip() for value in provenance):
        raise ValueError("MarketStructure ref provenance alanları non-empty str olmalıdır.")
    if schema_version is not None and (
        not isinstance(schema_version, str) or not schema_version.strip()
    ):
        raise ValueError("MarketStructure ref schema_version non-empty str olmalıdır.")
    schema_component = f":{schema_version}" if schema_version is not None else ""
    return (
        f"MS:{engine_version}{schema_component}:{projection_version}:{history_scope}:"
        f"{config_hash}:{symbol}:{analysis_time_ms}"
    )


def _compact_zone(zone):
    if not isinstance(zone, Mapping):
        return None
    return copy.deepcopy({
        key: zone.get(key) for key in (
            "zoneId", "state", "activeRole", "low", "high", "center",
            "distancePct", "distanceAtr", "touchCount", "reactionCount",
            "breakCount", "reclaimCount", "roleFlipCount", "ageBars",
            "lastTouchBarsAgo", "maxReactionAtr",
            "previous20High", "previous20Low", "pivotRangePercentile20",
            "pivotVolumePercentile20", "pivotIsPrevious20Extreme",
            "pivotDistanceBeyondPreviousExtremeAtr", "zoneMergedPivotCount",
            "zoneMergedExtremePivotCount", "zoneMergedExtremeRatio",
            "touchEpisodeCount20", "wickRejectionCount20",
            "closeRejectionCount20", "reactionCount20", "maxReactionAtr20",
            "breakCount20", "reclaimCount20", "roleFlipCount20",
            "validatedAtMs", "validationClass",
        )
    })


def _compact_fvg(fvg):
    if not isinstance(fvg, Mapping):
        return None
    return copy.deepcopy({
        key: fvg.get(key) for key in (
            "fvgId", "direction", "lower", "upper", "distancePct", "distanceAtr",
            "widthPct", "widthAtr", "ageBars", "status", "mitigationPct",
            "availableAtMs", "middleCandleBodyAtr", "middleCandleRangeAtr",
            "middleCandleRvol",
            "bCandlePrevious20High", "bCandlePrevious20Low",
            "bCandleRangePercentile20", "bCandleVolumePercentile20",
            "bCandleBreaksPrevious20High", "bCandleBreaksPrevious20Low",
            "bCandleBreaksPrevious20Extreme",
            "bCandleClosesThroughPrevious20High",
            "bCandleClosesThroughPrevious20Low", "firstTouchAtMs",
            "barsToFirstTouch", "firstTouchMitigationPct", "maxMitigationPct",
            "reactionAtr5Bars", "reactionAtr10Bars", "reactionAtr20Bars",
            "maxReactionAtrBeforeInvalidation", "reactionThresholdHit",
            "barsToReactionThreshold", "barsToFullMitigation",
            "barsToInvalidation", "fullyMitigatedAtMs", "invalidatedAtMs",
            "validationClass",
        )
    })


def _compact_semantic_zone(zone):
    if not isinstance(zone, Mapping):
        return None
    return copy.deepcopy({
        key: zone.get(key) for key in (
            "zoneId", "state", "activeRole", "directionalState",
            "structuralImportance", "structuralRelevance",
            "directionallyRelevant", "semanticClass", "priceRelation",
            "currentPriceContext",
            "originLow", "originHigh", "validatedLow", "validatedHigh",
            "low", "high", "center", "distancePct", "distanceAtr",
            "touchCount", "reactionCount", "successfulReactionCount",
            "pendingReactionCount", "roleFlipCount", "ageBars", "lastTouchBarsAgo",
            "previous20High", "previous20Low", "pivotRangePercentile20",
            "pivotVolumePercentile20", "pivotIsPrevious20Extreme",
            "pivotDistanceBeyondPreviousExtremeAtr", "zoneMergedPivotCount",
            "zoneMergedExtremePivotCount", "zoneMergedExtremeRatio",
            "touchEpisodeCount20", "wickRejectionCount20",
            "closeRejectionCount20", "reactionCount20", "maxReactionAtr20",
            "breakCount20", "reclaimCount20", "roleFlipCount20",
            "validatedAtMs", "validationClass",
        )
    })


def _compact_semantic_imbalance(imbalance):
    if not isinstance(imbalance, Mapping):
        return None
    return copy.deepcopy({
        key: imbalance.get(key) for key in (
            "imbalanceId", "fvgId", "imbalanceType", "direction",
            "lifecycleStatus", "relevanceStatus", "lower", "upper",
            "originalLower", "originalUpper", "remainingLower",
            "remainingUpper", "remainingPct", "distancePct", "distanceAtr",
            "remainingDistancePct", "remainingDistanceAtr", "widthPct",
            "widthAtr", "ageBars", "availableAtMs",
            "originCleanliness", "originCleanlinessBasis",
            "originAnchorPivotId", "originAnchorPivotTimeMs",
            "originPriorOverlapCount", "originPriorWickOverlapCount",
            "originPriorBodyOverlapCount", "originPriorOverlapPct",
            "bCandlePrevious20High", "bCandlePrevious20Low",
            "bCandleRangePercentile20", "bCandleVolumePercentile20",
            "bCandleBreaksPrevious20High", "bCandleBreaksPrevious20Low",
            "bCandleBreaksPrevious20Extreme",
            "bCandleClosesThroughPrevious20High",
            "bCandleClosesThroughPrevious20Low", "firstTouchAtMs",
            "barsToFirstTouch", "firstTouchMitigationPct", "maxMitigationPct",
            "reactionAtr5Bars", "reactionAtr10Bars", "reactionAtr20Bars",
            "maxReactionAtrBeforeInvalidation", "reactionThresholdHit",
            "barsToReactionThreshold", "barsToFullMitigation",
            "barsToInvalidation", "fullyMitigatedAtMs", "invalidatedAtMs",
            "validationClass",
        )
    })


def _validation_fvg_entity(fvg):
    if not isinstance(fvg, Mapping):
        return None
    payload = {
        key: fvg.get(key) for key in (
            "fvgId", "timeframe", "direction", "status", "availableAtMs",
            "bCandlePrevious20High", "bCandlePrevious20Low",
            "bCandleRangePercentile20", "bCandleVolumePercentile20",
            "bCandleBreaksPrevious20High", "bCandleBreaksPrevious20Low",
            "bCandleBreaksPrevious20Extreme",
            "bCandleClosesThroughPrevious20High",
            "bCandleClosesThroughPrevious20Low", "firstTouchAtMs",
            "barsToFirstTouch", "firstTouchMitigationPct", "maxMitigationPct",
            "reactionAtr5Bars", "reactionAtr10Bars", "reactionAtr20Bars",
            "maxReactionAtrBeforeInvalidation", "reactionThresholdHit",
            "barsToReactionThreshold", "barsToFullMitigation",
            "barsToInvalidation", "fullyMitigatedAtMs", "invalidatedAtMs",
            "validationClass",
        )
    }
    return copy.deepcopy({key: value for key, value in payload.items() if value is not None})


def _validation_entities(raw: Mapping) -> dict[str, object]:
    timeframes = raw.get("timeframes") if isinstance(raw, Mapping) else None
    output: dict[str, object] = {}
    for timeframe in ("15m", "1h"):
        value = timeframes.get(timeframe) if isinstance(timeframes, Mapping) else None
        fvg = value.get("fvg") if isinstance(value, Mapping) else None
        gaps = list(fvg.get("all") or []) if isinstance(fvg, Mapping) else []
        terminal_gaps = [
            item for item in gaps
            if isinstance(item, Mapping)
            and item.get("status") in {"FULLY_MITIGATED", "INVALIDATED"}
        ]
        selected_gaps = sorted(
            terminal_gaps,
            key=lambda item: (
                item.get("invalidatedAtMs") or item.get("fullyMitigatedAtMs")
                or item.get("availableAtMs") or -1,
                item.get("fvgId") or "",
            ),
        )[-1:]
        output[timeframe] = {
            "fvgs": [
                entity for item in selected_gaps
                if (entity := _validation_fvg_entity(item)) is not None
            ],
            "sourceTerminalFvgCount": len(terminal_gaps),
            "retentionPolicy": "LATEST_TERMINAL_FVG",
            "truncated": len(terminal_gaps) > len(selected_gaps),
        }
    return output


def _selector(namespace, semantic, field):
    return semantic.get(field) if field in semantic else namespace.get(field)


def _compact_liquidity_pool(pool):
    if not isinstance(pool, Mapping):
        return None
    return copy.deepcopy({
        "poolId": pool.get("liquidityPoolId"),
        "side": pool.get("side"),
        "low": pool.get("low"),
        "high": pool.get("high"),
        "distanceAtr": pool.get("distanceAtr"),
        "status": pool.get("status"),
        "touchCount": pool.get("touchCount"),
        "sweepCount": pool.get("sweepCount"),
        "reclaimCount": pool.get("reclaimCount"),
    })


def _compact_liquidity_event(event, pool_by_id):
    if not isinstance(event, Mapping):
        return None
    pool = pool_by_id.get(event.get("poolId"), {})
    event_type = event.get("eventType")
    if event_type == "RECLAIM":
        event_type = "SWEEP_RECLAIM"
    return copy.deepcopy({
        "eventId": event.get("eventId"),
        "poolId": event.get("poolId"),
        "eventType": event_type,
        "side": pool.get("side"),
        "eventTimeMs": event.get("availableAtMs"),
        "wickExtensionAtr": event.get("wickExtensionAtr"),
        "closeRelation": event.get("closeRelation"),
    })


def _semantic_liquidity_summary(raw_timeframe, *, analysis_time_ms, interval_ms):
    empty = {
        "nearestBuySideLiquidity": None,
        "nearestSellSideLiquidity": None,
        "buySideLiquidityDistanceAtr": None,
        "sellSideLiquidityDistanceAtr": None,
        "activeBuySidePoolCount": None,
        "activeSellSidePoolCount": None,
        "latestBuySideSweep": None,
        "latestSellSideSweep": None,
        "latestBuySideSweepReclaim": None,
        "latestSellSideSweepReclaim": None,
        "latestBuySideTaken": None,
        "latestSellSideTaken": None,
        "barsSinceBuySideSweep": None,
        "barsSinceSellSideSweep": None,
        "buySideSweep": None,
        "sellSideSweep": None,
        "buySideReclaim": None,
        "sellSideReclaim": None,
        "buySideTaken": None,
        "sellSideTaken": None,
        "buySideSweepCount": None,
        "sellSideSweepCount": None,
        "buySideReclaimCount": None,
        "sellSideReclaimCount": None,
    }
    if not isinstance(raw_timeframe, Mapping):
        return empty
    liquidity = raw_timeframe.get("liquidity")
    if not isinstance(liquidity, Mapping):
        return empty
    pools = [item for item in liquidity.get("pools", []) if isinstance(item, Mapping)]
    events = [item for item in liquidity.get("recentEvents", []) if isinstance(item, Mapping)]
    pool_by_id = {
        item.get("liquidityPoolId"): item
        for item in pools if isinstance(item.get("liquidityPoolId"), str)
    }

    def pool_selector(field):
        return _compact_liquidity_pool(resolve_entity(
            liquidity, liquidity.get(field), all_key="pools", id_key="liquidityPoolId"
        ))

    def event_selector(field):
        return _compact_liquidity_event(resolve_entity(
            liquidity, liquidity.get(field), all_key="recentEvents", id_key="eventId"
        ), pool_by_id)

    def latest_taken(side):
        matches = [
            item for item in events
            if item.get("eventType") == "TAKEN"
            and pool_by_id.get(item.get("poolId"), {}).get("side") == side
        ]
        latest = max(
            matches,
            key=lambda item: (item.get("availableAtMs") or -1, item.get("eventId") or ""),
            default=None,
        )
        return _compact_liquidity_event(latest, pool_by_id)

    buy_sweep = event_selector("latestBuySideSweep")
    sell_sweep = event_selector("latestSellSideSweep")
    buy_reclaim = event_selector("latestBuySideSweepReclaim")
    sell_reclaim = event_selector("latestSellSideSweepReclaim")
    buy_taken = latest_taken("BUY_SIDE")
    sell_taken = latest_taken("SELL_SIDE")

    def bars_since(event):
        event_time = None if event is None else event.get("eventTimeMs")
        if event_time is None or analysis_time_ms is None:
            return None
        return max(0, (int(analysis_time_ms) - int(event_time)) // interval_ms)

    def occurred_now(event):
        if event is None or event.get("eventTimeMs") is None or analysis_time_ms is None:
            return False
        return int(event["eventTimeMs"]) == int(analysis_time_ms)

    buy_pools = [item for item in pools if item.get("side") == "BUY_SIDE"]
    sell_pools = [item for item in pools if item.get("side") == "SELL_SIDE"]
    return {
        "nearestBuySideLiquidity": pool_selector("nearestBuySideLiquidity"),
        "nearestSellSideLiquidity": pool_selector("nearestSellSideLiquidity"),
        "buySideLiquidityDistanceAtr": liquidity.get("nearestBuySideLiquidityDistanceAtr"),
        "sellSideLiquidityDistanceAtr": liquidity.get("nearestSellSideLiquidityDistanceAtr"),
        "activeBuySidePoolCount": sum(item.get("status") != "TAKEN" for item in buy_pools),
        "activeSellSidePoolCount": sum(item.get("status") != "TAKEN" for item in sell_pools),
        "latestBuySideSweep": buy_sweep,
        "latestSellSideSweep": sell_sweep,
        "latestBuySideSweepReclaim": buy_reclaim,
        "latestSellSideSweepReclaim": sell_reclaim,
        "latestBuySideTaken": buy_taken,
        "latestSellSideTaken": sell_taken,
        "barsSinceBuySideSweep": bars_since(buy_sweep),
        "barsSinceSellSideSweep": bars_since(sell_sweep),
        "buySideSweep": occurred_now(buy_sweep),
        "sellSideSweep": occurred_now(sell_sweep),
        "buySideReclaim": occurred_now(buy_reclaim),
        "sellSideReclaim": occurred_now(sell_reclaim),
        "buySideTaken": occurred_now(buy_taken),
        "sellSideTaken": occurred_now(sell_taken),
        "buySideSweepCount": sum(int(item.get("sweepCount") or 0) for item in buy_pools),
        "sellSideSweepCount": sum(int(item.get("sweepCount") or 0) for item in sell_pools),
        "buySideReclaimCount": sum(int(item.get("reclaimCount") or 0) for item in buy_pools),
        "sellSideReclaimCount": sum(int(item.get("reclaimCount") or 0) for item in sell_pools),
    }


def _semantic_timeframe_summary(raw_timeframe, *, include_telemetry: bool = False):
    empty_imbalance = {
        "actionableBullishCount": None, "actionableBearishCount": None,
        "nearestBullishFvg": None, "nearestBearishFvg": None,
        "nearestBullishRemainingDistanceAtr": None,
        "nearestBearishRemainingDistanceAtr": None,
        "insideBullishActionableFvg": None,
        "insideBearishActionableFvg": None,
        "liquidityVoidCount": None, "dormantImbalanceCount": None,
        "microImbalanceCount": None,
    }
    if not isinstance(raw_timeframe, Mapping):
        return {
            "referenceAtr": None,
            "nearestActiveSupport": None,
            "nearestActiveResistance": None,
            "activeSupportDistanceAtr": None,
            "activeResistanceDistanceAtr": None,
            "insideActiveSupport": None,
            "insideActiveResistance": None,
            "activeSupportCount": None,
            "activeResistanceCount": None,
            "nearestDirectionalSupport": None,
            "nearestDirectionalResistance": None,
            "directionalSupportDistanceAtr": None,
            "directionalResistanceDistanceAtr": None,
            "insideDirectionalSupport": None,
            "insideDirectionalResistance": None,
            "directionalSupportCount": None,
            "directionalResistanceCount": None,
            "insideDecisionSupport": None,
            "insideDecisionResistance": None,
            "decisionSupportCount": None,
            "decisionResistanceCount": None,
            "decisionSupportIds": [],
            "decisionResistanceIds": [],
            "depletedLevelIds": [],
            "decisionExclusions": [],
            "historicalKeyLevelCount": None,
            "relevantKeyLevelCount": None,
            "crossedUnconfirmedSupportCount": None,
            "crossedUnconfirmedResistanceCount": None,
            "crossedUnconfirmedSupports": [],
            "crossedUnconfirmedResistances": [],
            "imbalance": empty_imbalance,
            "telemetry": {
                "levels": [], "corridor": {}, "fvgCandidates": [],
            },
        }

    sr = raw_timeframe.get("supportResistance") or {}
    sr_semantic = sr.get("semantic") if isinstance(sr.get("semantic"), Mapping) else {}
    imbalance = raw_timeframe.get("imbalance") or {}
    nearest_active_support_selector = _selector(sr, sr_semantic, "nearestActiveSupport")
    if (
        nearest_active_support_selector is None
        and "nearestActiveSupport" not in sr_semantic
        and "nearestActiveSupport" not in sr
    ):
        nearest_active_support_selector = sr.get("nearestSupport")
    nearest_active_resistance_selector = _selector(sr, sr_semantic, "nearestActiveResistance")
    if (
        nearest_active_resistance_selector is None
        and "nearestActiveResistance" not in sr_semantic
        and "nearestActiveResistance" not in sr
    ):
        nearest_active_resistance_selector = sr.get("nearestResistance")
    active_support_selector = _selector(sr, sr_semantic, "activeSupports")
    if active_support_selector is None:
        active_support_selector = sr.get("supports") or []
    active_resistance_selector = _selector(sr, sr_semantic, "activeResistances")
    if active_resistance_selector is None:
        active_resistance_selector = sr.get("resistances") or []
    nearest_active_support = _compact_semantic_zone(resolve_entity(
        sr, nearest_active_support_selector, all_key="zones", id_key="zoneId",
    ))
    nearest_active_resistance = _compact_semantic_zone(resolve_entity(
        sr, nearest_active_resistance_selector, all_key="zones", id_key="zoneId",
    ))
    nearest_support = _compact_semantic_zone(resolve_entity(
        sr, _selector(sr, sr_semantic, "nearestDirectionalSupport"),
        all_key="zones", id_key="zoneId",
    ))
    nearest_resistance = _compact_semantic_zone(resolve_entity(
        sr, _selector(sr, sr_semantic, "nearestDirectionalResistance"),
        all_key="zones", id_key="zoneId",
    ))
    directional_supports = _selector(sr, sr_semantic, "directionalSupports") or []
    directional_resistances = _selector(sr, sr_semantic, "directionalResistances") or []
    decision_support_ids = list(
        _selector(sr, sr_semantic, "decisionSupportIds") or []
    )
    decision_resistance_ids = list(
        _selector(sr, sr_semantic, "decisionResistanceIds") or []
    )
    depleted_level_ids = list(
        _selector(sr, sr_semantic, "depletedLevelIds") or []
    )
    zone_entities = {
        item.get("zoneId"): item
        for item in sr.get("zones", [])
        if isinstance(item, Mapping) and isinstance(item.get("zoneId"), str)
    }
    def inside_zone(identifier):
        zone = zone_entities.get(identifier, {})
        return (
            zone.get("currentPriceContext") == "INSIDE_ZONE"
            or zone.get("distancePct") == 0
        )

    decision_support_ids = [
        identifier for identifier in decision_support_ids if inside_zone(identifier)
    ]
    decision_resistance_ids = [
        identifier for identifier in decision_resistance_ids if inside_zone(identifier)
    ]
    depleted_level_ids = [
        identifier for identifier in depleted_level_ids if inside_zone(identifier)
    ]
    # Durable rows need the exclusion evidence affecting the current price,
    # not a repeated lifetime explanation for every historical zone.
    decision_exclusions = copy.deepcopy([
        item for item in (_selector(sr, sr_semantic, "decisionExclusions") or [])
        if isinstance(item, Mapping)
        and (
            zone_entities.get(item.get("zoneId"), {}).get("currentPriceContext")
            == "INSIDE_ZONE"
            or zone_entities.get(item.get("zoneId"), {}).get("distancePct") == 0
        )
    ])
    historical = _selector(sr, sr_semantic, "historicalKeyLevels") or []
    relevant = _selector(sr, sr_semantic, "relevantKeyLevels") or []
    crossed_supports = _selector(sr, sr_semantic, "crossedUnconfirmedSupports") or []
    crossed_resistances = _selector(sr, sr_semantic, "crossedUnconfirmedResistances") or []
    crossed_support_zones = [
        _compact_semantic_zone(item) for item in resolve_entity_list(
            sr, crossed_supports, all_key="zones", id_key="zoneId"
        )
    ] if isinstance(sr.get("zones"), list) else []
    crossed_resistance_zones = [
        _compact_semantic_zone(item) for item in resolve_entity_list(
            sr, crossed_resistances, all_key="zones", id_key="zoneId"
        )
    ] if isinstance(sr.get("zones"), list) else []

    actionable = resolve_entity_list(
        imbalance, imbalance.get("actionableFvgs"),
        all_key="all", id_key="imbalanceId",
    ) if isinstance(imbalance, Mapping) and isinstance(imbalance.get("all"), list) else []
    nearest_bullish = _compact_semantic_imbalance(resolve_entity(
        imbalance, imbalance.get("nearestBullishFvg"),
        all_key="all", id_key="imbalanceId",
    )) if isinstance(imbalance, Mapping) and isinstance(imbalance.get("all"), list) else None
    nearest_bearish = _compact_semantic_imbalance(resolve_entity(
        imbalance, imbalance.get("nearestBearishFvg"),
        all_key="all", id_key="imbalanceId",
    )) if isinstance(imbalance, Mapping) and isinstance(imbalance.get("all"), list) else None
    bullish_actionable = sum(item.get("direction") == "BULLISH" for item in actionable)
    bearish_actionable = sum(item.get("direction") == "BEARISH" for item in actionable)

    def zero_distance(entity, field="distanceAtr"):
        if entity is None or entity.get(field) is None:
            return None
        return math.isclose(float(entity[field]), 0.0, abs_tol=1e-12, rel_tol=0.0)

    inside_decision_support = _selector(
        sr, sr_semantic, "insideDecisionSupportZone"
    )
    inside_decision_resistance = _selector(
        sr, sr_semantic, "insideDecisionResistanceZone"
    )
    # Old/native synthetic fixtures do not carry the V1.5.8 decision surface.
    # Preserve readability by falling back to their directional truth rather
    # than emitting invalid nulls under the new summary version.
    if type(inside_decision_support) is not bool:
        inside_decision_support = bool(zero_distance(nearest_support))
        if inside_decision_support and nearest_support is not None:
            decision_support_ids = [nearest_support["zoneId"]]
    if type(inside_decision_resistance) is not bool:
        inside_decision_resistance = bool(zero_distance(nearest_resistance))
        if inside_decision_resistance and nearest_resistance is not None:
            decision_resistance_ids = [nearest_resistance["zoneId"]]

    return {
        "referenceAtr": raw_timeframe.get("referenceAtr"),
        "nearestActiveSupport": nearest_active_support,
        "nearestActiveResistance": nearest_active_resistance,
        "activeSupportDistanceAtr": (
            None if nearest_active_support is None else nearest_active_support.get("distanceAtr")
        ),
        "activeResistanceDistanceAtr": (
            None if nearest_active_resistance is None else nearest_active_resistance.get("distanceAtr")
        ),
        "insideActiveSupport": zero_distance(nearest_active_support),
        "insideActiveResistance": zero_distance(nearest_active_resistance),
        "activeSupportCount": len(active_support_selector),
        "activeResistanceCount": len(active_resistance_selector),
        "nearestDirectionalSupport": nearest_support,
        "nearestDirectionalResistance": nearest_resistance,
        "directionalSupportDistanceAtr": None if nearest_support is None else nearest_support.get("distanceAtr"),
        "directionalResistanceDistanceAtr": None if nearest_resistance is None else nearest_resistance.get("distanceAtr"),
        "insideDirectionalSupport": zero_distance(nearest_support),
        "insideDirectionalResistance": zero_distance(nearest_resistance),
        "directionalSupportCount": len(directional_supports),
        "directionalResistanceCount": len(directional_resistances),
        "insideDecisionSupport": inside_decision_support,
        "insideDecisionResistance": inside_decision_resistance,
        "decisionSupportCount": len(decision_support_ids),
        "decisionResistanceCount": len(decision_resistance_ids),
        "decisionSupportIds": sorted(decision_support_ids),
        "decisionResistanceIds": sorted(decision_resistance_ids),
        "depletedLevelIds": sorted(depleted_level_ids),
        "decisionExclusions": decision_exclusions,
        "historicalKeyLevelCount": len(historical),
        "relevantKeyLevelCount": len(relevant),
        "crossedUnconfirmedSupportCount": len(crossed_supports),
        "crossedUnconfirmedResistanceCount": len(crossed_resistances),
        "crossedUnconfirmedSupports": crossed_support_zones,
        "crossedUnconfirmedResistances": crossed_resistance_zones,
        "imbalance": {
            "actionableBullishCount": bullish_actionable,
            "actionableBearishCount": bearish_actionable,
            "nearestBullishFvg": nearest_bullish,
            "nearestBearishFvg": nearest_bearish,
            "nearestBullishRemainingDistanceAtr": None if nearest_bullish is None else nearest_bullish.get("remainingDistanceAtr"),
            "nearestBearishRemainingDistanceAtr": None if nearest_bearish is None else nearest_bearish.get("remainingDistanceAtr"),
            "insideBullishActionableFvg": zero_distance(nearest_bullish, "remainingDistanceAtr"),
            "insideBearishActionableFvg": zero_distance(nearest_bearish, "remainingDistanceAtr"),
            "liquidityVoidCount": len(imbalance.get("liquidityVoids") or []),
            "dormantImbalanceCount": len(imbalance.get("dormantImbalances") or []),
            "microImbalanceCount": len(imbalance.get("microImbalances") or []),
        },
        "telemetry": {
            "levels": copy.deepcopy(
                (_selector(sr, sr_semantic, "levelTelemetry") or [])
                if include_telemetry else []
            ),
            "corridor": copy.deepcopy(
                (_selector(sr, sr_semantic, "corridorTelemetry") or {})
                if include_telemetry else {}
            ),
            "fvgCandidates": copy.deepcopy(
                (imbalance.get("candidateTelemetry") or []) if include_telemetry else []
            ),
        },
    }


def _timeframe_summary(raw_timeframe):
    if not isinstance(raw_timeframe, Mapping):
        return {
            "referenceAtr": None,
            "nearestSupport": None, "nearestResistance": None,
            "supportDistanceAtr": None, "resistanceDistanceAtr": None,
            "insideSupport": None, "insideResistance": None,
            "nearestSupportState": None, "nearestResistanceState": None,
            "activeSupportCount": None, "activeResistanceCount": None,
            "nearestBullishFvgBelow": None, "nearestBearishFvgAbove": None,
            "insideBullishFvg": None, "insideBearishFvg": None,
            "activeBullishFvgCount": None, "activeBearishFvgCount": None,
        }
    sr = raw_timeframe.get("supportResistance") or {}
    fvg = raw_timeframe.get("fvg") or {}
    nearest_support = _compact_zone(resolve_entity(
        sr, sr.get("nearestSupport"), all_key="zones", id_key="zoneId"
    ))
    nearest_resistance = _compact_zone(resolve_entity(
        sr, sr.get("nearestResistance"), all_key="zones", id_key="zoneId"
    ))
    nearest_bull = _compact_fvg(resolve_entity(
        fvg, fvg.get("nearestBullishBelow"), all_key="all", id_key="fvgId"
    ))
    nearest_bear = _compact_fvg(resolve_entity(
        fvg, fvg.get("nearestBearishAbove"), all_key="all", id_key="fvgId"
    ))
    supports = sr.get("supports") if isinstance(sr.get("supports"), list) else []
    resistances = sr.get("resistances") if isinstance(sr.get("resistances"), list) else []
    bull = fvg.get("bullishActive") if isinstance(fvg.get("bullishActive"), list) else []
    bear = fvg.get("bearishActive") if isinstance(fvg.get("bearishActive"), list) else []
    return {
        "referenceAtr": raw_timeframe.get("referenceAtr"),
        "nearestSupport": nearest_support,
        "nearestResistance": nearest_resistance,
        "supportDistanceAtr": None if nearest_support is None else nearest_support.get("distanceAtr"),
        "resistanceDistanceAtr": None if nearest_resistance is None else nearest_resistance.get("distanceAtr"),
        "insideSupport": sr.get("insideSupportZone"),
        "insideResistance": sr.get("insideResistanceZone"),
        "nearestSupportState": None if nearest_support is None else nearest_support.get("state"),
        "nearestResistanceState": None if nearest_resistance is None else nearest_resistance.get("state"),
        "activeSupportCount": len(supports),
        "activeResistanceCount": len(resistances),
        "nearestBullishFvgBelow": nearest_bull,
        "nearestBearishFvgAbove": nearest_bear,
        "insideBullishFvg": fvg.get("insideBullishFvg"),
        "insideBearishFvg": fvg.get("insideBearishFvg"),
        "activeBullishFvgCount": len(bull),
        "activeBearishFvgCount": len(bear),
    }


MARKET_STRUCTURE_SUMMARY_VERSION = "3.4-semantic-sr-decision"
PREVIOUS_TELEMETRY_SUMMARY_VERSION = "3.3-semantic-telemetry"
PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION = "3.2-semantic-active-transitions"
PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION = "3.1-semantic-active-nearest"
PREVIOUS_LIQUIDITY_SUMMARY_VERSION = "3.0-semantic-liquidity"
PREVIOUS_SEMANTIC_SUMMARY_VERSION = "2.1-semantic"
LEGACY_SEMANTIC_SUMMARY_VERSION = "2.0-semantic"
_SEMANTIC_SUMMARY_VERSIONS = frozenset({
    MARKET_STRUCTURE_SUMMARY_VERSION, PREVIOUS_TELEMETRY_SUMMARY_VERSION,
    PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
    PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
    PREVIOUS_LIQUIDITY_SUMMARY_VERSION,
    PREVIOUS_SEMANTIC_SUMMARY_VERSION,
    LEGACY_SEMANTIC_SUMMARY_VERSION,
})


def build_post_entry_market_structure_summary(
    shadow: Mapping, *, include_telemetry: bool = False,
) -> dict[str, object]:
    if not isinstance(shadow, Mapping):
        raise TypeError("market structure shadow mapping olmalıdır.")
    status = shadow.get("marketStructureStatus") or "UNAVAILABLE"
    raw = shadow.get("marketStructure")
    if (
        isinstance(raw, Mapping)
        and raw.get("artifactProjection") in _POST_ENTRY_MARKET_STRUCTURE_PROJECTIONS
        and isinstance(raw.get("summary"), Mapping)
    ):
        return copy.deepcopy(dict(raw["summary"]))
    timeframes = raw.get("timeframes", {}) if isinstance(raw, Mapping) else {}
    legacy_15m = _timeframe_summary(timeframes.get("15m"))
    legacy_1h = _timeframe_summary(timeframes.get("1h"))
    semantic_capable = any(
        isinstance(timeframes.get(timeframe), Mapping)
        and (
            isinstance(timeframes[timeframe].get("imbalance"), Mapping)
            or isinstance(
                (timeframes[timeframe].get("supportResistance") or {}).get("semantic"),
                Mapping,
            )
            or "directionalSupports"
            in (timeframes[timeframe].get("supportResistance") or {})
        )
        for timeframe in ("15m", "1h")
    )
    if not semantic_capable:
        # Preserve the byte-stable Stage-4 V1 projection for old engine
        # artifacts. V1.3.4-native records take the V2 branch below.
        return {
            "status": status,
            "qualityReasons": copy.deepcopy(shadow.get("marketStructureQualityReasons") or []),
            "error": shadow.get("marketStructureError"),
            "15m": legacy_15m,
            "1h": legacy_1h,
        }
    semantic_15m = _semantic_timeframe_summary(
        timeframes.get("15m"), include_telemetry=include_telemetry,
    )
    semantic_1h = _semantic_timeframe_summary(
        timeframes.get("1h"), include_telemetry=include_telemetry,
    )
    analysis_time_ms = raw.get("analysisTimeMs")
    semantic_15m["liquidity"] = _semantic_liquidity_summary(
        timeframes.get("15m"), analysis_time_ms=analysis_time_ms,
        interval_ms=15 * 60_000,
    )
    semantic_1h["liquidity"] = _semantic_liquidity_summary(
        timeframes.get("1h"), analysis_time_ms=analysis_time_ms,
        interval_ms=60 * 60_000,
    )
    return {
        "status": status,
        "qualityReasons": copy.deepcopy(shadow.get("marketStructureQualityReasons") or []),
        "error": shadow.get("marketStructureError"),
        "summaryVersion": MARKET_STRUCTURE_SUMMARY_VERSION,
        "legacy": {"15m": copy.deepcopy(legacy_15m), "1h": copy.deepcopy(legacy_1h)},
        "semantic": {"15m": semantic_15m, "1h": semantic_1h},
        # Backward-compatible aliases for frozen Stage-4/5 consumers.
        "15m": legacy_15m,
        "1h": legacy_1h,
    }


def _selector_ids(namespace, selector, *, all_key: str, id_key: str) -> list[str]:
    if not isinstance(selector, list):
        return []
    resolved = (
        resolve_entity_list(namespace, selector, all_key=all_key, id_key=id_key)
        if isinstance(namespace.get(all_key), list) else selector
    )
    return sorted({
        item if isinstance(item, str) else item.get(id_key)
        for item in resolved
        if (
            isinstance(item, str) and item
            or isinstance(item, Mapping) and isinstance(item.get(id_key), str)
            and item.get(id_key)
        )
    })


def _transition_sets(raw: Mapping) -> dict[str, dict[str, list[str]]]:
    timeframes = raw.get("timeframes") if isinstance(raw.get("timeframes"), Mapping) else {}
    output = {}
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe) if isinstance(timeframes.get(timeframe), Mapping) else {}
        sr = tf.get("supportResistance") if isinstance(tf.get("supportResistance"), Mapping) else {}
        semantic = sr.get("semantic") if isinstance(sr.get("semantic"), Mapping) else {}
        imbalance = tf.get("imbalance") if isinstance(tf.get("imbalance"), Mapping) else {}
        directional_supports = semantic.get("directionalSupports", sr.get("directionalSupports"))
        directional_resistances = semantic.get("directionalResistances", sr.get("directionalResistances"))
        active_supports = semantic.get("activeSupports", sr.get("activeSupports", sr.get("supports")))
        active_resistances = semantic.get(
            "activeResistances", sr.get("activeResistances", sr.get("resistances"))
        )
        relevant = semantic.get("relevantKeyLevels", sr.get("relevantKeyLevels"))
        support_ids = _selector_ids(
            sr, directional_supports or [], all_key="zones", id_key="zoneId"
        )
        resistance_ids = _selector_ids(
            sr, directional_resistances or [], all_key="zones", id_key="zoneId"
        )
        zone_entities = {
            item.get("zoneId"): item for item in sr.get("zones", [])
            if isinstance(item, Mapping) and isinstance(item.get("zoneId"), str)
        }
        reference_price = raw.get("referencePrice")
        if isinstance(reference_price, (int, float)) and not isinstance(reference_price, bool):
            support_ids = sorted(
                identifier for identifier in support_ids
                if isinstance(zone_entities.get(identifier, {}).get("low"), (int, float))
                and zone_entities[identifier]["low"] <= reference_price
            )
            resistance_ids = sorted(
                identifier for identifier in resistance_ids
                if isinstance(zone_entities.get(identifier, {}).get("high"), (int, float))
                and zone_entities[identifier]["high"] >= reference_price
            )
        relevant_ids = _selector_ids(
            sr, relevant or [], all_key="zones", id_key="zoneId"
        )
        actionable_ids = _selector_ids(
            imbalance, imbalance.get("actionableFvgs") or [],
            all_key="all", id_key="imbalanceId",
        )
        entities = {
            item.get("imbalanceId"): item
            for item in imbalance.get("all", [])
            if isinstance(item, Mapping) and isinstance(item.get("imbalanceId"), str)
        }
        actionable_ids = sorted(
            identifier for identifier in actionable_ids
            if not any(
                key in entities.get(identifier, {})
                for key in ("isActionable", "classification", "imbalanceType")
            )
            or entities.get(identifier, {}).get("isActionable") is True
            or entities.get(identifier, {}).get("classification") == "ACTIONABLE_FVG"
            or entities.get(identifier, {}).get("imbalanceType") == "ACTIONABLE_FVG"
        )
        liquidity_void_ids = sorted(
            identifier for identifier in _selector_ids(
                imbalance, imbalance.get("liquidityVoids") or [],
                all_key="all", id_key="imbalanceId",
            )
            if not any(
                key in entities.get(identifier, {})
                for key in ("isLiquidityVoid", "classification", "imbalanceType")
            )
            or entities.get(identifier, {}).get("isLiquidityVoid") is True
            or entities.get(identifier, {}).get("classification") == "LIQUIDITY_VOID"
            or entities.get(identifier, {}).get("imbalanceType") == "LIQUIDITY_VOID"
        )
        output[timeframe] = {
            "activeSupportIds": _selector_ids(
                sr, active_supports or [], all_key="zones", id_key="zoneId"
            ),
            "activeResistanceIds": _selector_ids(
                sr, active_resistances or [], all_key="zones", id_key="zoneId"
            ),
            "directionalSupportIds": support_ids,
            "directionalResistanceIds": resistance_ids,
            "relevantKeyLevelIds": relevant_ids,
            "crossedUnconfirmedSupportIds": _selector_ids(
                sr, semantic.get("crossedUnconfirmedSupports", sr.get("crossedUnconfirmedSupports")) or [],
                all_key="zones", id_key="zoneId",
            ),
            "crossedUnconfirmedResistanceIds": _selector_ids(
                sr, semantic.get("crossedUnconfirmedResistances", sr.get("crossedUnconfirmedResistances")) or [],
                all_key="zones", id_key="zoneId",
            ),
            "actionableFvgIds": actionable_ids,
            "actionableBullishFvgIds": sorted(
                item for item in actionable_ids
                if entities.get(item, {}).get("direction") == "BULLISH"
            ),
            "actionableBearishFvgIds": sorted(
                item for item in actionable_ids
                if entities.get(item, {}).get("direction") == "BEARISH"
            ),
            "liquidityVoidIds": liquidity_void_ids,
            "dormantImbalanceIds": _selector_ids(
                imbalance, imbalance.get("dormantImbalances") or [],
                all_key="all", id_key="imbalanceId",
            ),
        }
    return output


def market_structure_summary_from_raw_record(record: Mapping) -> dict[str, object]:
    """Read both compact V1.3.4 and frozen full-payload raw records."""
    data = record.get("data") if isinstance(record, Mapping) else None
    if not isinstance(data, Mapping):
        raise TypeError("MarketStructure raw data mapping olmalıdır.")
    if data.get("artifactProjection") in _POST_ENTRY_MARKET_STRUCTURE_PROJECTIONS:
        summary = copy.deepcopy(data["summary"])
        # Entry-only candidate telemetry is persisted once in the linked raw
        # artifact. Feature rows intentionally carry the bounded base summary;
        # normalize the raw view before integrity comparison.
        if str(data.get("projectionVersion") or "").endswith("+entry-telemetry"):
            semantic = summary.get("semantic") if isinstance(summary, Mapping) else None
            if isinstance(semantic, Mapping):
                for timeframe in ("15m", "1h"):
                    value = semantic.get(timeframe)
                    if isinstance(value, dict) and "telemetry" in value:
                        value["telemetry"] = {"levels": [], "corridor": {}, "fvgCandidates": []}
        return summary
    return build_post_entry_market_structure_summary({
        "marketStructure": data,
        "marketStructureStatus": record.get("status"),
        "marketStructureQualityReasons": copy.deepcopy(record.get("qualityReasons") or []),
        "marketStructureError": record.get("error"),
    })


def build_post_entry_market_structure_persistence(
    shadow: Mapping, *, analysis_time_ms: int | None = None,
    include_telemetry: bool = False,
) -> dict[str, object] | None:
    """Project ephemeral V1.3.4 state to the bounded persistent contract."""
    raw = shadow.get("marketStructure") if isinstance(shadow, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    if raw.get("artifactProjection") in _POST_ENTRY_MARKET_STRUCTURE_PROJECTIONS:
        return copy.deepcopy(dict(raw))
    summary = build_post_entry_market_structure_summary(
        shadow, include_telemetry=include_telemetry,
    )
    return _persistence_from_summary(
        raw, summary, analysis_time_ms=analysis_time_ms,
        include_telemetry=include_telemetry,
    )


def _persistence_from_summary(raw, summary, *, analysis_time_ms, include_telemetry):
    """Consume an owned summary without recomputing its semantic projection."""
    if raw.get("artifactProjection") in _POST_ENTRY_MARKET_STRUCTURE_PROJECTIONS:
        return copy.deepcopy(dict(raw))
    if summary.get("summaryVersion") != MARKET_STRUCTURE_SUMMARY_VERSION:
        return copy.deepcopy(dict(raw))
    integration = raw.get("integrationProjection") if isinstance(raw.get("integrationProjection"), Mapping) else {}
    base_projection_version = str(
        integration.get("version") or MARKET_STRUCTURE_PROJECTION_VERSION
    )
    return {
        "artifactProjection": POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
        "analysisTimeMs": int(
            analysis_time_ms if analysis_time_ms is not None else raw.get("analysisTimeMs")
        ),
        "engineVersion": raw.get("engineVersion"),
        "schemaVersion": raw.get("schemaVersion"),
        "configHash": raw.get("configHash"),
        "projectionVersion": (
            f"{base_projection_version}+entry-telemetry"
            if include_telemetry else base_projection_version
        ),
        "historyScope": str(integration.get("historyScope") or "UNKNOWN"),
        "historyBars": copy.deepcopy(integration.get("historyBars") or {}),
        "historyCoverageThroughMs": integration.get("historyCoverageThroughMs"),
        "decisionImpact": integration.get("decisionImpact"),
        "summary": summary,
        "transitionSets": _transition_sets(raw),
        "validationEntities": _validation_entities(raw),
    }


def build_market_structure_raw_record(
    *, symbol: str, analysis_time_ms: int, shadow: Mapping, config_hash: str,
    include_telemetry: bool = False,
) -> dict[str, object] | None:
    raw = shadow.get("marketStructure") if isinstance(shadow, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    summary = build_post_entry_market_structure_summary(
        shadow, include_telemetry=include_telemetry,
    )
    return _raw_record_from_summary(
        symbol=symbol, analysis_time_ms=analysis_time_ms, shadow=shadow,
        config_hash=config_hash, include_telemetry=include_telemetry,
        summary=summary,
    )


def _raw_record_from_summary(
    *, symbol, analysis_time_ms, shadow, config_hash, include_telemetry, summary,
):
    raw = shadow["marketStructure"]
    semantic_v2 = summary.get("summaryVersion") in _SEMANTIC_SUMMARY_VERSIONS
    persisted_data = _persistence_from_summary(
        raw, summary, analysis_time_ms=analysis_time_ms,
        include_telemetry=include_telemetry,
    )
    projection_version = str(
        persisted_data.get("projectionVersion") if semantic_v2 else MARKET_STRUCTURE_PROJECTION_VERSION
    )
    history_scope = str(
        persisted_data.get("historyScope") if semantic_v2 else "UNKNOWN"
    )
    ref = build_market_structure_ref(
        config_hash, symbol, analysis_time_ms,
        engine_version=str(raw.get("engineVersion")),
        schema_version=(
            str(raw.get("schemaVersion"))
            if summary.get("summaryVersion") in {
                MARKET_STRUCTURE_SUMMARY_VERSION,
                PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
                PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
                PREVIOUS_LIQUIDITY_SUMMARY_VERSION,
            }
            else None
        ),
        projection_version=projection_version,
        history_scope=history_scope,
    ) if semantic_v2 else build_market_structure_ref(config_hash, symbol, analysis_time_ms)
    return {
        "marketStructureRef": ref,
        "symbol": symbol,
        "analysisTimeMs": analysis_time_ms,
        "engineVersion": persisted_data.get("engineVersion"),
        "schemaVersion": persisted_data.get("schemaVersion"),
        "configHash": persisted_data.get("configHash"),
        "status": shadow.get("marketStructureStatus"),
        "qualityReasons": copy.deepcopy(shadow.get("marketStructureQualityReasons") or []),
        "error": shadow.get("marketStructureError"),
        "data": persisted_data,
    }

_MARKET_STRUCTURE_SUMMARY_KEYS = frozenset({
    "status", "qualityReasons", "error", "summaryVersion",
    "legacy", "semantic", "15m", "1h",
})
_LEGACY_MARKET_STRUCTURE_SUMMARY_KEYS = frozenset({
    "status", "qualityReasons", "error", "15m", "1h",
})
_TIMEFRAME_SUMMARY_KEYS = frozenset({
    "referenceAtr", "nearestSupport", "nearestResistance",
    "supportDistanceAtr", "resistanceDistanceAtr", "insideSupport",
    "insideResistance", "nearestSupportState", "nearestResistanceState",
    "activeSupportCount", "activeResistanceCount", "nearestBullishFvgBelow",
    "nearestBearishFvgAbove", "insideBullishFvg", "insideBearishFvg",
    "activeBullishFvgCount", "activeBearishFvgCount",
})
_PRE_VALIDATION_COMPACT_ZONE_KEYS = frozenset({
    "zoneId", "state", "activeRole", "low", "high", "center",
    "distancePct", "distanceAtr", "touchCount", "reactionCount",
    "breakCount", "reclaimCount", "roleFlipCount", "ageBars",
    "lastTouchBarsAgo", "maxReactionAtr",
})
_COMPACT_ZONE_KEYS = _PRE_VALIDATION_COMPACT_ZONE_KEYS | frozenset({
    "previous20High", "previous20Low", "pivotRangePercentile20",
    "pivotVolumePercentile20", "pivotIsPrevious20Extreme",
    "pivotDistanceBeyondPreviousExtremeAtr", "zoneMergedPivotCount",
    "zoneMergedExtremePivotCount", "zoneMergedExtremeRatio",
    "touchEpisodeCount20", "wickRejectionCount20", "closeRejectionCount20",
    "reactionCount20", "maxReactionAtr20", "breakCount20", "reclaimCount20",
    "roleFlipCount20", "validatedAtMs", "validationClass",
})
_PRE_VALIDATION_COMPACT_FVG_KEYS = frozenset({
    "fvgId", "direction", "lower", "upper", "distancePct", "distanceAtr",
    "widthPct", "widthAtr", "ageBars", "status", "mitigationPct",
    "availableAtMs", "middleCandleBodyAtr", "middleCandleRangeAtr",
    "middleCandleRvol",
})
_FVG_VALIDATION_KEYS = frozenset({
    "bCandlePrevious20High", "bCandlePrevious20Low",
    "bCandleRangePercentile20", "bCandleVolumePercentile20",
    "bCandleBreaksPrevious20High", "bCandleBreaksPrevious20Low",
    "bCandleBreaksPrevious20Extreme", "bCandleClosesThroughPrevious20High",
    "bCandleClosesThroughPrevious20Low", "firstTouchAtMs", "barsToFirstTouch",
    "firstTouchMitigationPct", "maxMitigationPct", "reactionAtr5Bars",
    "reactionAtr10Bars", "reactionAtr20Bars", "maxReactionAtrBeforeInvalidation",
    "reactionThresholdHit", "barsToReactionThreshold", "barsToFullMitigation",
    "barsToInvalidation", "fullyMitigatedAtMs", "invalidatedAtMs",
    "validationClass",
})
_COMPACT_FVG_KEYS = _PRE_VALIDATION_COMPACT_FVG_KEYS | _FVG_VALIDATION_KEYS
_SEMANTIC_TIMEFRAME_KEYS = frozenset({
    "referenceAtr", "nearestDirectionalSupport", "nearestDirectionalResistance",
    "directionalSupportDistanceAtr", "directionalResistanceDistanceAtr",
    "insideDirectionalSupport", "insideDirectionalResistance",
    "directionalSupportCount", "directionalResistanceCount",
    "historicalKeyLevelCount", "relevantKeyLevelCount",
    "crossedUnconfirmedSupportCount", "crossedUnconfirmedResistanceCount",
    "crossedUnconfirmedSupports", "crossedUnconfirmedResistances",
    "imbalance",
})
_DECISION_SR_SEMANTIC_KEYS = frozenset({
    "insideDecisionSupport", "insideDecisionResistance",
    "decisionSupportCount", "decisionResistanceCount",
    "decisionSupportIds", "decisionResistanceIds", "depletedLevelIds",
    "decisionExclusions",
})
_ACTIVE_NEAREST_SEMANTIC_KEYS = frozenset({
    "nearestActiveSupport", "nearestActiveResistance",
    "activeSupportDistanceAtr", "activeResistanceDistanceAtr",
    "insideActiveSupport", "insideActiveResistance",
    "activeSupportCount", "activeResistanceCount",
})
_SEMANTIC_LIQUIDITY_KEYS = frozenset({
    "nearestBuySideLiquidity", "nearestSellSideLiquidity",
    "buySideLiquidityDistanceAtr", "sellSideLiquidityDistanceAtr",
    "activeBuySidePoolCount", "activeSellSidePoolCount",
    "latestBuySideSweep", "latestSellSideSweep",
    "latestBuySideSweepReclaim", "latestSellSideSweepReclaim",
    "latestBuySideTaken", "latestSellSideTaken",
    "barsSinceBuySideSweep", "barsSinceSellSideSweep",
    "buySideSweep", "sellSideSweep", "buySideReclaim", "sellSideReclaim",
    "buySideTaken", "sellSideTaken",
    "buySideSweepCount", "sellSideSweepCount",
    "buySideReclaimCount", "sellSideReclaimCount",
})
_PREVIOUS_LIQUIDITY_SEMANTIC_TIMEFRAME_KEYS = _SEMANTIC_TIMEFRAME_KEYS | {"liquidity"}
_PREVIOUS_TELEMETRY_SEMANTIC_TIMEFRAME_KEYS = (
    _PREVIOUS_LIQUIDITY_SEMANTIC_TIMEFRAME_KEYS
    | _ACTIVE_NEAREST_SEMANTIC_KEYS | {"telemetry"}
)
_CURRENT_SEMANTIC_TIMEFRAME_KEYS = (
    _PREVIOUS_TELEMETRY_SEMANTIC_TIMEFRAME_KEYS | _DECISION_SR_SEMANTIC_KEYS
)
_PREVIOUS_ACTIVE_SEMANTIC_TIMEFRAME_KEYS = (
    _PREVIOUS_LIQUIDITY_SEMANTIC_TIMEFRAME_KEYS | _ACTIVE_NEAREST_SEMANTIC_KEYS
)
_SEMANTIC_IMBALANCE_KEYS = frozenset({
    "actionableBullishCount", "actionableBearishCount",
    "nearestBullishFvg", "nearestBearishFvg",
    "nearestBullishRemainingDistanceAtr", "nearestBearishRemainingDistanceAtr",
    "insideBullishActionableFvg", "insideBearishActionableFvg",
    "liquidityVoidCount", "dormantImbalanceCount", "microImbalanceCount",
})
_LEGACY_SEMANTIC_TIMEFRAME_KEYS = _SEMANTIC_TIMEFRAME_KEYS - {
    "crossedUnconfirmedSupports", "crossedUnconfirmedResistances",
}
_PRE_VALIDATION_COMPACT_SEMANTIC_ZONE_KEYS = frozenset({
    "zoneId", "state", "activeRole", "directionalState",
    "structuralImportance", "structuralRelevance", "directionallyRelevant",
    "semanticClass", "priceRelation", "currentPriceContext",
    "originLow", "originHigh", "validatedLow",
    "validatedHigh", "low", "high", "center", "distancePct",
    "distanceAtr", "touchCount", "reactionCount", "successfulReactionCount",
    "pendingReactionCount", "roleFlipCount", "ageBars", "lastTouchBarsAgo",
})
_COMPACT_SEMANTIC_ZONE_KEYS = _PRE_VALIDATION_COMPACT_SEMANTIC_ZONE_KEYS | (
    _COMPACT_ZONE_KEYS - _PRE_VALIDATION_COMPACT_ZONE_KEYS
)
_LEGACY_COMPACT_SEMANTIC_ZONE_KEYS = _COMPACT_SEMANTIC_ZONE_KEYS - {
    "priceRelation", "currentPriceContext",
}
_PRE_VALIDATION_COMPACT_SEMANTIC_IMBALANCE_KEYS = frozenset({
    "imbalanceId", "fvgId", "imbalanceType", "direction",
    "lifecycleStatus", "relevanceStatus", "lower", "upper",
    "originalLower", "originalUpper", "remainingLower", "remainingUpper",
    "remainingPct", "distancePct", "distanceAtr", "remainingDistancePct",
    "remainingDistanceAtr", "widthPct", "widthAtr", "ageBars", "availableAtMs",
    "originCleanliness", "originCleanlinessBasis", "originAnchorPivotId",
    "originAnchorPivotTimeMs", "originPriorOverlapCount",
    "originPriorWickOverlapCount", "originPriorBodyOverlapCount",
    "originPriorOverlapPct",
})
_COMPACT_SEMANTIC_IMBALANCE_KEYS = (
    _PRE_VALIDATION_COMPACT_SEMANTIC_IMBALANCE_KEYS | _FVG_VALIDATION_KEYS
)
_LEVEL_TELEMETRY_KEYS = frozenset({
    "zoneId", "zoneLow", "zoneHigh", "midPrice", "activeRole",
    "directionalState", "distancePct", "semanticClass",
    "historicalImportance", "ageBars", "ageMinutes", "touchCount",
    "barsSinceLastTouch", "roleFlipCount", "barsSinceLastRoleFlip",
    "currentRoleAgeBars", "reactionCount", "lastReactionPct",
    "maxReactionPct", "isActive", "geometricEligible",
    "directionalEligible", "directionalExclusionReasons",
})
_FVG_CANDIDATE_TELEMETRY_KEYS = frozenset({
    "fvgId", "candidateId", "timeframe", "direction", "lowerBound",
    "upperBound", "distancePct", "state", "originCleanliness", "widthPct",
    "widthAtr", "middleBodyAtr", "middleRangeAtr", "mitigationPct",
    "ageBars", "isLegacyDetected", "isSemanticCandidate", "isActionable",
    "isLiquidityVoid", "classification", "classificationReason",
    "classificationEvidence", "classificationExclusionReasons",
})
_CORRIDOR_TELEMETRY_KEYS = frozenset({
    "supportCountWithin0_5Pct", "supportCountWithin1Pct",
    "supportCountWithin2Pct", "supportCountWithin3Pct",
    "resistanceCountWithin0_5Pct", "resistanceCountWithin1Pct",
    "resistanceCountWithin2Pct", "resistanceCountWithin3Pct",
    "supportsWithin1Pct", "supportsWithin2Pct",
    "resistancesWithin1Pct", "resistancesWithin2Pct",
})
_LEGACY_COMPACT_SEMANTIC_IMBALANCE_KEYS = _COMPACT_SEMANTIC_IMBALANCE_KEYS - {
    "originCleanliness", "originCleanlinessBasis", "originAnchorPivotId",
    "originAnchorPivotTimeMs", "originPriorOverlapCount",
    "originPriorWickOverlapCount", "originPriorBodyOverlapCount",
    "originPriorOverlapPct",
}
_COMPACT_LIQUIDITY_POOL_KEYS = frozenset({
    "poolId", "side", "low", "high", "distanceAtr", "status",
    "touchCount", "sweepCount", "reclaimCount",
})
_COMPACT_LIQUIDITY_EVENT_KEYS = frozenset({
    "eventId", "poolId", "eventType", "side", "eventTimeMs",
    "wickExtensionAtr", "closeRelation",
})


def _summary_number(value, path: str, *, non_negative: bool = False) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} numeric/None olmalıdır.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{path} finite olmalıdır.")
    if non_negative and number < 0:
        raise ValueError(f"{path} negatif olamaz.")


def _validate_compact_zone(value, path: str) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} mapping/None olmalıdır.")
    if set(value) not in {_COMPACT_ZONE_KEYS, _PRE_VALIDATION_COMPACT_ZONE_KEYS}:
        raise ValueError(f"{path} compact-zone key contract bozuk.")
    for field in (
        "low", "high", "center", "distancePct", "distanceAtr", "maxReactionAtr",
        "previous20High", "previous20Low", "pivotRangePercentile20",
        "pivotVolumePercentile20", "pivotDistanceBeyondPreviousExtremeAtr",
        "zoneMergedExtremeRatio", "maxReactionAtr20",
    ):
        _summary_number(value.get(field), f"{path}.{field}")
    low, high = value.get("low"), value.get("high")
    if low is not None and high is not None and float(low) > float(high):
        raise ValueError(f"{path}.low high'dan büyük olamaz.")
    for field in (
        "touchCount", "reactionCount", "breakCount", "reclaimCount",
        "roleFlipCount", "ageBars", "lastTouchBarsAgo",
        "zoneMergedPivotCount", "zoneMergedExtremePivotCount",
        "touchEpisodeCount20", "wickRejectionCount20", "closeRejectionCount20",
        "reactionCount20", "breakCount20", "reclaimCount20", "roleFlipCount20",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    extreme = value.get("pivotIsPrevious20Extreme")
    if extreme is not None and type(extreme) is not bool:
        raise TypeError(f"{path}.pivotIsPrevious20Extreme bool/None olmalıdır.")
    validation = value.get("validationClass")
    if validation is not None and validation not in {"RAW", "MATURE", "VALIDATED"}:
        raise ValueError(f"{path}.validationClass geçersiz.")


def _validate_compact_fvg(value, path: str) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} mapping/None olmalıdır.")
    if set(value) not in {_COMPACT_FVG_KEYS, _PRE_VALIDATION_COMPACT_FVG_KEYS}:
        raise ValueError(f"{path} compact-FVG key contract bozuk.")
    for field in (
        "lower", "upper", "distancePct", "distanceAtr", "widthPct", "widthAtr",
        "mitigationPct", "middleCandleBodyAtr", "middleCandleRangeAtr", "middleCandleRvol",
        "bCandlePrevious20High", "bCandlePrevious20Low",
        "bCandleRangePercentile20", "bCandleVolumePercentile20",
        "firstTouchMitigationPct", "maxMitigationPct", "reactionAtr5Bars",
        "reactionAtr10Bars", "reactionAtr20Bars", "maxReactionAtrBeforeInvalidation",
    ):
        _summary_number(value.get(field), f"{path}.{field}")
    lower, upper = value.get("lower"), value.get("upper")
    if lower is not None and upper is not None and float(lower) > float(upper):
        raise ValueError(f"{path}.lower upper'dan büyük olamaz.")
    age = value.get("ageBars")
    if age is not None and (isinstance(age, bool) or not isinstance(age, int) or age < 0):
        raise TypeError(f"{path}.ageBars non-negative int/None olmalıdır.")
    available = value.get("availableAtMs")
    if available is not None and (
        isinstance(available, bool) or not isinstance(available, int) or available < 0
    ):
        raise TypeError(f"{path}.availableAtMs non-negative int/None olmalıdır.")
    for field in (
        "barsToFirstTouch", "barsToReactionThreshold", "barsToFullMitigation",
        "barsToInvalidation", "firstTouchAtMs", "fullyMitigatedAtMs", "invalidatedAtMs",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    for field in (
        "bCandleBreaksPrevious20High", "bCandleBreaksPrevious20Low",
        "bCandleBreaksPrevious20Extreme", "bCandleClosesThroughPrevious20High",
        "bCandleClosesThroughPrevious20Low", "reactionThresholdHit",
    ):
        item = value.get(field)
        if item is not None and type(item) is not bool:
            raise TypeError(f"{path}.{field} bool/None olmalıdır.")
    validation = value.get("validationClass")
    if validation is not None and validation not in {"RAW", "MATURE", "REACTION_VALIDATED"}:
        raise ValueError(f"{path}.validationClass geçersiz.")


def _validate_timeframe_summary(value, path: str) -> None:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} mapping olmalıdır.")
    if set(value) != _TIMEFRAME_SUMMARY_KEYS:
        raise ValueError(f"{path} timeframe-summary key contract bozuk.")
    for field in ("referenceAtr", "supportDistanceAtr", "resistanceDistanceAtr"):
        _summary_number(value.get(field), f"{path}.{field}")
    for field in (
        "activeSupportCount", "activeResistanceCount", "activeBullishFvgCount",
        "activeBearishFvgCount",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    for field in ("insideSupport", "insideResistance", "insideBullishFvg", "insideBearishFvg"):
        item = value.get(field)
        if item is not None and type(item) is not bool:
            raise TypeError(f"{path}.{field} bool/None olmalıdır.")
    _validate_compact_zone(value.get("nearestSupport"), f"{path}.nearestSupport")
    _validate_compact_zone(value.get("nearestResistance"), f"{path}.nearestResistance")
    _validate_compact_fvg(value.get("nearestBullishFvgBelow"), f"{path}.nearestBullishFvgBelow")
    _validate_compact_fvg(value.get("nearestBearishFvgAbove"), f"{path}.nearestBearishFvgAbove")


def _validate_semantic_zone(value, path: str, *, legacy: bool = False) -> None:
    if value is None:
        return
    expected_keys = _LEGACY_COMPACT_SEMANTIC_ZONE_KEYS if legacy else _COMPACT_SEMANTIC_ZONE_KEYS
    old_keys = (
        _PRE_VALIDATION_COMPACT_SEMANTIC_ZONE_KEYS - {"priceRelation", "currentPriceContext"}
        if legacy else _PRE_VALIDATION_COMPACT_SEMANTIC_ZONE_KEYS
    )
    if not isinstance(value, Mapping) or set(value) not in {expected_keys, old_keys}:
        raise ValueError(f"{path} semantic-zone contract bozuk.")
    for field in (
        "originLow", "originHigh", "validatedLow", "validatedHigh",
        "low", "high", "center", "distancePct", "distanceAtr",
        "previous20High", "previous20Low", "pivotRangePercentile20",
        "pivotVolumePercentile20", "pivotDistanceBeyondPreviousExtremeAtr",
        "zoneMergedExtremeRatio", "maxReactionAtr20",
    ):
        _summary_number(value.get(field), f"{path}.{field}")
    for field in ("distancePct", "distanceAtr"):
        _summary_number(value.get(field), f"{path}.{field}", non_negative=True)
    for lower_key, upper_key in (
        ("originLow", "originHigh"), ("validatedLow", "validatedHigh"),
        ("low", "high"),
    ):
        lower, upper = value.get(lower_key), value.get(upper_key)
        if lower is not None and upper is not None and float(lower) > float(upper):
            raise ValueError(f"{path}.{lower_key}/{upper_key} sırası bozuk.")
    for field in (
        "touchCount", "reactionCount", "successfulReactionCount",
        "pendingReactionCount", "roleFlipCount", "ageBars", "lastTouchBarsAgo",
        "zoneMergedPivotCount", "zoneMergedExtremePivotCount",
        "touchEpisodeCount20", "wickRejectionCount20", "closeRejectionCount20",
        "reactionCount20", "breakCount20", "reclaimCount20", "roleFlipCount20",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    validation = value.get("validationClass")
    if validation is not None and validation not in {"RAW", "MATURE", "VALIDATED"}:
        raise ValueError(f"{path}.validationClass geçersiz.")
    relevant = value.get("directionallyRelevant")
    if relevant is not None and type(relevant) is not bool:
        raise TypeError(f"{path}.directionallyRelevant bool/None olmalıdır.")


def _validate_nearest_zone_consistency(
    value,
    path: str,
    *,
    expected_role: str | None,
    expected_directional_state: str | None,
    distance_atr,
    inside,
    count,
    require_price_relation: bool = True,
) -> None:
    """Bind selector identity, distance and containment fields together."""

    if value is None:
        if distance_atr is not None or inside is not None:
            raise ValueError(f"{path} null iken distance/inside null olmalıdır.")
        return
    if expected_role is not None and value.get("activeRole") != expected_role:
        raise ValueError(f"{path}.activeRole {expected_role} olmalıdır.")
    if (
        expected_directional_state is not None
        and value.get("directionalState") != expected_directional_state
    ):
        raise ValueError(
            f"{path}.directionalState {expected_directional_state} olmalıdır."
        )
    relation = value.get("priceRelation")
    allowed_relations = (
        {"ABOVE", "INSIDE"}
        if (expected_role or expected_directional_state) == "SUPPORT"
        else {"BELOW", "INSIDE"}
    )
    if require_price_relation and relation is None:
        raise ValueError(f"{path}.priceRelation zorunludur.")
    if relation is not None and relation not in allowed_relations:
        raise ValueError(f"{path}.priceRelation yönle uyuşmuyor.")
    zone_distance = value.get("distanceAtr")
    if zone_distance is not None and float(zone_distance) < 0.0:
        raise ValueError(f"{path}.distanceAtr negatif olamaz.")
    if distance_atr is not None and float(distance_atr) < 0.0:
        raise ValueError(f"{path} summary distanceAtr negatif olamaz.")
    if zone_distance is None or distance_atr is None:
        if zone_distance is not None or distance_atr is not None or inside is not None:
            raise ValueError(f"{path} distance/inside tutarlılığı bozuk.")
    else:
        if not math.isclose(
            float(zone_distance), float(distance_atr), rel_tol=1e-12, abs_tol=1e-12
        ):
            raise ValueError(f"{path} selector/summary distanceAtr uyuşmuyor.")
        expected_inside = math.isclose(
            float(zone_distance), 0.0, rel_tol=0.0, abs_tol=1e-12
        )
        if inside is not expected_inside:
            raise ValueError(f"{path} inside flag distanceAtr ile uyuşmuyor.")
        distance_pct = value.get("distancePct")
        if distance_pct is not None:
            pct_inside = math.isclose(
                float(distance_pct), 0.0, rel_tol=0.0, abs_tol=1e-12
            )
            if pct_inside is not expected_inside:
                raise ValueError(f"{path}.distancePct distanceAtr ile uyuşmuyor.")
        if relation is not None and (relation == "INSIDE") is not expected_inside:
            # Geometry uses exact price comparisons while compact selector
            # distances are normalized with a 1e-12 tolerance. At a boundary,
            # floating-point residue can therefore be a tiny positive distance
            # with ABOVE/BELOW even though the selector correctly marks INSIDE.
            boundary_rounding = (
                expected_inside
                and 0.0 < float(zone_distance) <= 1e-12
                and relation in allowed_relations - {"INSIDE"}
            )
            if not boundary_rounding:
                raise ValueError(f"{path}.priceRelation distanceAtr ile uyuşmuyor.")
    if count is not None and count < 1:
        raise ValueError(f"{path} mevcutken selector count en az 1 olmalıdır.")


def _validate_semantic_imbalance(value, path: str, *, legacy: bool = False) -> None:
    if value is None:
        return
    expected_keys = _LEGACY_COMPACT_SEMANTIC_IMBALANCE_KEYS if legacy else _COMPACT_SEMANTIC_IMBALANCE_KEYS
    old_keys = (
        _PRE_VALIDATION_COMPACT_SEMANTIC_IMBALANCE_KEYS - {
            "originCleanliness", "originCleanlinessBasis", "originAnchorPivotId",
            "originAnchorPivotTimeMs", "originPriorOverlapCount",
            "originPriorWickOverlapCount", "originPriorBodyOverlapCount",
            "originPriorOverlapPct",
        }
        if legacy else _PRE_VALIDATION_COMPACT_SEMANTIC_IMBALANCE_KEYS
    )
    if not isinstance(value, Mapping) or set(value) not in {expected_keys, old_keys}:
        raise ValueError(f"{path} semantic-imbalance contract bozuk.")
    if not isinstance(value.get("imbalanceId"), str) or not value["imbalanceId"]:
        raise TypeError(f"{path}.imbalanceId non-empty str olmalıdır.")
    if value.get("direction") not in {"BULLISH", "BEARISH"}:
        raise ValueError(f"{path}.direction geçersiz.")
    for field in (
        "lower", "upper", "originalLower", "originalUpper", "remainingLower",
        "remainingUpper", "remainingPct", "distancePct", "distanceAtr",
        "remainingDistancePct", "remainingDistanceAtr", "widthPct", "widthAtr",
        "originPriorOverlapPct",
        "bCandlePrevious20High", "bCandlePrevious20Low",
        "bCandleRangePercentile20", "bCandleVolumePercentile20",
        "firstTouchMitigationPct", "maxMitigationPct", "reactionAtr5Bars",
        "reactionAtr10Bars", "reactionAtr20Bars", "maxReactionAtrBeforeInvalidation",
    ):
        _summary_number(value.get(field), f"{path}.{field}")
    for field in (
        "remainingPct", "distancePct", "distanceAtr", "remainingDistancePct",
        "remainingDistanceAtr", "widthPct", "widthAtr",
    ):
        _summary_number(value.get(field), f"{path}.{field}", non_negative=True)
    for lower_key, upper_key in (
        ("lower", "upper"), ("originalLower", "originalUpper"),
        ("remainingLower", "remainingUpper"),
    ):
        lower, upper = value.get(lower_key), value.get(upper_key)
        if lower is not None and upper is not None and float(lower) > float(upper):
            raise ValueError(f"{path}.{lower_key}/{upper_key} sırası bozuk.")
    age = value.get("ageBars")
    if age is not None and (isinstance(age, bool) or not isinstance(age, int) or age < 0):
        raise TypeError(f"{path}.ageBars non-negative int/None olmalıdır.")
    cleanliness = value.get("originCleanliness")
    if cleanliness not in {"CLEAN", "PRETRADED", "UNKNOWN", None}:
        raise ValueError(f"{path}.originCleanliness geçersiz.")
    basis = value.get("originCleanlinessBasis")
    if basis is not None and (not isinstance(basis, str) or not basis):
        raise TypeError(f"{path}.originCleanlinessBasis str/None olmalıdır.")
    pivot_id = value.get("originAnchorPivotId")
    if pivot_id is not None and (not isinstance(pivot_id, str) or not pivot_id):
        raise TypeError(f"{path}.originAnchorPivotId str/None olmalıdır.")
    pivot_time = value.get("originAnchorPivotTimeMs")
    if pivot_time is not None and (isinstance(pivot_time, bool) or not isinstance(pivot_time, int) or pivot_time < 0):
        raise TypeError(f"{path}.originAnchorPivotTimeMs non-negative int/None olmalıdır.")
    for field in ("originPriorOverlapCount", "originPriorWickOverlapCount", "originPriorBodyOverlapCount"):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    overlap_pct = value.get("originPriorOverlapPct")
    if overlap_pct is not None and not 0.0 <= float(overlap_pct) <= 100.0:
        raise ValueError(f"{path}.originPriorOverlapPct 0..100 aralığında olmalıdır.")
    for field in (
        "barsToFirstTouch", "barsToReactionThreshold", "barsToFullMitigation",
        "barsToInvalidation", "firstTouchAtMs", "fullyMitigatedAtMs", "invalidatedAtMs",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    validation = value.get("validationClass")
    if validation is not None and validation not in {"RAW", "MATURE", "REACTION_VALIDATED"}:
        raise ValueError(f"{path}.validationClass geçersiz.")


def _validate_nearest_imbalance_consistency(
    value,
    path: str,
    *,
    expected_direction: str,
    summary_distance_atr,
    inside,
) -> None:
    if value is None:
        if summary_distance_atr is not None or inside is not None:
            raise ValueError(f"{path} null iken distance/inside null olmalıdır.")
        return
    if value.get("direction") != expected_direction:
        raise ValueError(f"{path}.direction {expected_direction} olmalıdır.")
    distance = value.get("remainingDistanceAtr")
    if distance is None or summary_distance_atr is None:
        if distance is not None or summary_distance_atr is not None or inside is not None:
            raise ValueError(f"{path} remaining distance/inside tutarlılığı bozuk.")
        return
    if not math.isclose(
        float(distance), float(summary_distance_atr), rel_tol=1e-12, abs_tol=1e-12
    ):
        raise ValueError(f"{path} selector/summary remainingDistanceAtr uyuşmuyor.")
    expected_inside = math.isclose(float(distance), 0.0, rel_tol=0.0, abs_tol=1e-12)
    if inside is not expected_inside:
        raise ValueError(f"{path} inside flag remainingDistanceAtr ile uyuşmuyor.")
    distance_pct = value.get("remainingDistancePct")
    if distance_pct is not None and (
        math.isclose(float(distance_pct), 0.0, rel_tol=0.0, abs_tol=1e-12)
        is not expected_inside
    ):
        raise ValueError(f"{path}.remainingDistancePct remainingDistanceAtr ile uyuşmuyor.")


def _validate_compact_liquidity_pool(value, path: str) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping) or set(value) != _COMPACT_LIQUIDITY_POOL_KEYS:
        raise ValueError(f"{path} compact liquidity pool contract bozuk.")
    for field in ("poolId", "side", "status"):
        if not isinstance(value.get(field), str) or not value[field]:
            raise TypeError(f"{path}.{field} non-empty str olmalıdır.")
    if value["side"] not in {"BUY_SIDE", "SELL_SIDE"}:
        raise ValueError(f"{path}.side geçersiz.")
    for field in ("low", "high"):
        _summary_number(value.get(field), f"{path}.{field}")
    _summary_number(value.get("distanceAtr"), f"{path}.distanceAtr", non_negative=True)
    if value.get("low") is not None and value.get("high") is not None and value["low"] > value["high"]:
        raise ValueError(f"{path}.low high'dan büyük olamaz.")
    for field in ("touchCount", "sweepCount", "reclaimCount"):
        item = value.get(field)
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise TypeError(f"{path}.{field} non-negative int olmalıdır.")


def _validate_compact_liquidity_event(value, path: str) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping) or set(value) != _COMPACT_LIQUIDITY_EVENT_KEYS:
        raise ValueError(f"{path} compact liquidity event contract bozuk.")
    for field in ("eventId", "poolId", "eventType", "side", "closeRelation"):
        if not isinstance(value.get(field), str) or not value[field]:
            raise TypeError(f"{path}.{field} non-empty str olmalıdır.")
    if value["eventType"] not in {"SWEEP", "SWEEP_RECLAIM", "TAKEN"}:
        raise ValueError(f"{path}.eventType geçersiz.")
    if value["side"] not in {"BUY_SIDE", "SELL_SIDE"}:
        raise ValueError(f"{path}.side geçersiz.")
    event_time = value.get("eventTimeMs")
    if isinstance(event_time, bool) or not isinstance(event_time, int) or event_time < 0:
        raise TypeError(f"{path}.eventTimeMs non-negative int olmalıdır.")
    _summary_number(value.get("wickExtensionAtr"), f"{path}.wickExtensionAtr")


def _validate_semantic_liquidity(value, path: str) -> None:
    if not isinstance(value, Mapping) or set(value) != _SEMANTIC_LIQUIDITY_KEYS:
        raise ValueError(f"{path} semantic liquidity contract bozuk.")
    _validate_compact_liquidity_pool(value.get("nearestBuySideLiquidity"), f"{path}.nearestBuySideLiquidity")
    _validate_compact_liquidity_pool(value.get("nearestSellSideLiquidity"), f"{path}.nearestSellSideLiquidity")
    for field in (
        "latestBuySideSweep", "latestSellSideSweep",
        "latestBuySideSweepReclaim", "latestSellSideSweepReclaim",
        "latestBuySideTaken", "latestSellSideTaken",
    ):
        _validate_compact_liquidity_event(value.get(field), f"{path}.{field}")
    for field in ("buySideLiquidityDistanceAtr", "sellSideLiquidityDistanceAtr"):
        _summary_number(value.get(field), f"{path}.{field}", non_negative=True)
    for field in (
        "activeBuySidePoolCount", "activeSellSidePoolCount",
        "barsSinceBuySideSweep", "barsSinceSellSideSweep",
        "buySideSweepCount", "sellSideSweepCount",
        "buySideReclaimCount", "sellSideReclaimCount",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    for field in (
        "buySideSweep", "sellSideSweep", "buySideReclaim", "sellSideReclaim",
        "buySideTaken", "sellSideTaken",
    ):
        if type(value.get(field)) is not bool:
            raise TypeError(f"{path}.{field} bool olmalıdır.")

    for side, pool_field, distance_field, count_field in (
        ("BUY_SIDE", "nearestBuySideLiquidity", "buySideLiquidityDistanceAtr", "activeBuySidePoolCount"),
        ("SELL_SIDE", "nearestSellSideLiquidity", "sellSideLiquidityDistanceAtr", "activeSellSidePoolCount"),
    ):
        pool = value.get(pool_field)
        distance = value.get(distance_field)
        if pool is None:
            if distance is not None:
                raise ValueError(f"{path}.{pool_field} null iken distance null olmalıdır.")
            continue
        if pool.get("side") != side:
            raise ValueError(f"{path}.{pool_field}.side {side} olmalıdır.")
        if pool.get("distanceAtr") is None or distance is None or not math.isclose(
            float(pool["distanceAtr"]), float(distance), rel_tol=1e-12, abs_tol=1e-12
        ):
            raise ValueError(f"{path}.{pool_field}/{distance_field} uyuşmuyor.")
        count = value.get(count_field)
        if count is not None and count < 1:
            raise ValueError(f"{path}.{pool_field} mevcutken {count_field} en az 1 olmalıdır.")

    for field, expected_side, expected_type in (
        ("latestBuySideSweep", "BUY_SIDE", "SWEEP"),
        ("latestSellSideSweep", "SELL_SIDE", "SWEEP"),
        ("latestBuySideSweepReclaim", "BUY_SIDE", "SWEEP_RECLAIM"),
        ("latestSellSideSweepReclaim", "SELL_SIDE", "SWEEP_RECLAIM"),
        ("latestBuySideTaken", "BUY_SIDE", "TAKEN"),
        ("latestSellSideTaken", "SELL_SIDE", "TAKEN"),
    ):
        event = value.get(field)
        if event is not None and (
            event.get("side") != expected_side or event.get("eventType") != expected_type
        ):
            raise ValueError(f"{path}.{field} side/eventType uyuşmuyor.")


def _validate_level_telemetry(value, path: str) -> None:
    if not isinstance(value, Mapping) or set(value) != _LEVEL_TELEMETRY_KEYS:
        raise ValueError(f"{path} level telemetry contract bozuk.")
    for field in (
        "zoneLow", "zoneHigh", "midPrice", "distancePct", "ageMinutes",
        "lastReactionPct", "maxReactionPct",
    ):
        _summary_number(value.get(field), f"{path}.{field}", non_negative=True)
    for field in (
        "ageBars", "touchCount", "barsSinceLastTouch", "roleFlipCount",
        "barsSinceLastRoleFlip", "currentRoleAgeBars", "reactionCount",
    ):
        item = value.get(field)
        if item is not None and (
            isinstance(item, bool) or not isinstance(item, int) or item < 0
        ):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    for field in ("isActive", "geometricEligible", "directionalEligible"):
        if type(value.get(field)) is not bool:
            raise TypeError(f"{path}.{field} bool olmalıdır.")
    reasons = value.get("directionalExclusionReasons")
    if not isinstance(reasons, list) or any(not isinstance(item, str) or not item for item in reasons):
        raise TypeError(f"{path}.directionalExclusionReasons string list olmalıdır.")
    if value.get("directionalEligible") and reasons:
        raise ValueError(f"{path} eligible iken exclusion reason taşıyamaz.")


def _validate_fvg_candidate_telemetry(value, path: str) -> None:
    if not isinstance(value, Mapping) or set(value) != _FVG_CANDIDATE_TELEMETRY_KEYS:
        raise ValueError(f"{path} FVG candidate telemetry contract bozuk.")
    for field in (
        "lowerBound", "upperBound", "distancePct", "widthPct", "widthAtr",
        "middleBodyAtr", "middleRangeAtr", "mitigationPct",
    ):
        _summary_number(value.get(field), f"{path}.{field}", non_negative=True)
    age = value.get("ageBars")
    if age is not None and (isinstance(age, bool) or not isinstance(age, int) or age < 0):
        raise TypeError(f"{path}.ageBars non-negative int/None olmalıdır.")
    for field in ("isLegacyDetected", "isSemanticCandidate", "isActionable", "isLiquidityVoid"):
        if type(value.get(field)) is not bool:
            raise TypeError(f"{path}.{field} bool olmalıdır.")
    reasons = value.get("classificationExclusionReasons")
    if not isinstance(reasons, list) or any(not isinstance(item, str) or not item for item in reasons):
        raise TypeError(f"{path}.classificationExclusionReasons string list olmalıdır.")
    if value.get("isActionable") and reasons:
        raise ValueError(f"{path} actionable iken exclusion reason taşıyamaz.")
    evidence = value.get("classificationEvidence")
    if not isinstance(evidence, Mapping):
        raise TypeError(f"{path}.classificationEvidence mapping olmalıdır.")


def _validate_telemetry(value, path: str) -> None:
    if not isinstance(value, Mapping) or set(value) != {"levels", "corridor", "fvgCandidates"}:
        raise ValueError(f"{path} telemetry contract bozuk.")
    levels = value.get("levels")
    if not isinstance(levels, list):
        raise TypeError(f"{path}.levels list olmalıdır.")
    for index, item in enumerate(levels):
        _validate_level_telemetry(item, f"{path}.levels[{index}]")
    corridor = value.get("corridor")
    if not isinstance(corridor, Mapping):
        raise TypeError(f"{path}.corridor mapping olmalıdır.")
    if corridor:
        if set(corridor) != _CORRIDOR_TELEMETRY_KEYS:
            raise ValueError(f"{path}.corridor contract bozuk.")
        for field in _CORRIDOR_TELEMETRY_KEYS:
            item = corridor.get(field)
            if field.endswith("Pct") and isinstance(item, list):
                for index, level in enumerate(item):
                    _validate_level_telemetry(level, f"{path}.corridor.{field}[{index}]")
            elif isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise TypeError(f"{path}.corridor.{field} non-negative int olmalıdır.")
    candidates = value.get("fvgCandidates")
    if not isinstance(candidates, list):
        raise TypeError(f"{path}.fvgCandidates list olmalıdır.")
    for index, item in enumerate(candidates):
        _validate_fvg_candidate_telemetry(item, f"{path}.fvgCandidates[{index}]")


def _validate_semantic_timeframe(
    value, path: str, *, legacy: bool = False, liquidity: bool = False,
    active_nearest: bool = False, telemetry: bool = False,
    decision_sr: bool = False,
) -> None:
    expected_keys = (
        _LEGACY_SEMANTIC_TIMEFRAME_KEYS if legacy
        else _CURRENT_SEMANTIC_TIMEFRAME_KEYS if decision_sr
        else _PREVIOUS_TELEMETRY_SEMANTIC_TIMEFRAME_KEYS if telemetry
        else _PREVIOUS_ACTIVE_SEMANTIC_TIMEFRAME_KEYS if active_nearest
        else _PREVIOUS_LIQUIDITY_SEMANTIC_TIMEFRAME_KEYS if liquidity
        else _SEMANTIC_TIMEFRAME_KEYS
    )
    # A newer in-memory summary may be relabelled by compatibility tests or
    # migration tooling. Accept the additive telemetry namespace on an older
    # semantic version without requiring it from genuinely old artifacts.
    telemetry_present = isinstance(value, Mapping) and "telemetry" in value
    if telemetry_present and "telemetry" not in expected_keys:
        expected_keys = expected_keys | {"telemetry"}
    decision_sr_present = (
        isinstance(value, Mapping)
        and _DECISION_SR_SEMANTIC_KEYS.issubset(value)
    )
    if decision_sr_present and not _DECISION_SR_SEMANTIC_KEYS.issubset(expected_keys):
        expected_keys = expected_keys | _DECISION_SR_SEMANTIC_KEYS
    if not isinstance(value, Mapping) or set(value) != expected_keys:
        raise ValueError(f"{path} semantic timeframe contract bozuk.")
    for field in (
        "referenceAtr", "directionalSupportDistanceAtr",
        "directionalResistanceDistanceAtr",
    ):
        _summary_number(value.get(field), f"{path}.{field}")
    for field in (
        "directionalSupportCount", "directionalResistanceCount",
        "historicalKeyLevelCount", "relevantKeyLevelCount",
        "crossedUnconfirmedSupportCount", "crossedUnconfirmedResistanceCount",
    ):
        item = value.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
    for field in ("insideDirectionalSupport", "insideDirectionalResistance"):
        item = value.get(field)
        if item is not None and type(item) is not bool:
            raise TypeError(f"{path}.{field} bool/None olmalıdır.")
    if decision_sr or decision_sr_present:
        for field in ("insideDecisionSupport", "insideDecisionResistance"):
            if type(value.get(field)) is not bool:
                raise TypeError(f"{path}.{field} bool olmalıdır.")
        for field in ("decisionSupportCount", "decisionResistanceCount"):
            item = value.get(field)
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise TypeError(f"{path}.{field} non-negative int olmalıdır.")
        for field, count_field in (
            ("decisionSupportIds", "decisionSupportCount"),
            ("decisionResistanceIds", "decisionResistanceCount"),
            ("depletedLevelIds", None),
        ):
            identifiers = value.get(field)
            if (
                not isinstance(identifiers, list)
                or any(not isinstance(item, str) or not item for item in identifiers)
                or identifiers != sorted(set(identifiers))
            ):
                raise ValueError(f"{path}.{field} unique sorted string list olmalıdır.")
            if count_field is not None and len(identifiers) != value.get(count_field):
                raise ValueError(f"{path}.{field} count ile uyuşmuyor.")
        exclusions = value.get("decisionExclusions")
        if not isinstance(exclusions, list):
            raise TypeError(f"{path}.decisionExclusions list olmalıdır.")
        for index, item in enumerate(exclusions):
            if (
                not isinstance(item, Mapping)
                or set(item) != {"zoneId", "exclusionReasons", "interactionStatus"}
                or not isinstance(item.get("zoneId"), str)
                or not item["zoneId"]
                or not isinstance(item.get("interactionStatus"), str)
                or not item["interactionStatus"]
                or not isinstance(item.get("exclusionReasons"), list)
                or any(
                    not isinstance(reason, str) or not reason
                    for reason in item["exclusionReasons"]
                )
            ):
                raise ValueError(f"{path}.decisionExclusions[{index}] contract bozuk.")
    _validate_semantic_zone(value.get("nearestDirectionalSupport"), f"{path}.nearestDirectionalSupport", legacy=legacy)
    _validate_semantic_zone(value.get("nearestDirectionalResistance"), f"{path}.nearestDirectionalResistance", legacy=legacy)
    _validate_nearest_zone_consistency(
        value.get("nearestDirectionalSupport"), f"{path}.nearestDirectionalSupport",
        expected_role=None, expected_directional_state="SUPPORT",
        distance_atr=value.get("directionalSupportDistanceAtr"),
        inside=value.get("insideDirectionalSupport"),
        count=value.get("directionalSupportCount"),
        require_price_relation=not legacy,
    )
    _validate_nearest_zone_consistency(
        value.get("nearestDirectionalResistance"), f"{path}.nearestDirectionalResistance",
        expected_role=None, expected_directional_state="RESISTANCE",
        distance_atr=value.get("directionalResistanceDistanceAtr"),
        inside=value.get("insideDirectionalResistance"),
        count=value.get("directionalResistanceCount"),
        require_price_relation=not legacy,
    )
    if active_nearest:
        for field in ("activeSupportDistanceAtr", "activeResistanceDistanceAtr"):
            _summary_number(value.get(field), f"{path}.{field}")
        for field in ("activeSupportCount", "activeResistanceCount"):
            item = value.get(field)
            if item is not None and (
                isinstance(item, bool) or not isinstance(item, int) or item < 0
            ):
                raise TypeError(f"{path}.{field} non-negative int/None olmalıdır.")
        for field in ("insideActiveSupport", "insideActiveResistance"):
            item = value.get(field)
            if item is not None and type(item) is not bool:
                raise TypeError(f"{path}.{field} bool/None olmalıdır.")
        _validate_semantic_zone(
            value.get("nearestActiveSupport"), f"{path}.nearestActiveSupport", legacy=False,
        )
        _validate_semantic_zone(
            value.get("nearestActiveResistance"), f"{path}.nearestActiveResistance", legacy=False,
        )
        _validate_nearest_zone_consistency(
            value.get("nearestActiveSupport"), f"{path}.nearestActiveSupport",
            expected_role="SUPPORT", expected_directional_state=None,
            distance_atr=value.get("activeSupportDistanceAtr"),
            inside=value.get("insideActiveSupport"),
            count=value.get("activeSupportCount"),
        )
        _validate_nearest_zone_consistency(
            value.get("nearestActiveResistance"), f"{path}.nearestActiveResistance",
            expected_role="RESISTANCE", expected_directional_state=None,
            distance_atr=value.get("activeResistanceDistanceAtr"),
            inside=value.get("insideActiveResistance"),
            count=value.get("activeResistanceCount"),
        )
    if not legacy:
        for field, count_field in (
            ("crossedUnconfirmedSupports", "crossedUnconfirmedSupportCount"),
            ("crossedUnconfirmedResistances", "crossedUnconfirmedResistanceCount"),
        ):
            zones = value.get(field)
            if not isinstance(zones, list):
                raise TypeError(f"{path}.{field} list olmalıdır.")
            for index, zone in enumerate(zones):
                _validate_semantic_zone(zone, f"{path}.{field}[{index}]", legacy=legacy)
            count = value.get(count_field)
            if count is not None and count != len(zones):
                raise ValueError(f"{path}.{field} count ile uyuşmuyor.")
    imbalance = value.get("imbalance")
    if not isinstance(imbalance, Mapping) or set(imbalance) != _SEMANTIC_IMBALANCE_KEYS:
        raise ValueError(f"{path}.imbalance contract bozuk.")
    for field in (
        "actionableBullishCount", "actionableBearishCount", "liquidityVoidCount",
        "dormantImbalanceCount", "microImbalanceCount",
    ):
        item = imbalance.get(field)
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 0):
            raise TypeError(f"{path}.imbalance.{field} non-negative int/None olmalıdır.")
    for field in (
        "nearestBullishRemainingDistanceAtr", "nearestBearishRemainingDistanceAtr",
    ):
        _summary_number(imbalance.get(field), f"{path}.imbalance.{field}")
    for field in ("insideBullishActionableFvg", "insideBearishActionableFvg"):
        item = imbalance.get(field)
        if item is not None and type(item) is not bool:
            raise TypeError(f"{path}.imbalance.{field} bool/None olmalıdır.")
    _validate_semantic_imbalance(imbalance.get("nearestBullishFvg"), f"{path}.imbalance.nearestBullishFvg", legacy=legacy)
    _validate_semantic_imbalance(imbalance.get("nearestBearishFvg"), f"{path}.imbalance.nearestBearishFvg", legacy=legacy)
    _validate_nearest_imbalance_consistency(
        imbalance.get("nearestBullishFvg"), f"{path}.imbalance.nearestBullishFvg",
        expected_direction="BULLISH",
        summary_distance_atr=imbalance.get("nearestBullishRemainingDistanceAtr"),
        inside=imbalance.get("insideBullishActionableFvg"),
    )
    _validate_nearest_imbalance_consistency(
        imbalance.get("nearestBearishFvg"), f"{path}.imbalance.nearestBearishFvg",
        expected_direction="BEARISH",
        summary_distance_atr=imbalance.get("nearestBearishRemainingDistanceAtr"),
        inside=imbalance.get("insideBearishActionableFvg"),
    )
    if liquidity or active_nearest:
        _validate_semantic_liquidity(value.get("liquidity"), f"{path}.liquidity")
    if telemetry or telemetry_present:
        _validate_telemetry(value.get("telemetry"), f"{path}.telemetry")


def validate_post_entry_market_structure_summary(summary: Mapping) -> None:
    """Validate the compact durable summary even without opening the raw artifact."""
    if not isinstance(summary, Mapping):
        raise TypeError("marketStructureSummary mapping olmalıdır.")
    summary_keys = set(summary)
    if summary_keys not in {
        _MARKET_STRUCTURE_SUMMARY_KEYS,
        _LEGACY_MARKET_STRUCTURE_SUMMARY_KEYS,
    }:
        raise ValueError("marketStructureSummary key contract bozuk.")
    if summary.get("status") not in {"AVAILABLE", "PARTIAL", "UNAVAILABLE"}:
        raise ValueError("marketStructureSummary.status geçersiz.")
    reasons = summary.get("qualityReasons")
    if not isinstance(reasons, list) or any(not isinstance(x, str) or not x for x in reasons):
        raise TypeError("marketStructureSummary.qualityReasons string list olmalıdır.")
    if len(set(reasons)) != len(reasons):
        raise ValueError("marketStructureSummary.qualityReasons duplicate içeremez.")
    error = summary.get("error")
    if error is not None and not isinstance(error, str):
        raise TypeError("marketStructureSummary.error str/None olmalıdır.")
    # Frozen Stage-4 V1 artifacts remain readable. New summaries are always
    # emitted as V2 by build_post_entry_market_structure_summary().
    if summary_keys == _LEGACY_MARKET_STRUCTURE_SUMMARY_KEYS:
        for timeframe in ("15m", "1h"):
            _validate_timeframe_summary(
                summary.get(timeframe), f"marketStructureSummary.{timeframe}"
            )
        return
    summary_version = summary.get("summaryVersion")
    if summary_version not in _SEMANTIC_SUMMARY_VERSIONS:
        raise ValueError("marketStructureSummary.summaryVersion geçersiz.")
    legacy_semantic = summary_version == LEGACY_SEMANTIC_SUMMARY_VERSION
    active_nearest_semantic = summary_version in {
        MARKET_STRUCTURE_SUMMARY_VERSION, PREVIOUS_TELEMETRY_SUMMARY_VERSION,
        PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
        PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
    }
    liquidity_semantic = summary_version in {
        MARKET_STRUCTURE_SUMMARY_VERSION, PREVIOUS_TELEMETRY_SUMMARY_VERSION,
        PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
        PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
        PREVIOUS_LIQUIDITY_SUMMARY_VERSION,
    }
    telemetry_semantic = summary_version in {
        MARKET_STRUCTURE_SUMMARY_VERSION, PREVIOUS_TELEMETRY_SUMMARY_VERSION,
    }
    decision_sr_semantic = summary_version == MARKET_STRUCTURE_SUMMARY_VERSION
    legacy = summary.get("legacy")
    semantic = summary.get("semantic")
    if not isinstance(legacy, Mapping) or set(legacy) != {"15m", "1h"}:
        raise ValueError("marketStructureSummary.legacy contract bozuk.")
    if not isinstance(semantic, Mapping) or set(semantic) != {"15m", "1h"}:
        raise ValueError("marketStructureSummary.semantic contract bozuk.")
    for timeframe in ("15m", "1h"):
        _validate_timeframe_summary(legacy.get(timeframe), f"marketStructureSummary.legacy.{timeframe}")
        _validate_semantic_timeframe(
            semantic.get(timeframe), f"marketStructureSummary.semantic.{timeframe}",
            legacy=legacy_semantic, liquidity=liquidity_semantic,
            active_nearest=active_nearest_semantic, telemetry=telemetry_semantic,
            decision_sr=decision_sr_semantic,
        )
        _validate_timeframe_summary(summary.get(timeframe), f"marketStructureSummary.{timeframe}")
