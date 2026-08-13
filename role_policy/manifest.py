"""Machine-readable semantic freeze for the OBSERVE role-policy core."""

from __future__ import annotations

import hashlib
import json

from .policy import CONSUMER_SCOPE, POLICY_MODE, POLICY_VERSION
from .validation import (
    ACTION_SPECIFIC_ENDPOINTS,
    DEFAULT_BOOTSTRAP_ITERATIONS,
    DEFAULT_MINIMUM_DECISIVE_N_PER_FOUR_DAY_BLOCK,
    LIVE_CANARY_MIN_OUTCOME_COVERAGE,
    OFFLINE_VALIDATION_MIN_OUTCOME_COVERAGE,
    PRIMARY_ENFORCEMENT_HYPOTHESES,
)


ROLE_POLICY_OBSERVE_MANIFEST = {
    "policyVersion": POLICY_VERSION,
    "mode": POLICY_MODE,
    "consumerScope": CONSUMER_SCOPE,
    "enforcementAllowed": False,
    "decisionContract": {
        "stages": {
            "ESTABLISHED_CURRENT_ROLE": "PASS",
            "NEW_ROLE_CONFIRMED": "PASS",
            "NEW_ROLE_RETESTED": "PASS",
            "NEW_ROLE_UNCONFIRMED": "FORCE_WATCH",
            "FRESH_UNPROVEN": "FORCE_WATCH",
            "FAILED_CURRENT_ROLE": "REJECT",
        },
        "heavilyContested": "OBSERVE_ONLY",
        "effectiveDecision": "PASS_THROUGH",
        "gateInvariant": (
            "IF evidenceGateStatus != PASSED "
            "THEN effectiveDecision = PASS_THROUGH"
        ),
        "observeInvariant": "effectiveDecision = PASS_THROUGH",
        "evidenceGateIdentity": "CLASS_SPECIFIC_PRIMARY_HYPOTHESIS",
        "genericActionGateFallbackAllowed": False,
    },
    "episodeContract": {
        "candidateObservationVersionIdentityRequired": True,
        "marketEpisodeIdentityVersion": (
            "CANONICAL_BASE_LIFECYCLE_SIGNAL_ID_TIME_PRICE_V2"
        ),
        "maximumHypotheticalEntries": 1,
        "maximumDelayedOutcomes": 1,
        "policyPassIsEntry": False,
        "entryRequires": ["POLICY_PASS", "RAW_STATUS_CONFIRMED"],
        "forceWatchBaselineEntry": (
            "FIRST(desiredDecision=FORCE_WATCH AND rawStatus=CONFIRMED "
            "AND hypotheticalEntryAbsent)"
        ),
        "forceWatchPrimaryEndpoint": (
            "DELAYED_MINUS_FIRST_FORCE_WATCH_BLOCK_TP3_FIRST_RATE"
        ),
        "canonicalOriginalEntryOutcomeRole": (
            "STATIC_OPPORTUNITY_TELEMETRY_ONLY"
        ),
        "forceWatchBaselineFallbackAllowed": False,
        "watchDurationDefinition": (
            "firstPolicyPassAtMs-firstForceWatchBlockAtMs"
        ),
        "timeToHypotheticalEntryDefinition": (
            "firstHypotheticalEntryAtMs-firstForceWatchBlockAtMs"
        ),
        "postReleaseWaitDefinition": (
            "firstHypotheticalEntryAtMs-firstPolicyPassAtMs"
        ),
        "postEntryWindowMs": 14_400_000,
        "postEntryTrackingIndependentOfScannerClosure": True,
        "liveOutcomePendingWhilePathOpenWithoutEntry": True,
        "activeAdmissionRejectOriginalOutcomeMaturesAtSignalPlus4h": True,
        "liveCompleteOutcomeReuseRequiresExactPathAnchors": True,
        "nonGridEntryOutcomeContract": {
            "silentRoundToCandleBoundaryAllowed": False,
            "15mOnlyDataStatus": "INTRABAR_MARKET_DATA_REQUIRED",
            "outcomeStatus": "POLICY_OUTCOME_CENSORED",
            "liveEvidenceEligible": False,
            "telemetryStillPersisted": True,
        },
        "prePolicyPassPathQualityFields": (
            "prePolicyPassPathStatus",
            "prePolicyPassPathReason",
            "prePolicyPassExpectedCandleCount",
            "prePolicyPassEvaluatedCandleCount",
        ),
        "prePolicyPassUnavailableTouchFlags": "NULL",
        "forceWatchCounterfactualCompleteRequiresPrePolicyPassComplete": True,
        "naturalNeverReleaseDistinctFromEndDataCensoring": True,
        "policyReleaseDistinctFromHypotheticalEntry": True,
        "policyReleaseRequires": "POST_BLOCK_PASS_DECISION",
        "policyReleaseRawStatusConstraint": "NONE",
        "hypotheticalEntryRequires": "PASS_DECISION_AND_RAW_CONFIRMED",
        "genericNoBlockPassRequiresForEntry": "RAW_CONFIRMED",
        "preBlockPassRawWatchIsRelease": False,
        "preBlockPassRawConfirmedMayEnterGenericPath": True,
        "releaseSupportIdentityField": "supportIdAtFirstForceWatchBlock",
        "sameSupportAtReleaseComparator": "supportIdAtFirstForceWatchBlock",
        "wouldNeverReleaseField": "NO_POLICY_PASS_BEFORE_NATURAL_CLOSE",
        "wouldNeverEnterField": "NO_HYPOTHETICAL_ENTRY_BEFORE_NATURAL_CLOSE",
        "pathEventAuditFields": (
            "evidenceGateHypothesisId",
            "evidenceGateStatus",
            "evidenceGateVersion",
            "effectiveDecision",
            "policyStatusCap",
            "policyVersion",
            "policyMode",
            "consumerScope",
            "rolePolicySemanticManifestHash",
            "roleLifecycleKernelVersion",
            "roleLifecycleKernelSemanticManifestHash",
        ),
        "pathEventGateInvariant": (
            "IF evidenceGateStatus != PASSED "
            "THEN effectiveDecision = PASS_THROUGH"
        ),
        "pathEventObserveInvariant": (
            "policyMode = OBSERVE AND effectiveDecision = PASS_THROUGH "
            "AND policyStatusCap = NONE"
        ),
        "rawSignalStatusDefinition": (
            "IMMUTABLE_PER_EVALUATION_CLASSIFIER_OUTPUT_BEFORE_"
            "CANONICAL_LIFECYCLE_PARTIAL_RETENTION"
        ),
        "canonicalLifecycleSignalStatusIsSeparate": True,
        "observeEffectiveSignalStatus": "rawSignalStatus",
        "policyEventTimeSource": "candidateObservationTimeMs",
        "policyEventTimeFallbackAllowed": False,
        "candidateObservationTimePrimarySource": "analysisTimeMs",
        "explicitCandidateObservationTimeHasPriority": True,
        "signalTimeIsMarketEpisodeAnchorOnly": True,
        "legacyPolicyEventTimeFallbackPersistenceAllowed": True,
        "legacyPolicyEventTimeFallbackEvidenceEligible": False,
        "candidateObservationTimeContract": "NONNEGATIVE_INT_REQUIRED",
        "liveObservationTimeInvariant": (
            "candidateObservationTimeMs <= evaluationTimeMs"
        ),
        "canonicalSignalAnchorInvariant": (
            "history(signalTimeMs,signalPrice) == "
            "episode(marketEpisodeSignalTimeMs,marketEpisodeSignalPrice) "
            "AND signalTimeMs <= startedAtMs"
        ),
        "policyObservationLagMsDefinition": "startedAtMs-signalTimeMs",
        "policyObservationPriceContract": {
            "batchPrimary": (
                "analysisPrice WHEN candidateObservationTimeMs == "
                "batchEffectiveTimeMs"
            ),
            "batchCurrentPriceNeverOverridesAlignedAnalysisPrice": True,
            "livePrimary": "currentPrice",
            "liveFallback": "analysisPrice",
            "requiredEvidenceTimestamp": (
                "currentPriceObservedAtMs == candidateObservationTimeMs"
            ),
            "pathEventField": "policyObservationPriceSource",
            "hypotheticalEntryPrice": "PATH_EVENT_PRICE_AT_RAW_CONFIRMED_PASS",
            "missingExactPriceTimestamp": "EVIDENCE_INELIGIBLE",
        },
        "batchEffectiveTimeMismatch": (
            "PERSIST_INVALID_TIMING_AND_EXCLUDE_FROM_EVIDENCE"
        ),
    },
    "delayedOutcomeOrigin": {
        "timeField": "firstHypotheticalEntryAtMs",
        "priceField": "firstHypotheticalEntryPrice",
    },
    "validation": {
        "schemaVersion": "role-policy-validation-v1.5.0",
        "observationLevelTelemetry": {
            "distributions": (
                "ROLE_LIFECYCLE_STAGE", "CONTESTATION_STATE", "SELECTOR_OUTCOME",
            ),
            "reachabilitySeparateFromAdmission": True,
        },
        "rejectInterventionScope": "ADMISSION_ONLY",
        "allApplicableUniverse": (
            "CANONICAL_ANCHOR_VALID_AND_POLICY_OBSERVATION_LAG_MS_EQ_0_"
            "AND_TIMING_VALID_AND_PRICE_VALID_AND_ADMISSION_SELECTOR_"
            "SELECTED_WITH_SELECTED_STAGE"
        ),
        "rejectAdmissionPredicate": (
            "policyObservationLagMs == 0 AND exact canonical first observation"
        ),
        "laggedFirstFailedObservation": (
            "DYNAMIC_OR_LATE_TELEMETRY_ONLY_NOT_REJECT_ADMISSION_EVIDENCE"
        ),
        "forceWatchPairedCohortRequiresZeroAdmissionLag": False,
        "rejectEvidenceComparatorSupportRequired": {
            "decisiveN": True,
            "uniqueSymbolN": True,
            "uniqueSymbolDayN": True,
            "missingRequirement": "NOT_PASSED",
        },
        "dynamicEligibilityLossEvidenceReusableForAdmission": False,
        "dynamicFailedObservationTelemetry": (
            "POST_ADMISSION_PLUS_LATE_DISCOVERED_FAILED_OBSERVATIONS"
        ),
        "primaryHypotheses": list(PRIMARY_ENFORCEMENT_HYPOTHESES),
        "actionSpecificEndpoints": ACTION_SPECIFIC_ENDPOINTS,
        "primaryBootstrapCluster": "symbol",
        "sensitivityBootstrapCluster": "symbol-day",
        "bootstrapIterations": DEFAULT_BOOTSTRAP_ITERATIONS,
        "multipleTesting": "HOLM_FAMILY_ALPHA_0.05",
        "offlineMinimumCoverage": OFFLINE_VALIDATION_MIN_OUTCOME_COVERAGE,
        "liveMinimumCoverage": LIVE_CANARY_MIN_OUTCOME_COVERAGE,
        "minimumDecisiveNPerFourDayBlock": (
            DEFAULT_MINIMUM_DECISIVE_N_PER_FOUR_DAY_BLOCK
        ),
        "oppositeSupportedBlocksToFail": 2,
    },
    "canary": {
        "rolloutSaltVersion": "role-policy-canary-v1",
        "identity": "rolloutSaltVersion:symbol",
        "digest": "SHA256",
        "integerBytes": "FIRST_8_BIG_ENDIAN_UNSIGNED",
        "modulo": 100,
        "policyVersionAffectsCohort": False,
        "rampRequires": [
            "MINIMUM_WALL_CLOCK",
            "MINIMUM_APPLICABLE_CANDIDATE_N",
            "MINIMUM_EVALUABLE_OUTCOME_N",
        ],
        "rampPercentages": [5, 25, 50, 100],
        "minimumThresholdsStatus": "MUST_BE_FROZEN_BEFORE_ENFORCE_RELEASE",
    },
}


def semantic_manifest_hash() -> str:
    payload = json.dumps(
        ROLE_POLICY_OBSERVE_MANIFEST,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


ROLE_POLICY_OBSERVE_MANIFEST_HASH = semantic_manifest_hash()
