"""Entry-relative downside MarketStructure corridor research projection.

This is intentionally separate from ``target_aware_structure`` so the proven
upside contract and every scanner/decision consumer remain unchanged.
"""
from __future__ import annotations

import copy
import math
from typing import Mapping

from market_structure.role_lifecycle_kernel import (
    GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
    ROLE_LIFECYCLE_KERNEL_VERSION,
    evaluate_snapshot_role_lifecycle,
    select_nearest_geometric_support,
)
from market_structure_projection import resolve_entity_list
from .market_structure_temporal import is_market_structure_temporal_key


DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION = "1.2-research"
PRE_TARGET_SCOPED_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION = "1.1-research"
LEGACY_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION = "1.0-research"
DOWNSIDE_TARGET_AWARE_STRUCTURE_BASIS = "ENTRY_PRICE"
DOWNSIDE_SUPPORT_SELECTOR_MAX_DISTANCE_PCT = 3.0
DOWNSIDE_TARGET_PCTS = (1, 2, 3, 5)
DOWNSIDE_TARGET_LABELS = tuple(f"minus{value}pct" for value in DOWNSIDE_TARGET_PCTS)

_SUPPORT_LEVEL_KEYS = frozenset({
    "zoneId", "timeframe", "low", "high", "validatedLow", "validatedHigh",
    "distancePct", "distanceAtr", "state", "directionalState",
    "currentPriceContext", "structuralImportance", "structuralRelevance",
    "touchCount", "reactionCount", "successfulReactionCount", "roleFlipCount",
})
_BULLISH_FVG_LEVEL_KEYS = frozenset({
    "imbalanceId", "timeframe", "lower", "upper", "remainingLower",
    "remainingUpper", "distancePct", "remainingDistancePct", "distanceAtr",
    "remainingDistanceAtr", "widthPct", "widthAtr", "lifecycleStatus",
    "relevanceStatus", "originCleanliness", "originPriorOverlapPct",
})
_SELL_SIDE_LIQUIDITY_LEVEL_KEYS = frozenset({
    "liquidityPoolId", "timeframe", "low", "high", "center",
    "distancePct", "distanceAtr", "status", "priceRelation", "currentContext",
    "touchCount", "sweepCount", "reclaimCount", "takenCount",
    "lastTouchAtMs", "lastSweepAtMs", "lastReclaimAtMs", "takenAtMs",
})
_FIRST_DOWNSIDE_LEVEL_KEYS = frozenset({
    "type", "id", "timeframe", "distancePct", "distanceAtr", "state",
    "structuralImportance", "structuralRelevance",
})
_SUPPORT_SELECTOR_AUDIT_KEYS = frozenset({
    "kernelVersion", "semanticManifestHash", "selectorVersion",
    "maxDistancePct", "selectedSupportId", "candidateZoneIdsInOrder",
})


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _positive(value):
    number = _finite_number(value)
    return number if number is not None and number > 0 else None


def _non_negative_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _downside_distance(entry_price: float, level_price: float, reference_atr):
    absolute = max(0.0, entry_price - level_price)
    pct = absolute / entry_price * 100.0
    atr = _positive(reference_atr)
    return pct, (absolute / atr if atr is not None else None)


def _assert_causal_entity(value, *, analysis_time_ms: int, path: str) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            nested_path = f"{path}.{key}"
            if is_market_structure_temporal_key(key) and nested is not None:
                if (
                    isinstance(nested, bool)
                    or not isinstance(nested, int)
                    or nested < 0
                ):
                    raise TypeError(f"{nested_path} non-negative int/null olmalıdır.")
                if nested > analysis_time_ms:
                    raise ValueError(
                        f"{nested_path} analysisTimeMs sonrasında olamaz."
                    )
            _assert_causal_entity(
                nested, analysis_time_ms=analysis_time_ms, path=nested_path
            )
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _assert_causal_entity(
                nested,
                analysis_time_ms=analysis_time_ms,
                path=f"{path}[{index}]",
            )


def _resolved(namespace, selector, *, all_key: str, id_key: str):
    if not isinstance(namespace, Mapping) or not isinstance(selector, list):
        return []
    canonical = namespace.get(all_key)
    if isinstance(canonical, list):
        return [
            item for item in resolve_entity_list(
                namespace, selector, all_key=all_key, id_key=id_key
            )
            if isinstance(item, Mapping)
        ]
    return [item for item in selector if isinstance(item, Mapping)]


