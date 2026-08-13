"""Pre-registration contract for the next untouched role-policy validation.

Sample-count fields deliberately remain null until a discovery/pilot cluster
power run is frozen.  This is a safety lock, not missing runtime behavior: the
untouched dataset must not be opened and no evidence gate can pass while those
fields are null.
"""

from __future__ import annotations

import hashlib
import json

from .validation import ACTION_SPECIFIC_ENDPOINTS, PRIMARY_ENFORCEMENT_HYPOTHESES


ROLE_POLICY_EVIDENCE_MANIFEST_VERSION = "role-policy-evidence-prereg-v1.5.0"
ROLE_POLICY_EVIDENCE_MANIFEST = {
    "manifestVersion": ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
    "validationSchemaVersion": "role-policy-validation-v1.5.0",
    "episodeSchemaVersion": "role-policy-episode-v1.4.0",
    "outcomeSchemaVersion": "role-policy-counterfactual-outcome-v1.3.0",
    "liveStoreIdentity": {
        "candidateObservationVersionRequired": True,
        "marketEpisodeIdentityVersion": (
            "CANONICAL_BASE_LIFECYCLE_SIGNAL_ID_TIME_PRICE_V2"
        ),
    },
    "causalObservationClock": {
        "currentSource": "analysisTimeMs",
        "explicitCandidateObservationTimeHasPriority": True,
        "signalTimeIsMarketEpisodeAnchorOnly": True,
        "legacySignalTimeFallbackEvidenceEligible": False,
        "batchRequiresObservationTimeEqualsEffectiveTime": True,
        "liveRequiresObservationTimeNotAfterEvaluationTime": True,
    },
    "causalObservationPrice": {
        "batchPrimary": (
            "analysisPrice WHEN observationTimeMs == batchEffectiveTimeMs"
        ),
        "batchCurrentPriceNeverOverridesAlignedAnalysisPrice": True,
        "livePrimary": "currentPrice",
        "liveFallback": "analysisPrice",
        "pathEventSourceField": "policyObservationPriceSource",
        "entryTimePriceAlignmentRequired": (
            "currentPriceObservedAtMs == candidateObservationTimeMs"
        ),
        "currentLiveRefreshDoesNotPersistAtomicPriceTime": True,
        "missingExactPriceTimestampEvidenceEligible": False,
    },
    "canonicalSignalAnchor": {
        "requiresPersistedMarketEpisodeSignalIdentity": True,
        "requiresSignalTimeAndPriceMatchCanonicalHistory": True,
        "requiresCanonicalSignalTimeLteFirstObservation": True,
        "policyObservationLagMsPersisted": True,
        "futureSignalAnchorEvidenceEligible": False,
    },
    "liveNonGridForceWatchOutcome": {
        "entryAnchorMayBeScannerAnalysisTime": True,
        "silentRoundingAllowed": False,
        "15mCandleHighLowMayIncludePreEntryPath": True,
        "withoutIntrabarData": "POLICY_OUTCOME_CENSORED",
        "censorReason": "NON_GRID_ENTRY_REQUIRES_INTRABAR_MARKET_DATA",
        "liveEvidenceEligible": False,
        "livePromotionBlocked": True,
        "telemetryPersistenceRequired": True,
    },
    "status": "AWAITING_FROZEN_CLUSTER_POWER_REQUIREMENTS",
    "enforcementAllowed": False,
    "untouchedValidationMayOpen": False,
    "primaryHypotheses": list(PRIMARY_ENFORCEMENT_HYPOTHESES),
    "actionSpecificEndpoints": ACTION_SPECIFIC_ENDPOINTS,
    "statistics": {
        "familyAlpha": 0.05,
        "power": 0.80,
        "minimumDetectableEffectPercentagePoints": 5.0,
        "multipleTestingAdjustment": "HOLM",
        "bootstrapIterations": 10_000,
        "primaryCluster": "symbol",
        "sensitivityCluster": "symbol-day",
        "forceWatchPowerDesign": "PAIRED_EPISODE_EMPIRICAL_CLUSTER_SIMULATION",
        "rejectPowerDesign": "CLUSTER_DESIGN_EFFECT_OR_EMPIRICAL_CLUSTER_SIMULATION",
    },
    "frozenEvidenceCounts": {
        "requiredDecisiveN": None,
        "requiredUniqueSymbolN": None,
        "requiredUniqueSymbolDayN": None,
        "freezeSource": "DISCOVERY_OR_PILOT_ONLY",
        "recalculationAfterUntouchedOpenAllowed": False,
        "rejectComparatorArm": {
            "requiredDecisiveN": None,
            "requiredUniqueSymbolN": None,
            "requiredUniqueSymbolDayN": None,
            "missingRequirementBlocksPromotion": True,
        },
    },
    "coverage": {
        "offlineHardMinimum": 0.95,
        "offlineTarget": "100_PERCENT_OF_ELIGIBLE_NON_CENSORED",
        "liveCanaryHardMinimum": 0.80,
    },
    "temporalStability": {
        "blockDays": 4,
        "minimumDecisiveNPerEligibleBlock": 20,
        "promotionFailsAtOppositeSupportedBlockCount": 2,
    },
    "comparators": [
        "ESTABLISHED_CURRENT_ROLE",
        "ALL_APPLICABLE_CANDIDATES",
        "LEGACY_PASS_THROUGH_COHORT",
    ],
    "legacyPassThroughComparator": {
        "currentStatus": "UNAVAILABLE_UNTIL_FROZEN_EXACT_DEFINITION",
        "exactDefinition": None,
        "requiredRowTag": None,
        "promotionBlockedUntilDefinitionFrozen": True,
        "definitionMustBeFrozenBeforeUntouchedOpen": True,
    },
    "rejectInterventionScope": {
        "scope": "ADMISSION_ONLY",
        "exactAdmissionPredicate": (
            "canonicalSignalAnchorStatus=BOUND_TO_HISTORY AND "
            "policyObservationLagMs=0 AND timing=VALID AND price=VALID "
            "AND admission selector=SELECTED with selected stage"
        ),
        "allApplicableComparatorUsesExactAdmissionPredicate": True,
        "laggedFirstFailedObservationUse": (
            "DYNAMIC_OR_LATE_TELEMETRY_ONLY_NOT_ADMISSION_EVIDENCE"
        ),
        "forceWatchPairedCohortRequiresZeroAdmissionLag": False,
        "dynamicEligibilityLossEvidenceReusableForAdmission": False,
        "dynamicFailedObservationTelemetry": (
            "POST_ADMISSION_PLUS_LATE_DISCOVERED_FAILED_OBSERVATIONS"
        ),
    },
    "promotion": {
        "classByClass": True,
        "crossClassEvidenceReuseAllowed": False,
        "currentStatus": "NO_CLASS_PROMOTED",
    },
}


ROLE_POLICY_EVIDENCE_MANIFEST_HASH = hashlib.sha256(
    json.dumps(
        ROLE_POLICY_EVIDENCE_MANIFEST,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
).hexdigest()


__all__ = [
    "ROLE_POLICY_EVIDENCE_MANIFEST",
    "ROLE_POLICY_EVIDENCE_MANIFEST_HASH",
    "ROLE_POLICY_EVIDENCE_MANIFEST_VERSION",
]
