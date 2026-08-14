from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from market_structure.role_lifecycle_kernel import RoleLifecycleKernel

from .models import (
    DirectionalConfidence,
    RoleLifecycleClass,
    RoleTransitionType,
)
from .semantic_manifest import KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH


MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS


def build_explicit_zone_timestamp_sidecar(
    native_snapshot: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Join explicit serialized pivot/event times without decoding stable IDs."""

    result: dict[str, dict[str, Any]] = {}
    timeframes = native_snapshot.get("timeframes")
    if not isinstance(timeframes, Mapping):
        return result
    for timeframe in ("15m", "1h"):
        value = timeframes.get(timeframe)
        if not isinstance(value, Mapping):
            continue
        pivots = {
            str(item.get("pivotId", item.get("pivot_id"))): item
            for item in value.get("pivots", [])
            if isinstance(item, Mapping)
            and item.get("pivotId", item.get("pivot_id")) is not None
        }
        support_resistance = value.get("supportResistance")
        if not isinstance(support_resistance, Mapping):
            continue
        for zone in support_resistance.get("zones", []):
            if not isinstance(zone, Mapping) or zone.get("zoneId") is None:
                continue
            source_pivots = [
                pivots[str(pivot_id)]
                for pivot_id in zone.get("pivotIds", [])
                if str(pivot_id) in pivots
            ]
            origin_pivot = min(
                (
                    item for item in source_pivots
                    if isinstance(
                        item.get("pivotTimeMs", item.get("pivot_time_ms")), int
                    )
                    and not isinstance(
                        item.get("pivotTimeMs", item.get("pivot_time_ms")), bool
                    )
                ),
                key=lambda item: (
                    int(item.get("pivotTimeMs", item.get("pivot_time_ms"))),
                    str(item.get("pivotId", item.get("pivot_id"))),
                ),
                default=None,
            )
            lifecycle_role = zone.get("activeRole")
            if lifecycle_role not in {"SUPPORT", "RESISTANCE"}:
                state = zone.get("state")
                if state == "BROKEN_SUPPORT":
                    lifecycle_role = "SUPPORT"
                elif state == "BROKEN_RESISTANCE":
                    lifecycle_role = "RESISTANCE"
                else:
                    lifecycle_role = None
            transition_names = (
                set()
                if lifecycle_role is None else {
                    f"ROLE_FLIPPED_TO_{lifecycle_role}",
                    f"{lifecycle_role}_RECLAIM",
                }
            )
            events = [
                item for item in zone.get("structuralEvents", [])
                if isinstance(item, Mapping)
            ]
            transition_times = [
                int(item["confirmedAtMs"])
                for item in events
                if item.get("event") in transition_names
                and isinstance(item.get("confirmedAtMs"), int)
                and not isinstance(item.get("confirmedAtMs"), bool)
            ]
            confirmed_reaction_times = [
                int(item["resolvedAtMs"])
                for item in zone.get("reactionHistory", [])
                if isinstance(item, Mapping)
                and item.get("status") == "REACTION_CONFIRMED"
                and isinstance(item.get("resolvedAtMs"), int)
                and not isinstance(item.get("resolvedAtMs"), bool)
            ]
            first_confirmed_at = zone.get("firstConfirmedAtMs")
            if isinstance(first_confirmed_at, bool) or not isinstance(
                first_confirmed_at, int
            ):
                first_confirmed_at = None
            result[str(zone["zoneId"])] = {
                "timestampArchitectureVersion": (
                    "RESEARCH_SERIALIZED_EXPLICIT_TIMESTAMPS_V2"
                ),
                "originTimeMs": (
                    None if origin_pivot is None
                    else int(origin_pivot.get(
                        "pivotTimeMs", origin_pivot.get("pivot_time_ms")
                    ))
                ),
                "originSourcePivotId": (
                    None if origin_pivot is None else origin_pivot.get(
                        "pivotId", origin_pivot.get("pivot_id")
                    )
                ),
                "availableAtMs": first_confirmed_at,
                "validatedAtMs": zone.get("validatedAtMs"),
                "currentRoleSinceMs": (
                    None if lifecycle_role is None else max(
                        transition_times, default=first_confirmed_at
                    )
                ),
                "currentRoleSinceSource": (
                    "NONE_INACTIVE_ROLE"
                    if lifecycle_role is None else (
                        "EXPLICIT_ROLE_TRANSITION_EVENT"
                        if transition_times else "ZONE_FIRST_CONFIRMATION"
                    )
                ),
                "currentRoleForLifecycle": lifecycle_role,
                "lastRoleFlipAtMs": zone.get("lastRoleFlipTimeMs"),
                "lastTouchAtMs": zone.get("lastTouchTimeMs"),
                "lastReactionAtMs": max(
                    confirmed_reaction_times, default=None
                ),
                "lastReactionTimestampSemantics": (
                    "LAST_CONFIRMED_REACTION_RESOLUTION"
                ),
                "lastBreakAtMs": zone.get("lastBreakTimeMs"),
                "lastReclaimAtMs": zone.get("lastReclaimTimeMs"),
            }
    return result


def _elapsed(analysis_time_ms: int, timestamp_ms: int | None, unit_ms: int) -> float | None:
    if timestamp_ms is None:
        return None
    return max(0.0, (analysis_time_ms - timestamp_ms) / unit_ms)


def _zone_age_bucket(hours: float | None) -> str | None:
    if hours is None:
        return None
    if hours < 6:
        return "LT_6H"
    if hours < 24:
        return "H6_24"
    if hours < 72:
        return "D1_3"
    if hours < 168:
        return "D3_7"
    if hours < 336:
        return "D7_14"
    return "GT_14D"


def _role_age_bucket(hours: float | None) -> str | None:
    if hours is None:
        return None
    if hours < 1:
        return "LT_1H"
    if hours < 3:
        return "H1_3"
    if hours < 6:
        return "H3_6"
    if hours < 12:
        return "H6_12"
    if hours < 24:
        return "H12_24"
    return "GT_24H"


def _events(zone: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        item for item in zone.get("structuralEvents", [])
        if isinstance(item, Mapping)
    ]


def _reaction_history(zone: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    values = [
        item for item in zone.get("reactionHistory", [])
        if isinstance(item, Mapping)
    ]
    current = zone.get("currentReaction")
    if isinstance(current, Mapping):
        values.append(current)
    return values


def _role_transition(
    zone: Mapping[str, Any],
    explicit_timestamps: Mapping[str, Any],
) -> tuple[str | None, str | None, int | None, str]:
    active_role = zone.get("activeRole")
    state = str(zone.get("state") or "")
    current_role = active_role if active_role in {"SUPPORT", "RESISTANCE"} else None
    if current_role is None:
        if "SUPPORT" in state:
            current_role = "SUPPORT"
        elif "RESISTANCE" in state:
            current_role = "RESISTANCE"
    explicit_current_role = explicit_timestamps.get(
        "currentRoleForLifecycle"
    )
    if explicit_current_role in {"SUPPORT", "RESISTANCE"}:
        current_role = explicit_current_role
    origin_role = "RESISTANCE" if zone.get("originKind") == "HIGH" else "SUPPORT"
    origin_time = zone.get("firstConfirmedAtMs")
    previous_role: str | None = None
    transition = (
        RoleTransitionType.ORIGINAL_SUPPORT.value
        if origin_role == "SUPPORT"
        else RoleTransitionType.ORIGINAL_RESISTANCE.value
    )
    role_since = origin_time if isinstance(origin_time, int) else None
    for event in _events(zone):
        name = event.get("event")
        at_ms = event.get("confirmedAtMs")
        if not isinstance(at_ms, int):
            continue
        if name == "ROLE_FLIPPED_TO_SUPPORT":
            previous_role, role_since = "RESISTANCE", at_ms
            transition = RoleTransitionType.RESISTANCE_TO_SUPPORT.value
        elif name == "ROLE_FLIPPED_TO_RESISTANCE":
            previous_role, role_since = "SUPPORT", at_ms
            transition = RoleTransitionType.SUPPORT_TO_RESISTANCE.value
        elif name == "SUPPORT_RECLAIM":
            previous_role, role_since = "SUPPORT", at_ms
            transition = RoleTransitionType.BROKEN_SUPPORT_TO_RECLAIMED_SUPPORT.value
        elif name == "RESISTANCE_RECLAIM":
            previous_role, role_since = "RESISTANCE", at_ms
            transition = RoleTransitionType.BROKEN_RESISTANCE_TO_RECLAIMED_RESISTANCE.value
    if previous_role is None:
        previous_role = origin_role
    if current_role is None and not state.startswith("BROKEN_"):
        transition = RoleTransitionType.UNKNOWN.value
    explicit_role_since = explicit_timestamps.get("currentRoleSinceMs")
    if isinstance(explicit_role_since, int) and not isinstance(
        explicit_role_since, bool
    ):
        role_since = explicit_role_since
    return current_role, previous_role, role_since, transition


def _event_time(event: Mapping[str, Any]) -> int | None:
    value = event.get("confirmedAtMs")
    return value if isinstance(value, int) else None


def _post_role_counts(
    zone: Mapping[str, Any], *, current_role: str | None, role_since_ms: int | None,
) -> dict[str, Any]:
    if current_role is None or role_since_ms is None:
        return {
            "touchCountSinceCurrentRole": 0,
            "reactionCountSinceCurrentRole": 0,
            "breakCountSinceCurrentRole": 0,
            "reclaimCountSinceCurrentRole": 0,
            "currentRoleRetested": False,
            "currentRoleReacted": False,
        }
    events = [
        event for event in _events(zone)
        if (_event_time(event) or -1) >= role_since_ms
    ]
    # The transition candle can emit ROLE_FLIPPED and *_TOUCH_STARTED at the
    # same timestamp. Formation overlap is not a later retest of the new role.
    touch_count = sum(
        event.get("event") == f"{current_role}_TOUCH_STARTED"
        and _event_time(event) > role_since_ms
        for event in events
    )
    break_count = sum(
        event.get("event") == f"{current_role}_BREAK"
        and _event_time(event) > role_since_ms
        for event in events
    )
    reclaim_count = sum(
        event.get("event") == f"{current_role}_RECLAIM"
        and _event_time(event) > role_since_ms
        for event in events
    )
    reaction_count = sum(
        item.get("role") == current_role
        and item.get("status") == "REACTION_CONFIRMED"
        and isinstance(
            item.get("touchAtMs", item.get("resolvedAtMs")), int
        )
        and item.get("touchAtMs", item.get("resolvedAtMs")) > role_since_ms
        for item in _reaction_history(zone)
    )
    return {
        "touchCountSinceCurrentRole": touch_count,
        "reactionCountSinceCurrentRole": reaction_count,
        "breakCountSinceCurrentRole": break_count,
        "reclaimCountSinceCurrentRole": reclaim_count,
        "currentRoleRetested": touch_count >= 1,
        "currentRoleReacted": reaction_count >= 1,
    }


def _historical_interaction_before_role(
    zone: Mapping[str, Any], *, role_since_ms: int | None,
) -> dict[str, Any]:
    if role_since_ms is None:
        return {
            "historicalTouchCountBeforeCurrentRole": 0,
            "historicalReactionCountBeforeCurrentRole": 0,
            "historicalBreakCountBeforeCurrentRole": 0,
            "historicalReclaimCountBeforeCurrentRole": 0,
            "historicalInteractionBeforeCurrentRole": False,
        }
    touch_count = sum(
        str(event.get("event") or "").endswith("_TOUCH_STARTED")
        and _event_time(event) is not None
        and _event_time(event) < role_since_ms
        for event in _events(zone)
    )
    reaction_count = sum(
        item.get("status") == "REACTION_CONFIRMED"
        and isinstance(
            item.get("touchAtMs", item.get("resolvedAtMs")), int
        )
        and item.get("touchAtMs", item.get("resolvedAtMs")) < role_since_ms
        for item in _reaction_history(zone)
    )
    break_count = sum(
        str(event.get("event") or "").endswith("_BREAK")
        and _event_time(event) is not None
        and _event_time(event) < role_since_ms
        for event in _events(zone)
    )
    reclaim_count = sum(
        str(event.get("event") or "").endswith("_RECLAIM")
        and _event_time(event) is not None
        and _event_time(event) < role_since_ms
        for event in _events(zone)
    )
    return {
        "historicalTouchCountBeforeCurrentRole": touch_count,
        "historicalReactionCountBeforeCurrentRole": reaction_count,
        "historicalBreakCountBeforeCurrentRole": break_count,
        "historicalReclaimCountBeforeCurrentRole": reclaim_count,
        "historicalInteractionBeforeCurrentRole": bool(
            touch_count or reaction_count or break_count or reclaim_count
        ),
    }


def _last_reaction_at(zone: Mapping[str, Any]) -> int | None:
    values = [
        item.get("resolvedAtMs")
        for item in _reaction_history(zone)
        if item.get("status") == "REACTION_CONFIRMED"
        if isinstance(item.get("resolvedAtMs"), int)
    ]
    return max(values) if values else None


def _explicit_timestamp(
    explicit_timestamps: Mapping[str, Any],
    zone: Mapping[str, Any],
    field: str,
    legacy_field: str | None = None,
) -> int | None:
    value = explicit_timestamps.get(field)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    value = zone.get(field)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if legacy_field is not None:
        value = zone.get(legacy_field)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _geometry(
    zone: Mapping[str, Any], *, entry_price: float, current_role: str | None,
) -> tuple[bool, float, float | None]:
    low, high = zone.get("low"), zone.get("high")
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return False, float("inf"), None
    active_role = zone.get("activeRole")
    eligible = bool(
        current_role is not None
        and active_role == current_role
        and (
            current_role == "SUPPORT" and float(low) <= entry_price
            or current_role == "RESISTANCE" and float(high) >= entry_price
        )
    )
    if float(low) <= entry_price <= float(high):
        absolute = 0.0
    elif entry_price < float(low):
        absolute = float(low) - entry_price
    else:
        absolute = entry_price - float(high)
    reference_atr = zone.get("referenceAtr")
    distance_atr = (
        absolute / float(reference_atr)
        if isinstance(reference_atr, (int, float)) and float(reference_atr) > 0
        else None
    )
    return eligible, absolute / entry_price * 100.0, distance_atr


def _legacy_directional(
    zone: Mapping[str, Any], *, current_role: str | None, geometry_eligible: bool,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    directional_state = zone.get("directionalState")
    if current_role is None:
        reasons.append("NO_CURRENT_ROLE")
    elif directional_state != current_role:
        reasons.append(f"DIRECTIONAL_STATE_{directional_state or 'UNAVAILABLE'}")
    if not geometry_eligible:
        reasons.append("GEOMETRY_WRONG_SIDE_OR_INACTIVE")
    return not reasons, reasons


def _classify_role(
    zone: Mapping[str, Any],
    *,
    current_role: str | None,
    previous_role: str | None,
    counters: Mapping[str, Any],
    historical_interaction: bool,
) -> RoleLifecycleClass:
    state = str(zone.get("state") or "")
    if current_role is None or state.startswith("BROKEN_") or zone.get("activeRole") is None:
        return RoleLifecycleClass.FAILED_CURRENT_ROLE
    flip_count = int(zone.get("roleFlipCount") or 0)
    # ``reactionCount`` includes every resolved attempt, including failures.
    # Freshness is defined only by causally confirmed reactions; an explicit
    # zero must therefore never fall through to the broader legacy counter.
    reaction_count = int(zone.get("successfulReactionCount") or 0)
    touch_count = int(zone.get("touchCount") or 0)
    if flip_count == 0 and reaction_count == 0 and touch_count <= 1:
        return RoleLifecycleClass.FRESH_UNPROVEN

    new_role = previous_role != current_role
    if new_role and historical_interaction:
        if int(counters["reactionCountSinceCurrentRole"]) >= 1:
            return RoleLifecycleClass.HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED
        if int(counters["touchCountSinceCurrentRole"]) >= 1:
            return RoleLifecycleClass.HISTORICAL_LEVEL_NEW_ROLE_RETESTED
        return RoleLifecycleClass.HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED
    if (
        zone.get("directionalState") == "CONTESTED"
        or (int(zone.get("breakCount") or 0) >= 3 and flip_count >= 2)
    ):
        return RoleLifecycleClass.HEAVILY_CONTESTED
    return RoleLifecycleClass.ESTABLISHED_CURRENT_ROLE


def _shadow_directional(
    classification: RoleLifecycleClass,
    *,
    reacted: bool,
) -> tuple[bool, DirectionalConfidence]:
    if classification is RoleLifecycleClass.FAILED_CURRENT_ROLE:
        return False, DirectionalConfidence.NONE
    if classification is RoleLifecycleClass.FRESH_UNPROVEN:
        return False, DirectionalConfidence.LOW
    if classification is RoleLifecycleClass.HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED:
        return True, DirectionalConfidence.LOW
    if classification is RoleLifecycleClass.HISTORICAL_LEVEL_NEW_ROLE_RETESTED:
        return True, DirectionalConfidence.MEDIUM
    if classification is RoleLifecycleClass.HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED:
        return True, DirectionalConfidence.HIGH
    if classification is RoleLifecycleClass.HEAVILY_CONTESTED:
        return False, DirectionalConfidence.LOW
    return True, DirectionalConfidence.HIGH if reacted else DirectionalConfidence.MEDIUM


def _kernel_directional(
    kernel: Mapping[str, Any],
) -> tuple[bool, DirectionalConfidence]:
    """Apply the frozen shadow confidence scale to shared-kernel semantics.

    This is deliberately a parallel classifier.  It must never overwrite the
    V0 ``roleLifecycleClass``-based Shadow V2 result.
    """

    stage = kernel.get("roleLifecycleStage")
    contestation = kernel.get("contestationState")
    if stage == "FAILED_CURRENT_ROLE":
        return False, DirectionalConfidence.NONE
    if contestation == "HEAVILY_CONTESTED":
        return False, DirectionalConfidence.LOW
    if stage == "FRESH_UNPROVEN":
        return False, DirectionalConfidence.LOW
    if stage == "NEW_ROLE_UNCONFIRMED":
        return True, DirectionalConfidence.LOW
    if stage == "NEW_ROLE_RETESTED":
        return True, DirectionalConfidence.MEDIUM
    if stage == "NEW_ROLE_CONFIRMED":
        return True, DirectionalConfidence.HIGH
    if stage == "ESTABLISHED_CURRENT_ROLE":
        return (
            True,
            DirectionalConfidence.HIGH
            if kernel.get("currentRoleReacted") is True
            else DirectionalConfidence.MEDIUM,
        )
    return False, DirectionalConfidence.NONE


def build_level_role_lifecycle(
    zone: Mapping[str, Any], *, analysis_time_ms: int, entry_price: float,
    legacy_telemetry: Mapping[str, Any] | None = None,
    explicit_timestamps: Mapping[str, Any] | None = None,
    kernel_evaluation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    explicit_timestamps = explicit_timestamps or {}
    shared_kernel = dict(kernel_evaluation) if isinstance(
        kernel_evaluation, Mapping
    ) else RoleLifecycleKernel.evaluate(
        zone,
        analysis_time_ms=analysis_time_ms,
        entry_price=entry_price,
        explicit_timestamps=explicit_timestamps,
    )
    current_role, previous_role, role_since, transition = _role_transition(
        zone, explicit_timestamps
    )
    counters = _post_role_counts(
        zone, current_role=current_role, role_since_ms=role_since
    )
    historical_interaction = _historical_interaction_before_role(
        zone, role_since_ms=role_since
    )
    geometry_eligible, distance_pct, distance_atr = _geometry(
        zone, entry_price=entry_price, current_role=current_role
    )
    if isinstance(legacy_telemetry, Mapping):
        if isinstance(legacy_telemetry.get("geometricEligible"), bool):
            geometry_eligible = legacy_telemetry["geometricEligible"]
        if isinstance(legacy_telemetry.get("distancePct"), (int, float)):
            distance_pct = float(legacy_telemetry["distancePct"])
        directional_eligible = bool(legacy_telemetry.get("directionalEligible"))
        reject_reasons = [
            str(item)
            for item in legacy_telemetry.get("directionalExclusionReasons", [])
        ]
    else:
        directional_eligible, reject_reasons = _legacy_directional(
            zone,
            current_role=current_role,
            geometry_eligible=geometry_eligible,
        )
    classification = _classify_role(
        zone,
        current_role=current_role,
        previous_role=previous_role,
        counters=counters,
        historical_interaction=bool(
            historical_interaction["historicalInteractionBeforeCurrentRole"]
        ),
    )
    shadow_eligible, confidence = _shadow_directional(
        classification, reacted=bool(counters["currentRoleReacted"])
    )
    kernel_eligible, kernel_confidence = _kernel_directional(shared_kernel)
    kernel_support_stage = (
        shared_kernel.get("roleLifecycleStage")
        if shared_kernel.get("currentRole") == "SUPPORT" else None
    )
    origin_time = _explicit_timestamp(explicit_timestamps, zone, "originTimeMs")
    available_at = _explicit_timestamp(
        explicit_timestamps, zone, "availableAtMs", "firstConfirmedAtMs"
    )
    validated_at = _explicit_timestamp(
        explicit_timestamps, zone, "validatedAtMs", "validatedAtMs"
    )
    last_touch = _explicit_timestamp(
        explicit_timestamps, zone, "lastTouchAtMs", "lastTouchTimeMs"
    )
    last_reaction = _explicit_timestamp(
        explicit_timestamps, zone, "lastReactionAtMs"
    )
    if last_reaction is None:
        last_reaction = _last_reaction_at(zone)
    last_flip = _explicit_timestamp(
        explicit_timestamps, zone, "lastRoleFlipAtMs", "lastRoleFlipTimeMs"
    )
    last_break = _explicit_timestamp(
        explicit_timestamps, zone, "lastBreakAtMs", "lastBreakTimeMs"
    )
    last_reclaim = _explicit_timestamp(
        explicit_timestamps, zone, "lastReclaimAtMs", "lastReclaimTimeMs"
    )
    named_timestamps = {
        "originTimeMs": origin_time,
        "availableAtMs": available_at,
        "validatedAtMs": validated_at,
        "currentRoleSinceMs": role_since,
        "lastRoleFlipAtMs": last_flip,
        "lastTouchAtMs": last_touch,
        "lastReactionAtMs": last_reaction,
        "lastBreakAtMs": last_break,
        "lastReclaimAtMs": last_reclaim,
    }
    future_fields = [
        field for field, value in named_timestamps.items()
        if value is not None and value > analysis_time_ms
    ]
    if future_fields:
        raise ValueError(
            "Role lifecycle future timestamp içeriyor: "
            + ",".join(sorted(future_fields))
        )
    if (
        origin_time is not None and available_at is not None
        and origin_time > available_at
    ):
        raise ValueError("originTimeMs availableAtMs sonrasında olamaz.")
    if (
        available_at is not None and validated_at is not None
        and validated_at < available_at
    ):
        raise ValueError("validatedAtMs availableAtMs öncesinde olamaz.")
    if (
        available_at is not None and role_since is not None
        and role_since < available_at
    ):
        raise ValueError("currentRoleSinceMs availableAtMs öncesinde olamaz.")
    zone_age_hours = _elapsed(analysis_time_ms, origin_time, HOUR_MS)
    role_age_hours = _elapsed(analysis_time_ms, role_since, HOUR_MS)
    return {
        "zoneId": zone.get("zoneId"),
        "timeframe": zone.get("timeframe"),
        "researchLevelSource": zone.get("researchLevelSource"),
        "historicalRegistryVersion": zone.get("historicalRegistryVersion"),
        "price": zone.get("center"),
        "zoneLow": zone.get("low"),
        "zoneHigh": zone.get("high"),
        "distancePct": distance_pct,
        "distanceAtr": distance_atr,
        "originTimeMs": origin_time,
        "availableAtMs": available_at,
        "availabilityTimestampKnown": shared_kernel.get(
            "availabilityTimestampKnown"
        ),
        "availableAtAnalysis": shared_kernel.get("availableAtAnalysis"),
        "availabilityExclusionReason": shared_kernel.get(
            "availabilityExclusionReason"
        ),
        "validatedAtMs": validated_at,
        "currentRoleSinceMs": role_since,
        "lastRoleFlipAtMs": last_flip,
        "lastTouchAtMs": last_touch,
        "lastReactionAtMs": last_reaction,
        "lastBreakAtMs": last_break,
        "lastReclaimAtMs": last_reclaim,
        "timestampSource": (
            "RESEARCH_SERIALIZED_EXPLICIT_SIDECAR"
            if explicit_timestamps else "ZONE_EXPLICIT_FIELDS"
        ),
        "timestampArchitectureVersion": explicit_timestamps.get(
            "timestampArchitectureVersion",
            "ZONE_EXPLICIT_FIELDS_NO_ID_DERIVATION_V1",
        ),
        "originSourcePivotId": explicit_timestamps.get(
            "originSourcePivotId"
        ),
        "currentRoleSinceSource": explicit_timestamps.get(
            "currentRoleSinceSource"
        ),
        "lastReactionTimestampSemantics": explicit_timestamps.get(
            "lastReactionTimestampSemantics",
            "LAST_CONFIRMED_REACTION_RESOLUTION",
        ),
        "explicitTimestampComplete": bool(
            origin_time is not None and available_at is not None
            and (current_role is None or role_since is not None)
        ),
        "timestampOrderValid": True,
        "zoneAgeMinutes": _elapsed(analysis_time_ms, origin_time, MINUTE_MS),
        "zoneAgeHours": zone_age_hours,
        "zoneAgeDays": _elapsed(analysis_time_ms, origin_time, DAY_MS),
        "currentRoleAgeMinutes": _elapsed(analysis_time_ms, role_since, MINUTE_MS),
        "currentRoleAgeHours": role_age_hours,
        "minutesSinceLastTouch": _elapsed(analysis_time_ms, last_touch, MINUTE_MS),
        "minutesSinceLastReaction": _elapsed(analysis_time_ms, last_reaction, MINUTE_MS),
        "minutesSinceLastRoleFlip": _elapsed(analysis_time_ms, last_flip, MINUTE_MS),
        "zoneAgeBucket": _zone_age_bucket(zone_age_hours),
        "currentRoleAgeBucket": _role_age_bucket(role_age_hours),
        "currentRole": current_role,
        "previousRole": previous_role,
        "roleTransitionType": transition,
        "semanticClass": zone.get("semanticClass"),
        "historicalImportance": zone.get("structuralImportance"),
        "directionalStateLegacy": zone.get("directionalState"),
        "touchCount": int(zone.get("touchCount") or 0),
        "reactionCount": int(zone.get("reactionCount") or 0),
        "successfulReactionCount": int(zone.get("successfulReactionCount") or 0),
        "breakCount": int(zone.get("breakCount") or 0),
        "reclaimCount": int(zone.get("reclaimCount") or 0),
        "roleFlipCount": int(zone.get("roleFlipCount") or 0),
        **counters,
        **historical_interaction,
        "geometryEligible": geometry_eligible,
        "semanticAvailable": bool(
            zone.get("semanticClass") is not None
            or zone.get("structuralImportance") is not None
        ),
        "directionalEligibleLegacy": directional_eligible,
        "directionalRejectReasonLegacy": reject_reasons[0] if reject_reasons else None,
        "directionalRejectReasonsLegacy": reject_reasons,
        "roleLifecycleClass": classification.value,
        "roleLifecycleStage": shared_kernel["roleLifecycleStage"],
        "contestationState": shared_kernel["contestationState"],
        "roleResolutionState": shared_kernel["roleResolutionState"],
        "roleLifecycleKernelVersion": shared_kernel["kernelVersion"],
        "roleLifecycleKernelSemanticManifestHash": shared_kernel[
            "semanticManifestHash"
        ],
        "roleLifecycleKernel": copy.deepcopy(shared_kernel),
        # The shared kernel is authoritative for Role Policy, but Release A's
        # already-frozen V0 fields above remain byte/semantic compatible.  Do
        # not copy kernel counters or role timestamps back over those fields:
        # event-derived kernel values can intentionally differ from V0's
        # serialized legacy counters.  Consumers that need the new semantics
        # read this namespaced payload (or the three additive state fields).
        "kernelRoleTransitionType": shared_kernel.get("roleTransitionType"),
        "roleEpisodeOrigin": shared_kernel.get("roleEpisodeOrigin"),
        "roleEpisodeOriginEvidence": shared_kernel.get(
            "roleEpisodeOriginEvidence"
        ),
        "historicalRoleEpisode": shared_kernel.get(
            "historicalRoleEpisode"
        ),
        "roleEpisodeOriginVersion": shared_kernel.get(
            "roleEpisodeOriginVersion"
        ),
        "roleEpisodeOriginSemanticManifestHash": shared_kernel.get(
            "roleEpisodeOriginSemanticManifestHash"
        ),
        "kernelDirectionalEligible": kernel_eligible,
        "kernelDirectionalConfidence": kernel_confidence.value,
        "kernelDirectionalSemanticManifestHash": (
            KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH
        ),
        "kernelSupportLifecycleStage": kernel_support_stage,
        "kernelRoleResolutionState": shared_kernel.get(
            "roleResolutionState"
        ),
        "kernelContestationState": shared_kernel.get("contestationState"),
        "signedDistancePct": shared_kernel.get("geometry", {}).get(
            "signedDistancePct"
        ),
        "insideZone": shared_kernel.get("geometry", {}).get("insideZone"),
        "geometryRelation": shared_kernel.get("geometry", {}).get(
            "geometryRelation"
        ),
        "directionalEligibleShadowV2": shadow_eligible,
        "directionalConfidenceShadow": confidence.value,
        "actionable": False,
        "researchOnly": True,
    }


def _nearest(values: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not values:
        return None
    return dict(min(values, key=lambda item: (float(item["distancePct"]), str(item["zoneId"]))))


def build_role_lifecycle_context(
    native_snapshot: Mapping[str, Any],
    *,
    analysis_time_ms: int,
    entry_price: float,
    suppressed_max_distance_pct: float,
    zone_timestamps_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    shared_kernel_result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    levels: list[dict[str, Any]] = []
    availability_audit_levels: list[dict[str, Any]] = []
    shared_levels = {
        (str(item.get("timeframe")), str(item.get("zoneId"))): item
        for item in (
            shared_kernel_result.get("levels", [])
            if isinstance(shared_kernel_result, Mapping) else []
        )
        if isinstance(item, Mapping)
    }
    timeframes = native_snapshot.get("timeframes")
    if not isinstance(timeframes, Mapping):
        timeframes = {}
    nearest_directional_candidates: dict[str, list[dict[str, Any]]] = {
        "Support": [],
        "Resistance": [],
    }
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe)
        sr = tf.get("supportResistance") if isinstance(tf, Mapping) else None
        if not isinstance(sr, Mapping):
            continue
        telemetry_by_zone = {
            item.get("zoneId"): item
            for item in sr.get("levelTelemetry", [])
            if isinstance(item, Mapping) and item.get("zoneId") is not None
        }
        for zone in sr.get("zones", []):
            if isinstance(zone, Mapping):
                zone_id = str(zone.get("zoneId"))
                explicit = (zone_timestamps_by_id or {}).get(zone_id, {})
                kernel_evaluation = shared_levels.get((timeframe, zone_id))
                if not isinstance(kernel_evaluation, Mapping):
                    kernel_evaluation = RoleLifecycleKernel.evaluate(
                        zone,
                        analysis_time_ms=analysis_time_ms,
                        entry_price=entry_price,
                        explicit_timestamps=explicit,
                    )
                current_role, _, _, _ = _role_transition(zone, explicit)
                geometry_eligible, _, _ = _geometry(
                    zone,
                    entry_price=entry_price,
                    current_role=current_role,
                )
                legacy_telemetry = telemetry_by_zone.get(zone.get("zoneId"))
                if (
                    isinstance(legacy_telemetry, Mapping)
                    and isinstance(
                        legacy_telemetry.get("geometricEligible"), bool
                    )
                ):
                    geometry_eligible = legacy_telemetry["geometricEligible"]
                availability_audit_levels.append({
                    "zoneId": zone.get("zoneId"),
                    "currentRole": current_role,
                    "geometryEligible": geometry_eligible,
                    "availabilityTimestampKnown": kernel_evaluation.get(
                        "availabilityTimestampKnown"
                    ),
                    "availableAtAnalysis": kernel_evaluation.get(
                        "availableAtAnalysis"
                    ),
                })
                # A not-yet-available zone is retained in the shared-kernel
                # exclusion audit but must not enter the lifecycle level
                # payload or its nearest/suppressed projections.
                if (
                    kernel_evaluation.get("availabilityTimestampKnown") is True
                    and kernel_evaluation.get("availableAtAnalysis") is False
                ):
                    continue
                levels.append(build_level_role_lifecycle(
                    zone,
                    analysis_time_ms=analysis_time_ms,
                    entry_price=entry_price,
                    legacy_telemetry=legacy_telemetry,
                    explicit_timestamps=explicit,
                    kernel_evaluation=kernel_evaluation,
                ))
        for side in ("Support", "Resistance"):
            value = sr.get(f"nearestDirectional{side}")
            if isinstance(value, Mapping):
                nearest_directional_candidates[side].append({
                    "zoneId": value.get("zoneId"),
                    "distancePct": value.get("distancePct"),
                    "distanceAtr": value.get("distanceAtr"),
                    "timeframe": timeframe,
                })

    nearest_directional = {}
    for side, values in nearest_directional_candidates.items():
        eligible = [
            item for item in values
            if isinstance(item.get("distancePct"), (int, float))
        ]
        nearest_directional[f"nearestDirectional{side}"] = (
            None
            if not eligible
            else min(
                eligible,
                key=lambda item: (float(item["distancePct"]), str(item["zoneId"])),
            )
        )

    geometric_supports = [
        item for item in levels
        if item["currentRole"] == "SUPPORT"
        and item["geometryEligible"]
        and item.get("availableAtAnalysis") is True
    ]
    geometric_resistances = [
        item for item in levels
        if item["currentRole"] == "RESISTANCE"
        and item["geometryEligible"]
        and item.get("availableAtAnalysis") is True
    ]
    suppressed_supports = sorted(
        (
            item for item in geometric_supports
            if not item["directionalEligibleLegacy"]
            and item["distancePct"] <= suppressed_max_distance_pct
        ),
        key=lambda item: (item["distancePct"], item["zoneId"]),
    )
    suppressed_resistances = sorted(
        (
            item for item in geometric_resistances
            if not item["directionalEligibleLegacy"]
            and item["distancePct"] <= suppressed_max_distance_pct
        ),
        key=lambda item: (item["distancePct"], item["zoneId"]),
    )

    def summary(supports: Sequence[Mapping[str, Any]], resistances: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for label, radius in (("05", 0.5), ("1", 1.0), ("2", 2.0), ("3", 3.0)):
            result[f"suppressedSupportCountWithin{label}Pct"] = sum(
                float(item["distancePct"]) <= radius for item in supports
            )
            result[f"suppressedResistanceCountWithin{label}Pct"] = sum(
                float(item["distancePct"]) <= radius for item in resistances
            )
        result["nearestSuppressedSupportDistancePct"] = (
            None if not supports else float(supports[0]["distancePct"])
        )
        result["nearestSuppressedResistanceDistancePct"] = (
            None if not resistances else float(resistances[0]["distancePct"])
        )
        return result

    suppressed_support_payloads = [dict(item) for item in suppressed_supports]
    suppressed_resistance_payloads = [
        dict(item) for item in suppressed_resistances
    ]
    incomplete_timestamp_zone_ids = sorted(
        str(item.get("zoneId"))
        for item in levels
        if not item.get("explicitTimestampComplete")
    )
    unknown_support_availability_zone_ids = sorted(
        str(item.get("zoneId"))
        for item in availability_audit_levels
        if item.get("currentRole") == "SUPPORT"
        and item.get("geometryEligible") is True
        and item.get("availabilityTimestampKnown") is False
    )
    future_support_availability_zone_ids = sorted(
        str(item.get("zoneId"))
        for item in availability_audit_levels
        if item.get("currentRole") == "SUPPORT"
        and item.get("geometryEligible") is True
        and item.get("availabilityTimestampKnown") is True
        and item.get("availableAtAnalysis") is False
    )
    unknown_resistance_availability_zone_ids = sorted(
        str(item.get("zoneId"))
        for item in availability_audit_levels
        if item.get("currentRole") == "RESISTANCE"
        and item.get("geometryEligible") is True
        and item.get("availabilityTimestampKnown") is False
    )
    future_resistance_availability_zone_ids = sorted(
        str(item.get("zoneId"))
        for item in availability_audit_levels
        if item.get("currentRole") == "RESISTANCE"
        and item.get("geometryEligible") is True
        and item.get("availabilityTimestampKnown") is True
        and item.get("availableAtAnalysis") is False
    )
    return {
        "pipeline": "GEOMETRIC_LEVEL_THEN_SEMANTIC_LEVEL_THEN_DIRECTIONAL_ELIGIBILITY",
        "decisionImpact": "SHADOW_ONLY",
        "sharedRoleLifecycleKernel": copy.deepcopy(shared_kernel_result),
        "explicitTimestampCoverage": {
            "architectureVersion": (
                "RESEARCH_SERIALIZED_EXPLICIT_TIMESTAMPS_V2"
            ),
            "status": (
                "NOT_APPLICABLE"
                if not levels else (
                    "PARTIAL" if incomplete_timestamp_zone_ids else "AVAILABLE"
                )
            ),
            "totalLevelCount": len(levels),
            "completeLevelCount": (
                len(levels) - len(incomplete_timestamp_zone_ids)
            ),
            "incompleteLevelCount": len(incomplete_timestamp_zone_ids),
            "incompleteZoneIds": incomplete_timestamp_zone_ids,
        },
        "geometricSupportAvailability": {
            "predicate": "availableAtAnalysis is true",
            "unknownAvailabilityExcludedCount": len(
                unknown_support_availability_zone_ids
            ),
            "unknownAvailabilityExcludedZoneIds": (
                unknown_support_availability_zone_ids
            ),
            "futureAvailabilityExcludedCount": len(
                future_support_availability_zone_ids
            ),
            "futureAvailabilityExcludedZoneIds": (
                future_support_availability_zone_ids
            ),
        },
        "geometricResistanceAvailability": {
            "predicate": "availableAtAnalysis is true",
            "unknownAvailabilityExcludedCount": len(
                unknown_resistance_availability_zone_ids
            ),
            "unknownAvailabilityExcludedZoneIds": (
                unknown_resistance_availability_zone_ids
            ),
            "futureAvailabilityExcludedCount": len(
                future_resistance_availability_zone_ids
            ),
            "futureAvailabilityExcludedZoneIds": (
                future_resistance_availability_zone_ids
            ),
        },
        "nearestGeometricSupport": _nearest(geometric_supports),
        "nearestGeometricResistance": _nearest(geometric_resistances),
        **nearest_directional,
        "suppressedSupports": suppressed_support_payloads,
        "suppressedResistances": suppressed_resistance_payloads,
        # Explicit Stage-17 names; the shorter aliases above remain stable for
        # the final output model and existing research consumers.
        "suppressedDirectionalSupports": copy.deepcopy(
            suppressed_support_payloads
        ),
        "suppressedDirectionalResistances": copy.deepcopy(
            suppressed_resistance_payloads
        ),
        "suppressionSummary": summary(suppressed_supports, suppressed_resistances),
        "levels": levels,
    }
