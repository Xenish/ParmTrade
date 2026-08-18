"""ParmTrade persistence projection for native MarketStructure snapshots.

The V1.3 engine intentionally exposes rich, backward-compatible selector views.
Those views repeat the same zone/imbalance objects many times and the native
snapshot also carries a duplicate ``marketStructure.timeframes`` alias.  This
module keeps canonical entities once and turns selector views into stable IDs.
It does not change engine mathematics or the decision path.
"""
from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from typing import Any


# V2.7 is the re-frozen projection identity paired with Market Structure
# engine 1.5.9/schema 1.16.  Canonical entity storage and legacy directional
# selector semantics are unchanged.
MARKET_STRUCTURE_PROJECTION_VERSION = "2.7-shadow"
MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE = "ROLLING_WINDOW"
MARKET_STRUCTURE_FULL_HISTORY_SCOPE = "FIXED_WARMUP_FULL_HISTORY"
# Backward-compatible name used by the original rolling integration.
MARKET_STRUCTURE_HISTORY_SCOPE = MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE

_ZONE_LIST_SELECTORS = (
    "keyLevels",
    "historicalKeyLevels",
    "relevantKeyLevels",
    "directionalSupports",
    "directionalResistances",
    "decisionSupportIds",
    "decisionResistanceIds",
    "depletedLevelIds",
    "activeSupports",
    "activeResistances",
    "contestedLevels",
    "crossedUnconfirmedSupports",
    "crossedUnconfirmedResistances",
    "legacyCrossedUnconfirmedSupports",
    "legacyCrossedUnconfirmedResistances",
    "supports",
    "resistances",
)
_ZONE_SINGLE_SELECTORS = (
    "nearestActiveSupport",
    "nearestActiveResistance",
    "nearestDirectionalSupport",
    "nearestDirectionalResistance",
    "nearestSupport",
    "nearestResistance",
)
_FVG_LIST_SELECTORS = (
    "bullishActive",
    "bearishActive",
)
_FVG_SINGLE_SELECTORS = (
    "nearestBullishBelow",
    "nearestBearishAbove",
)
_IMBALANCE_LIST_SELECTORS = (
    "actionableFvgs",
    "liquidityVoids",
    "microImbalances",
    "dormantImbalances",
)
_IMBALANCE_SINGLE_SELECTORS = (
    "nearestBullishFvg",
    "nearestBearishFvg",
)
_LIQUIDITY_LIST_SELECTORS = (
    "buySidePools",
    "sellSidePools",
)
_LIQUIDITY_POOL_SINGLE_SELECTORS = (
    "nearestBuySideLiquidity",
    "nearestSellSideLiquidity",
)
_LIQUIDITY_EVENT_SINGLE_SELECTORS = (
    "latestBuySideSweep",
    "latestSellSideSweep",
    "latestBuySideSweepReclaim",
    "latestSellSideSweepReclaim",
)
_EPHEMERAL_ZONE_HISTORY_FIELDS = (
    "structuralEvents",
    "reactionHistory",
    "directionalStateHistory",
    "reactionAnchors",
    "currentReaction",
)