def _support_levels(
    raw: Mapping, *, entry_price: float, target_price: float,
    analysis_time_ms: int, selector_rank: Mapping[str, int],
):
    levels = []
    timeframes = raw.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return levels
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe)
        if not isinstance(tf, Mapping):
            continue
        reference_atr = tf.get("referenceAtr")
        sr = tf.get("supportResistance")
        if not isinstance(sr, Mapping):
            continue
        seen = set()
        for zone in _resolved(
            sr, sr.get("zones") or [], all_key="zones", id_key="zoneId"
        ):
            zone_id = zone.get("zoneId")
            low, high = _positive(zone.get("low")), _positive(zone.get("high"))
            if (
                not isinstance(zone_id, str)
                or not zone_id
                or low is None
                or high is None
            ):
                continue
            if (
                zone_id not in selector_rank
                or zone_id in seen
                or not (low <= entry_price and high >= target_price)
            ):
                continue
            _assert_causal_entity(
                zone,
                analysis_time_ms=analysis_time_ms,
                path=f"marketStructure.{timeframe}.support[{zone_id}]",
            )
            seen.add(zone_id)
            distance_pct, distance_atr = _downside_distance(
                entry_price, high, reference_atr
            )
            levels.append({
                "zoneId": zone_id,
                "timeframe": timeframe,
                "low": low,
                "high": high,
                "validatedLow": _finite_number(zone.get("validatedLow")),
                "validatedHigh": _finite_number(zone.get("validatedHigh")),
                "distancePct": distance_pct,
                "distanceAtr": distance_atr,
                "state": zone.get("state"),
                "directionalState": zone.get("directionalState"),
                "currentPriceContext": zone.get("currentPriceContext"),
                "structuralImportance": zone.get("structuralImportance"),
                "structuralRelevance": zone.get("structuralRelevance"),
                "touchCount": zone.get("touchCount"),
                "reactionCount": zone.get("reactionCount"),
                "successfulReactionCount": zone.get("successfulReactionCount"),
                "roleFlipCount": zone.get("roleFlipCount"),
            })
    return sorted(
        levels,
        key=lambda item: selector_rank[item["zoneId"]],
    )


def _geometric_support_selector(
    raw: Mapping, *, entry_price: float, analysis_time_ms: int,
):
    """Resolve the nearest-support audit and reusable causal kernel levels."""

    lifecycle = evaluate_snapshot_role_lifecycle(
        raw,
        analysis_time_ms=analysis_time_ms,
        entry_price=entry_price,
        max_distance_pct=DOWNSIDE_SUPPORT_SELECTOR_MAX_DISTANCE_PCT,
    )
    selector = lifecycle["selector"]
    return _support_selector_audit(lifecycle, selector), lifecycle["levels"]


def _support_selector_audit(lifecycle: Mapping, selector: Mapping):
    candidate_ids = selector["candidateZoneIdsInOrder"]
    return {
        "kernelVersion": lifecycle["kernelVersion"],
        "semanticManifestHash": lifecycle["semanticManifestHash"],
        "selectorVersion": selector["selectorVersion"],
        "maxDistancePct": selector["maxDistancePct"],
        "selectedSupportId": selector["selectedSupportId"],
        "candidateZoneIdsInOrder": list(candidate_ids),
    }


