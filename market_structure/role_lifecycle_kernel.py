"""Pure, causal role-lifecycle semantics shared by research and policy.

The kernel deliberately knows nothing about scanner status, production actions,
storage, or UI visibility.  It consumes one immutable market-structure zone (or
one native snapshot), excludes evidence that was not knowable at
``analysis_time_ms``, and returns an audit-friendly semantic result.

Two role normalizers are intentionally separate:

* ``directional_state_resolves_to_role`` answers whether directional evidence
  currently validates SUPPORT or RESISTANCE.
* ``zone_state_resolves_to_role`` recovers the geometric role represented by a
  lifecycle state, including a broken level.  It must never be used as proof
  of directional validation.

Keeping those questions separate prevents a ``FLIPPED_TO_SUPPORT`` zone state
from silently validating a native ``CONTESTED`` directional state.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from math import isfinite
from typing import Any


ROLE_LIFECYCLE_KERNEL_VERSION = "1.0.0-observe"
GEOMETRIC_SUPPORT_SELECTOR_VERSION = (
    "SIGNED_DOWNSIDE_SUPPORT_V3_PARAMETRIC_COUNT"
)
ROLE_EPISODE_ORIGIN_VERSION = "1.0-observe"
ROLE_LIFECYCLE_STAGES = (
    "FRESH_UNPROVEN",
    "NEW_ROLE_UNCONFIRMED",
    "NEW_ROLE_RETESTED",
    "NEW_ROLE_CONFIRMED",
    "ESTABLISHED_CURRENT_ROLE",
    "FAILED_CURRENT_ROLE",
)
CONTESTATION_STATES = ("NORMAL", "HEAVILY_CONTESTED")
ROLE_RESOLUTION_STATES = ("FAILED", "VALIDATED", "PENDING_VALIDATION")

_ROLES = frozenset({"SUPPORT", "RESISTANCE"})
_DIRECTIONAL_SUPPORT_VALUES = frozenset({
    "SUPPORT",
    "ACTIVE_SUPPORT",
    "RECLAIMED_SUPPORT",
    "FLIPPED_TO_SUPPORT",
})
_DIRECTIONAL_RESISTANCE_VALUES = frozenset({
    "RESISTANCE",
    "ACTIVE_RESISTANCE",
    "RECLAIMED_RESISTANCE",
    "FLIPPED_TO_RESISTANCE",
})
_ZONE_SUPPORT_VALUES = frozenset({
    "ACTIVE_SUPPORT",
    "RECLAIMED_SUPPORT",
    "FLIPPED_TO_SUPPORT",
    "BROKEN_SUPPORT",
    "SUPPORT",
})
_ZONE_RESISTANCE_VALUES = frozenset({
    "ACTIVE_RESISTANCE",
    "RECLAIMED_RESISTANCE",
    "FLIPPED_TO_RESISTANCE",
    "BROKEN_RESISTANCE",
    "RESISTANCE",
})
_MISSING = object()


ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "role-lifecycle-kernel-semantic-v1",
    "kernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
    "causality": {
        "structuralEventAvailability": "confirmedAtMs <= analysisTimeMs",
        "reactionConfirmationAvailability": "resolvedAtMs <= analysisTimeMs",
        "futureEvidence": "EXCLUDED_AND_COUNTED",
        "sameTimestampOrdering": (
            "time,event-priority,event-name,canonical-event-json"
        ),
        "historicalBoundary": "evidenceTime < currentRoleSinceMs",
        "postRoleBoundary": "evidenceTime > currentRoleSinceMs",
        "transitionTimestampIsRetest": False,
    },
    "normalization": {
        "nativeDirectionalStates": [
            "SUPPORT",
            "RESISTANCE",
            "CONTESTED",
            "BROKEN",
            "UNRESOLVED",
        ],
        "directionalCompatibilitySupport": sorted(
            _DIRECTIONAL_SUPPORT_VALUES
        ),
        "directionalCompatibilityResistance": sorted(
            _DIRECTIONAL_RESISTANCE_VALUES
        ),
        "directionalOtherwise": "NONE",
        "zoneStateNormalizationIsDirectionalEvidence": False,
    },
    "successfulReactionCount": {
        "primaryWhenReactionHistoryPresent": (
            "COUNT(status == REACTION_CONFIRMED AND resolvedAtMs <= analysisTimeMs)"
        ),
        "fallbackWhenReactionHistoryAbsent": (
            "PRESENCE_AWARE successfulReactionCount; never reactionCount"
        ),
        "postRoleEpisodeTime": "touchAtMs; fallback resolvedAtMs",
    },
    "historicalInteraction": {
        "predicate": (
            "touchCountBeforeCurrentRole >= 1 OR "
            "reactionCountBeforeCurrentRole >= 1 OR "
            "breakCountBeforeCurrentRole >= 1 OR "
            "reclaimCountBeforeCurrentRole >= 1"
        ),
    },
    "roleTransition": {
        "eventMapping": {
            "ROLE_FLIPPED_TO_SUPPORT": "SUPPORT",
            "ROLE_FLIPPED_TO_RESISTANCE": "RESISTANCE",
            "SUPPORT_RECLAIM": "SUPPORT",
            "RESISTANCE_RECLAIM": "RESISTANCE",
        },
        "eventDerivedCausalRoleWinsSnapshotDisagreement": True,
        "currentRoleChangedPredicate": (
            "ANY_CAUSAL_MAPPED_FLIP_OR_RECLAIM_EVENT OR "
            "(NO_MAPPED_EVENT AND snapshotRole != originRole)"
        ),
        "reclaimOpensNewRoleEpisodeWhenRoleLabelIsUnchanged": True,
        "currentRoleSinceExplicitOverride": (
            "explicitCurrentRoleSinceMs <= analysisTimeMs AND "
            "(noMappedRoleEvent OR explicitCurrentRoleSinceMs == "
            "lastMappedRoleEventTimeMs)"
        ),
    },
    "invalidation": {
        "hardInvalidationPredicate": (
            "explicitHardInvalidation == true OR "
            "zoneState IN {BROKEN_SUPPORT,BROKEN_RESISTANCE} OR "
            "directionalState == BROKEN OR brokenWithoutReclaim"
        ),
        "brokenWithoutReclaimEventUniverse": [
            "*_BREAK",
            "*_RECLAIM",
            "ROLE_FLIPPED_TO_*",
        ],
        "brokenWithoutReclaimPredicate": (
            "LAST(causalLifecycleEvents ordered by frozen event ordering) "
            "matches *_BREAK"
        ),
        "emptyLifecycleEventUniverseIsBroken": False,
    },
    "stageOrder": list(ROLE_LIFECYCLE_STAGES),
    "stagePredicates": {
        "FAILED_CURRENT_ROLE": (
            "hardInvalidation OR currentRole == NONE"
        ),
        "FRESH_UNPROVEN": (
            "roleFlipCount == 0 AND successfulReactionCount == 0 "
            "AND touchCount <= 1"
        ),
        "NEW_ROLE_CONFIRMED": (
            "currentRoleChanged AND hasHistoricalInteraction "
            "AND reactionCountSinceCurrentRole >= 1"
        ),
        "NEW_ROLE_RETESTED": (
            "currentRoleChanged AND hasHistoricalInteraction "
            "AND touchCountSinceCurrentRole >= 1"
        ),
        "NEW_ROLE_UNCONFIRMED": (
            "currentRoleChanged AND hasHistoricalInteraction"
        ),
        "ESTABLISHED_CURRENT_ROLE": "otherwise",
    },
    "contestationPredicate": (
        "breakCount >= 3 AND roleFlipCount >= 2"
    ),
    "directionalContestedMeaning": (
        "PENDING_ROLE_RESOLUTION_NOT_HEAVY_CONTESTATION_BY_ITSELF"
    ),
    "resolutionPredicates": {
        "FAILED": "stage == FAILED_CURRENT_ROLE",
        "VALIDATED": (
            "stage IN {NEW_ROLE_CONFIRMED,ESTABLISHED_CURRENT_ROLE} AND "
            "directionalStateResolvesToRole(directionalState) == currentRole"
        ),
        "PENDING_VALIDATION": "otherwise",
    },
    "supportGeometry": {
        "insideZoneDistancePct": 0.0,
        "belowZoneSignedDistance": "(entryPrice - zoneHigh) / entryPrice * 100",
        "wrongSideSignedDistance": "(entryPrice - zoneLow) / entryPrice * 100 < 0",
        "maxDistancePct": 3.0,
        "failedStageRequiresActiveRole": False,
    },
    "selectorTieBreak": [
        "signedDistancePct ASC",
        "insideZone priority",
        "timeframePriority:1h=0,15m=1",
        "zoneId ASC",
    ],
}


def _canonical_hash(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH = _canonical_hash(
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST
)


# Additive identities.  Neither manifest mutates the frozen lifecycle stage
# predicates above; they version new provenance and selector eligibility only.
ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "role-episode-origin-semantic-v1",
    "version": ROLE_EPISODE_ORIGIN_VERSION,
    "decisionImpact": "SHADOW_ONLY",
    "productionConsumersAllowed": False,
    "baseLifecycleManifestHash": ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
    "baseLifecycleStageMutation": False,
    "values": ["FRESH_ORIGIN", "ROLE_FLIP", "RECLAIM", "CONTINUATION"],
    "eventSelection": "LAST_CAUSAL_MAPPED_ROLE_EVENT_BY_FROZEN_ORDER",
    "eventMapping": {
        "SUPPORT_RECLAIM|RESISTANCE_RECLAIM": "RECLAIM",
        "ROLE_FLIPPED_TO_SUPPORT|ROLE_FLIPPED_TO_RESISTANCE": "ROLE_FLIP",
    },
    "fallbackOrder": [
        "SNAPSHOT_ROLE_DIFFERS_FROM_ORIGIN",
        "FROZEN_FRESH_UNPROVEN_STAGE",
        "CONTINUATION",
    ],
    "historicalRoleEpisodePredicate": (
        "roleEpisodeOrigin IN {ROLE_FLIP,RECLAIM} OR "
        "hasHistoricalInteraction == true"
    ),
}
ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH = _canonical_hash(
    ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST
)

GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "geometric-support-selector-semantic-v3",
    "version": GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    "decisionImpact": "SHADOW_ONLY",
    "productionConsumersAllowed": False,
    "availabilityPredicate": "availableAtAnalysis is true",
    "unknownAvailability": "EXCLUDED_FAIL_CLOSED",
    "futureAvailability": "EXCLUDED_FAIL_CLOSED",
    "candidateCountField": "candidateCount",
    "candidateCountBoundary": (
        "0 <= signedDistancePct <= maxDistancePct"
    ),
    "geometryAndTieBreak": "UNCHANGED_FROM_SIGNED_DOWNSIDE_SUPPORT_V1",
    "conflictDimensions": [
        "roleLifecycleStage",
        "roleResolutionState",
        "contestationState",
        "roleEpisodeOrigin",
        "historicalRoleEpisode",
    ],
}
GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH = _canonical_hash(
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST
)


def directional_state_resolves_to_role(value: Any) -> str | None:
    """Normalize only an explicitly supplied directional-state value."""

    normalized = str(value or "").upper()
    if normalized in _DIRECTIONAL_SUPPORT_VALUES:
        return "SUPPORT"
    if normalized in _DIRECTIONAL_RESISTANCE_VALUES:
        return "RESISTANCE"
    return None


def zone_state_resolves_to_role(value: Any) -> str | None:
    """Normalize zone lifecycle geometry without granting validation."""

    normalized = str(value or "").upper()
    if normalized in _ZONE_SUPPORT_VALUES:
        return "SUPPORT"
    if normalized in _ZONE_RESISTANCE_VALUES:
        return "RESISTANCE"
    return None


def _time(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if isfinite(result) else None


def _nonnegative_int(value: Any) -> int | None:
    number = _number(value)
    if number is None or number < 0 or not number.is_integer():
        return None
    return int(number)


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    )


def _canonical_item(value: Mapping[str, Any]) -> str:
    try:
        return json.dumps(
            dict(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError):
        return repr(sorted((str(key), repr(item)) for key, item in value.items()))


def _event_priority(name: str) -> int:
    if name.endswith("_BREAK"):
        return 10
    if name.startswith("ROLE_FLIPPED_TO_") or name.endswith("_RECLAIM"):
        return 20
    if name.endswith("_TOUCH_STARTED"):
        return 30
    return 40


def _causal_structural_events(
    zone: Mapping[str, Any], analysis_time_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, int | str]]:
    raw = zone.get("structuralEvents", _MISSING)
    source = "STRUCTURAL_EVENTS" if _is_sequence(raw) else "DECLARED_COUNTERS"
    values = raw if _is_sequence(raw) else ()
    causal: list[dict[str, Any]] = []
    future = invalid = 0
    for item in values:
        if not isinstance(item, Mapping):
            invalid += 1
            continue
        timestamp = _time(item.get("confirmedAtMs"))
        if timestamp is None:
            invalid += 1
            continue
        if timestamp > analysis_time_ms:
            future += 1
            continue
        causal.append(dict(item))
    causal.sort(key=lambda item: (
        int(item["confirmedAtMs"]),
        _event_priority(str(item.get("event") or "")),
        str(item.get("event") or ""),
        _canonical_item(item),
    ))
    return causal, {
        "structuralCounterSource": source,
        "futureStructuralEventCountExcluded": future,
        "invalidStructuralEventCountExcluded": invalid,
    }


def _causal_reactions(
    zone: Mapping[str, Any], analysis_time_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, int | str | None]]:
    raw = zone.get("reactionHistory", _MISSING)
    history_present = _is_sequence(raw)
    values = raw if history_present else ()
    causal: list[dict[str, Any]] = []
    future = invalid = 0
    for item in values:
        if not isinstance(item, Mapping):
            invalid += 1
            continue
        if item.get("status") != "REACTION_CONFIRMED":
            continue
        resolved_at = _time(item.get("resolvedAtMs"))
        if resolved_at is None:
            invalid += 1
            continue
        if resolved_at > analysis_time_ms:
            future += 1
            continue
        causal.append(dict(item))
    causal.sort(key=lambda item: (
        int(item["resolvedAtMs"]),
        _time(item.get("touchAtMs")) or int(item["resolvedAtMs"]),
        str(item.get("role") or ""),
        _canonical_item(item),
    ))

    declared = (
        _nonnegative_int(zone.get("successfulReactionCount"))
        if "successfulReactionCount" in zone
        else None
    )
    if history_present:
        successful_count = len(causal)
        source = "CAUSAL_REACTION_HISTORY"
    elif declared is not None:
        successful_count = declared
        source = "EXPLICIT_SUCCESSFUL_REACTION_COUNT"
    else:
        successful_count = 0
        source = "UNAVAILABLE_DEFAULT_ZERO"
    return causal, {
        "successfulReactionCount": successful_count,
        "successfulReactionCountSource": source,
        "declaredSuccessfulReactionCount": declared,
        "successfulReactionCountMismatch": (
            history_present
            and declared is not None
            and declared != successful_count
        ),
        "futureReactionCountExcluded": future,
        "invalidReactionRecordCountExcluded": invalid,
    }


def _count_or_declared(
    zone: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    *,
    field: str,
    predicate: Any,
    event_source: str,
) -> int:
    if event_source == "STRUCTURAL_EVENTS":
        return sum(bool(predicate(str(item.get("event") or ""))) for item in events)
    return _nonnegative_int(zone.get(field)) or 0


def _origin_role(zone: Mapping[str, Any]) -> str | None:
    origin = str(zone.get("originKind") or "").upper()
    if origin == "LOW":
        return "SUPPORT"
    if origin == "HIGH":
        return "RESISTANCE"
    return None


def _snapshot_role(
    zone: Mapping[str, Any], explicit_timestamps: Mapping[str, Any],
) -> str | None:
    explicit = str(explicit_timestamps.get("currentRoleForLifecycle") or "").upper()
    if explicit in _ROLES:
        return explicit
    active = str(zone.get("activeRole") or "").upper()
    if active in _ROLES:
        return active
    return zone_state_resolves_to_role(zone.get("state"))


def _role_transition(
    zone: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    explicit_timestamps: Mapping[str, Any],
    analysis_time_ms: int,
) -> dict[str, Any]:
    origin_role = _origin_role(zone)
    current_role = origin_role
    previous_role = origin_role
    role_since = _time(zone.get("firstConfirmedAtMs"))
    transition = "ORIGINAL_ROLE"
    role_changed = False
    saw_role_event = False
    for item in events:
        name = str(item.get("event") or "")
        timestamp = int(item["confirmedAtMs"])
        target: str | None = None
        if name == "ROLE_FLIPPED_TO_SUPPORT":
            target = "SUPPORT"
            transition = "ROLE_FLIPPED_TO_SUPPORT"
        elif name == "ROLE_FLIPPED_TO_RESISTANCE":
            target = "RESISTANCE"
            transition = "ROLE_FLIPPED_TO_RESISTANCE"
        elif name == "SUPPORT_RECLAIM":
            target = "SUPPORT"
            transition = "SUPPORT_RECLAIM"
        elif name == "RESISTANCE_RECLAIM":
            target = "RESISTANCE"
            transition = "RESISTANCE_RECLAIM"
        if target is None:
            continue
        saw_role_event = True
        prior = current_role
        previous_role = prior
        current_role = target
        role_since = timestamp
        # A reclaim starts a new role episode even though the semantic role on
        # both sides of the broken interval has the same SUPPORT/RESISTANCE
        # label.  Literal previousRole != currentRole loses that transition.
        role_changed = True

    snapshot_role = _snapshot_role(zone, explicit_timestamps)
    if not saw_role_event:
        current_role = snapshot_role or current_role
        previous_role = origin_role
        role_changed = bool(
            current_role is not None
            and origin_role is not None
            and current_role != origin_role
        )
    elif snapshot_role is not None and snapshot_role != current_role:
        # Event-derived causal truth wins; expose disagreement for audit.
        pass

    explicit_since = _time(explicit_timestamps.get("currentRoleSinceMs"))
    if (
        explicit_since is not None
        and explicit_since <= analysis_time_ms
        and (not saw_role_event or explicit_since == role_since)
    ):
        role_since = explicit_since
    return {
        "originRole": origin_role,
        "currentRole": current_role,
        "previousRole": previous_role,
        "currentRoleSinceMs": role_since,
        "currentRoleChanged": role_changed,
        "roleTransitionType": transition,
        "snapshotRole": snapshot_role,
        "snapshotRoleDisagreesWithCausalEvents": bool(
            saw_role_event
            and snapshot_role is not None
            and snapshot_role != current_role
        ),
    }


def _reaction_episode_time(item: Mapping[str, Any]) -> int:
    return _time(item.get("touchAtMs")) or int(item["resolvedAtMs"])


def _split_counters(
    events: Sequence[Mapping[str, Any]],
    reactions: Sequence[Mapping[str, Any]],
    *,
    current_role: str | None,
    role_since_ms: int | None,
) -> tuple[dict[str, int | bool], dict[str, int | bool]]:
    if role_since_ms is None:
        historical = {
            "touchCountBeforeCurrentRole": 0,
            "reactionCountBeforeCurrentRole": 0,
            "breakCountBeforeCurrentRole": 0,
            "reclaimCountBeforeCurrentRole": 0,
            "hasHistoricalInteraction": False,
        }
        post = {
            "touchCountSinceCurrentRole": 0,
            "reactionCountSinceCurrentRole": 0,
            "breakCountSinceCurrentRole": 0,
            "reclaimCountSinceCurrentRole": 0,
            "currentRoleRetested": False,
            "currentRoleReacted": False,
        }
        return historical, post

    def before(name_suffix: str) -> int:
        return sum(
            str(item.get("event") or "").endswith(name_suffix)
            and int(item["confirmedAtMs"]) < role_since_ms
            for item in events
        )

    historical = {
        "touchCountBeforeCurrentRole": before("_TOUCH_STARTED"),
        "reactionCountBeforeCurrentRole": sum(
            _reaction_episode_time(item) < role_since_ms for item in reactions
        ),
        "breakCountBeforeCurrentRole": before("_BREAK"),
        "reclaimCountBeforeCurrentRole": before("_RECLAIM"),
    }
    historical["hasHistoricalInteraction"] = any(historical.values())

    role_prefix = f"{current_role}_" if current_role in _ROLES else ""
    post_touch = sum(
        bool(role_prefix)
        and str(item.get("event") or "") == f"{role_prefix}TOUCH_STARTED"
        and int(item["confirmedAtMs"]) > role_since_ms
        for item in events
    )
    post_reaction = sum(
        current_role in _ROLES
        and str(item.get("role") or "") == current_role
        and _reaction_episode_time(item) > role_since_ms
        for item in reactions
    )
    post_break = sum(
        bool(role_prefix)
        and str(item.get("event") or "") == f"{role_prefix}BREAK"
        and int(item["confirmedAtMs"]) > role_since_ms
        for item in events
    )
    post_reclaim = sum(
        bool(role_prefix)
        and str(item.get("event") or "") == f"{role_prefix}RECLAIM"
        and int(item["confirmedAtMs"]) > role_since_ms
        for item in events
    )
    post = {
        "touchCountSinceCurrentRole": post_touch,
        "reactionCountSinceCurrentRole": post_reaction,
        "breakCountSinceCurrentRole": post_break,
        "reclaimCountSinceCurrentRole": post_reclaim,
        "currentRoleRetested": post_touch >= 1,
        "currentRoleReacted": post_reaction >= 1,
    }
    return historical, post


def _broken_without_reclaim(events: Sequence[Mapping[str, Any]]) -> bool:
    lifecycle_events = [
        item for item in events
        if str(item.get("event") or "").endswith("_BREAK")
        or str(item.get("event") or "").endswith("_RECLAIM")
        or str(item.get("event") or "").startswith("ROLE_FLIPPED_TO_")
    ]
    return bool(
        lifecycle_events
        and str(lifecycle_events[-1].get("event") or "").endswith("_BREAK")
    )


def _role_episode_origin(
    transition: Mapping[str, Any],
    historical: Mapping[str, Any],
    *,
    stage: str,
) -> dict[str, Any]:
    """Classify episode provenance without changing frozen stage semantics."""

    transition_type = str(transition.get("roleTransitionType") or "")
    if transition_type in {"SUPPORT_RECLAIM", "RESISTANCE_RECLAIM"}:
        origin = "RECLAIM"
        evidence = "EXPLICIT_CAUSAL_RECLAIM_EVENT"
    elif transition_type in {
        "ROLE_FLIPPED_TO_SUPPORT", "ROLE_FLIPPED_TO_RESISTANCE",
    }:
        origin = "ROLE_FLIP"
        evidence = "EXPLICIT_CAUSAL_ROLE_FLIP_EVENT"
    elif transition.get("currentRoleChanged") is True:
        origin = "ROLE_FLIP"
        evidence = "SNAPSHOT_ROLE_DIFFERS_FROM_ORIGIN"
    elif stage == "FRESH_UNPROVEN":
        origin = "FRESH_ORIGIN"
        evidence = "FROZEN_FRESH_UNPROVEN_STAGE"
    else:
        origin = "CONTINUATION"
        evidence = "ORIGINAL_ROLE_CONTINUATION"
    return {
        "roleEpisodeOrigin": origin,
        "roleEpisodeOriginEvidence": evidence,
        "historicalRoleEpisode": bool(
            origin in {"ROLE_FLIP", "RECLAIM"}
            or historical.get("hasHistoricalInteraction") is True
        ),
        "roleEpisodeOriginVersion": ROLE_EPISODE_ORIGIN_VERSION,
        "roleEpisodeOriginSemanticManifestHash": (
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH
        ),
    }


def _support_geometry(
    zone: Mapping[str, Any], entry_price: float, current_role: str | None,
) -> dict[str, Any]:
    low, high, entry = (
        _number(zone.get("low")),
        _number(zone.get("high")),
        _number(entry_price),
    )
    if low is None or high is None or entry is None or entry <= 0 or low > high:
        return {
            "geometryValid": False,
            "insideZone": False,
            "signedDistancePct": None,
            "distancePct": None,
            "geometryRelation": "INVALID_GEOMETRY",
            "wrongSide": False,
            "geometricallyRelevantToDownsideSupport": False,
        }
    if low <= entry <= high:
        signed = 0.0
        inside = True
        relation = "INSIDE_ZONE"
    elif high < entry:
        signed = (entry - high) / entry * 100.0
        inside = False
        relation = "SUPPORT_BELOW_ENTRY"
    else:
        signed = (entry - low) / entry * 100.0
        inside = False
        relation = "WRONG_SIDE_ABOVE_ENTRY"
    wrong_side = signed < 0.0
    relevant = bool(current_role == "SUPPORT" and not wrong_side)
    return {
        "geometryValid": True,
        "insideZone": inside,
        "signedDistancePct": signed,
        "distancePct": abs(signed),
        "geometryRelation": relation,
        "wrongSide": wrong_side,
        "geometricallyRelevantToDownsideSupport": relevant,
    }


def evaluate_role_lifecycle(
    zone: Mapping[str, Any],
    *,
    analysis_time_ms: int,
    entry_price: float,
    explicit_timestamps: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one zone using evidence knowable at ``analysis_time_ms``."""

    if _time(analysis_time_ms) is None:
        raise ValueError("analysis_time_ms must be an integer epoch millisecond")
    explicit = explicit_timestamps or {}
    events, event_audit = _causal_structural_events(zone, analysis_time_ms)
    reactions, reaction_audit = _causal_reactions(zone, analysis_time_ms)
    transition = _role_transition(
        zone, events, explicit, analysis_time_ms
    )
    current_role = transition["currentRole"]
    role_since = transition["currentRoleSinceMs"]
    historical, post = _split_counters(
        events,
        reactions,
        current_role=current_role,
        role_since_ms=role_since,
    )

    event_source = str(event_audit["structuralCounterSource"])
    touch_count = _count_or_declared(
        zone, events, field="touchCount",
        predicate=lambda name: name.endswith("_TOUCH_STARTED"),
        event_source=event_source,
    )
    break_count = _count_or_declared(
        zone, events, field="breakCount",
        predicate=lambda name: name.endswith("_BREAK"),
        event_source=event_source,
    )
    reclaim_count = _count_or_declared(
        zone, events, field="reclaimCount",
        predicate=lambda name: name.endswith("_RECLAIM"),
        event_source=event_source,
    )
    role_flip_count = _count_or_declared(
        zone, events, field="roleFlipCount",
        predicate=lambda name: name.startswith("ROLE_FLIPPED_TO_"),
        event_source=event_source,
    )
    successful_reaction_count = int(reaction_audit["successfulReactionCount"])

    zone_state = str(zone.get("state") or "").upper()
    directional_state = str(zone.get("directionalState") or "").upper()
    broken_without_reclaim = _broken_without_reclaim(events)
    hard_invalidation = bool(
        zone.get("hardInvalidation") is True
        or zone_state in {"BROKEN_SUPPORT", "BROKEN_RESISTANCE"}
        or directional_state == "BROKEN"
        or broken_without_reclaim
    )

    if hard_invalidation or current_role is None:
        stage = "FAILED_CURRENT_ROLE"
    elif (
        role_flip_count == 0
        and successful_reaction_count == 0
        and touch_count <= 1
    ):
        stage = "FRESH_UNPROVEN"
    elif transition["currentRoleChanged"] and historical["hasHistoricalInteraction"]:
        if int(post["reactionCountSinceCurrentRole"]) >= 1:
            stage = "NEW_ROLE_CONFIRMED"
        elif int(post["touchCountSinceCurrentRole"]) >= 1:
            stage = "NEW_ROLE_RETESTED"
        else:
            stage = "NEW_ROLE_UNCONFIRMED"
    else:
        stage = "ESTABLISHED_CURRENT_ROLE"
    episode_origin = _role_episode_origin(
        transition, historical, stage=stage
    )

    contestation = (
        "HEAVILY_CONTESTED"
        if break_count >= 3 and role_flip_count >= 2
        else "NORMAL"
    )
    directional_role = directional_state_resolves_to_role(directional_state)
    if stage == "FAILED_CURRENT_ROLE":
        resolution = "FAILED"
    elif (
        stage in {"NEW_ROLE_CONFIRMED", "ESTABLISHED_CURRENT_ROLE"}
        and directional_role == current_role
    ):
        resolution = "VALIDATED"
    else:
        resolution = "PENDING_VALIDATION"

    available_at = _time(explicit.get("availableAtMs"))
    if available_at is None:
        available_at = _time(zone.get("firstConfirmedAtMs"))
    availability_timestamp_known = available_at is not None
    available_at_analysis = bool(
        availability_timestamp_known and available_at <= analysis_time_ms
    )
    availability_exclusion_reason = (
        None
        if available_at_analysis else (
            "UNKNOWN_AVAILABLE_AT_TIMESTAMP"
            if not availability_timestamp_known
            else "FUTURE_AVAILABILITY"
        )
    )
    geometry = _support_geometry(zone, entry_price, current_role)

    return {
        "kernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
        "semanticManifestHash": ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        "zoneId": zone.get("zoneId"),
        "timeframe": zone.get("timeframe"),
        **(
            {"researchLevelSource": zone.get("researchLevelSource")}
            if zone.get("researchLevelSource") is not None else {}
        ),
        **(
            {"historicalRegistryVersion": zone.get("historicalRegistryVersion")}
            if zone.get("historicalRegistryVersion") is not None else {}
        ),
        "analysisTimeMs": analysis_time_ms,
        "availableAtMs": available_at,
        "availabilityTimestampKnown": availability_timestamp_known,
        "availableAtAnalysis": available_at_analysis,
        "availabilityExclusionReason": availability_exclusion_reason,
        **transition,
        **episode_origin,
        "zoneState": zone.get("state"),
        "directionalState": zone.get("directionalState"),
        "directionalStateResolvedRole": directional_role,
        "roleLifecycleStage": stage,
        "contestationState": contestation,
        "roleResolutionState": resolution,
        "hardInvalidation": hard_invalidation,
        "brokenWithoutReclaim": broken_without_reclaim,
        "touchCount": touch_count,
        "successfulReactionCount": successful_reaction_count,
        "breakCount": break_count,
        "reclaimCount": reclaim_count,
        "roleFlipCount": role_flip_count,
        **historical,
        **post,
        "historicalCounters": {
            key: value for key, value in historical.items()
            if key != "hasHistoricalInteraction"
        },
        "postRoleCounters": {
            key: value for key, value in post.items()
            if key not in {"currentRoleRetested", "currentRoleReacted"}
        },
        "geometry": geometry,
        **event_audit,
        **reaction_audit,
        "causalStructuralEventCount": len(events),
        "causalConfirmedReactionCount": len(reactions),
        "actionable": False,
        "researchOnly": True,
    }


