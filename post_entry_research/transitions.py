"""Causal categorical and MarketStructure transitions for Stage-5."""
from __future__ import annotations

from typing import Mapping


def _change(previous, current) -> dict[str, object]:
    return {"changed": previous != current, "from": previous, "to": current}


def _bool_change(previous, current) -> dict[str, object]:
    if previous is not None and type(previous) is not bool:
        raise TypeError("previous transition boolean bool/None olmalıdır.")
    if current is not None and type(current) is not bool:
        raise TypeError("current transition boolean bool/None olmalıdır.")
    return {"changed": previous != current, "from": previous, "to": current}


def _ids(items, key: str) -> set[str]:
    if not isinstance(items, list):
        return set()
    result = set()
    for item in items:
        if isinstance(item, str) and item:
            result.add(item)
            continue
        if isinstance(item, Mapping):
            value = item.get(key)
            if isinstance(value, str) and value:
                result.add(value)
    return result


def extract_raw_active_sets(raw_record: Mapping | None) -> dict[str, dict[str, set[str]]] | None:
    if not isinstance(raw_record, Mapping):
        return None
    data = raw_record.get("data")
    if not isinstance(data, Mapping):
        return None
    compact_sets = data.get("transitionSets")
    if isinstance(compact_sets, Mapping):
        output = {}
        for timeframe in ("15m", "1h"):
            item = compact_sets.get(timeframe)
            if not isinstance(item, Mapping):
                return None
            support_ids = set(item.get("directionalSupportIds") or [])
            resistance_ids = set(item.get("directionalResistanceIds") or [])
            active_support_ids = (
                set(item.get("activeSupportIds") or [])
                if "activeSupportIds" in item else set(support_ids)
            )
            active_resistance_ids = (
                set(item.get("activeResistanceIds") or [])
                if "activeResistanceIds" in item else set(resistance_ids)
            )
            bullish_ids = set(item.get("actionableBullishFvgIds") or [])
            bearish_ids = set(item.get("actionableBearishFvgIds") or [])
            output[timeframe] = {
                "directionalSupportIds": support_ids,
                "directionalResistanceIds": resistance_ids,
                "directionalZoneIds": support_ids | resistance_ids,
                "activeSupportIds": active_support_ids,
                "activeResistanceIds": active_resistance_ids,
                "relevantKeyLevelIds": set(item.get("relevantKeyLevelIds") or []),
                "actionableFvgIds": set(item.get("actionableFvgIds") or []),
                "actionableBullishFvgIds": bullish_ids,
                "actionableBearishFvgIds": bearish_ids,
                "liquidityVoidIds": set(item.get("liquidityVoidIds") or []),
                "dormantImbalanceIds": set(item.get("dormantImbalanceIds") or []),
                "activeZoneIds": active_support_ids | active_resistance_ids,
                "activeBullishFvgIds": bullish_ids,
                "activeBearishFvgIds": bearish_ids,
            }
        return output
    timeframes = data.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return None
    output = {}
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe)
        if not isinstance(tf, Mapping):
            return None
        sr = tf.get("supportResistance") if isinstance(tf.get("supportResistance"), Mapping) else {}
        sr_semantic = sr.get("semantic") if isinstance(sr.get("semantic"), Mapping) else {}
        imbalance = tf.get("imbalance") if isinstance(tf.get("imbalance"), Mapping) else {}
        fvg = tf.get("fvg") if isinstance(tf.get("fvg"), Mapping) else {}
        support_source = sr_semantic.get("directionalSupports", sr.get("directionalSupports"))
        resistance_source = sr_semantic.get("directionalResistances", sr.get("directionalResistances"))
        semantic_available = support_source is not None or resistance_source is not None
        support_ids = _ids(
            support_source if semantic_available else sr.get("supports"), "zoneId"
        )
        resistance_ids = _ids(
            resistance_source if semantic_available else sr.get("resistances"), "zoneId"
        )
        active_support_ids = _ids(
            sr_semantic.get("activeSupports", sr.get("activeSupports", sr.get("supports"))),
            "zoneId",
        )
        active_resistance_ids = _ids(
            sr_semantic.get(
                "activeResistances", sr.get("activeResistances", sr.get("resistances"))
            ),
            "zoneId",
        )
        actionable_source = imbalance.get("actionableFvgs")
        actionable_ids = _ids(actionable_source, "imbalanceId")
        liquidity_void_ids = _ids(imbalance.get("liquidityVoids"), "imbalanceId")
        dormant_ids = _ids(imbalance.get("dormantImbalances"), "imbalanceId")
        entity_by_id = {
            item.get("imbalanceId"): item for item in imbalance.get("all", [])
            if isinstance(item, Mapping) and isinstance(item.get("imbalanceId"), str)
        }
        if actionable_source is None:
            legacy_bullish = _ids(fvg.get("bullishActive"), "fvgId")
            legacy_bearish = _ids(fvg.get("bearishActive"), "fvgId")
            actionable_ids = legacy_bullish | legacy_bearish
        else:
            legacy_bullish = {
                identifier for identifier in actionable_ids
                if entity_by_id.get(identifier, {}).get("direction") == "BULLISH"
            }
            legacy_bearish = {
                identifier for identifier in actionable_ids
                if entity_by_id.get(identifier, {}).get("direction") == "BEARISH"
            }
        output[timeframe] = {
            "directionalSupportIds": support_ids,
            "directionalResistanceIds": resistance_ids,
            "directionalZoneIds": support_ids | resistance_ids,
            "activeSupportIds": active_support_ids,
            "activeResistanceIds": active_resistance_ids,
            "relevantKeyLevelIds": _ids(
                sr_semantic.get("relevantKeyLevels", sr.get("relevantKeyLevels")),
                "zoneId",
            ),
            "actionableFvgIds": actionable_ids,
            "actionableBullishFvgIds": legacy_bullish,
            "actionableBearishFvgIds": legacy_bearish,
            "liquidityVoidIds": liquidity_void_ids,
            "dormantImbalanceIds": dormant_ids,
            "activeZoneIds": active_support_ids | active_resistance_ids,
            "activeBullishFvgIds": legacy_bullish,
            "activeBearishFvgIds": legacy_bearish,
        }
    return output