def _bullish_fvg_levels(
    raw: Mapping, *, entry_price: float, target_price: float,
    analysis_time_ms: int,
):
    levels = []
    timeframes = raw.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return levels
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe)
        if not isinstance(tf, Mapping):
            continue
        reference_atr = tf.get("referenceAtr")
        imbalance = tf.get("imbalance")
        if not isinstance(imbalance, Mapping):
            continue
        seen = set()
        for fvg in _resolved(
            imbalance, imbalance.get("actionableFvgs") or [],
            all_key="all", id_key="imbalanceId",
        ):
            if any(
                key in fvg for key in ("isActionable", "classification", "imbalanceType")
            ) and not (
                fvg.get("isActionable") is True
                or fvg.get("classification") == "ACTIONABLE_FVG"
                or fvg.get("imbalanceType") == "ACTIONABLE_FVG"
            ):
                continue
            imbalance_id = fvg.get("imbalanceId")
            if (
                fvg.get("direction") != "BULLISH"
                or not isinstance(imbalance_id, str)
                or not imbalance_id
            ):
                continue
            remaining_lower = _positive(fvg.get("remainingLower"))
            remaining_upper = _positive(fvg.get("remainingUpper"))
            if remaining_lower is None or remaining_upper is None:
                continue
            # Membership is deliberately based on the remaining, actionable gap.
            if imbalance_id in seen or not (
                remaining_lower < entry_price and remaining_upper >= target_price
            ):
                continue
            _assert_causal_entity(
                fvg,
                analysis_time_ms=analysis_time_ms,
                path=f"marketStructure.{timeframe}.bullishFvg[{imbalance_id}]",
            )
            seen.add(imbalance_id)
            original_upper = _positive(fvg.get("upper")) or remaining_upper
            distance_pct, distance_atr = _downside_distance(
                entry_price, original_upper, reference_atr
            )
            remaining_distance_pct, remaining_distance_atr = _downside_distance(
                entry_price, remaining_upper, reference_atr
            )
            levels.append({
                "imbalanceId": imbalance_id,
                "timeframe": timeframe,
                "lower": _finite_number(fvg.get("lower")),
                "upper": _finite_number(fvg.get("upper")),
                "remainingLower": remaining_lower,
                "remainingUpper": remaining_upper,
                "distancePct": distance_pct,
                "remainingDistancePct": remaining_distance_pct,
                "distanceAtr": distance_atr,
                "remainingDistanceAtr": remaining_distance_atr,
                "widthPct": _finite_number(fvg.get("widthPct")),
                "widthAtr": _finite_number(fvg.get("widthAtr")),
                "lifecycleStatus": fvg.get("lifecycleStatus"),
                "relevanceStatus": fvg.get("relevanceStatus"),
                "originCleanliness": fvg.get("originCleanliness"),
                "originPriorOverlapPct": _finite_number(fvg.get("originPriorOverlapPct")),
            })
    return sorted(
        levels,
        key=lambda item: (
            item["remainingDistancePct"],
            0 if item["timeframe"] == "15m" else 1,
            item["imbalanceId"],
        ),
    )


def _sell_side_liquidity_levels(
    raw: Mapping, *, entry_price: float, target_price: float,
    analysis_time_ms: int,
):
    levels = []
    timeframes = raw.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return levels
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe)
        if not isinstance(tf, Mapping):
            continue
        reference_atr = tf.get("referenceAtr")
        liquidity = tf.get("liquidity")
        if not isinstance(liquidity, Mapping):
            continue
        seen = set()
        for pool in _resolved(
            liquidity, liquidity.get("sellSidePools") or [],
            all_key="pools", id_key="liquidityPoolId",
        ):
            pool_id = pool.get("liquidityPoolId")
            low, high = _positive(pool.get("low")), _positive(pool.get("high"))
            center = _positive(pool.get("center"))
            if (
                pool.get("side") != "SELL_SIDE"
                or not isinstance(pool_id, str)
                or not pool_id
                or low is None
                or high is None
                or center is None
            ):
                continue
            if pool_id in seen or not (low < entry_price and high >= target_price):
                continue
            _assert_causal_entity(
                pool,
                analysis_time_ms=analysis_time_ms,
                path=f"marketStructure.{timeframe}.sellSideLiquidity[{pool_id}]",
            )
            seen.add(pool_id)
            distance_pct, distance_atr = _downside_distance(
                entry_price, high, reference_atr
            )
            levels.append({
                "liquidityPoolId": pool_id,
                "timeframe": timeframe,
                "low": low,
                "high": high,
                "center": center,
                # Recomputed against immutable lifecycle entry, never analysis price.
                "distancePct": distance_pct,
                "distanceAtr": distance_atr,
                "status": pool.get("status"),
                "priceRelation": pool.get("priceRelation"),
                "currentContext": pool.get("currentContext"),
                "touchCount": pool.get("touchCount"),
                "sweepCount": pool.get("sweepCount"),
                "reclaimCount": pool.get("reclaimCount"),
                "takenCount": pool.get("takenCount"),
                "lastTouchAtMs": pool.get("lastTouchAtMs"),
                "lastSweepAtMs": pool.get("lastSweepAtMs"),
                "lastReclaimAtMs": pool.get("lastReclaimAtMs"),
                "takenAtMs": pool.get("takenAtMs"),
            })
    return sorted(
        levels,
        key=lambda item: (
            item["distancePct"], 0 if item["timeframe"] == "15m" else 1,
            item["liquidityPoolId"],
        ),
    )


