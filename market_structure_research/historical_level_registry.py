"""Causal historical S/R registry and research-only native merge.

The registry replays only the 1h pivot/S/R subsystem over extended history.
It does not run the production MarketStructure engine and it never mutates the
native snapshot.  Completed-candle prefixes are cached so four 15m snapshots
sharing the same 1h close reuse one registry build.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from threading import RLock
from typing import Any

from market_structure.candles import normalize_candles
from market_structure.config import MarketStructureConfig
from market_structure.indicators import atr_sma
from market_structure.pivots import detect_pivots
from market_structure.support_resistance import build_support_resistance_zones

from .version import HISTORICAL_LEVEL_REGISTRY_VERSION
from .semantic_manifest import (
    HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH,
)


HISTORICAL_LEVEL_REGISTRY_TIMEFRAME = "1h"
_INTERVAL_MS = 60 * 60_000


def _candle_fingerprint(candles: Sequence[Any]) -> str:
    payload = [
        [
            item.open_time_ms,
            item.close_time_ms,
            item.open,
            item.high,
            item.low,
            item.close,
            item.quote_volume,
            item.taker_buy_quote_volume,
        ]
        for item in candles
    ]
    encoded = json.dumps(
        payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_contiguous(candles: Sequence[Any]) -> None:
    for previous, current in zip(candles, candles[1:]):
        if current.open_time_ms - previous.open_time_ms != _INTERVAL_MS:
            raise ValueError(
                "Historical Level Registry 1h candle geçmişi contiguous değil."
            )


def _build_registry_from_normalized(
    candles: Sequence[Any], *, analysis_time_ms: int,
    config: MarketStructureConfig,
) -> dict[str, Any]:
    _validate_contiguous(candles)
    timeframe_config = config.for_timeframe(HISTORICAL_LEVEL_REGISTRY_TIMEFRAME)
    pivots = detect_pivots(
        candles,
        timeframe=HISTORICAL_LEVEL_REGISTRY_TIMEFRAME,
        config=timeframe_config,
        analysis_time_ms=analysis_time_ms,
    )
    zones = build_support_resistance_zones(
        candles,
        pivots,
        timeframe=HISTORICAL_LEVEL_REGISTRY_TIMEFRAME,
        config=timeframe_config,
    )
    latest_atr = atr_sma(candles, timeframe_config.atr_period)
    current_index = len(candles) - 1 if candles else None
    zone_payloads = []
    for zone in zones:
        payload = zone.to_dict(
            current_index=current_index,
            reference_price=None,
            reference_atr=latest_atr,
        )
        payload["researchLevelSource"] = "HISTORICAL_LEVEL_REGISTRY"
        payload["historicalRegistryVersion"] = (
            HISTORICAL_LEVEL_REGISTRY_VERSION
        )
        zone_payloads.append(payload)
    return {
        "registryVersion": HISTORICAL_LEVEL_REGISTRY_VERSION,
        "semanticManifestHash": (
            HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH
        ),
        "status": "AVAILABLE",
        "timeframes": [HISTORICAL_LEVEL_REGISTRY_TIMEFRAME],
        "analysisTimeMs": analysis_time_ms,
        "historyStartMs": (
            None if not candles else candles[0].open_time_ms
        ),
        "historyEndMs": (
            None if not candles else candles[-1].close_time_ms + 1
        ),
        "historyCandleCount1h": len(candles),
        "pivotCount1h": len(pivots),
        "levelCount1h": len(zone_payloads),
        "candleFingerprint": _candle_fingerprint(candles),
        "snapshot": {
            "analysisTimeMs": analysis_time_ms,
            "timeframes": {
                HISTORICAL_LEVEL_REGISTRY_TIMEFRAME: {
                    "pivots": [item.to_dict() for item in pivots],
                    "supportResistance": {"zones": zone_payloads},
                },
            },
        },
        "decisionImpact": "SHADOW_ONLY",
        "productionConsumersAllowed": False,
    }


def build_historical_level_registry(
    candles_1h: Sequence[Any], *, analysis_time_ms: int,
    config: MarketStructureConfig | None = None,
) -> dict[str, Any]:
    """Build a point-in-time 1h registry from strictly closed candles."""

    if analysis_time_ms <= 0:
        raise ValueError("Historical Level Registry analysisTimeMs pozitif olmalıdır.")
    normalized = normalize_candles(
        candles_1h, analysis_time_ms=analysis_time_ms
    )
    return _build_registry_from_normalized(
        normalized,
        analysis_time_ms=analysis_time_ms,
        config=config or MarketStructureConfig(),
    )


class HistoricalLevelRegistryCache:
    """Bounded exact-prefix cache for deterministic registry snapshots."""

    def __init__(self, max_entries: int = 32) -> None:
        if max_entries <= 0:
            raise ValueError("HistoricalLevelRegistryCache max_entries pozitif olmalıdır.")
        self.max_entries = int(max_entries)
        self._values: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._lock = RLock()

    def clear(self) -> None:
        with self._lock:
            self._values.clear()

    def get_or_build(
        self,
        candles_1h: Sequence[Any],
        *,
        analysis_time_ms: int,
        config: MarketStructureConfig | None = None,
    ) -> dict[str, Any]:
        resolved_config = config or MarketStructureConfig()
        normalized = normalize_candles(
            candles_1h, analysis_time_ms=analysis_time_ms
        )
        fingerprint = _candle_fingerprint(normalized)
        key = (
            HISTORICAL_LEVEL_REGISTRY_VERSION,
            resolved_config.config_hash(),
            fingerprint,
        )
        with self._lock:
            cached = self._values.get(key)
            if cached is not None:
                self._values.move_to_end(key)
                result = copy.deepcopy(cached)
                result["analysisTimeMs"] = analysis_time_ms
                result["snapshot"]["analysisTimeMs"] = analysis_time_ms
                result["cacheHit"] = True
                return result
        built = _build_registry_from_normalized(
            normalized,
            analysis_time_ms=analysis_time_ms,
            config=resolved_config,
        )
        with self._lock:
            self._values[key] = copy.deepcopy(built)
            self._values.move_to_end(key)
            while len(self._values) > self.max_entries:
                self._values.popitem(last=False)
        built["cacheHit"] = False
        return built


HISTORICAL_LEVEL_REGISTRY_CACHE = HistoricalLevelRegistryCache()


def _zone_id(zone: Mapping[str, Any]) -> str | None:
    value = zone.get("zoneId")
    return value if isinstance(value, str) and value else None


def _pivot_ids(zone: Mapping[str, Any]) -> set[str]:
    return {
        str(value) for value in zone.get("pivotIds", [])
        if value is not None
    }


def merge_recent_snapshot_with_historical_registry(
    native_snapshot: Mapping[str, Any],
    registry: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge registry and recent native S/R without changing native input."""

    output = copy.deepcopy(dict(native_snapshot))
    registry_snapshot = (
        registry.get("snapshot") if isinstance(registry, Mapping) else None
    )
    registry_timeframes = (
        registry_snapshot.get("timeframes")
        if isinstance(registry_snapshot, Mapping) else None
    )
    if not isinstance(registry_timeframes, Mapping):
        return output, {
            "mergeStatus": "REGISTRY_UNAVAILABLE_NATIVE_ONLY",
            "registryVersion": (
                registry.get("registryVersion")
                if isinstance(registry, Mapping) else None
            ),
            "decisionImpact": "SHADOW_ONLY",
        }

    timeframes = output.get("timeframes")
    if not isinstance(timeframes, dict):
        raise ValueError("Native snapshot timeframe ağacı eksik.")
    recent_tf = timeframes.get(HISTORICAL_LEVEL_REGISTRY_TIMEFRAME)
    registry_tf = registry_timeframes.get(HISTORICAL_LEVEL_REGISTRY_TIMEFRAME)
    if not isinstance(recent_tf, dict) or not isinstance(registry_tf, Mapping):
        raise ValueError("Historical registry 1h merge namespace eksik.")
    recent_sr = recent_tf.get("supportResistance")
    registry_sr = registry_tf.get("supportResistance")
    if not isinstance(recent_sr, dict) or not isinstance(registry_sr, Mapping):
        raise ValueError("Historical registry S/R namespace eksik.")

    registry_zones = [
        copy.deepcopy(item) for item in registry_sr.get("zones", [])
        if isinstance(item, Mapping) and _zone_id(item) is not None
    ]
    recent_zones = [
        copy.deepcopy(item) for item in recent_sr.get("zones", [])
        if isinstance(item, Mapping) and _zone_id(item) is not None
    ]
    registry_by_id = {_zone_id(item): item for item in registry_zones}
    registry_pivots = [(_pivot_ids(item), item) for item in registry_zones]
    exact_dedup_ids: list[str] = []
    pivot_dedup_ids: list[str] = []
    recent_only: list[dict[str, Any]] = []
    for zone in recent_zones:
        identifier = _zone_id(zone)
        if identifier in registry_by_id:
            exact_dedup_ids.append(str(identifier))
            registry_by_id[identifier]["researchLevelSource"] = (
                "HISTORICAL_REGISTRY_EXACT_ID_MERGE"
            )
            continue
        pivots = _pivot_ids(zone)
        duplicate = next(
            (
                candidate for candidate_pivots, candidate in registry_pivots
                if pivots and candidate_pivots.intersection(pivots)
            ),
            None,
        )
        if duplicate is not None:
            pivot_dedup_ids.append(str(identifier))
            duplicate["researchLevelSource"] = (
                "HISTORICAL_REGISTRY_SHARED_PIVOT_MERGE"
            )
            continue
        zone["researchLevelSource"] = "RECENT_NATIVE_SR"
        recent_only.append(zone)

    historical_only_ids = sorted(
        str(_zone_id(item))
        for item in registry_zones
        if _zone_id(item) not in set(exact_dedup_ids)
        and item.get("researchLevelSource") == "HISTORICAL_LEVEL_REGISTRY"
    )
    merged_zones = registry_zones + recent_only
    merged_zones.sort(key=lambda item: (
        int(item.get("firstConfirmedAtMs") or 0),
        str(item.get("zoneId") or ""),
    ))
    recent_sr["zones"] = merged_zones
    recent_sr["historicalLevelRegistryMerge"] = {
        "registryVersion": registry.get("registryVersion"),
        "registryLevelCount": len(registry_zones),
        "recentNativeLevelCount": len(recent_zones),
        "mergedLevelCount": len(merged_zones),
        "exactIdDedupCount": len(exact_dedup_ids),
        "sharedPivotDedupCount": len(pivot_dedup_ids),
    }

    pivots_by_id: dict[str, dict[str, Any]] = {}
    for source in (
        registry_tf.get("pivots", []), recent_tf.get("pivots", [])
    ):
        for item in source:
            if not isinstance(item, Mapping):
                continue
            identifier = item.get("pivotId", item.get("pivot_id"))
            if identifier is not None:
                pivots_by_id[str(identifier)] = copy.deepcopy(dict(item))
    recent_tf["pivots"] = [pivots_by_id[key] for key in sorted(pivots_by_id)]

    audit = {
        "mergeStatus": "MERGED",
        "registryVersion": registry.get("registryVersion"),
        "registryStatus": registry.get("status"),
        "registryCacheHit": registry.get("cacheHit"),
        "registryHistoryStartMs": registry.get("historyStartMs"),
        "registryHistoryEndMs": registry.get("historyEndMs"),
        "registryHistoryCandleCount1h": registry.get("historyCandleCount1h"),
        "registryLevelCount1h": len(registry_zones),
        "recentNativeLevelCount1h": len(recent_zones),
        "mergedLevelCount1h": len(merged_zones),
        "exactIdDedupZoneIds": sorted(exact_dedup_ids),
        "sharedPivotDedupRecentZoneIds": sorted(pivot_dedup_ids),
        "historicalOnlyZoneIds": historical_only_ids,
        "recentOnlyZoneIds": sorted(
            str(_zone_id(item)) for item in recent_only
        ),
        "pointInTime": True,
        "decisionImpact": "SHADOW_ONLY",
        "productionConsumersAllowed": False,
    }
    return output, audit


__all__ = [
    "HISTORICAL_LEVEL_REGISTRY_CACHE",
    "HISTORICAL_LEVEL_REGISTRY_TIMEFRAME",
    "HistoricalLevelRegistryCache",
    "build_historical_level_registry",
    "merge_recent_snapshot_with_historical_registry",
]
