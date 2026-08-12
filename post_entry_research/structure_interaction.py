"""Causal entry-barrier interaction tracking for post-entry research.

The MarketStructure engine answers *where* structural levels are.  This module
answers a different question without changing engine mathematics: what did
price do to the exact resistance that existed when a LONG lifecycle entered?

The entry barrier is frozen by ``zoneId`` and entry-time geometry.  It is never
reselected just because another zone later becomes nearer.  Every state is
computed from information available at the current snapshot only.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from math import isfinite
from typing import Mapping

STRUCTURE_INTERACTION_VERSION = "1.1-research"
LEGACY_STRUCTURE_INTERACTION_VERSION = "1.0-research"
STRUCTURE_INTERACTION_MODEL = "FROZEN_ENTRY_BARRIER_CLOSE_INTERACTION_V1"

INTERACTION_STATES = frozenset({
    "UNAVAILABLE",
    "NO_BARRIER",
    "BELOW_BARRIER",
    "TESTING",
    "CROSSED_UNCONFIRMED",
    "ACCEPTED_ABOVE",
    "REJECTED_BELOW",
    "FAILED_BREAK",
})
ENTRY_CONTEXTS = frozenset({
    "UNAVAILABLE",
    "NO_RESISTANCE",
    "NEAREST_RESISTANCE",
    "INSIDE_RESISTANCE",
    "CROSSED_UNCONFIRMED_RESISTANCE",
})
PRICE_RELATIONS = frozenset({"BELOW", "INSIDE", "ABOVE", None})
_CHECKPOINT_MINUTES = (15, 30, 60)


@dataclass(slots=True)
class _BarrierState:
    timeframe: str
    available: bool
    missing_reason: str | None
    zone_id: str | None
    entry_context: str
    low: float | None
    high: float | None
    validated_low: float | None
    validated_high: float | None
    structural_importance: str | None
    structural_relevance: str | None
    directional_state_at_entry: str | None
    entry_distance_pct: float | None
    entry_distance_atr: float | None
    entry_price_relation: str | None
    state: str
    current_price_relation: str | None
    entry_time_ms: int = 0
    ever_tested: bool = False
    ever_accepted_above: bool = False
    ever_rejected_below: bool = False
    ever_failed_break: bool = False
    first_tested_at_ms: int | None = None
    first_accepted_above_at_ms: int | None = None
    first_rejected_below_at_ms: int | None = None
    first_failed_break_at_ms: int | None = None
    last_state_change_at_ms: int | None = None
    first_crossed_unconfirmed_at_ms: int | None = None
    accepted_checkpoints: dict[int, bool] | None = None
    rejected_checkpoints: dict[int, bool] | None = None
    acceptance_failed: bool = False
    rejection_recovered: bool = False


def _semantic_timeframe(row: Mapping, timeframe: str) -> Mapping | None:
    summary = row.get("marketStructureSummary")
    if not isinstance(summary, Mapping) or summary.get("status") not in {"AVAILABLE", "PARTIAL"}:
        return None
    semantic = summary.get("semantic")
    if not isinstance(semantic, Mapping):
        return None
    value = semantic.get(timeframe)
    return value if isinstance(value, Mapping) else None


def _finite_or_none(value) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) else None


def _zone_relation(price: float | None, low: float | None, high: float | None) -> str | None:
    if price is None or low is None or high is None:
        return None
    if price < low:
        return "BELOW"
    if price > high:
        return "ABOVE"
    return "INSIDE"


def _crossed_resistance_candidate(summary: Mapping) -> Mapping | None:
    items = summary.get("crossedUnconfirmedResistances")
    if not isinstance(items, list):
        return None
    candidates = [item for item in items if isinstance(item, Mapping) and item.get("zoneId")]
    if not candidates:
        return None

    def key(item: Mapping):
        distance = _finite_or_none(item.get("distanceAtr"))
        high = _finite_or_none(item.get("high"))
        return (
            float("inf") if distance is None else distance,
            -(high if high is not None else float("-inf")),
            str(item.get("zoneId")),
        )

    return min(candidates, key=key)


def _entry_barrier(summary: Mapping) -> tuple[Mapping | None, str]:
    nearest = summary.get("nearestDirectionalResistance")
    nearest = nearest if isinstance(nearest, Mapping) else None
    if nearest is not None and summary.get("insideDirectionalResistance") is True:
        return nearest, "INSIDE_RESISTANCE"
    crossed = _crossed_resistance_candidate(summary)
    if crossed is not None:
        return crossed, "CROSSED_UNCONFIRMED_RESISTANCE"
    if nearest is not None:
        return nearest, "NEAREST_RESISTANCE"
    return None, "NO_RESISTANCE"


def _initial_state(entry_context: str, relation: str | None) -> str:
    if entry_context == "NO_RESISTANCE":
        return "NO_BARRIER"
    if relation is None:
        return "UNAVAILABLE"
    if entry_context == "CROSSED_UNCONFIRMED_RESISTANCE" and relation == "ABOVE":
        return "CROSSED_UNCONFIRMED"
    if relation == "INSIDE":
        return "TESTING"
    if relation == "ABOVE":
        return "ACCEPTED_ABOVE"
    return "BELOW_BARRIER"


def _raw_sets(row: Mapping, raw_by_ref: Mapping[str, Mapping], timeframe: str) -> Mapping | None:
    ref = row.get("marketStructureRef")
    if not isinstance(ref, str):
        return None
    raw = raw_by_ref.get(ref)
    if not isinstance(raw, Mapping):
        return None
    data = raw.get("data")
    if not isinstance(data, Mapping):
        return None
    sets = data.get("transitionSets")
    if not isinstance(sets, Mapping):
        return None
    value = sets.get(timeframe)
    return value if isinstance(value, Mapping) else None


def _zone_membership(
    row: Mapping,
    raw_by_ref: Mapping[str, Mapping],
    timeframe: str,
    zone_id: str | None,
) -> tuple[str | None, bool | None, bool | None]:
    if zone_id is None:
        return None, None, None
    sets = _raw_sets(row, raw_by_ref, timeframe)
    if sets is None:
        return None, None, None
    supports = set(sets.get("directionalSupportIds") or [])
    resistances = set(sets.get("directionalResistanceIds") or [])
    relevant = set(sets.get("relevantKeyLevelIds") or [])
    crossed = set(sets.get("crossedUnconfirmedResistanceIds") or [])
    if zone_id in resistances:
        role = "RESISTANCE"
    elif zone_id in supports:
        role = "SUPPORT"
    else:
        role = "NONE"
    return role, zone_id in relevant, zone_id in crossed


def initialize_unavailable_structure_interaction(
    row: Mapping,
    *,
    raw_by_ref: Mapping[str, Mapping],
    reason: str,
) -> tuple[dict[str, _BarrierState], dict[str, object]]:
    analysis_time = row.get("analysisTimeMs")
    states = {
        timeframe: _BarrierState(
            timeframe, False, reason, None, "UNAVAILABLE", None, None, None, None,
            None, None, None, None, None, None, "UNAVAILABLE", None,
            entry_time_ms=row.get("entryTimeMs", analysis_time),
            last_state_change_at_ms=analysis_time,
        )
        for timeframe in ("15m", "1h")
    }
    return states, snapshot_structure_interaction(states, row, raw_by_ref=raw_by_ref)


def initialize_structure_interaction(
    entry_row: Mapping,
    *,
    raw_by_ref: Mapping[str, Mapping],
) -> tuple[dict[str, _BarrierState], dict[str, object]]:
    """Freeze one upside barrier per timeframe from the entry snapshot."""

    if entry_row.get("sourceDirection") != "LONG":
        raise ValueError("StructureInteraction V1 yalnız MAIN LONG lifecycle destekler.")
    analysis_time = entry_row.get("analysisTimeMs")
    price = _finite_or_none((entry_row.get("features") or {}).get("analysisPrice"))
    states: dict[str, _BarrierState] = {}
    for timeframe in ("15m", "1h"):
        summary = _semantic_timeframe(entry_row, timeframe)
        if summary is None:
            states[timeframe] = _BarrierState(
                timeframe, False, "MARKET_STRUCTURE_SEMANTIC_UNAVAILABLE", None,
                "UNAVAILABLE", None, None, None, None, None, None, None,
                None, None, None, "UNAVAILABLE", None,
                entry_time_ms=entry_row.get("entryTimeMs", analysis_time),
            )
            continue
        # Semantic summary 2.0 persisted only crossed-unconfirmed counts, not
        # the zone identities.  A frozen-entry barrier cannot be reconstructed
        # honestly from a count alone, so make the new interaction feature
        # explicitly unavailable instead of laundering that case into
        # NO_RESISTANCE. New 2.1 summaries persist the zone list.
        if (
            int(summary.get("crossedUnconfirmedResistanceCount") or 0) > 0
            and "crossedUnconfirmedResistances" not in summary
        ):
            states[timeframe] = _BarrierState(
                timeframe, False, "CROSSED_RESISTANCE_IDENTITIES_UNAVAILABLE", None,
                "UNAVAILABLE", None, None, None, None, None, None, None,
                None, None, None, "UNAVAILABLE", None,
                entry_time_ms=entry_row.get("entryTimeMs", analysis_time),
                last_state_change_at_ms=analysis_time,
            )
            continue
        barrier, context = _entry_barrier(summary)
        if barrier is None:
            states[timeframe] = _BarrierState(
                timeframe, True, None, None, context, None, None, None, None,
                None, None, None, None, None, None, "NO_BARRIER", None,
                entry_time_ms=entry_row.get("entryTimeMs", analysis_time),
                last_state_change_at_ms=analysis_time,
            )
            continue
        low = _finite_or_none(barrier.get("low"))
        high = _finite_or_none(barrier.get("high"))
        relation = _zone_relation(price, low, high)
        state = _initial_state(context, relation)
        tested = state in {"TESTING", "CROSSED_UNCONFIRMED", "ACCEPTED_ABOVE"}
        accepted = state == "ACCEPTED_ABOVE"
        states[timeframe] = _BarrierState(
            timeframe=timeframe,
            available=relation is not None,
            missing_reason=None if relation is not None else "ENTRY_BARRIER_GEOMETRY_UNAVAILABLE",
            zone_id=str(barrier.get("zoneId")),
            entry_context=context,
            low=low,
            high=high,
            validated_low=_finite_or_none(barrier.get("validatedLow")),
            validated_high=_finite_or_none(barrier.get("validatedHigh")),
            structural_importance=barrier.get("structuralImportance"),
            structural_relevance=barrier.get("structuralRelevance"),
            directional_state_at_entry=barrier.get("directionalState"),
            entry_distance_pct=_finite_or_none(barrier.get("distancePct")),
            entry_distance_atr=_finite_or_none(barrier.get("distanceAtr")),
            entry_price_relation=relation,
            state=state,
            current_price_relation=relation,
            entry_time_ms=entry_row.get("entryTimeMs", analysis_time),
            ever_tested=tested,
            ever_accepted_above=accepted,
            first_tested_at_ms=analysis_time if tested else None,
            first_accepted_above_at_ms=analysis_time if accepted else None,
            first_crossed_unconfirmed_at_ms=(
                analysis_time if state == "CROSSED_UNCONFIRMED" else None
            ),
            accepted_checkpoints={},
            rejected_checkpoints={},
            last_state_change_at_ms=analysis_time,
        )
    return states, snapshot_structure_interaction(states, entry_row, raw_by_ref=raw_by_ref)


def advance_structure_interaction(
    states: dict[str, _BarrierState],
    row: Mapping,
    *,
    raw_by_ref: Mapping[str, Mapping],
) -> dict[str, object]:
    """Advance frozen entry barriers using only the current closed-snapshot price."""

    analysis_time = row.get("analysisTimeMs")
    price = _finite_or_none((row.get("features") or {}).get("analysisPrice"))
    for timeframe, state in states.items():
        if not state.available or state.zone_id is None:
            continue
        relation = _zone_relation(price, state.low, state.high)
        if relation is None:
            continue
        previous_state = state.state
        if relation == "INSIDE":
            new_state = "TESTING"
            if not state.ever_tested:
                state.first_tested_at_ms = analysis_time
            state.ever_tested = True
        elif relation == "ABOVE":
            new_state = "ACCEPTED_ABOVE"
            if not state.ever_tested:
                state.first_tested_at_ms = analysis_time
            state.ever_tested = True
            if not state.ever_accepted_above:
                state.first_accepted_above_at_ms = analysis_time
            state.ever_accepted_above = True
        else:  # BELOW
            if state.ever_accepted_above or previous_state in {"CROSSED_UNCONFIRMED", "ACCEPTED_ABOVE", "FAILED_BREAK"}:
                new_state = "FAILED_BREAK"
                if not state.ever_failed_break:
                    state.first_failed_break_at_ms = analysis_time
                state.ever_failed_break = True
            elif state.ever_tested or previous_state in {"TESTING", "REJECTED_BELOW"}:
                new_state = "REJECTED_BELOW"
                if not state.ever_rejected_below:
                    state.first_rejected_below_at_ms = analysis_time
                state.ever_rejected_below = True
            else:
                new_state = "BELOW_BARRIER"
        state.current_price_relation = relation
        if state.ever_rejected_below and new_state == "ACCEPTED_ABOVE":
            state.rejection_recovered = True
        if state.ever_accepted_above and new_state == "FAILED_BREAK":
            state.acceptance_failed = True
        if new_state != previous_state:
            state.state = new_state
            state.last_state_change_at_ms = analysis_time
        elapsed_minutes = (analysis_time - state.entry_time_ms) // 60_000
        if elapsed_minutes in _CHECKPOINT_MINUTES:
            if state.accepted_checkpoints is None:
                state.accepted_checkpoints = {}
            if state.rejected_checkpoints is None:
                state.rejected_checkpoints = {}
            state.accepted_checkpoints[elapsed_minutes] = new_state == "ACCEPTED_ABOVE"
            state.rejected_checkpoints[elapsed_minutes] = new_state == "REJECTED_BELOW"
    return snapshot_structure_interaction(states, row, raw_by_ref=raw_by_ref)


def _state_payload(
    state: _BarrierState,
    row: Mapping,
    *,
    raw_by_ref: Mapping[str, Mapping],
) -> dict[str, object]:
    role, relevant, crossed = _zone_membership(
        row, raw_by_ref, state.timeframe, state.zone_id
    )
    accepted = state.accepted_checkpoints or {}
    rejected = state.rejected_checkpoints or {}

    def persistent(checkpoints: Mapping[int, bool], through: int) -> bool | None:
        required = tuple(item for item in _CHECKPOINT_MINUTES if item <= through)
        if any(item not in checkpoints for item in required):
            return None
        return all(checkpoints[item] for item in required)

    persistent_acceptance_30 = persistent(accepted, 30)
    persistent_acceptance_60 = persistent(accepted, 60)
    persistent_rejection_30 = persistent(rejected, 30)
    persistent_rejection_60 = persistent(rejected, 60)
    if not state.available:
        trajectory = None
    elif state.state == "NO_BARRIER":
        trajectory = "NO_BARRIER"
    elif state.acceptance_failed:
        trajectory = "ACCEPTED_THEN_FAILED"
    elif state.rejection_recovered:
        trajectory = "REJECTED_THEN_RECOVERED"
    elif persistent_acceptance_30 is True or persistent_acceptance_60 is True:
        trajectory = "ACCEPTED_PERSISTENT"
    elif persistent_rejection_30 is True or persistent_rejection_60 is True:
        trajectory = "REJECTED_PERSISTENT"
    elif state.state == "FAILED_BREAK":
        trajectory = "FAILED_BREAK"
    else:
        trajectory = "UNRESOLVED_TESTING"

    def elapsed(timestamp: int | None) -> int | None:
        return None if timestamp is None else (timestamp - state.entry_time_ms) // 60_000

    return {
        "available": state.available,
        "missingReason": state.missing_reason,
        "zoneId": state.zone_id,
        "entryBarrierZoneId": state.zone_id,
        "entryBarrierRole": None if state.zone_id is None else "RESISTANCE",
        "entryContext": state.entry_context,
        "entryLow": state.low,
        "entryHigh": state.high,
        "entryValidatedLow": state.validated_low,
        "entryValidatedHigh": state.validated_high,
        "entryStructuralImportance": state.structural_importance,
        "entryStructuralRelevance": state.structural_relevance,
        "entryDirectionalState": state.directional_state_at_entry,
        "entryDistancePct": state.entry_distance_pct,
        "entryDistanceAtr": state.entry_distance_atr,
        "entryBarrierLow": state.low,
        "entryBarrierHigh": state.high,
        "entryBarrierValidatedLow": state.validated_low,
        "entryBarrierValidatedHigh": state.validated_high,
        "entryBarrierStructuralImportance": state.structural_importance,
        "entryBarrierStructuralRelevance": state.structural_relevance,
        "entryBarrierDirectionalState": state.directional_state_at_entry,
        "entryBarrierDistancePct": state.entry_distance_pct,
        "entryBarrierDistanceAtr": state.entry_distance_atr,
        "entryPriceRelation": state.entry_price_relation,
        "currentPriceRelation": state.current_price_relation,
        "state": state.state,
        "interactionState": state.state,
        "currentZoneRole": role,
        "currentZoneRelevant": relevant,
        "currentCrossedUnconfirmed": crossed,
        "everTested": state.ever_tested,
        "everAcceptedAbove": state.ever_accepted_above,
        "everRejectedBelow": state.ever_rejected_below,
        "everFailedBreak": state.ever_failed_break,
        "firstTestedAtMs": state.first_tested_at_ms,
        "firstCrossedUnconfirmedAtMs": state.first_crossed_unconfirmed_at_ms,
        "firstAcceptedAboveAtMs": state.first_accepted_above_at_ms,
        "firstRejectedBelowAtMs": state.first_rejected_below_at_ms,
        "firstFailedBreakAtMs": state.first_failed_break_at_ms,
        "lastStateChangeAtMs": state.last_state_change_at_ms,
        "timeToTestMinutes": elapsed(state.first_tested_at_ms),
        "timeToAcceptanceMinutes": elapsed(state.first_accepted_above_at_ms),
        "timeToRejectionMinutes": elapsed(state.first_rejected_below_at_ms),
        "timeToFailedBreakMinutes": elapsed(state.first_failed_break_at_ms),
        **{f"acceptedAtT{minute}": accepted.get(minute) for minute in _CHECKPOINT_MINUTES},
        **{f"rejectedAtT{minute}": rejected.get(minute) for minute in _CHECKPOINT_MINUTES},
        "persistentAcceptance30": persistent_acceptance_30,
        "persistentAcceptance60": persistent_acceptance_60,
        "persistentRejection30": persistent_rejection_30,
        "persistentRejection60": persistent_rejection_60,
        "acceptanceFailed": state.acceptance_failed,
        "rejectionRecovered": state.rejection_recovered,
        "structureInteractionTrajectory": trajectory,
    }


def snapshot_structure_interaction(
    states: Mapping[str, _BarrierState],
    row: Mapping,
    *,
    raw_by_ref: Mapping[str, Mapping],
) -> dict[str, object]:
    output = {
        "version": STRUCTURE_INTERACTION_VERSION,
        "model": STRUCTURE_INTERACTION_MODEL,
        "selectionPolicy": "INSIDE_THEN_CROSSED_UNCONFIRMED_THEN_NEAREST_RESISTANCE",
        "geometryPolicy": "FREEZE_ENTRY_ZONE_ID_AND_BOUNDS",
        "observationBasis": "CURRENT_SNAPSHOT_15M_CLOSE",
        "timeframes": {
            timeframe: _state_payload(state, row, raw_by_ref=raw_by_ref)
            for timeframe, state in states.items()
        },
    }
    validate_structure_interaction_snapshot(output, analysis_time_ms=row.get("analysisTimeMs"))
    return copy.deepcopy(output)


def validate_structure_interaction_snapshot(value: Mapping, *, analysis_time_ms: int) -> None:
    if not isinstance(value, Mapping) or set(value) != {
        "version", "model", "selectionPolicy", "geometryPolicy",
        "observationBasis", "timeframes",
    }:
        raise ValueError("structureInteraction top-level contract bozuk.")
    if value.get("version") not in {
        STRUCTURE_INTERACTION_VERSION, LEGACY_STRUCTURE_INTERACTION_VERSION,
    }:
        raise ValueError("structureInteraction version uyuşmuyor.")
    timeframes = value.get("timeframes")
    if not isinstance(timeframes, Mapping) or set(timeframes) != {"15m", "1h"}:
        raise ValueError("structureInteraction timeframe contract bozuk.")
    legacy_expected_keys = {
        "available", "missingReason", "zoneId", "entryContext", "entryLow", "entryHigh",
        "entryValidatedLow", "entryValidatedHigh", "entryStructuralImportance",
        "entryStructuralRelevance", "entryDirectionalState", "entryDistancePct",
        "entryDistanceAtr", "entryPriceRelation", "currentPriceRelation", "state",
        "currentZoneRole", "currentZoneRelevant", "currentCrossedUnconfirmed",
        "everTested", "everAcceptedAbove", "everRejectedBelow", "everFailedBreak",
        "firstTestedAtMs", "firstAcceptedAboveAtMs", "firstRejectedBelowAtMs",
        "firstFailedBreakAtMs", "lastStateChangeAtMs",
    }
    added_keys = {
        "entryBarrierZoneId", "entryBarrierRole", "entryBarrierLow", "entryBarrierHigh",
        "entryBarrierValidatedLow", "entryBarrierValidatedHigh",
        "entryBarrierStructuralImportance", "entryBarrierStructuralRelevance",
        "entryBarrierDirectionalState", "entryBarrierDistancePct", "entryBarrierDistanceAtr",
        "firstCrossedUnconfirmedAtMs", "timeToTestMinutes", "timeToAcceptanceMinutes",
        "timeToRejectionMinutes", "timeToFailedBreakMinutes", "acceptedAtT15",
        "acceptedAtT30", "acceptedAtT60", "rejectedAtT15", "rejectedAtT30",
        "rejectedAtT60", "persistentAcceptance30", "persistentAcceptance60",
        "persistentRejection30", "persistentRejection60", "acceptanceFailed",
        "rejectionRecovered", "structureInteractionTrajectory", "interactionState",
    }
    current_version = value.get("version") == STRUCTURE_INTERACTION_VERSION
    expected_keys = legacy_expected_keys | added_keys if current_version else legacy_expected_keys
    for timeframe in ("15m", "1h"):
        item = timeframes[timeframe]
        if not isinstance(item, Mapping) or set(item) != expected_keys:
            raise ValueError(f"structureInteraction.{timeframe} contract bozuk.")
        if type(item["available"]) is not bool:
            raise TypeError(f"structureInteraction.{timeframe}.available bool olmalıdır.")
        if item["entryContext"] not in ENTRY_CONTEXTS:
            raise ValueError(f"structureInteraction.{timeframe}.entryContext geçersiz.")
        if item["state"] not in INTERACTION_STATES:
            raise ValueError(f"structureInteraction.{timeframe}.state geçersiz.")
        for field in ("entryPriceRelation", "currentPriceRelation"):
            if item[field] not in PRICE_RELATIONS:
                raise ValueError(f"structureInteraction.{timeframe}.{field} geçersiz.")
        for field in ("everTested", "everAcceptedAbove", "everRejectedBelow", "everFailedBreak"):
            if type(item[field]) is not bool:
                raise TypeError(f"structureInteraction.{timeframe}.{field} bool olmalıdır.")
        for field in ("currentZoneRelevant", "currentCrossedUnconfirmed"):
            if item[field] is not None and type(item[field]) is not bool:
                raise TypeError(f"structureInteraction.{timeframe}.{field} bool/None olmalıdır.")
        low, high = item["entryLow"], item["entryHigh"]
        if low is not None and high is not None and float(low) > float(high):
            raise ValueError(f"structureInteraction.{timeframe} entry geometry bozuk.")
        for field in (
            "firstTestedAtMs", "firstAcceptedAboveAtMs", "firstRejectedBelowAtMs",
            "firstFailedBreakAtMs", "lastStateChangeAtMs",
        ):
            timestamp = item[field]
            if timestamp is not None:
                if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
                    raise TypeError(f"structureInteraction.{timeframe}.{field} time/None olmalıdır.")
                if timestamp > analysis_time_ms:
                    raise ValueError(f"structureInteraction.{timeframe}.{field} future olamaz.")
        if current_version:
            if item["interactionState"] != item["state"]:
                raise ValueError(f"structureInteraction.{timeframe}.interactionState drift etti.")
            if item["entryBarrierZoneId"] != item["zoneId"]:
                raise ValueError(f"structureInteraction.{timeframe}.entryBarrierZoneId drift etti.")
            crossed_time = item["firstCrossedUnconfirmedAtMs"]
            if crossed_time is not None and (
                isinstance(crossed_time, bool) or not isinstance(crossed_time, int)
                or crossed_time < 0 or crossed_time > analysis_time_ms
            ):
                raise TypeError(
                    f"structureInteraction.{timeframe}.firstCrossedUnconfirmedAtMs geçersiz."
                )
            for field in ("acceptanceFailed", "rejectionRecovered"):
                if type(item[field]) is not bool:
                    raise TypeError(f"structureInteraction.{timeframe}.{field} bool olmalıdır.")
            for field in (
                "timeToTestMinutes", "timeToAcceptanceMinutes",
                "timeToRejectionMinutes", "timeToFailedBreakMinutes",
            ):
                minutes = item[field]
                if minutes is not None and (
                    isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0
                ):
                    raise TypeError(f"structureInteraction.{timeframe}.{field} geçersiz.")
            if item["structureInteractionTrajectory"] not in {
                None, "NO_BARRIER", "ACCEPTED_PERSISTENT", "ACCEPTED_THEN_FAILED",
                "REJECTED_PERSISTENT", "REJECTED_THEN_RECOVERED", "FAILED_BREAK",
                "UNRESOLVED_TESTING",
            }:
                raise ValueError(f"structureInteraction.{timeframe}.trajectory geçersiz.")
            for field in (
                "acceptedAtT15", "acceptedAtT30", "acceptedAtT60",
                "rejectedAtT15", "rejectedAtT30", "rejectedAtT60",
                "persistentAcceptance30", "persistentAcceptance60",
                "persistentRejection30", "persistentRejection60",
            ):
                if item[field] is not None and type(item[field]) is not bool:
                    raise TypeError(f"structureInteraction.{timeframe}.{field} bool/None olmalıdır.")