def _family(levels):
    copied = copy.deepcopy(levels)
    return {
        "count15m": sum(item["timeframe"] == "15m" for item in copied),
        "count1h": sum(item["timeframe"] == "1h" for item in copied),
        "totalCount": len(copied),
        "levels": copied,
    }


def _first_downside(supports, bullish_fvgs, sell_side_liquidity):
    candidates = [
        {
            "type": "SUPPORT",
            "id": item["zoneId"],
            "timeframe": item["timeframe"],
            "distancePct": item["distancePct"],
            "distanceAtr": item["distanceAtr"],
            "state": item["state"],
            "structuralImportance": item["structuralImportance"],
            "structuralRelevance": item["structuralRelevance"],
        }
        for item in supports
    ] + [
        {
            "type": "BULLISH_FVG",
            "id": item["imbalanceId"],
            "timeframe": item["timeframe"],
            "distancePct": item["remainingDistancePct"],
            "distanceAtr": item["remainingDistanceAtr"],
            "state": item["lifecycleStatus"],
            "structuralImportance": None,
            "structuralRelevance": item["relevanceStatus"],
        }
        for item in bullish_fvgs
    ] + [
        {
            "type": "SELL_SIDE_LIQUIDITY",
            "id": item["liquidityPoolId"],
            "timeframe": item["timeframe"],
            "distancePct": item["distancePct"],
            "distanceAtr": item["distanceAtr"],
            "state": item["status"],
            "structuralImportance": None,
            "structuralRelevance": None,
        }
        for item in sell_side_liquidity
    ]
    if not candidates:
        return None
    priority = {"SUPPORT": 0, "BULLISH_FVG": 1, "SELL_SIDE_LIQUIDITY": 2}
    return copy.deepcopy(min(
        candidates,
        key=lambda item: (
            item["distancePct"], priority[item["type"]],
            0 if item["timeframe"] == "15m" else 1, item["id"],
        ),
    ))


def build_downside_target_aware_structure(
    shadow: Mapping, *, entry_price: float, direction: str = "LONG",
):
    """Build every raw downside structure intersecting fixed stop corridors."""
    entry = _positive(entry_price)
    if entry is None:
        raise ValueError("entry_price positive finite olmalıdır.")
    if direction != "LONG":
        return None
    if not isinstance(shadow, Mapping) or shadow.get("marketStructureStatus") != "AVAILABLE":
        return None
    raw = shadow.get("marketStructure")
    if not isinstance(raw, Mapping) or not isinstance(raw.get("timeframes"), Mapping):
        return None
    analysis_time_ms = raw.get("analysisTimeMs")
    if (
        isinstance(analysis_time_ms, bool)
        or not isinstance(analysis_time_ms, int)
        or analysis_time_ms < 0
    ):
        raise ValueError("MarketStructure analysisTimeMs geçersiz/eksik.")
    integration = raw.get("integrationProjection")
    if isinstance(integration, Mapping):
        coverage = integration.get("historyCoverageThroughMs")
        if coverage is not None and (
            isinstance(coverage, bool)
            or not isinstance(coverage, int)
            or coverage < 0
        ):
            raise TypeError(
                "MarketStructure historyCoverageThroughMs non-negative int/null olmalıdır."
            )
        if coverage is not None and coverage > analysis_time_ms:
            raise ValueError(
                "MarketStructure historyCoverageThroughMs analysisTimeMs sonrasında olamaz."
            )

    support_selector, kernel_levels = _geometric_support_selector(
        raw, entry_price=entry, analysis_time_ms=analysis_time_ms
    )
    targets = {}
    for target_pct in DOWNSIDE_TARGET_PCTS:
        target_price = entry * (1.0 - target_pct / 100.0)
        corridor_selector = select_nearest_geometric_support(
            kernel_levels, max_distance_pct=float(target_pct)
        )
        support_corridor_selector = _support_selector_audit(
            {
                "kernelVersion": support_selector["kernelVersion"],
                "semanticManifestHash": support_selector[
                    "semanticManifestHash"
                ],
            },
            corridor_selector,
        )
        support_selector_rank = {
            zone_id: index
            for index, zone_id in enumerate(
                support_corridor_selector["candidateZoneIdsInOrder"]
            )
        }
        supports = _support_levels(
            raw, entry_price=entry, target_price=target_price,
            analysis_time_ms=analysis_time_ms,
            selector_rank=support_selector_rank,
        )
        bullish_fvgs = _bullish_fvg_levels(
            raw, entry_price=entry, target_price=target_price,
            analysis_time_ms=analysis_time_ms,
        )
        sell_side_liquidity = _sell_side_liquidity_levels(
            raw, entry_price=entry, target_price=target_price,
            analysis_time_ms=analysis_time_ms,
        )
        targets[f"minus{target_pct}pct"] = {
            "targetPct": -float(target_pct),
            "targetPrice": target_price,
            "supportCorridorSelector": support_corridor_selector,
            "support": _family(supports),
            "bullishFvg": _family(bullish_fvgs),
            "sellSideLiquidity": _family(sell_side_liquidity),
            "firstDownsideLevel": _first_downside(
                supports, bullish_fvgs, sell_side_liquidity
            ),
            "rawDownsideStructureCount": (
                len(supports) + len(bullish_fvgs) + len(sell_side_liquidity)
            ),
        }
    result = {
        "version": DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
        "basis": DOWNSIDE_TARGET_AWARE_STRUCTURE_BASIS,
        "direction": direction,
        "entryPrice": entry,
        "supportSelector": support_selector,
        "targets": targets,
    }
    validate_downside_target_aware_structure(
        result, entry_price=entry, direction=direction
    )
    return result


