"""Shared causal timestamp aliases for raw and compact MarketStructure paths."""
from __future__ import annotations


MARKET_STRUCTURE_TEMPORAL_KEYS = frozenset({
    "analysisTimeMs",
    "pivot_time_ms", "confirmed_at_ms",
    "firstConfirmedAtMs", "lastUpdatedAtMs", "lastTouchTimeMs",
    "lastBreakTimeMs", "lastReclaimTimeMs",
    "createdFromAOpenTimeMs", "createdFromBOpenTimeMs",
    "createdFromCOpenTimeMs", "availableAtMs",
    "firstMitigationTimeMs", "fullyMitigatedAtMs", "invalidatedAtMs",
    "directionalStateSinceMs", "firstSeenAtMs", "firstSeenAt",
    "lastInteractionAtMs", "lastInteractionAt", "lastRoleFlipTimeMs",
    "lastDirectionalValidationAtMs", "atMs",
    "validatedAtMs", "firstTouchAtMs",
    "touchAtMs", "touchAt", "touchSourceBarOpenTimeMs",
    "touchSourceBarCloseTimeMs", "resolvedAtMs", "resolvedAt",
    "resolutionSourceBarOpenTimeMs", "resolutionSourceBarCloseTimeMs",
    "sourceBarOpenTimeMs", "sourceBarCloseTimeMs", "confirmedAtMs",
    "sourceBarOpenTime", "sourceBarCloseTime", "confirmedAt",
    "observedAtMs", "followThroughAvailableAtMs",
    "originAnchorPivotTimeMs", "eventTimeMs",
})


def is_market_structure_temporal_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    if key in MARKET_STRUCTURE_TEMPORAL_KEYS:
        return True
    lowered = key.lower()
    return lowered.endswith("timems") or lowered.endswith("atms")
