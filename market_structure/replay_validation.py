"""Stage-4 deterministic replay and manual liquidity validation helpers.

The module evaluates an already-frozen engine.  It owns no detection threshold,
trading rule or model promotion decision.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .candles import normalize_candles
from .engine import MarketStructureEngine
from .models import Candle


REPLAY_VALIDATION_VERSION = "1.1"
REQUIRED_MANUAL_CASES = (
    "BUY_SIDE_SWEEP_RECLAIM",
    "SELL_SIDE_SWEEP_RECLAIM",
    "LIQUIDITY_TAKEN",
    "FALSE_INTRAHOUR_SWEEP",
    "CONFIRMED_1H_ACCEPTANCE",
    "REPEATED_SWEEP",
    "POOL_SR_OVERLAP",
    "POOL_WITHOUT_SR_OVERLAP",
)


def _canonical_hash(value: Mapping[str, Any]) -> str:
    payload = json.dumps(
        dict(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _replay_comparable_snapshot(value: Mapping[str, Any]) -> dict[str, Any]:
    """Remove diagnostics that describe the supplied container, not market state.

    A full input intentionally reports future rows as dropped while a physically
    truncated input has no such rows to report.  Those counters prove that the
    cutoff was applied, but cannot be part of the semantic no-lookahead hash.
    """
    comparable = json.loads(json.dumps(dict(value), allow_nan=False))
    for timeframe in ("15m", "1h"):
        diagnostics = (
            comparable.get("diagnostics", {})
            .get("timeframes", {})
            .get(timeframe, {})
        )
        diagnostics.pop("inputCandleCount", None)
        diagnostics.pop("droppedByCutoffOrDuplicateCount", None)
    return comparable


def _close_boundary(candle: Candle | Sequence[Any] | Mapping[str, Any]) -> int:
    if isinstance(candle, Candle):
        return candle.close_boundary_ms
    if isinstance(candle, Mapping):
        value = candle.get("closeTimeMs", candle.get("close_time_ms"))
        if value is None:
            raise ValueError("Candle close time eksik.")
        return int(value) + 1
    return int(candle[6]) + 1


def _physical_truncate(candles: Iterable[Any], cutoff_ms: int) -> list[Any]:
    return [candle for candle in candles if _close_boundary(candle) <= cutoff_ms]


def _regime(candles_15m: Iterable[Any], cutoff_ms: int) -> dict[str, Any]:
    closed = normalize_candles(candles_15m, analysis_time_ms=cutoff_ms)
    if len(closed) < 17:
        return {"name": "UNKNOWN", "returnPct": None, "lookbackBars": 16}
    change = (closed[-1].close / closed[-17].close - 1.0) * 100.0
    name = "UP" if change >= 1.0 else "DOWN" if change <= -1.0 else "FLAT"
    return {"name": name, "returnPct": change, "lookbackBars": 16}


def audit_physical_truncation_no_lookahead(
    *,
    engine: MarketStructureEngine,
    candles_15m: Iterable[Any],
    candles_1h: Iterable[Any],
    cutoffs_ms: Sequence[int],
    minimum_snapshots: int = 15,
) -> dict[str, Any]:
    """Compare cutoff filtering against physically absent future candles."""
    full_15m, full_1h = list(candles_15m), list(candles_1h)
    cutoffs = [int(value) for value in cutoffs_ms]
    if len(cutoffs) < minimum_snapshots or len(cutoffs) != len(set(cutoffs)):
        raise ValueError("No-lookahead audit unique minimum snapshot sayısını karşılamıyor.")
    if cutoffs != sorted(cutoffs):
        raise ValueError("No-lookahead cutoff listesi ascending olmalıdır.")
    records = []
    for cutoff in cutoffs:
        from_full = engine.analyze(
            candles_15m=full_15m, candles_1h=full_1h,
            analysis_time_ms=cutoff,
        ).to_dict()
        truncated_15m = _physical_truncate(full_15m, cutoff)
        truncated_1h = _physical_truncate(full_1h, cutoff)
        from_truncated = engine.analyze(
            candles_15m=truncated_15m, candles_1h=truncated_1h,
            analysis_time_ms=cutoff,
        ).to_dict()
        full_hash = _canonical_hash(_replay_comparable_snapshot(from_full))
        truncated_hash = _canonical_hash(_replay_comparable_snapshot(from_truncated))
        records.append({
            "analysisTimeMs": cutoff,
            "fullDatasetCutoffHash": full_hash,
            "physicallyTruncatedHash": truncated_hash,
            "match": full_hash == truncated_hash,
            "closedBars": {"15m": len(truncated_15m), "1h": len(truncated_1h)},
            "regime": _regime(full_15m, cutoff),
        })
    regimes = sorted({item["regime"]["name"] for item in records})
    passed = all(item["match"] for item in records) and len(regimes) >= 2
    return {
        "validationVersion": REPLAY_VALIDATION_VERSION,
        "audit": "PHYSICAL_TRUNCATION_NO_LOOKAHEAD",
        "status": "PASS" if passed else "FAIL",
        "snapshotCount": len(records),
        "regimes": regimes,
        "mismatchCount": sum(not item["match"] for item in records),
        "excludedContainerDiagnostics": [
            "inputCandleCount", "droppedByCutoffOrDuplicateCount",
        ],
        "records": records,
    }


def audit_replay_determinism(
    *,
    engine: MarketStructureEngine,
    candles_15m: Iterable[Any],
    candles_1h: Iterable[Any],
    cutoffs_ms: Sequence[int],
    repetitions: int = 3,
) -> dict[str, Any]:
    if repetitions < 2:
        raise ValueError("Determinism audit en az iki repetition gerektirir.")
    full_15m, full_1h = list(candles_15m), list(candles_1h)
    records = []
    for cutoff in cutoffs_ms:
        hashes = [
            _canonical_hash(engine.analyze(
                candles_15m=full_15m, candles_1h=full_1h,
                analysis_time_ms=int(cutoff),
            ).to_dict())
            for _ in range(repetitions)
        ]
        records.append({
            "analysisTimeMs": int(cutoff), "hashes": hashes,
            "match": len(set(hashes)) == 1,
        })
    return {
        "validationVersion": REPLAY_VALIDATION_VERSION,
        "audit": "REPLAY_DETERMINISM",
        "status": "PASS" if records and all(item["match"] for item in records) else "FAIL",
        "repetitions": repetitions,
        "records": records,
    }


def _range_overlaps(left_low, left_high, right_low, right_high) -> bool:
    return max(float(left_low), float(right_low)) <= min(float(left_high), float(right_high))


def _zone_range(zone: Mapping[str, Any]) -> tuple[float, float]:
    low = zone.get("validatedLow") if zone.get("validatedLow") is not None else zone["low"]
    high = zone.get("validatedHigh") if zone.get("validatedHigh") is not None else zone["high"]
    return float(low), float(high)


def _case(category: str, timeframe: str, pool: Mapping[str, Any], event: Mapping[str, Any], **extra) -> dict[str, Any]:
    return {
        "caseId": f"KOMA:{category}:{event['eventId']}",
        "category": category,
        "time": event["availableAtMs"],
        "timeframe": timeframe,
        "poolId": pool["liquidityPoolId"],
        "poolRange": {"low": event["poolLow"], "high": event["poolHigh"]},
        "event": event["semanticType"],
        "eventId": event["eventId"],
        "sourceCandle": {
            "openTimeMs": event["sourceBarOpenTimeMs"],
            "closeTimeMs": event["sourceBarCloseTimeMs"],
        },
        "closeRelation": event["closeRelation"],
        **extra,
    }


def _event_rows(snapshot: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]:
    rows = []
    for timeframe in ("15m", "1h"):
        liquidity = snapshot["timeframes"][timeframe]["liquidity"]
        for pool in liquidity.get("pools", []):
            for event in pool.get("events", []):
                rows.append((timeframe, pool, event))
    return sorted(rows, key=lambda item: (
        item[2]["availableAtMs"], item[0], item[1]["liquidityPoolId"], item[2]["eventId"]
    ))


def build_manual_liquidity_replay_catalog(
    *,
    engine: MarketStructureEngine,
    candles_15m: Iterable[Any],
    candles_1h: Iterable[Any],
    analysis_time_ms: int,
) -> dict[str, Any]:
    """Select deterministic KOMA-style chart-review cases from native evidence."""
    raw_15m, raw_1h = list(candles_15m), list(candles_1h)
    normalized_15m = normalize_candles(raw_15m, analysis_time_ms=analysis_time_ms)
    snapshot = engine.analyze(
        candles_15m=raw_15m, candles_1h=raw_1h,
        analysis_time_ms=int(analysis_time_ms),
    ).to_dict()
    rows = _event_rows(snapshot)
    cases: dict[str, dict[str, Any]] = {}
    event_time_snapshots: dict[int, dict[str, Any]] = {}

    def snapshot_at(event_time_ms: int) -> dict[str, Any]:
        event_time_ms = int(event_time_ms)
        if event_time_ms not in event_time_snapshots:
            event_time_snapshots[event_time_ms] = engine.analyze(
                candles_15m=raw_15m, candles_1h=raw_1h,
                analysis_time_ms=event_time_ms,
            ).to_dict()
        return event_time_snapshots[event_time_ms]

    def overlapping_zones(timeframe: str, event: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        causal_snapshot = snapshot_at(event["availableAtMs"])
        zones = causal_snapshot["timeframes"][timeframe]["supportResistance"].get("zones", [])
        return sorted((
            zone for zone in zones
            if _range_overlaps(event["poolLow"], event["poolHigh"], *_zone_range(zone))
        ), key=lambda zone: zone["zoneId"])

    def zone_evidence(zone: Mapping[str, Any], event_time_ms: int) -> dict[str, Any]:
        low, high = _zone_range(zone)
        return {
            "zoneId": zone["zoneId"], "directionalState": zone.get("directionalState"),
            "activeRole": zone.get("activeRole"), "low": low, "high": high,
            "evidenceTimeMs": int(event_time_ms),
        }

    def choose(category, predicate, *, decorate=None):
        for timeframe, pool, event in rows:
            if predicate(timeframe, pool, event):
                extra = {} if decorate is None else decorate(timeframe, pool, event)
                if extra is None:
                    continue
                cases[category] = _case(category, timeframe, pool, event, **extra)
                return

    choose("BUY_SIDE_SWEEP_RECLAIM", lambda _tf, pool, event:
           pool.get("side") == "BUY_SIDE" and event.get("eventType") == "RECLAIM")
    choose("SELL_SIDE_SWEEP_RECLAIM", lambda _tf, pool, event:
           pool.get("side") == "SELL_SIDE" and event.get("eventType") == "RECLAIM")
    choose("LIQUIDITY_TAKEN", lambda _tf, _pool, event: event.get("eventType") == "TAKEN")
    choose("CONFIRMED_1H_ACCEPTANCE", lambda tf, _pool, event:
           tf == "1h" and event.get("eventType") == "TAKEN")
    choose("REPEATED_SWEEP", lambda _tf, pool, event:
           int(pool.get("sweepCount") or 0) >= 2 and event.get("eventType") == "RECLAIM",
           decorate=lambda _tf, pool, _event: {"sweepCount": pool["sweepCount"]})

    def intrahour(timeframe, _pool, event):
        resistance = next((
            zone for zone in overlapping_zones(timeframe, event)
            if zone.get("activeRole") == "RESISTANCE"
            or "RESISTANCE" in str(zone.get("directionalState") or "")
        ), None)
        if resistance is None:
            return None
        matches = [
            candle for candle in normalized_15m
            if event["sourceBarOpenTimeMs"] <= candle.open_time_ms
            and candle.close_boundary_ms <= event["sourceBarCloseTimeMs"]
            and candle.close > event["poolHigh"]
        ]
        if not matches:
            return None
        candle = matches[0]
        rejection = next((
            item for item in normalized_15m
            if item.open_time_ms > candle.open_time_ms
            and item.close_boundary_ms <= event["sourceBarCloseTimeMs"]
            and item.close < event["poolLow"]
        ), None)
        if rejection is None:
            return None
        return {"resistanceEvidence": zone_evidence(resistance, event["availableAtMs"]),
        "intrahourEvidence": {
            "openTimeMs": candle.open_time_ms,
            "closeTimeMs": candle.close_boundary_ms,
            "high": candle.high, "close": candle.close,
            "relation": "TEMPORARY_CLOSE_ABOVE_POOL",
        }, "rejectionEvidence": {
            "openTimeMs": rejection.open_time_ms,
            "closeTimeMs": rejection.close_boundary_ms,
            "low": rejection.low, "close": rejection.close,
            "relation": "SUBSEQUENT_CLOSE_BELOW_POOL",
        }}

    choose("FALSE_INTRAHOUR_SWEEP", lambda tf, pool, event:
           tf == "1h" and pool.get("side") == "BUY_SIDE"
           and event.get("eventType") == "RECLAIM"
           and event.get("closeRelation") == "BELOW_POOL", decorate=intrahour)

    for category, should_overlap in (
        ("POOL_SR_OVERLAP", True), ("POOL_WITHOUT_SR_OVERLAP", False),
    ):
        for timeframe, pool, event in rows:
            if event.get("eventType") not in {"SWEEP", "RECLAIM", "TAKEN"}:
                continue
            matched_zones = overlapping_zones(timeframe, event)
            matching = [zone["zoneId"] for zone in matched_zones]
            if bool(matching) == should_overlap:
                cases[category] = _case(
                    category, timeframe, pool, event,
                    overlapsSupportResistance=should_overlap,
                    overlappingZoneIds=matching,
                    supportResistanceEvidenceTimeMs=int(event["availableAtMs"]),
                    overlappingZones=[
                        zone_evidence(zone, event["availableAtMs"]) for zone in matched_zones
                    ],
                )
                break

    ordered = [cases[name] for name in REQUIRED_MANUAL_CASES if name in cases]
    missing = [name for name in REQUIRED_MANUAL_CASES if name not in cases]
    payload = {
        "validationVersion": REPLAY_VALIDATION_VERSION,
        "dataset": "KOMAUSDT_2026-07-27_2026-08-10",
        "analysisTimeMs": int(analysis_time_ms),
        "status": "PASS" if not missing else "INCOMPLETE",
        "requiredCategories": list(REQUIRED_MANUAL_CASES),
        "missingCategories": missing,
        "cases": ordered,
    }
    payload["catalogHash"] = _canonical_hash(payload)
    return payload


def validate_manual_catalog_against_golden(
    catalog: Mapping[str, Any], golden: Mapping[str, Any],
) -> dict[str, Any]:
    expected = golden.get("cases")
    actual = catalog.get("cases")
    if not isinstance(expected, list) or not isinstance(actual, list):
        raise TypeError("Manual replay catalog cases list olmalıdır.")
    expected_by_category = {item["category"]: item for item in expected}
    actual_by_category = {item["category"]: item for item in actual}
    matches = {
        category: actual_by_category.get(category) == expected_by_category.get(category)
        for category in REQUIRED_MANUAL_CASES
    }
    return {
        "validationVersion": REPLAY_VALIDATION_VERSION,
        "audit": "MANUAL_GOLDEN_REPLAY",
        "status": "PASS" if all(matches.values()) else "FAIL",
        "categoryMatches": matches,
        "expectedCatalogHash": golden.get("catalogHash"),
        "actualCatalogHash": catalog.get("catalogHash"),
    }


__all__ = [
    "REPLAY_VALIDATION_VERSION", "REQUIRED_MANUAL_CASES",
    "audit_physical_truncation_no_lookahead", "audit_replay_determinism",
    "build_manual_liquidity_replay_catalog", "validate_manual_catalog_against_golden",
]