def _set_diff(previous: set[str], current: set[str]) -> dict[str, list[str]]:
    return {
        "added": sorted(current - previous),
        "removed": sorted(previous - current),
        "persisted": sorted(previous & current),
    }


def _raw_has_v134_semantics(raw_record: Mapping | None) -> bool:
    if not isinstance(raw_record, Mapping):
        return False
    data = raw_record.get("data") or {}
    if isinstance(data.get("transitionSets"), Mapping):
        return True
    timeframes = data.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return False
    return all(
        isinstance(timeframes.get(timeframe), Mapping)
        and isinstance(timeframes[timeframe].get("imbalance"), Mapping)
        for timeframe in ("15m", "1h")
    )


def _raw_has_explicit_active_sets(raw_record: Mapping | None) -> bool:
    if not isinstance(raw_record, Mapping):
        return False
    data = raw_record.get("data")
    if not isinstance(data, Mapping):
        return False
    compact_sets = data.get("transitionSets")
    if isinstance(compact_sets, Mapping):
        return all(
            isinstance(compact_sets.get(timeframe), Mapping)
            and "activeSupportIds" in compact_sets[timeframe]
            and "activeResistanceIds" in compact_sets[timeframe]
            for timeframe in ("15m", "1h")
        )
    timeframes = data.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return False
    return all(
        isinstance(timeframes.get(timeframe), Mapping)
        and isinstance(timeframes[timeframe].get("supportResistance"), Mapping)
        and (
            "activeSupports" in timeframes[timeframe]["supportResistance"]
            or isinstance(
                timeframes[timeframe]["supportResistance"].get("semantic"), Mapping
            )
            and "activeSupports"
            in timeframes[timeframe]["supportResistance"]["semantic"]
        )
        and (
            "activeResistances" in timeframes[timeframe]["supportResistance"]
            or isinstance(
                timeframes[timeframe]["supportResistance"].get("semantic"), Mapping
            )
            and "activeResistances"
            in timeframes[timeframe]["supportResistance"]["semantic"]
        )
        for timeframe in ("15m", "1h")
    )


