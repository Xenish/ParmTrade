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