def market_structure_timeframes(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return canonical timeframes from native or projected snapshots."""
    direct = snapshot.get("timeframes")
    if isinstance(direct, Mapping):
        return direct
    unified = snapshot.get("marketStructure")
    if isinstance(unified, Mapping) and isinstance(unified.get("timeframes"), Mapping):
        return unified["timeframes"]
    raise ValueError("MarketStructure snapshot timeframe ağacı taşımıyor.")


def _entity_id(value: Any, key: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value:
        return value
    if isinstance(value, Mapping):
        identifier = value.get(key)
        if isinstance(identifier, str) and identifier:
            return identifier
    raise ValueError(f"MarketStructure selector {key} referansı bozuk.")


def _list_refs(value: Any, key: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise TypeError(f"MarketStructure {key} selector list olmalıdır.")
    references: list[str] = []
    for item in value:
        identifier = _entity_id(item, key)
        if identifier is None:
            raise ValueError(f"MarketStructure {key} selector null referans içeremez.")
        references.append(identifier)
    return references


def _project_zone_namespace(namespace: dict[str, Any]) -> None:
    zones = namespace.get("zones")
    if isinstance(zones, list):
        for zone in zones:
            if isinstance(zone, dict):
                # Native replay retains full causal histories. The integration
                # projection persists current state/counters once and omits
                # event arrays that dominate payload size but are not consumed
                # by compact post-entry summaries.
                for field in _EPHEMERAL_ZONE_HISTORY_FIELDS:
                    zone.pop(field, None)
    for field in _ZONE_LIST_SELECTORS:
        if field in namespace:
            namespace[field] = _list_refs(namespace[field], "zoneId")
    for field in _ZONE_SINGLE_SELECTORS:
        if field in namespace:
            namespace[field] = _entity_id(namespace[field], "zoneId")
    semantic = namespace.get("semantic")
    if isinstance(semantic, dict):
        for field in (
            "historicalKeyLevels", "relevantKeyLevels", "directionalSupports",
            "directionalResistances", "decisionSupportIds",
            "decisionResistanceIds", "depletedLevelIds",
            "activeSupports", "activeResistances",
            "crossedUnconfirmedSupports",
            "crossedUnconfirmedResistances",
        ):
            if field in semantic:
                semantic[field] = _list_refs(semantic[field], "zoneId")
        for field in (
            "nearestActiveSupport", "nearestActiveResistance",
            "nearestDirectionalSupport", "nearestDirectionalResistance",
        ):
            if field in semantic:
                semantic[field] = _entity_id(semantic[field], "zoneId")


def _project_fvg_namespace(namespace: dict[str, Any]) -> None:
    for field in _FVG_LIST_SELECTORS:
        if field in namespace:
            namespace[field] = _list_refs(namespace[field], "fvgId")
    for field in _FVG_SINGLE_SELECTORS:
        if field in namespace:
            namespace[field] = _entity_id(namespace[field], "fvgId")
    semantic = namespace.get("semantic")
    if isinstance(semantic, dict):
        for field in ("directionAlignedBullishActive", "directionAlignedBearishActive"):
            if field in semantic:
                semantic[field] = _list_refs(semantic[field], "fvgId")
        for field in ("nearestBullishRemainingBelow", "nearestBearishRemainingAbove"):
            if field in semantic:
                semantic[field] = _entity_id(semantic[field], "fvgId")


def _project_imbalance_namespace(namespace: dict[str, Any]) -> None:
    for field in _IMBALANCE_LIST_SELECTORS:
        if field in namespace:
            namespace[field] = _list_refs(namespace[field], "imbalanceId")
    for field in _IMBALANCE_SINGLE_SELECTORS:
        if field in namespace:
            namespace[field] = _entity_id(namespace[field], "imbalanceId")


def _project_liquidity_namespace(namespace: dict[str, Any]) -> None:
    pools = namespace.get("pools")
    if isinstance(pools, list):
        for pool in pools:
            if isinstance(pool, dict):
                # Full immutable event history remains native/ephemeral. The
                # bounded projection stores recent canonical events once.
                pool.pop("events", None)
    for field in _LIQUIDITY_LIST_SELECTORS:
        if field in namespace:
            namespace[field] = _list_refs(namespace[field], "liquidityPoolId")
    for field in _LIQUIDITY_POOL_SINGLE_SELECTORS:
        if field in namespace:
            namespace[field] = _entity_id(namespace[field], "liquidityPoolId")
    for field in _LIQUIDITY_EVENT_SINGLE_SELECTORS:
        if field in namespace:
            namespace[field] = _entity_id(namespace[field], "eventId")


def _validate_references(
    namespace: Mapping[str, Any],
    *,
    all_key: str,
    id_key: str,
    list_selectors: tuple[str, ...],
    single_selectors: tuple[str, ...],
    nested_list_selectors: tuple[str, ...] = (),
    nested_single_selectors: tuple[str, ...] = (),
) -> None:
    entities = namespace.get(all_key)
    if not isinstance(entities, list):
        raise TypeError(f"MarketStructure {all_key} canonical entity list olmalıdır.")
    identifiers = {
        item.get(id_key) for item in entities
        if isinstance(item, Mapping) and isinstance(item.get(id_key), str)
    }

    if len(identifiers) != len(entities):
        raise ValueError(f"MarketStructure {id_key} canonical kimlikleri unique olmalıdır.")

    def check(field: str, value: Any, *, multiple: bool) -> None:
        references = value if multiple else [value]
        if multiple and not isinstance(references, list):
            raise TypeError(f"MarketStructure {field} selector list olmalıdır.")
        for identifier in references:
            if identifier is None and not multiple:
                continue
            if not isinstance(identifier, str) or identifier not in identifiers:
                raise ValueError(f"Çözülemeyen MarketStructure referansı: {field}={identifier}")

    for field in list_selectors:
        if field in namespace:
            check(field, namespace[field], multiple=True)
    for field in single_selectors:
        if field in namespace:
            check(field, namespace[field], multiple=False)
    semantic = namespace.get("semantic")
    if isinstance(semantic, Mapping):
        for field in nested_list_selectors:
            if field in semantic:
                check(f"semantic.{field}", semantic[field], multiple=True)
        for field in nested_single_selectors:
            if field in semantic:
                check(f"semantic.{field}", semantic[field], multiple=False)


def build_market_structure_projection(
    snapshot: Mapping[str, Any],
    *,
    history_bars_15m: int,
    history_bars_1h: int,
    history_scope: str = MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE,
) -> dict[str, Any]:
    """Build the bounded, reference-normalized ParmTrade shadow payload."""
    if not isinstance(snapshot, Mapping):
        raise TypeError("Native MarketStructure snapshot mapping olmalıdır.")
    if history_bars_15m < 0 or history_bars_1h < 0:
        raise ValueError("MarketStructure history bar sayıları negatif olamaz.")
    if history_scope not in {
        MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE,
        MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
    }:
        raise ValueError("MarketStructure history scope geçersiz.")

    # The native snapshot can expose the same very large timeframe graph both
    # directly and under the compatibility ``marketStructure`` alias.  Copying
    # the whole mapping before dropping that alias transiently duplicates the
    # causal histories (and used to dominate Stage-4 RAM/CPU).  Copy only the
    # retained top-level fields, then clone the canonical timeframe graph once.
    output = {
        key: copy.deepcopy(value)
        for key, value in snapshot.items()
        if key not in {"marketStructure", "timeframes"}
    }
    output["timeframes"] = copy.deepcopy(dict(market_structure_timeframes(snapshot)))
    output["integrationProjection"] = {
        "version": MARKET_STRUCTURE_PROJECTION_VERSION,
        "entityStorage": "CANONICAL_ENTITIES_WITH_ID_SELECTORS",
        "nativeUnifiedAliasPersisted": False,
        "zoneHistoryPersisted": False,
        "omittedZoneHistoryFields": list(_EPHEMERAL_ZONE_HISTORY_FIELDS),
        "historyScope": history_scope,
        "historyBars": {"15m": history_bars_15m, "1h": history_bars_1h},
        "decisionImpact": "SHADOW_ONLY",
    }

    for timeframe in ("15m", "1h"):
        tf = output["timeframes"].get(timeframe)
        if not isinstance(tf, dict):
            raise ValueError(f"MarketStructure {timeframe} timeframe eksik.")
        sr = tf.get("supportResistance")
        fvg = tf.get("fvg")
        imbalance = tf.get("imbalance")
        liquidity = tf.get("liquidity")
        if (
            not isinstance(sr, dict)
            or not isinstance(fvg, dict)
            or not isinstance(imbalance, dict)
            or not isinstance(liquidity, dict)
        ):
            raise ValueError(f"MarketStructure {timeframe} namespace sözleşmesi eksik.")
        _project_zone_namespace(sr)
        _project_fvg_namespace(fvg)
        _project_imbalance_namespace(imbalance)
        _project_liquidity_namespace(liquidity)
        _validate_references(
            sr, all_key="zones", id_key="zoneId",
            list_selectors=_ZONE_LIST_SELECTORS,
            single_selectors=_ZONE_SINGLE_SELECTORS,
            nested_list_selectors=(
                "historicalKeyLevels", "relevantKeyLevels", "directionalSupports",
                "directionalResistances", "decisionSupportIds",
                "decisionResistanceIds", "depletedLevelIds",
                "activeSupports", "activeResistances",
                "crossedUnconfirmedSupports",
                "crossedUnconfirmedResistances",
            ),
            nested_single_selectors=(
                "nearestActiveSupport", "nearestActiveResistance",
                "nearestDirectionalSupport", "nearestDirectionalResistance",
            ),
        )
        _validate_references(
            fvg, all_key="all", id_key="fvgId",
            list_selectors=_FVG_LIST_SELECTORS,
            single_selectors=_FVG_SINGLE_SELECTORS,
            nested_list_selectors=("directionAlignedBullishActive", "directionAlignedBearishActive"),
            nested_single_selectors=("nearestBullishRemainingBelow", "nearestBearishRemainingAbove"),
        )
        _validate_references(
            imbalance, all_key="all", id_key="imbalanceId",
            list_selectors=_IMBALANCE_LIST_SELECTORS,
            single_selectors=_IMBALANCE_SINGLE_SELECTORS,
        )
        _validate_references(
            liquidity, all_key="pools", id_key="liquidityPoolId",
            list_selectors=_LIQUIDITY_LIST_SELECTORS,
            single_selectors=_LIQUIDITY_POOL_SINGLE_SELECTORS,
        )
        _validate_references(
            liquidity, all_key="recentEvents", id_key="eventId",
            list_selectors=(),
            single_selectors=_LIQUIDITY_EVENT_SINGLE_SELECTORS,
        )

    json.dumps(output, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return output


def resolve_entity(
    namespace: Mapping[str, Any],
    value: Any,
    *,
    all_key: str,
    id_key: str,
) -> Mapping[str, Any] | None:
    """Resolve a native inline object or a projected selector ID."""
    if value is None:
        return None
    if isinstance(value, Mapping):
        return value
    if not isinstance(value, str) or not value:
        raise TypeError(f"MarketStructure {id_key} selector object/id olmalıdır.")
    entities = namespace.get(all_key)
    if not isinstance(entities, list):
        raise TypeError(f"MarketStructure {all_key} canonical list eksik.")
    for entity in entities:
        if isinstance(entity, Mapping) and entity.get(id_key) == value:
            return entity
    raise ValueError(f"MarketStructure selector referansı çözülemedi: {value}")


def resolve_entity_list(
    namespace: Mapping[str, Any],
    values: Any,
    *,
    all_key: str,
    id_key: str,
) -> list[Mapping[str, Any]]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise TypeError(f"MarketStructure {id_key} selector list olmalıdır.")
    return [
        resolved for value in values
        if (resolved := resolve_entity(namespace, value, all_key=all_key, id_key=id_key)) is not None
    ]


def projection_json_size_bytes(snapshot: Mapping[str, Any]) -> int:
    return len(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