def _timeframe_transition(previous_row: Mapping, current_row: Mapping, timeframe: str) -> dict[str, object]:
    previous_market_structure = previous_row["marketStructureSummary"]
    current_market_structure = current_row["marketStructureSummary"]
    uses_semantic = (
        isinstance(previous_market_structure.get("semantic"), Mapping)
        and isinstance(current_market_structure.get("semantic"), Mapping)
    )
    prev_summary = (
        previous_market_structure["semantic"][timeframe]
        if uses_semantic else previous_market_structure[timeframe]
    )
    curr_summary = (
        current_market_structure["semantic"][timeframe]
        if uses_semantic else current_market_structure[timeframe]
    )
    if not uses_semantic:
        prev_quality = previous_row.get("qualityByFamily", {}).get(f"marketStructure{timeframe}")
        curr_quality = current_row.get("qualityByFamily", {}).get(f"marketStructure{timeframe}")
        return {
            "quality": _change(prev_quality, curr_quality),
            "nearestSupportState": _change(prev_summary.get("nearestSupportState"), curr_summary.get("nearestSupportState")),
            "nearestResistanceState": _change(prev_summary.get("nearestResistanceState"), curr_summary.get("nearestResistanceState")),
            "insideSupport": _bool_change(prev_summary.get("insideSupport"), curr_summary.get("insideSupport")),
            "insideResistance": _bool_change(prev_summary.get("insideResistance"), curr_summary.get("insideResistance")),
            "insideBullishFvg": _bool_change(prev_summary.get("insideBullishFvg"), curr_summary.get("insideBullishFvg")),
            "insideBearishFvg": _bool_change(prev_summary.get("insideBearishFvg"), curr_summary.get("insideBearishFvg")),
        }
    prev_directional_support = prev_summary.get("nearestDirectionalSupport") or {}
    curr_directional_support = curr_summary.get("nearestDirectionalSupport") or {}
    prev_directional_resistance = prev_summary.get("nearestDirectionalResistance") or {}
    curr_directional_resistance = curr_summary.get("nearestDirectionalResistance") or {}
    active_semantic = all(
        field in summary
        for summary in (prev_summary, curr_summary)
        for field in ("nearestActiveSupport", "nearestActiveResistance")
    )
    prev_support = (
        prev_summary.get("nearestActiveSupport") or {}
        if active_semantic else prev_directional_support
    )
    curr_support = (
        curr_summary.get("nearestActiveSupport") or {}
        if active_semantic else curr_directional_support
    )
    prev_resistance = (
        prev_summary.get("nearestActiveResistance") or {}
        if active_semantic else prev_directional_resistance
    )
    curr_resistance = (
        curr_summary.get("nearestActiveResistance") or {}
        if active_semantic else curr_directional_resistance
    )
    prev_imbalance = prev_summary.get("imbalance") or {}
    curr_imbalance = curr_summary.get("imbalance") or {}
    prev_quality = previous_row.get("qualityByFamily", {}).get(f"marketStructure{timeframe}")
    curr_quality = current_row.get("qualityByFamily", {}).get(f"marketStructure{timeframe}")
    output = {
        "quality": _change(prev_quality, curr_quality),
        "nearestSupportState": _change(
            prev_support.get("state" if active_semantic else "directionalState"),
            curr_support.get("state" if active_semantic else "directionalState"),
        ),
        "nearestResistanceState": _change(
            prev_resistance.get("state" if active_semantic else "directionalState"),
            curr_resistance.get("state" if active_semantic else "directionalState"),
        ),
        "insideSupport": _bool_change(
            prev_summary.get("insideActiveSupport" if active_semantic else "insideDirectionalSupport"),
            curr_summary.get("insideActiveSupport" if active_semantic else "insideDirectionalSupport"),
        ),
        "insideResistance": _bool_change(
            prev_summary.get("insideActiveResistance" if active_semantic else "insideDirectionalResistance"),
            curr_summary.get("insideActiveResistance" if active_semantic else "insideDirectionalResistance"),
        ),
        "insideBullishFvg": _bool_change(prev_imbalance.get("insideBullishActionableFvg"), curr_imbalance.get("insideBullishActionableFvg")),
        "insideBearishFvg": _bool_change(prev_imbalance.get("insideBearishActionableFvg"), curr_imbalance.get("insideBearishActionableFvg")),
        "relevantKeyLevelCount": _change(prev_summary.get("relevantKeyLevelCount"), curr_summary.get("relevantKeyLevelCount")),
        "liquidityVoidCount": _change(prev_imbalance.get("liquidityVoidCount"), curr_imbalance.get("liquidityVoidCount")),
        "dormantImbalanceCount": _change(prev_imbalance.get("dormantImbalanceCount"), curr_imbalance.get("dormantImbalanceCount")),
    }
    if active_semantic:
        output.update({
            "nearestDirectionalSupportState": _change(
                prev_directional_support.get("directionalState"),
                curr_directional_support.get("directionalState"),
            ),
            "nearestDirectionalResistanceState": _change(
                prev_directional_resistance.get("directionalState"),
                curr_directional_resistance.get("directionalState"),
            ),
            "insideDirectionalSupport": _bool_change(
                prev_summary.get("insideDirectionalSupport"),
                curr_summary.get("insideDirectionalSupport"),
            ),
            "insideDirectionalResistance": _bool_change(
                prev_summary.get("insideDirectionalResistance"),
                curr_summary.get("insideDirectionalResistance"),
            ),
        })
    prev_liquidity = prev_summary.get("liquidity")
    curr_liquidity = curr_summary.get("liquidity")
    if not isinstance(prev_liquidity, Mapping) or not isinstance(curr_liquidity, Mapping):
        return output

    def new_event(field: str) -> bool:
        previous = prev_liquidity.get(field)
        current = curr_liquidity.get(field)
        if not isinstance(current, Mapping) or not current.get("eventId"):
            return False
        previous_id = previous.get("eventId") if isinstance(previous, Mapping) else None
        return current.get("eventId") != previous_id

    def approached(side: str) -> bool:
        field = f"{side}SideLiquidityDistanceAtr"
        previous = prev_liquidity.get(field)
        current = curr_liquidity.get(field)
        if (
            isinstance(previous, bool) or isinstance(current, bool)
            or not isinstance(previous, (int, float))
            or not isinstance(current, (int, float))
        ):
            return False
        return float(current) < float(previous) and float(current) <= 1.0

    event_flags = {
        "liquidityPoolApproached": approached("buy") or approached("sell"),
        "buySideSweep": new_event("latestBuySideSweep"),
        "buySideReclaim": new_event("latestBuySideSweepReclaim"),
        "sellSideSweep": new_event("latestSellSideSweep"),
        "sellSideReclaim": new_event("latestSellSideSweepReclaim"),
        "buySideTaken": new_event("latestBuySideTaken"),
        "sellSideTaken": new_event("latestSellSideTaken"),
    }
    names = {
        "liquidityPoolApproached": "LIQUIDITY_POOL_APPROACHED",
        "buySideSweep": "BUY_SIDE_SWEEP",
        "buySideReclaim": "BUY_SIDE_RECLAIM",
        "sellSideSweep": "SELL_SIDE_SWEEP",
        "sellSideReclaim": "SELL_SIDE_RECLAIM",
        "buySideTaken": "BUY_SIDE_TAKEN",
        "sellSideTaken": "SELL_SIDE_TAKEN",
    }
    output.update(event_flags)
    output["liquidityEvents"] = [
        names[field] for field in names if event_flags[field]
    ]
    return output