def _selector_key(item: Mapping[str, Any]) -> tuple[float, int, int, str]:
    geometry = item["geometry"]
    timeframe_priority = {"1h": 0, "15m": 1}.get(str(item.get("timeframe")), 99)
    return (
        float(geometry["signedDistancePct"]),
        0 if geometry["insideZone"] else 1,
        timeframe_priority,
        str(item.get("zoneId") or ""),
    )


def select_nearest_geometric_support(
    levels: Sequence[Mapping[str, Any]], *, max_distance_pct: float = 3.0,
) -> dict[str, Any]:
    """Select signed downside support without using ``activeRole``."""

    maximum = _number(max_distance_pct)
    if maximum is None or maximum < 0:
        raise ValueError("max_distance_pct must be finite and non-negative")
    level_values = [dict(item) for item in levels if isinstance(item, Mapping)]
    unknown_availability = [
        item for item in level_values
        if item.get("availableAtAnalysis") is not True
        and (
            item.get("availabilityTimestampKnown") is False
            or item.get("availableAtAnalysis") is None
        )
    ]
    future_availability = [
        item for item in level_values
        if item.get("availableAtAnalysis") is False
        and item.get("availabilityTimestampKnown") is not False
    ]
    candidates = [
        item for item in level_values
        if item.get("availableAtAnalysis") is True
        and item.get("currentRole") == "SUPPORT"
        and isinstance(item.get("geometry"), Mapping)
        and item["geometry"].get("geometryValid") is True
        and item["geometry"].get("wrongSide") is False
        and _number(item["geometry"].get("signedDistancePct")) is not None
        and 0.0 <= float(item["geometry"]["signedDistancePct"]) <= maximum
    ]
    candidates.sort(key=_selector_key)
    selected = candidates[0] if candidates else None
    alternate = candidates[1] if len(candidates) > 1 else None

    by_timeframe: dict[str, dict[str, Any] | None] = {}
    for timeframe in ("15m", "1h"):
        values = [item for item in candidates if item.get("timeframe") == timeframe]
        by_timeframe[timeframe] = values[0] if values else None

    conflict_reasons: list[str] = []
    if selected is not None and alternate is not None:
        for field in (
            "roleLifecycleStage", "roleResolutionState", "contestationState",
            "roleEpisodeOrigin", "historicalRoleEpisode",
        ):
            if selected.get(field) != alternate.get(field):
                conflict_reasons.append(field)

    reachability: dict[str, dict[str, int | bool]] = {}
    for stage in ROLE_LIFECYCLE_STAGES:
        count = sum(item.get("roleLifecycleStage") == stage for item in candidates)
        reachability[stage] = {
            "reachableBySelector": count > 0,
            "N": count,
        }

    def compact(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if item is None:
            return None
        geometry = item["geometry"]
        return {
            "zoneId": item.get("zoneId"),
            "timeframe": item.get("timeframe"),
            **(
                {"researchLevelSource": item.get("researchLevelSource")}
                if item.get("researchLevelSource") is not None else {}
            ),
            **(
                {
                    "historicalRegistryVersion": item.get(
                        "historicalRegistryVersion"
                    )
                }
                if item.get("historicalRegistryVersion") is not None else {}
            ),
            "signedDistancePct": geometry.get("signedDistancePct"),
            "distancePct": geometry.get("distancePct"),
            "insideZone": geometry.get("insideZone"),
            "availableAtMs": item.get("availableAtMs"),
            "availabilityTimestampKnown": item.get(
                "availabilityTimestampKnown"
            ),
            "availableAtAnalysis": item.get("availableAtAnalysis"),
            "roleEpisodeOrigin": item.get("roleEpisodeOrigin"),
            "roleEpisodeOriginEvidence": item.get(
                "roleEpisodeOriginEvidence"
            ),
            "historicalRoleEpisode": item.get("historicalRoleEpisode"),
            "roleEpisodeOriginVersion": item.get("roleEpisodeOriginVersion"),
            "roleEpisodeOriginSemanticManifestHash": item.get(
                "roleEpisodeOriginSemanticManifestHash"
            ),
            "roleLifecycleStage": item.get("roleLifecycleStage"),
            "contestationState": item.get("contestationState"),
            "roleResolutionState": item.get("roleResolutionState"),
            "currentRole": item.get("currentRole"),
        }

    selected_compact = compact(selected)
    alternate_compact = compact(alternate)
    tf15 = compact(by_timeframe["15m"])
    tf1h = compact(by_timeframe["1h"])
    return {
        "selectorVersion": GEOMETRIC_SUPPORT_SELECTOR_VERSION,
        "selectorSemanticManifestHash": (
            GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH
        ),
        "availabilityPredicate": "availableAtAnalysis is true",
        "maxDistancePct": maximum,
        "selectedSupport": selected_compact,
        "selectedSupportId": (
            None if selected_compact is None else selected_compact["zoneId"]
        ),
        "selectedSupportStage": (
            None if selected_compact is None
            else selected_compact["roleLifecycleStage"]
        ),
        "candidateCount": len(candidates),
        "unknownAvailabilityExcludedCount": len(unknown_availability),
        "unknownAvailabilityExcludedZoneIds": sorted(
            str(item.get("zoneId")) for item in unknown_availability
            if item.get("zoneId") is not None
        ),
        "futureAvailabilityExcludedCount": len(future_availability),
        "futureAvailabilityExcludedZoneIds": sorted(
            str(item.get("zoneId")) for item in future_availability
            if item.get("zoneId") is not None
        ),
        "alternateNearestSupport": alternate_compact,
        "alternateNearestSupportId": (
            None if alternate_compact is None else alternate_compact["zoneId"]
        ),
        "alternateNearestSupportClass": (
            None if alternate_compact is None
            else alternate_compact["roleLifecycleStage"]
        ),
        "supportContextConflict": bool(conflict_reasons),
        "supportContextConflictFields": conflict_reasons,
        "nearestSupport15m": tf15,
        "nearestSupport15mId": None if tf15 is None else tf15["zoneId"],
        "nearestSupport15mDistancePct": (
            None if tf15 is None else tf15["signedDistancePct"]
        ),
        "nearestSupport15mStage": (
            None if tf15 is None else tf15["roleLifecycleStage"]
        ),
        "nearestSupport1h": tf1h,
        "nearestSupport1hId": None if tf1h is None else tf1h["zoneId"],
        "nearestSupport1hDistancePct": (
            None if tf1h is None else tf1h["signedDistancePct"]
        ),
        "nearestSupport1hStage": (
            None if tf1h is None else tf1h["roleLifecycleStage"]
        ),
        "reachabilityByStage": reachability,
        "candidateZoneIdsInOrder": [item.get("zoneId") for item in candidates],
    }


def evaluate_snapshot_role_lifecycle(
    native_snapshot: Mapping[str, Any],
    *,
    analysis_time_ms: int,
    entry_price: float,
    max_distance_pct: float = 3.0,
    zone_timestamps_by_id: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate all 15m/1h native zones and their support selector once."""

    levels: list[dict[str, Any]] = []
    timeframes = native_snapshot.get("timeframes")
    if not isinstance(timeframes, Mapping):
        timeframes = {}
    for timeframe in ("15m", "1h"):
        tf = timeframes.get(timeframe)
        support_resistance = (
            tf.get("supportResistance") if isinstance(tf, Mapping) else None
        )
        if not isinstance(support_resistance, Mapping):
            continue
        zones = support_resistance.get("zones")
        if not _is_sequence(zones):
            continue
        for raw_zone in zones:
            if not isinstance(raw_zone, Mapping):
                continue
            zone = dict(raw_zone)
            zone.setdefault("timeframe", timeframe)
            zone_id = str(zone.get("zoneId") or "")
            levels.append(evaluate_role_lifecycle(
                zone,
                analysis_time_ms=analysis_time_ms,
                entry_price=entry_price,
                explicit_timestamps=(zone_timestamps_by_id or {}).get(zone_id),
            ))
    selector = select_nearest_geometric_support(
        levels, max_distance_pct=max_distance_pct
    )
    return {
        "kernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
        "semanticManifestHash": ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        "analysisTimeMs": analysis_time_ms,
        "entryPrice": entry_price,
        "levels": levels,
        "selector": selector,
        "actionable": False,
        "researchOnly": True,
    }


class RoleLifecycleKernel:
    """Namespaced API used by both research export and policy observation."""

    version = ROLE_LIFECYCLE_KERNEL_VERSION
    semantic_manifest = ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST
    semantic_manifest_hash = ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH

    @staticmethod
    def evaluate(
        zone: Mapping[str, Any],
        *,
        analysis_time_ms: int,
        entry_price: float,
        explicit_timestamps: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return evaluate_role_lifecycle(
            zone,
            analysis_time_ms=analysis_time_ms,
            entry_price=entry_price,
            explicit_timestamps=explicit_timestamps,
        )

    @staticmethod
    def evaluate_snapshot(
        native_snapshot: Mapping[str, Any],
        *,
        analysis_time_ms: int,
        entry_price: float,
        max_distance_pct: float = 3.0,
        zone_timestamps_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return evaluate_snapshot_role_lifecycle(
            native_snapshot,
            analysis_time_ms=analysis_time_ms,
            entry_price=entry_price,
            max_distance_pct=max_distance_pct,
            zone_timestamps_by_id=zone_timestamps_by_id,
        )


__all__ = [
    "CONTESTATION_STATES",
    "GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST",
    "GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH",
    "GEOMETRIC_SUPPORT_SELECTOR_VERSION",
    "ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST",
    "ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH",
    "ROLE_LIFECYCLE_KERNEL_VERSION",
    "ROLE_LIFECYCLE_STAGES",
    "ROLE_RESOLUTION_STATES",
    "ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST",
    "ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH",
    "ROLE_EPISODE_ORIGIN_VERSION",
    "RoleLifecycleKernel",
    "directional_state_resolves_to_role",
    "evaluate_role_lifecycle",
    "evaluate_snapshot_role_lifecycle",
    "select_nearest_geometric_support",
    "zone_state_resolves_to_role",
]
