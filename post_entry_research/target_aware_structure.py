"""Entry-relative compact MarketStructure corridor research projection."""
from __future__ import annotations

import copy
import math
from typing import Mapping

from market_structure_projection import resolve_entity_list
from .market_structure_temporal import is_market_structure_temporal_key

TARGET_AWARE_STRUCTURE_VERSION = "1.1-research"
LEGACY_TARGET_AWARE_STRUCTURE_VERSION = "1.0-research"
TARGET_AWARE_STRUCTURE_BASIS = "ENTRY_PRICE"
TARGET_PCTS = (1, 2, 3, 5)
TARGET_LABELS = tuple(f"{value}pct" for value in TARGET_PCTS)

_RESISTANCE_LEVEL_KEYS = frozenset({
    "zoneId", "timeframe", "low", "high", "validatedLow", "validatedHigh",
    "distancePct", "distanceAtr", "state", "directionalState",
    "currentPriceContext", "structuralImportance", "structuralRelevance",
    "touchCount", "reactionCount", "successfulReactionCount", "roleFlipCount",
})
_BEARISH_FVG_LEVEL_KEYS = frozenset({
    "imbalanceId", "timeframe", "lower", "upper", "remainingLower",
    "remainingUpper", "distancePct", "remainingDistancePct", "distanceAtr",
    "remainingDistanceAtr", "widthPct", "widthAtr", "lifecycleStatus",
    "relevanceStatus", "originCleanliness", "originPriorOverlapPct",
})
_FIRST_LEVEL_KEYS = frozenset({
    "type", "timeframe", "levelId", "distancePct",
    "structuralImportance", "state",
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


def _distance(entry_price: float, level_price: float, reference_atr):
    absolute = max(0.0, level_price - entry_price)
    pct = absolute / entry_price * 100.0
    atr = _positive(reference_atr)
    return pct, (absolute / atr if atr is not None else None)


def _assert_causal_entity(value, *, analysis_time_ms: int, path: str) -> None:
    """Reject hidden future timestamps before compact projection drops them."""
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


def _resistance_levels(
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
        sr = tf.get("supportResistance")
        if not isinstance(sr, Mapping):
            continue
        semantic = sr.get("semantic") if isinstance(sr.get("semantic"), Mapping) else {}
        selector = semantic.get("directionalResistances", sr.get("directionalResistances"))
        seen = set()
        for zone in _resolved(sr, selector or [], all_key="zones", id_key="zoneId"):
            zone_id = zone.get("zoneId")
            low, high = _positive(zone.get("low")), _positive(zone.get("high"))
            if not isinstance(zone_id, str) or not zone_id or low is None or high is None:
                continue
            if zone_id in seen or not (high > entry_price and low <= target_price):
                continue
            _assert_causal_entity(
                zone,
                analysis_time_ms=analysis_time_ms,
                path=f"marketStructure.{timeframe}.resistance[{zone_id}]",
            )
            seen.add(zone_id)
            distance_pct, distance_atr = _distance(entry_price, low, reference_atr)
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
        key=lambda item: (
            item["distancePct"], 0 if item["timeframe"] == "15m" else 1,
            item["zoneId"],
        ),
    )


def _bearish_imbalance_levels(
    raw: Mapping, *, entry_price: float, target_price: float,
    analysis_time_ms: int, selector_key: str, path_family: str,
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
            imbalance, imbalance.get(selector_key) or [],
            all_key="all", id_key="imbalanceId",
        ):
            semantic_keys_present = any(
                key in fvg for key in ("isActionable", "isLiquidityVoid", "classification", "imbalanceType")
            )
            if semantic_keys_present and selector_key == "actionableFvgs" and not (
                fvg.get("isActionable") is True
                or fvg.get("classification") == "ACTIONABLE_FVG"
                or fvg.get("imbalanceType") == "ACTIONABLE_FVG"
            ):
                continue
            if semantic_keys_present and selector_key == "liquidityVoids" and not (
                fvg.get("isLiquidityVoid") is True
                or fvg.get("classification") == "LIQUIDITY_VOID"
                or fvg.get("imbalanceType") == "LIQUIDITY_VOID"
            ):
                continue
            imbalance_id = fvg.get("imbalanceId")
            if fvg.get("direction") != "BEARISH" or not isinstance(imbalance_id, str) or not imbalance_id:
                continue
            remaining_lower = _positive(fvg.get("remainingLower"))
            remaining_upper = _positive(fvg.get("remainingUpper"))
            if remaining_lower is None or remaining_upper is None:
                continue
            if imbalance_id in seen or not (
                remaining_upper > entry_price and remaining_lower <= target_price
            ):
                continue
            _assert_causal_entity(
                fvg,
                analysis_time_ms=analysis_time_ms,
                path=f"marketStructure.{timeframe}.{path_family}[{imbalance_id}]",
            )
            seen.add(imbalance_id)
            original_lower = _positive(fvg.get("lower")) or remaining_lower
            distance_pct, distance_atr = _distance(entry_price, original_lower, reference_atr)
            remaining_distance_pct, remaining_distance_atr = _distance(
                entry_price, remaining_lower, reference_atr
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


def _family(levels):
    copied = copy.deepcopy(levels)
    return {
        "count15m": sum(item["timeframe"] == "15m" for item in copied),
        "count1h": sum(item["timeframe"] == "1h" for item in copied),
        "totalCount": len(copied),
        "levels": copied,
    }


def _first_opposing(resistances, bearish_fvgs, bearish_liquidity_voids=()):
    candidates = [
        {
            "type": "RESISTANCE", "timeframe": item["timeframe"],
            "levelId": item["zoneId"], "distancePct": item["distancePct"],
            "structuralImportance": item["structuralImportance"],
            "state": item["directionalState"] or item["state"],
        }
        for item in resistances
    ] + [
        {
            "type": "BEARISH_FVG", "timeframe": item["timeframe"],
            "levelId": item["imbalanceId"],
            "distancePct": item["remainingDistancePct"],
            "structuralImportance": None,
            "state": item["lifecycleStatus"],
        }
        for item in bearish_fvgs
    ] + [
        {
            "type": "BEARISH_LIQUIDITY_VOID", "timeframe": item["timeframe"],
            "levelId": item["imbalanceId"],
            "distancePct": item["remainingDistancePct"],
            "structuralImportance": None,
            "state": item["lifecycleStatus"],
        }
        for item in bearish_liquidity_voids
        if (item["timeframe"], item["imbalanceId"]) not in {
            (fvg["timeframe"], fvg["imbalanceId"]) for fvg in bearish_fvgs
        }
    ]
    if not candidates:
        return None
    return copy.deepcopy(min(
        candidates,
        key=lambda item: (
            item["distancePct"],
            {
                "RESISTANCE": 0,
                "BEARISH_FVG": 1,
                "BEARISH_LIQUIDITY_VOID": 2,
            }[item["type"]],
            0 if item["timeframe"] == "15m" else 1,
            item["levelId"],
        ),
    ))


def build_target_aware_structure(
    shadow: Mapping, *, entry_price: float, direction: str = "LONG",
):
    """Build all opposing structures intersecting fixed entry-return corridors."""
    entry = _positive(entry_price)
    if entry is None:
        raise ValueError("entry_price positive finite olmalıdır.")
    if direction != "LONG":
        return None
    # The projection claims complete corridor membership. A PARTIAL/stale
    # MarketStructure snapshot cannot support that claim, even if it still
    # carries a usable-looking engine payload.
    if not isinstance(shadow, Mapping) or shadow.get("marketStructureStatus") != "AVAILABLE":
        return None
    raw = shadow.get("marketStructure") if isinstance(shadow, Mapping) else None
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
    targets = {}
    for target_pct in TARGET_PCTS:
        target_price = entry * (1.0 + target_pct / 100.0)
        resistances = _resistance_levels(
            raw, entry_price=entry, target_price=target_price,
            analysis_time_ms=analysis_time_ms,
        )
        bearish_fvgs = _bearish_imbalance_levels(
            raw, entry_price=entry, target_price=target_price,
            analysis_time_ms=analysis_time_ms,
            selector_key="actionableFvgs", path_family="bearishFvg",
        )
        bearish_liquidity_voids = _bearish_imbalance_levels(
            raw, entry_price=entry, target_price=target_price,
            analysis_time_ms=analysis_time_ms,
            selector_key="liquidityVoids", path_family="bearishLiquidityVoid",
        )
        imbalance_identities = {
            (item["timeframe"], item["imbalanceId"])
            for item in bearish_fvgs + bearish_liquidity_voids
        }
        targets[f"{target_pct}pct"] = {
            "targetPct": float(target_pct),
            "targetPrice": target_price,
            "resistance": _family(resistances),
            "bearishFvg": _family(bearish_fvgs),
            "bearishLiquidityVoid": _family(bearish_liquidity_voids),
            "rawObstructionCount": len(resistances) + len(imbalance_identities),
            "firstOpposingLevel": _first_opposing(
                resistances, bearish_fvgs, bearish_liquidity_voids
            ),
        }
    result = {
        "version": TARGET_AWARE_STRUCTURE_VERSION,
        "basis": TARGET_AWARE_STRUCTURE_BASIS,
        "direction": direction,
        "entryPrice": entry,
        "targets": targets,
    }
    validate_target_aware_structure(result, entry_price=entry, direction=direction)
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


def _validate_family(value, path, *, target_price, entry_price, kind):
    if not isinstance(value, Mapping) or set(value) != {
        "count15m", "count1h", "totalCount", "levels",
    }:
        raise ValueError(f"{path} family contract bozuk.")
    levels = value["levels"]
    if not isinstance(levels, list):
        raise TypeError(f"{path}.levels list olmalıdır.")
    expected_keys = (
        _RESISTANCE_LEVEL_KEYS if kind == "RESISTANCE" else _BEARISH_FVG_LEVEL_KEYS
    )
    id_key = "zoneId" if kind == "RESISTANCE" else "imbalanceId"
    seen = set()
    for index, item in enumerate(levels):
        item_path = f"{path}.levels[{index}]"
        if not isinstance(item, Mapping) or set(item) != expected_keys:
            raise ValueError(f"{item_path} contract bozuk.")
        identifier = item.get(id_key)
        timeframe = item.get("timeframe")
        if not isinstance(identifier, str) or not identifier or (timeframe, identifier) in seen:
            raise ValueError(f"{item_path} identity bozuk/duplicate.")
        seen.add((timeframe, identifier))
        if timeframe not in {"15m", "1h"}:
            raise ValueError(f"{item_path}.timeframe geçersiz.")
        if kind == "RESISTANCE":
            low = _validate_number(item.get("low"), f"{item_path}.low", positive=True)
            high = _validate_number(item.get("high"), f"{item_path}.high", positive=True)
            if low > high or not (high > entry_price and low <= target_price):
                raise ValueError(f"{item_path} target corridor dışında.")
            expected_distance = max(0.0, low - entry_price) / entry_price * 100.0
            validated_bounds = {}
            for field in ("validatedLow", "validatedHigh"):
                if item.get(field) is not None:
                    validated_bounds[field] = _validate_number(
                        item[field], f"{item_path}.{field}", positive=True
                    )
            if (
                set(validated_bounds) == {"validatedLow", "validatedHigh"}
                and validated_bounds["validatedLow"]
                > validated_bounds["validatedHigh"]
            ):
                raise ValueError(f"{item_path} validated geometry ters.")
            for field in (
                "state", "directionalState", "currentPriceContext",
                "structuralImportance", "structuralRelevance",
            ):
                if item.get(field) is not None and not isinstance(item[field], str):
                    raise TypeError(f"{item_path}.{field} string/null olmalıdır.")
            for field in (
                "touchCount", "reactionCount", "successfulReactionCount",
                "roleFlipCount",
            ):
                if item.get(field) is not None and not _non_negative_int(item[field]):
                    raise TypeError(f"{item_path}.{field} non-negative int/null olmalıdır.")
            distance = _validate_number(
                item.get("distancePct"), f"{item_path}.distancePct", non_negative=True
            )
        else:
            lower = _validate_number(
                item.get("remainingLower"), f"{item_path}.remainingLower", positive=True
            )
            upper = _validate_number(
                item.get("remainingUpper"), f"{item_path}.remainingUpper", positive=True
            )
            if lower > upper or not (upper > entry_price and lower <= target_price):
                raise ValueError(f"{item_path} remaining corridor dışında.")
            original_lower = lower
            original_upper = None
            if item.get("lower") is not None:
                original_lower = _validate_number(
                    item["lower"], f"{item_path}.lower", positive=True
                )
            if item.get("upper") is not None:
                original_upper = _validate_number(
                    item["upper"], f"{item_path}.upper", positive=True
                )
            if original_upper is not None:
                if original_lower > original_upper:
                    raise ValueError(f"{item_path} original FVG geometry ters.")
                if (
                    lower < original_lower - 1e-12
                    or upper > original_upper + 1e-12
                ):
                    raise ValueError(
                        f"{item_path} remaining geometry original gap dışında."
                    )
            expected_original_distance = (
                max(0.0, original_lower - entry_price) / entry_price * 100.0
            )
            original_distance = _validate_number(
                item.get("distancePct"), f"{item_path}.distancePct", non_negative=True
            )
            if not math.isclose(
                original_distance, expected_original_distance,
                rel_tol=0.0, abs_tol=1e-12,
            ):
                raise ValueError(f"{item_path}.distancePct geometry ile uyuşmuyor.")
            expected_distance = max(0.0, lower - entry_price) / entry_price * 100.0
            distance = _validate_number(
                item.get("remainingDistancePct"),
                f"{item_path}.remainingDistancePct", non_negative=True,
            )
            for field in ("widthPct", "widthAtr", "originPriorOverlapPct"):
                if item.get(field) is not None:
                    _validate_number(
                        item[field], f"{item_path}.{field}", non_negative=True
                    )
            for field in (
                "lifecycleStatus", "relevanceStatus", "originCleanliness",
            ):
                if item.get(field) is not None and not isinstance(item[field], str):
                    raise TypeError(f"{item_path}.{field} string/null olmalıdır.")
        if not math.isclose(
            distance, expected_distance, rel_tol=0.0, abs_tol=1e-12
        ):
            raise ValueError(f"{item_path} distance geometry ile uyuşmuyor.")
        for field in (
            ("distanceAtr",)
            if kind == "RESISTANCE"
            else ("distanceAtr", "remainingDistanceAtr")
        ):
            if item.get(field) is not None:
                _validate_number(
                    item[field], f"{item_path}.{field}", non_negative=True
                )
    count15 = sum(item["timeframe"] == "15m" for item in levels)
    count1h = sum(item["timeframe"] == "1h" for item in levels)
    for field, expected in (
        ("count15m", count15), ("count1h", count1h), ("totalCount", len(levels))
    ):
        if not _non_negative_int(value.get(field)) or value[field] != expected:
            raise ValueError(f"{path}.{field} levels ile uyuşmuyor.")


def validate_target_aware_structure(
    value: Mapping, *, entry_price: float | None = None, direction: str | None = None,
) -> None:
    if not isinstance(value, Mapping) or set(value) != {
        "version", "basis", "direction", "entryPrice", "targets",
    }:
        raise ValueError("targetAwareStructure top-level contract bozuk.")
    version = value.get("version")
    if version not in {
        TARGET_AWARE_STRUCTURE_VERSION, LEGACY_TARGET_AWARE_STRUCTURE_VERSION,
    }:
        raise ValueError("targetAwareStructure version uyuşmuyor.")
    legacy = version == LEGACY_TARGET_AWARE_STRUCTURE_VERSION
    if value.get("basis") != TARGET_AWARE_STRUCTURE_BASIS:
        raise ValueError("targetAwareStructure basis uyuşmuyor.")
    if value.get("direction") != "LONG":
        raise ValueError("targetAwareStructure yalnız LONG direction destekler.")
    entry = _validate_number(value.get("entryPrice"), "targetAwareStructure.entryPrice", positive=True)
    if entry_price is not None and not math.isclose(entry, float(entry_price), rel_tol=0.0, abs_tol=1e-12):
        raise ValueError("targetAwareStructure entryPrice snapshot ile uyuşmuyor.")
    if direction is not None and value.get("direction") != direction:
        raise ValueError("targetAwareStructure direction snapshot ile uyuşmuyor.")
    targets = value.get("targets")
    if not isinstance(targets, Mapping) or tuple(targets) != TARGET_LABELS:
        raise ValueError("targetAwareStructure targets contract/order bozuk.")
    previous_resistance = {}
    previous_fvg = {}
    previous_liquidity_void = {}
    for target_pct, label in zip(TARGET_PCTS, TARGET_LABELS):
        target = targets[label]
        path = f"targetAwareStructure.targets.{label}"
        expected_target_keys = {
            "targetPct", "targetPrice", "resistance", "bearishFvg",
            "rawObstructionCount", "firstOpposingLevel",
        }
        if not legacy:
            expected_target_keys.add("bearishLiquidityVoid")
        if not isinstance(target, Mapping) or set(target) != expected_target_keys:
            raise ValueError(f"{path} contract bozuk.")
        persisted_pct = _validate_number(
            target.get("targetPct"), f"{path}.targetPct", positive=True
        )
        if persisted_pct != float(target_pct):
            raise ValueError(f"{path}.targetPct uyuşmuyor.")
        target_price = _validate_number(target.get("targetPrice"), f"{path}.targetPrice", positive=True)
        expected_price = entry * (1.0 + target_pct / 100.0)
        if not math.isclose(target_price, expected_price, rel_tol=0.0, abs_tol=1e-12):
            raise ValueError(f"{path}.targetPrice entry ile uyuşmuyor.")
        _validate_family(
            target["resistance"], f"{path}.resistance",
            target_price=target_price, entry_price=entry, kind="RESISTANCE",
        )
        _validate_family(
            target["bearishFvg"], f"{path}.bearishFvg",
            target_price=target_price, entry_price=entry, kind="BEARISH_FVG",
        )
        liquidity_family = target.get("bearishLiquidityVoid")
        if not legacy:
            _validate_family(
                liquidity_family, f"{path}.bearishLiquidityVoid",
                target_price=target_price, entry_price=entry,
                kind="BEARISH_LIQUIDITY_VOID",
            )
        imbalance_identities = {
            (item["timeframe"], item["imbalanceId"])
            for item in target["bearishFvg"]["levels"]
        }
        if liquidity_family is not None:
            imbalance_identities.update(
                (item["timeframe"], item["imbalanceId"])
                for item in liquidity_family["levels"]
            )
        expected_count = target["resistance"]["totalCount"] + len(imbalance_identities)
        if not _non_negative_int(target.get("rawObstructionCount")) or target["rawObstructionCount"] != expected_count:
            raise ValueError(f"{path}.rawObstructionCount uyuşmuyor.")
        expected_first = _first_opposing(
            target["resistance"]["levels"], target["bearishFvg"]["levels"],
            () if liquidity_family is None else liquidity_family["levels"],
        )
        first = target.get("firstOpposingLevel")
        if first is not None and (not isinstance(first, Mapping) or set(first) != _FIRST_LEVEL_KEYS):
            raise ValueError(f"{path}.firstOpposingLevel contract bozuk.")
        if first != expected_first:
            raise ValueError(f"{path}.firstOpposingLevel levels ile uyuşmuyor.")

        resistance_by_id = {
            (item["timeframe"], item["zoneId"]): item
            for item in target["resistance"]["levels"]
        }
        fvg_by_id = {
            (item["timeframe"], item["imbalanceId"]): item
            for item in target["bearishFvg"]["levels"]
        }
        liquidity_void_by_id = {
            (item["timeframe"], item["imbalanceId"]): item
            for item in (() if liquidity_family is None else liquidity_family["levels"])
        }
        if not set(previous_resistance).issubset(resistance_by_id):
            raise ValueError(
                f"{path}.resistance önceki target seviyelerini kaybedemez."
            )
        if not set(previous_fvg).issubset(fvg_by_id):
            raise ValueError(
                f"{path}.bearishFvg önceki target seviyelerini kaybedemez."
            )
        if not set(previous_liquidity_void).issubset(liquidity_void_by_id):
            raise ValueError(
                f"{path}.bearishLiquidityVoid önceki target seviyelerini kaybedemez."
            )
        for identity, prior in previous_resistance.items():
            if resistance_by_id[identity] != prior:
                raise ValueError(
                    f"{path}.resistance entity targetlar arasında değişemez: {identity}"
                )
        for identity, prior in previous_fvg.items():
            if fvg_by_id[identity] != prior:
                raise ValueError(
                    f"{path}.bearishFvg entity targetlar arasında değişemez: {identity}"
                )
        for identity, prior in previous_liquidity_void.items():
            if liquidity_void_by_id[identity] != prior:
                raise ValueError(
                    f"{path}.bearishLiquidityVoid entity targetlar arasında değişemez: {identity}"
                )
        previous_resistance = resistance_by_id
        previous_fvg = fvg_by_id
        previous_liquidity_void = liquidity_void_by_id
