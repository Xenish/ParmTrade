from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from .candles import normalize_candles
from .engine import MarketStructureEngine
from .models import Candle


def _index_by_id(items: list[dict[str, Any]], id_key: str) -> dict[str, dict[str, Any]]:
    return {item[id_key]: item for item in items}


def _diff_timeframe(previous: dict[str, Any] | None, current: dict[str, Any], timeframe: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current_sr = current["supportResistance"]
    current_fvg = current["fvg"]
    current_imbalance = current.get("imbalance", {"all": []})
    current_liquidity = current.get("liquidity", {"pools": []})
    previous_sr = previous["supportResistance"] if previous else {"zones": []}
    previous_fvg = previous["fvg"] if previous else {"all": []}
    previous_imbalance = previous.get("imbalance", {"all": []}) if previous else {"all": []}
    previous_liquidity = previous.get("liquidity", {"pools": []}) if previous else {"pools": []}

    prev_zones = _index_by_id(previous_sr.get("zones", []), "zoneId")
    curr_zones = _index_by_id(current_sr.get("zones", []), "zoneId")
    for zone_id, zone in curr_zones.items():
        old = prev_zones.get(zone_id)
        if old is None:
            events.append({"type": "ZONE_CREATED", "timeframe": timeframe, "zone": zone})
        elif old.get("state") != zone.get("state"):
            events.append(
                {
                    "type": "ZONE_STATE_CHANGED",
                    "timeframe": timeframe,
                    "zoneId": zone_id,
                    "from": old.get("state"),
                    "to": zone.get("state"),
                }
            )
        elif old.get("pivotCount") != zone.get("pivotCount"):
            events.append(
                {
                    "type": "ZONE_EXPANDED",
                    "timeframe": timeframe,
                    "zoneId": zone_id,
                    "pivotCount": zone.get("pivotCount"),
                }
            )

    prev_imbalances = _index_by_id(previous_imbalance.get("all", []), "imbalanceId")
    curr_imbalances = _index_by_id(current_imbalance.get("all", []), "imbalanceId")
    for imbalance_id, item in curr_imbalances.items():
        old = prev_imbalances.get(imbalance_id)
        if old is None:
            events.append({"type": "IMBALANCE_CREATED", "timeframe": timeframe, "imbalance": item})
            continue
        if old.get("imbalanceType") != item.get("imbalanceType"):
            events.append(
                {
                    "type": "IMBALANCE_TYPE_CHANGED",
                    "timeframe": timeframe,
                    "imbalanceId": imbalance_id,
                    "from": old.get("imbalanceType"),
                    "to": item.get("imbalanceType"),
                }
            )
        if old.get("lifecycleStatus") != item.get("lifecycleStatus"):
            events.append(
                {
                    "type": "IMBALANCE_LIFECYCLE_CHANGED",
                    "timeframe": timeframe,
                    "imbalanceId": imbalance_id,
                    "from": old.get("lifecycleStatus"),
                    "to": item.get("lifecycleStatus"),
                    "mitigatedPct": item.get("mitigatedPct"),
                }
            )
        if old.get("relevanceStatus") != item.get("relevanceStatus"):
            events.append(
                {
                    "type": "IMBALANCE_RELEVANCE_CHANGED",
                    "timeframe": timeframe,
                    "imbalanceId": imbalance_id,
                    "from": old.get("relevanceStatus"),
                    "to": item.get("relevanceStatus"),
                }
            )
        if old.get("mitigatedPct") != item.get("mitigatedPct"):
            events.append(
                {
                    "type": "IMBALANCE_MITIGATION_CHANGED",
                    "timeframe": timeframe,
                    "imbalanceId": imbalance_id,
                    "mitigatedPct": item.get("mitigatedPct"),
                }
            )

    prev_gaps = _index_by_id(previous_fvg.get("all", []), "fvgId")
    curr_gaps = _index_by_id(current_fvg.get("all", []), "fvgId")
    for fvg_id, gap in curr_gaps.items():
        old = prev_gaps.get(fvg_id)
        if old is None:
            events.append({"type": "FVG_CREATED", "timeframe": timeframe, "fvg": gap})
        elif old.get("status") != gap.get("status"):
            events.append(
                {
                    "type": "FVG_STATE_CHANGED",
                    "timeframe": timeframe,
                    "fvgId": fvg_id,
                    "from": old.get("status"),
                    "to": gap.get("status"),
                    "mitigationPct": gap.get("mitigationPct"),
                }
            )
        elif old.get("mitigationPct") != gap.get("mitigationPct"):
            events.append(
                {
                    "type": "FVG_MITIGATION_CHANGED",
                    "timeframe": timeframe,
                    "fvgId": fvg_id,
                    "mitigationPct": gap.get("mitigationPct"),
                }
            )

    prev_pools = _index_by_id(previous_liquidity.get("pools", []), "liquidityPoolId")
    curr_pools = _index_by_id(current_liquidity.get("pools", []), "liquidityPoolId")
    for pool_id, pool in curr_pools.items():
        old = prev_pools.get(pool_id)
        if old is None:
            events.append({
                "type": "LIQUIDITY_POOL_CREATED", "timeframe": timeframe,
                "pool": pool,
            })
        elif old.get("status") != pool.get("status"):
            events.append({
                "type": "LIQUIDITY_POOL_STATUS_CHANGED", "timeframe": timeframe,
                "poolId": pool_id, "side": pool.get("side"),
                "from": old.get("status"), "to": pool.get("status"),
            })
        previous_event_ids = {
            item.get("eventId") for item in (old or {}).get("events", [])
            if isinstance(item, dict)
        }
        for event in pool.get("events", []):
            if event.get("eventId") not in previous_event_ids:
                events.append({
                    "type": "LIQUIDITY_EVENT", "timeframe": timeframe,
                    "poolId": pool_id, "side": pool.get("side"),
                    "event": event,
                })
    return events


def replay_snapshots(
    *,
    engine: MarketStructureEngine,
    candles_15m: Iterable[Candle | Sequence[Any] | dict[str, Any]],
    candles_1h: Iterable[Candle | Sequence[Any] | dict[str, Any]],
    start_time_ms: int | None = None,
    end_time_ms: int | None = None,
) -> list[dict[str, Any]]:
    normalized_15m = normalize_candles(candles_15m)
    normalized_1h = normalize_candles(candles_1h)
    analysis_times = [c.close_time_ms + 1 for c in normalized_15m]
    if start_time_ms is not None:
        analysis_times = [t for t in analysis_times if t >= start_time_ms]
    if end_time_ms is not None:
        analysis_times = [t for t in analysis_times if t <= end_time_ms]

    records: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for analysis_time_ms in analysis_times:
        snapshot = engine.analyze(
            candles_15m=normalized_15m,
            candles_1h=normalized_1h,
            analysis_time_ms=analysis_time_ms,
        ).to_dict()
        events: list[dict[str, Any]] = []
        for timeframe in ("15m", "1h"):
            prev_tf = None if previous is None else previous["timeframes"][timeframe]
            events.extend(_diff_timeframe(prev_tf, snapshot["timeframes"][timeframe], timeframe))
        records.append(
            {
                "analysisTimeMs": analysis_time_ms,
                "events": events,
                "snapshot": snapshot,
            }
        )
        previous = snapshot
    return records