def _validate_number(value, path, *, positive=False, non_negative=False):
    number = _finite_number(value)
    if number is None:
        raise TypeError(f"{path} finite numeric olmalıdır.")
    if positive and number <= 0:
        raise ValueError(f"{path} positive olmalıdır.")
    if non_negative and number < 0:
        raise ValueError(f"{path} non-negative olmalıdır.")
    return number


def _validate_family(value, path, *, entry_price, target_price, kind):
    if not isinstance(value, Mapping) or set(value) != {
        "count15m", "count1h", "totalCount", "levels",
    }:
        raise ValueError(f"{path} family contract bozuk.")
    levels = value["levels"]
    if not isinstance(levels, list):
        raise TypeError(f"{path}.levels list olmalıdır.")
    key_sets = {
        "SUPPORT": _SUPPORT_LEVEL_KEYS,
        "BULLISH_FVG": _BULLISH_FVG_LEVEL_KEYS,
        "SELL_SIDE_LIQUIDITY": _SELL_SIDE_LIQUIDITY_LEVEL_KEYS,
    }
    id_keys = {
        "SUPPORT": "zoneId",
        "BULLISH_FVG": "imbalanceId",
        "SELL_SIDE_LIQUIDITY": "liquidityPoolId",
    }
    seen = set()
    for index, item in enumerate(levels):
        item_path = f"{path}.levels[{index}]"
        if not isinstance(item, Mapping) or set(item) != key_sets[kind]:
            raise ValueError(f"{item_path} contract bozuk.")
        identifier = item.get(id_keys[kind])
        timeframe = item.get("timeframe")
        if (
            not isinstance(identifier, str)
            or not identifier
            or timeframe not in {"15m", "1h"}
            or (timeframe, identifier) in seen
        ):
            raise ValueError(f"{item_path} identity/timeframe bozuk veya duplicate.")
        seen.add((timeframe, identifier))

        if kind == "SUPPORT":
            low = _validate_number(item.get("low"), f"{item_path}.low", positive=True)
            high = _validate_number(item.get("high"), f"{item_path}.high", positive=True)
            if low > high or not (low <= entry_price and high >= target_price):
                raise ValueError(f"{item_path} target corridor dışında.")
            expected_distance = max(0.0, entry_price - high) / entry_price * 100.0
            for field in ("validatedLow", "validatedHigh"):
                if item.get(field) is not None:
                    _validate_number(item[field], f"{item_path}.{field}", positive=True)
            for field in (
                "state", "directionalState", "currentPriceContext",
                "structuralImportance", "structuralRelevance",
            ):
                if item.get(field) is not None and not isinstance(item[field], str):
                    raise TypeError(f"{item_path}.{field} string/null olmalıdır.")
            for field in (
                "touchCount", "reactionCount", "successfulReactionCount", "roleFlipCount",
            ):
                if item.get(field) is not None and not _non_negative_int(item[field]):
                    raise TypeError(f"{item_path}.{field} non-negative int/null olmalıdır.")
            distance = _validate_number(
                item.get("distancePct"), f"{item_path}.distancePct", non_negative=True
            )
        elif kind == "BULLISH_FVG":
            remaining_lower = _validate_number(
                item.get("remainingLower"), f"{item_path}.remainingLower", positive=True
            )
            remaining_upper = _validate_number(
                item.get("remainingUpper"), f"{item_path}.remainingUpper", positive=True
            )
            if remaining_lower > remaining_upper or not (
                remaining_lower < entry_price and remaining_upper >= target_price
            ):
                raise ValueError(f"{item_path} remaining corridor dışında.")
            original_lower = remaining_lower
            original_upper = remaining_upper
            if item.get("lower") is not None:
                original_lower = _validate_number(
                    item["lower"], f"{item_path}.lower", positive=True
                )
            if item.get("upper") is not None:
                original_upper = _validate_number(
                    item["upper"], f"{item_path}.upper", positive=True
                )
            if (
                original_lower > original_upper
                or remaining_lower < original_lower - 1e-12
                or remaining_upper > original_upper + 1e-12
            ):
                raise ValueError(f"{item_path} original/remaining FVG geometry bozuk.")
            expected_original_distance = (
                max(0.0, entry_price - original_upper) / entry_price * 100.0
            )
            original_distance = _validate_number(
                item.get("distancePct"), f"{item_path}.distancePct", non_negative=True
            )
            if not math.isclose(
                original_distance, expected_original_distance,
                rel_tol=0.0, abs_tol=1e-12,
            ):
                raise ValueError(f"{item_path}.distancePct geometry ile uyuşmuyor.")
            expected_distance = (
                max(0.0, entry_price - remaining_upper) / entry_price * 100.0
            )
            distance = _validate_number(
                item.get("remainingDistancePct"),
                f"{item_path}.remainingDistancePct", non_negative=True,
            )
            for field in ("widthPct", "widthAtr", "originPriorOverlapPct"):
                if item.get(field) is not None:
                    _validate_number(item[field], f"{item_path}.{field}", non_negative=True)
            for field in ("lifecycleStatus", "relevanceStatus", "originCleanliness"):
                if item.get(field) is not None and not isinstance(item[field], str):
                    raise TypeError(f"{item_path}.{field} string/null olmalıdır.")
        else:
            low = _validate_number(item.get("low"), f"{item_path}.low", positive=True)
            high = _validate_number(item.get("high"), f"{item_path}.high", positive=True)
            center = _validate_number(
                item.get("center"), f"{item_path}.center", positive=True
            )
            if (
                low > center or center > high
                or not (low < entry_price and high >= target_price)
            ):
                raise ValueError(f"{item_path} liquidity geometry/corridor bozuk.")
            expected_distance = max(0.0, entry_price - high) / entry_price * 100.0
            distance = _validate_number(
                item.get("distancePct"), f"{item_path}.distancePct", non_negative=True
            )
            for field in ("status", "priceRelation", "currentContext"):
                if item.get(field) is not None and not isinstance(item[field], str):
                    raise TypeError(f"{item_path}.{field} string/null olmalıdır.")
            for field in ("touchCount", "sweepCount", "reclaimCount", "takenCount"):
                if item.get(field) is not None and not _non_negative_int(item[field]):
                    raise TypeError(f"{item_path}.{field} non-negative int/null olmalıdır.")
            for field in (
                "lastTouchAtMs", "lastSweepAtMs", "lastReclaimAtMs", "takenAtMs",
            ):
                if item.get(field) is not None and not _non_negative_int(item[field]):
                    raise TypeError(f"{item_path}.{field} non-negative int/null olmalıdır.")

        if not math.isclose(distance, expected_distance, rel_tol=0.0, abs_tol=1e-12):
            raise ValueError(f"{item_path} distance geometry ile uyuşmuyor.")
        atr_fields = (
            ("distanceAtr", "remainingDistanceAtr")
            if kind == "BULLISH_FVG" else ("distanceAtr",)
        )
        for field in atr_fields:
            if item.get(field) is not None:
                _validate_number(item[field], f"{item_path}.{field}", non_negative=True)

    expected_counts = {
        "count15m": sum(item["timeframe"] == "15m" for item in levels),
        "count1h": sum(item["timeframe"] == "1h" for item in levels),
        "totalCount": len(levels),
    }
    for field, expected in expected_counts.items():
        if not _non_negative_int(value.get(field)) or value[field] != expected:
            raise ValueError(f"{path}.{field} levels ile uyuşmuyor.")


