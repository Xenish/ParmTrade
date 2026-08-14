from __future__ import annotations

import hashlib
import json
from typing import Any


ROLE_LIFECYCLE_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "role-lifecycle-semantic-freeze-v0.7",
    "timestampBoundaryPolicy": {
        "historical": "EVENT_TIME_LT_CURRENT_ROLE_SINCE",
        "postCurrentRole": "EVENT_TIME_GT_CURRENT_ROLE_SINCE",
        "transitionTimestampIsRetest": False,
    },
    "successfulReactionCount": (
        "COUNT_REACTION_HISTORY_STATUS_REACTION_CONFIRMED"
    ),
    "historicalInteraction": {
        "operator": "OR",
        "predicates": [
            "TOUCH_COUNT_BEFORE_CURRENT_ROLE_GE_1",
            "REACTION_COUNT_BEFORE_CURRENT_ROLE_GE_1",
            "BREAK_COUNT_BEFORE_CURRENT_ROLE_GE_1",
            "RECLAIM_COUNT_BEFORE_CURRENT_ROLE_GE_1",
        ],
    },
    "roleClasses": [
        "FRESH_UNPROVEN",
        "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
        "HISTORICAL_LEVEL_NEW_ROLE_RETESTED",
        "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED",
        "ESTABLISHED_CURRENT_ROLE",
        "HEAVILY_CONTESTED",
        "FAILED_CURRENT_ROLE",
    ],
    "freshPredicate": {
        "roleFlipCountEq": 0,
        "successfulReactionCountEq": 0,
        "touchCountLte": 1,
    },
    "heavyContestationPredicateV0": (
        "DIRECTIONAL_STATE_CONTESTED_OR_BREAK_COUNT_GE_3_AND_ROLE_FLIP_COUNT_GE_2"
    ),
    "failedPredicateV0": (
        "NO_CURRENT_ROLE_OR_BROKEN_ZONE_STATE_OR_NO_ACTIVE_ROLE"
    ),
}

# Additive overlay.  The V0 manifest above is an immutable compatibility
# identity and must not be edited when kernel research evolves.
KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "kernel-directional-research-v1",
    "decisionImpact": "SHADOW_ONLY",
    "productionConsumersAllowed": False,
    "legacyCompatibilityFreeze": {
        "fields": [
            "roleLifecycleClass",
            "directionalEligibleShadowV2",
            "directionalConfidenceShadow",
        ],
        "classifier": "V0_PREVIOUS_ROLE_LABEL_COMPARISON",
        "newRolePredicate": "previousRole != currentRole",
        "mutationPolicy": "FROZEN_NO_KERNEL_BACKFILL",
    },
    "kernelDirectionalResearch": {
        "source": "SHARED_ROLE_LIFECYCLE_KERNEL",
        "fields": [
            "kernelDirectionalEligible",
            "kernelDirectionalConfidence",
            "kernelSupportLifecycleStage",
            "kernelRoleResolutionState",
            "kernelContestationState",
        ],
        "sameRoleReclaimStartsNewEpisode": True,
        "eligibilityByStage": {
            "FRESH_UNPROVEN": False,
            "NEW_ROLE_UNCONFIRMED": True,
            "NEW_ROLE_RETESTED": True,
            "NEW_ROLE_CONFIRMED": True,
            "ESTABLISHED_CURRENT_ROLE": True,
            "FAILED_CURRENT_ROLE": False,
        },
        "confidenceByStage": {
            "FRESH_UNPROVEN": "LOW",
            "NEW_ROLE_UNCONFIRMED": "LOW",
            "NEW_ROLE_RETESTED": "MEDIUM",
            "NEW_ROLE_CONFIRMED": "HIGH",
            "ESTABLISHED_CURRENT_ROLE": (
                "HIGH_IF_KERNEL_CURRENT_ROLE_REACTED_ELSE_MEDIUM"
            ),
            "FAILED_CURRENT_ROLE": "NONE",
        },
        "heavyContestationOverride": {
            "eligible": False,
            "confidence": "LOW",
        },
        "roleResolutionStateIsTelemetryNotEligibilityGate": True,
    },
    "csvExport": {
        "source": "roleLifecycleContext.nearestGeometricSupport",
        "legacyColumnsPreserved": True,
        "canonicalKernelColumns": [
            "roleLifecycleStage",
            "roleResolutionState",
            "contestationState",
            "kernelRoleTransitionType",
        ],
    },
}

# Separate additive identity for extended 1h S/R memory.  This does not provide
# an extended 15m registry: 15m local structure remains bounded by the recent
# research horizon.  Keeping this out of the frozen V0 research manifest makes
# compatibility drift explicit.
HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "historical-level-registry-semantic-v1",
    "decisionImpact": "SHADOW_ONLY",
    "productionConsumersAllowed": False,
    "timeframes": ["1h"],
    "build": {
        "input": "STRICTLY_CLOSED_EXTENDED_1H_CANDLES",
        "subsystems": ["PIVOT_DETECTION", "SUPPORT_RESISTANCE_REPLAY"],
        "excludedSubsystems": [
            "FVG", "LIQUIDITY", "PRODUCTION_PROJECTION", "SCANNER_POLICY"
        ],
        "pointInTime": "candle.closeTimeMs < analysisTimeMs",
        "gapPolicy": "ERROR_NATIVE_FALLBACK",
    },
    "merge": {
        "order": [
            "HISTORICAL_REGISTRY", "RECENT_NATIVE_SR", "ROLE_LIFECYCLE_KERNEL"
        ],
        "dedupPriority": ["EXACT_ZONE_ID", "SHARED_PIVOT_ID"],
        "duplicateWinner": "HISTORICAL_REGISTRY_FULL_HISTORY_EPISODE",
        "nativeSnapshotMutation": False,
    },
    "cache": "BOUNDED_EXACT_COMPLETED_CANDLE_PREFIX",
}

FROZEN_HYPOTHESIS_IDS = (
    "H-MS1",
    "H-MS2",
    "H-MS3",
    "H-MS4",
    "H-MS5-EDGE",
    "H-MS5-PRICE_DISCOVERY",
    "H-R1",
    "H-R2",
    "H-R3",
    "H-R4",
    "H-R5",
)

MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST: dict[str, Any] = {
    "schemaVersion": "market-structure-research-semantic-freeze-v0.9",
    "decisionImpact": "SHADOW_ONLY",
    "productionConsumersAllowed": False,
    "roleLifecycle": ROLE_LIFECYCLE_SEMANTIC_MANIFEST,
    "frozenHypothesisIds": list(FROZEN_HYPOTHESIS_IDS),
    "causality": {
        "candleOpenTime": "STRICTLY_BEFORE_ANALYSIS_TIME",
        "coverageEnd": "LTE_ANALYSIS_TIME",
        "futureLeakageStatus": "ERROR_SHADOW_ONLY",
    },
}


def semantic_manifest_hash() -> str:
    payload = json.dumps(
        MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH = semantic_manifest_hash()


def _kernel_directional_manifest_hash() -> str:
    payload = json.dumps(
        KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH = (
    _kernel_directional_manifest_hash()
)


def _historical_level_registry_manifest_hash() -> str:
    payload = json.dumps(
        HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH = (
    _historical_level_registry_manifest_hash()
)