def build_transitions(
    current_row: Mapping,
    previous_scheduled_row: Mapping | None,
    *,
    raw_by_ref: Mapping[str, Mapping],
) -> dict[str, object]:
    if previous_scheduled_row is None:
        return {
            "available": False,
            "missingReason": "NO_PREVIOUS_SCHEDULED_SNAPSHOT",
            "previousPathSnapshotId": None,
            "trend": None,
            "setupType": None,
            "opportunityType": None,
            "scannerEligibility": None,
            "marketStructure": None,
            "rawSetDiff": {"available": False, "missingReason": "NO_PREVIOUS_SCHEDULED_SNAPSHOT", "15m": None, "1h": None},
        }

    prev_features = previous_scheduled_row["features"]
    curr_features = current_row["features"]
    prev_elig = previous_scheduled_row["scannerEligibilityAtTime"]
    curr_elig = current_row["scannerEligibilityAtTime"]
    prev_common = prev_elig["passesCommonFilters"]
    curr_common = curr_elig["passesCommonFilters"]
    scanner = {
        "priceGateChanged": prev_elig["passesPriceGate"] != curr_elig["passesPriceGate"],
        "atrPctGateChanged": (
            prev_elig.get("passesAtrPctGate", True)
            != curr_elig.get("passesAtrPctGate", True)
        ),
        "rvolGateChanged": prev_elig["passesRvolGate"] != curr_elig["passesRvolGate"],
        "normalizedGateChanged": prev_elig["passesNormalizedMoveGate"] != curr_elig["passesNormalizedMoveGate"],
        "oiUsableChanged": prev_elig["oiWindowUsable"] != curr_elig["oiWindowUsable"],
        "commonEligibilityChanged": prev_common != curr_common,
        "wasEligiblePrevious": prev_common,
        "isEligibleCurrent": curr_common,
        "lostThisBar": prev_common is True and curr_common is False,
        "regainedThisBar": prev_common is False and curr_common is True,
    }

    prev_raw = raw_by_ref.get(previous_scheduled_row.get("marketStructureRef")) if previous_scheduled_row.get("marketStructureRef") else None
    curr_raw = raw_by_ref.get(current_row.get("marketStructureRef")) if current_row.get("marketStructureRef") else None
    prev_sets = extract_raw_active_sets(prev_raw)
    curr_sets = extract_raw_active_sets(curr_raw)
    raw_diff = {"available": False, "missingReason": None, "15m": None, "1h": None}
    if prev_sets is None or curr_sets is None:
        raw_diff["missingReason"] = "RAW_MARKET_STRUCTURE_UNAVAILABLE"
    else:
        raw_diff["available"] = True
        semantic_raw = _raw_has_v134_semantics(prev_raw) and _raw_has_v134_semantics(curr_raw)
        comparable_active_sets = (
            _raw_has_explicit_active_sets(prev_raw)
            and _raw_has_explicit_active_sets(curr_raw)
        )
        for timeframe in ("15m", "1h"):
            zone_set_field = "activeZoneIds" if comparable_active_sets else "directionalZoneIds"
            timeframe_diff = {
                "zones": _set_diff(
                    prev_sets[timeframe][zone_set_field],
                    curr_sets[timeframe][zone_set_field],
                ),
                "bullishFvg": _set_diff(prev_sets[timeframe]["activeBullishFvgIds"], curr_sets[timeframe]["activeBullishFvgIds"]),
                "bearishFvg": _set_diff(prev_sets[timeframe]["activeBearishFvgIds"], curr_sets[timeframe]["activeBearishFvgIds"]),
            }
            if semantic_raw:
                timeframe_diff.update({
                "directionalSupports": _set_diff(prev_sets[timeframe]["directionalSupportIds"], curr_sets[timeframe]["directionalSupportIds"]),
                "directionalResistances": _set_diff(prev_sets[timeframe]["directionalResistanceIds"], curr_sets[timeframe]["directionalResistanceIds"]),
                "relevantKeyLevels": _set_diff(prev_sets[timeframe]["relevantKeyLevelIds"], curr_sets[timeframe]["relevantKeyLevelIds"]),
                "actionableFvgs": _set_diff(prev_sets[timeframe]["actionableFvgIds"], curr_sets[timeframe]["actionableFvgIds"]),
                "liquidityVoids": _set_diff(prev_sets[timeframe]["liquidityVoidIds"], curr_sets[timeframe]["liquidityVoidIds"]),
                "dormantImbalances": _set_diff(prev_sets[timeframe]["dormantImbalanceIds"], curr_sets[timeframe]["dormantImbalanceIds"]),
                })
            raw_diff[timeframe] = timeframe_diff

    return {
        "available": True,
        "missingReason": None,
        "previousPathSnapshotId": previous_scheduled_row["pathSnapshotId"],
        "trend": _change(prev_features.get("trend1h"), curr_features.get("trend1h")),
        "setupType": _change(prev_features.get("setupType"), curr_features.get("setupType")),
        "opportunityType": _change(prev_features.get("opportunityType"), curr_features.get("opportunityType")),
        "scannerEligibility": scanner,
        "marketStructure": {
            "15m": _timeframe_transition(previous_scheduled_row, current_row, "15m"),
            "1h": _timeframe_transition(previous_scheduled_row, current_row, "1h"),
        },
        "rawSetDiff": raw_diff,
    }