def _validate_support_selector_audit(
    selector, path: str, *, expected_max_distance_pct: float,
) -> list[str]:
    if (
        not isinstance(selector, Mapping)
        or set(selector) != _SUPPORT_SELECTOR_AUDIT_KEYS
    ):
        raise ValueError(f"{path} contract bozuk.")
    if selector.get("kernelVersion") != ROLE_LIFECYCLE_KERNEL_VERSION:
        raise ValueError(f"{path}.kernelVersion uyuşmuyor.")
    if (
        selector.get("semanticManifestHash")
        != ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH
    ):
        raise ValueError(f"{path}.semanticManifestHash uyuşmuyor.")
    if selector.get("selectorVersion") != GEOMETRIC_SUPPORT_SELECTOR_VERSION:
        raise ValueError(f"{path}.selectorVersion uyuşmuyor.")
    maximum = _validate_number(
        selector.get("maxDistancePct"),
        f"{path}.maxDistancePct",
        non_negative=True,
    )
    if maximum != expected_max_distance_pct:
        raise ValueError(f"{path}.maxDistancePct uyuşmuyor.")
    ordered_ids = selector.get("candidateZoneIdsInOrder")
    if (
        not isinstance(ordered_ids, list)
        or any(not isinstance(item, str) or not item for item in ordered_ids)
        or len(set(ordered_ids)) != len(ordered_ids)
    ):
        raise ValueError(f"{path}.candidateZoneIdsInOrder bozuk.")
    selected_id = selector.get("selectedSupportId")
    expected_selected = ordered_ids[0] if ordered_ids else None
    if selected_id != expected_selected:
        raise ValueError(f"{path}.selectedSupportId bozuk.")
    return ordered_ids


def validate_downside_target_aware_structure(
    value: Mapping, *, entry_price: float | None = None,
    direction: str | None = None,
) -> None:
    if not isinstance(value, Mapping):
        raise ValueError("downsideTargetAwareStructure top-level contract bozuk.")
    version = value.get("version")
    if version not in {
        DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
        PRE_TARGET_SCOPED_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
        LEGACY_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
    }:
        raise ValueError("downsideTargetAwareStructure version uyuşmuyor.")
    legacy = version == LEGACY_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION
    target_scoped = version == DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION
    expected_keys = {"version", "basis", "direction", "entryPrice", "targets"}
    if not legacy:
        expected_keys.add("supportSelector")
    if set(value) != expected_keys:
        raise ValueError("downsideTargetAwareStructure top-level contract bozuk.")
    if value.get("basis") != DOWNSIDE_TARGET_AWARE_STRUCTURE_BASIS:
        raise ValueError("downsideTargetAwareStructure basis uyuşmuyor.")
    if value.get("direction") != "LONG":
        raise ValueError("downsideTargetAwareStructure yalnız LONG destekler.")
    entry = _validate_number(
        value.get("entryPrice"), "downsideTargetAwareStructure.entryPrice", positive=True
    )
    if entry_price is not None and not math.isclose(
        entry, float(entry_price), rel_tol=0.0, abs_tol=1e-12
    ):
        raise ValueError("downsideTargetAwareStructure entryPrice snapshot ile uyuşmuyor.")
    if direction is not None and value.get("direction") != direction:
        raise ValueError("downsideTargetAwareStructure direction snapshot ile uyuşmuyor.")
    candidate_ids: set[str] | None = None
    if not legacy:
        ordered_ids = _validate_support_selector_audit(
            value.get("supportSelector"),
            "downsideTargetAwareStructure.supportSelector",
            expected_max_distance_pct=(
                DOWNSIDE_SUPPORT_SELECTOR_MAX_DISTANCE_PCT
            ),
        )
        candidate_ids = set(ordered_ids)
    targets = value.get("targets")
    if not isinstance(targets, Mapping) or tuple(targets) != DOWNSIDE_TARGET_LABELS:
        raise ValueError("downsideTargetAwareStructure targets contract/order bozuk.")

    previous = {"support": {}, "bullishFvg": {}, "sellSideLiquidity": {}}
    previous_corridor_candidate_ids: list[str] = []
    id_keys = {
        "support": "zoneId",
        "bullishFvg": "imbalanceId",
        "sellSideLiquidity": "liquidityPoolId",
    }
    kinds = {
        "support": "SUPPORT",
        "bullishFvg": "BULLISH_FVG",
        "sellSideLiquidity": "SELL_SIDE_LIQUIDITY",
    }
    for target_pct, label in zip(DOWNSIDE_TARGET_PCTS, DOWNSIDE_TARGET_LABELS):
        target = targets[label]
        path = f"downsideTargetAwareStructure.targets.{label}"
        expected_target_keys = {
            "targetPct", "targetPrice", "support", "bullishFvg",
            "sellSideLiquidity", "firstDownsideLevel",
            "rawDownsideStructureCount",
        }
        if target_scoped:
            expected_target_keys.add("supportCorridorSelector")
        if not isinstance(target, Mapping) or set(target) != expected_target_keys:
            raise ValueError(f"{path} contract bozuk.")
        persisted_pct = _validate_number(target.get("targetPct"), f"{path}.targetPct")
        if persisted_pct != -float(target_pct):
            raise ValueError(f"{path}.targetPct uyuşmuyor.")
        target_price = _validate_number(
            target.get("targetPrice"), f"{path}.targetPrice", positive=True
        )
        expected_price = entry * (1.0 - target_pct / 100.0)
        if not math.isclose(target_price, expected_price, rel_tol=0.0, abs_tol=1e-12):
            raise ValueError(f"{path}.targetPrice entry ile uyuşmuyor.")

        corridor_candidate_ids: list[str] | None = None
        if target_scoped:
            corridor_candidate_ids = _validate_support_selector_audit(
                target.get("supportCorridorSelector"),
                f"{path}.supportCorridorSelector",
                expected_max_distance_pct=float(target_pct),
            )
            if (
                corridor_candidate_ids[:len(previous_corridor_candidate_ids)]
                != previous_corridor_candidate_ids
            ):
                raise ValueError(
                    f"{path}.supportCorridorSelector önceki target evrenini "
                    "kaybedemez veya yeniden sıralayamaz."
                )

        current = {}
        for family, kind in kinds.items():
            _validate_family(
                target[family], f"{path}.{family}", entry_price=entry,
                target_price=target_price, kind=kind,
            )
            id_key = id_keys[family]
            current[family] = {
                (item["timeframe"], item[id_key]): item
                for item in target[family]["levels"]
            }
            if family == "support" and target_scoped:
                persisted_support_ids = [
                    item["zoneId"] for item in target[family]["levels"]
                ]
                if persisted_support_ids != corridor_candidate_ids:
                    raise ValueError(
                        f"{path}.support target-scoped selector ile uyuşmuyor."
                    )
            elif family == "support" and candidate_ids is not None:
                if any(identity[1] not in candidate_ids for identity in current[family]):
                    raise ValueError(
                        f"{path}.support canonical selector dışında seviye içeriyor."
                    )
            if not set(previous[family]).issubset(current[family]):
                raise ValueError(f"{path}.{family} önceki target seviyelerini kaybedemez.")
            for identity, prior in previous[family].items():
                if current[family][identity] != prior:
                    raise ValueError(
                        f"{path}.{family} entity targetlar arasında değişemez: {identity}"
                    )

        expected_count = sum(target[family]["totalCount"] for family in kinds)
        if (
            not _non_negative_int(target.get("rawDownsideStructureCount"))
            or target["rawDownsideStructureCount"] != expected_count
        ):
            raise ValueError(f"{path}.rawDownsideStructureCount uyuşmuyor.")
        expected_first = _first_downside(
            target["support"]["levels"], target["bullishFvg"]["levels"],
            target["sellSideLiquidity"]["levels"],
        )
        first = target.get("firstDownsideLevel")
        if first is not None and (
            not isinstance(first, Mapping) or set(first) != _FIRST_DOWNSIDE_LEVEL_KEYS
        ):
            raise ValueError(f"{path}.firstDownsideLevel contract bozuk.")
        if first != expected_first:
            raise ValueError(f"{path}.firstDownsideLevel levels ile uyuşmuyor.")
        previous = current
        if corridor_candidate_ids is not None:
            previous_corridor_candidate_ids = corridor_candidate_ids
