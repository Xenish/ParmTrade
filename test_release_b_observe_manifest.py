from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

import main
from long_entry_policy import (
    CANDIDATE_OBSERVATION_VERSION,
    LONG_ELIGIBILITY_VERSION,
    LONG_ENTRY_VIEWS_MANIFEST_HASH,
    LONG_ENTRY_VIEWS_VERSION,
    LONG_LIFECYCLE_VERSION,
    LONG_LIVE_STORE_SCHEMA_VERSION,
    PROD_4_ENFORCEMENT_SWITCH_VERSION,
    PROD_4_FILTER_MANIFEST_HASH,
    PROD_4_FILTER_MANIFEST_VERSION,
    get_prod4_filter_manifest,
)
from market_structure.role_lifecycle_kernel import (
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
    ROLE_LIFECYCLE_KERNEL_VERSION,
)
from role_policy import (
    POLICY_MODE,
    POLICY_VERSION,
    ROLE_POLICY_EVIDENCE_MANIFEST,
    ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
    ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
    ROLE_POLICY_OBSERVE_MANIFEST,
    ROLE_POLICY_OBSERVE_MANIFEST_HASH,
)
from role_policy.runtime import (
    ROLE_POLICY_EPISODE_SCHEMA_VERSION,
    ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION,
    ROLE_POLICY_OUTCOME_SCHEMA_VERSION,
    ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
)


BASE_DIR = Path(__file__).resolve().parent
RELEASE_MANIFEST_PATH = BASE_DIR / "ROLE_POLICY_OBSERVE_RELEASE_MANIFEST.json"
RESEARCH_V0_MANIFEST_PATH = (
    BASE_DIR / "MARKET_STRUCTURE_RESEARCH_V0_FREEZE_MANIFEST.json"
)


class ReleaseBObserveManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = json.loads(
            RELEASE_MANIFEST_PATH.read_text(encoding="utf-8")
        )
        cls.research_v0 = json.loads(
            RESEARCH_V0_MANIFEST_PATH.read_text(encoding="utf-8")
        )

    def test_release_chain_is_pinned_to_frozen_release_a(self):
        release_a = self.release["releaseChain"]["releaseA"]
        self.assertEqual(
            release_a["commit"],
            "c9aff03045b52c12a9c5969899288fab4cc47980",
        )
        self.assertEqual(release_a["shortCommit"], "c9aff03")
        self.assertEqual(release_a["status"], "FROZEN")
        self.assertEqual(
            hashlib.sha256(RESEARCH_V0_MANIFEST_PATH.read_bytes()).hexdigest(),
            release_a["manifestFileSha256"],
        )
        self.assertEqual(
            self.release["frozenIdentities"]["researchV0"]
            ["semanticManifestHash"],
            self.research_v0["semanticManifestHash"],
        )

    def test_every_exported_semantic_identity_is_pinned(self):
        identities = self.release["frozenIdentities"]
        canonical = identities["canonicalCandidate"]
        prod4 = identities["prod4"]
        long_branch = identities["longBranch"]
        kernel = identities["roleLifecycleKernel"]
        policy = identities["rolePolicy"]

        self.assertEqual(
            identities["legacyConfigHash"], main.build_config_hash()
        )
        self.assertEqual(
            canonical["candidateObservationVersion"],
            CANDIDATE_OBSERVATION_VERSION,
        )
        self.assertEqual(
            canonical["marketEpisodeIdentityVersion"],
            ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION,
        )
        self.assertEqual(
            prod4["manifestVersion"], PROD_4_FILTER_MANIFEST_VERSION
        )
        self.assertEqual(prod4["manifestHash"], PROD_4_FILTER_MANIFEST_HASH)
        self.assertEqual(
            prod4["enforcementSwitchVersion"],
            PROD_4_ENFORCEMENT_SWITCH_VERSION,
        )
        self.assertEqual(
            prod4["filterIds"],
            [item["filterId"] for item in get_prod4_filter_manifest()["filters"]],
        )
        self.assertEqual(
            long_branch["eligibilityVersion"], LONG_ELIGIBILITY_VERSION
        )
        self.assertEqual(
            long_branch["lifecycleVersion"], LONG_LIFECYCLE_VERSION
        )
        self.assertEqual(
            long_branch["liveStoreSchemaVersion"],
            LONG_LIVE_STORE_SCHEMA_VERSION,
        )
        self.assertEqual(
            long_branch["viewsVersion"], LONG_ENTRY_VIEWS_VERSION
        )
        self.assertEqual(
            long_branch["viewsManifestHash"], LONG_ENTRY_VIEWS_MANIFEST_HASH
        )
        self.assertEqual(
            kernel["kernelVersion"], ROLE_LIFECYCLE_KERNEL_VERSION
        )
        self.assertEqual(
            kernel["semanticManifestHash"],
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(policy["policyVersion"], POLICY_VERSION)
        self.assertEqual(policy["policyMode"], POLICY_MODE)
        self.assertEqual(
            policy["semanticManifestHash"], ROLE_POLICY_OBSERVE_MANIFEST_HASH
        )
        self.assertEqual(
            policy["evidenceManifestVersion"],
            ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
        )
        self.assertEqual(
            policy["evidenceManifestHash"],
            ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
        )
        self.assertEqual(
            policy["episodeSchemaVersion"], ROLE_POLICY_EPISODE_SCHEMA_VERSION
        )
        self.assertEqual(
            policy["outcomeSchemaVersion"], ROLE_POLICY_OUTCOME_SCHEMA_VERSION
        )
        self.assertEqual(
            policy["validationSchemaVersion"],
            ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
        )

    def test_role_policy_is_hard_locked_to_observe(self):
        locks = self.release["hardLocks"]
        impact = self.release["decisionImpact"]["rolePolicy"]
        self.assertEqual(self.release["status"], "OBSERVE_READY_ENFORCE_BLOCKED")
        self.assertEqual(POLICY_MODE, "OBSERVE")
        self.assertFalse(ROLE_POLICY_OBSERVE_MANIFEST["enforcementAllowed"])
        self.assertFalse(locks["rolePolicyEnforceModeAvailable"])
        self.assertFalse(
            locks["rolePolicyEffectiveDecisionCanDifferFromPassThrough"]
        )
        self.assertEqual(impact["effectiveDecision"], "PASS_THROUGH")
        self.assertIsNone(impact["policyStatusCap"])
        self.assertFalse(impact["productionAdmissionImpact"])
        self.assertFalse(impact["productionLifecycleImpact"])
        self.assertEqual(locks["promotedClasses"], [])
        self.assertFalse(locks["canaryExecutorIncluded"])
        self.assertFalse(locks["releaseCPromotionIncluded"])
        self.assertEqual(
            locks["rejectAdmissionRequiresPolicyObservationLagMs"], 0
        )
        self.assertFalse(
            locks["laggedFirstFailedObservationAdmissionEvidenceEligible"]
        )
        self.assertFalse(
            locks["forceWatchPairedCohortRequiresZeroAdmissionLag"]
        )

    def test_policy_clock_and_active_reject_outcome_are_frozen(self):
        clock = self.release["observationClockContract"]
        episode = ROLE_POLICY_OBSERVE_MANIFEST["episodeContract"]
        self.assertEqual(clock["policyEventTime"], "candidateObservationTimeMs")
        self.assertEqual(
            clock["originalOutcomeAnchor"], "signalTimeMs"
        )
        self.assertEqual(
            clock["orderingInvariant"],
            "signalTimeMs <= firstCandidateObservationTimeMs",
        )
        self.assertEqual(
            clock["batchEffectiveTimeMismatch"],
            "PERSIST_INVALID_TIMING_AND_EXCLUDE_FROM_EVIDENCE",
        )
        self.assertEqual(
            clock["policyObservationBatchPricePrimary"], "analysisPrice"
        )
        self.assertTrue(
            clock["batchCurrentPriceNeverOverridesAlignedAnalysisPrice"]
        )
        self.assertEqual(clock["policyObservationLivePricePrimary"], "currentPrice")
        self.assertEqual(
            clock["policyObservationLivePriceFallback"], "analysisPrice"
        )
        self.assertEqual(
            clock["livePriceEvidenceInvariant"],
            "currentPriceObservedAtMs == candidateObservationTimeMs",
        )
        self.assertEqual(
            clock["batchAnalysisPriceEvidenceInvariant"],
            "candidateObservationTimeMs == batchEffectiveTimeMs",
        )
        self.assertTrue(clock["policyObservationPriceSourcePersisted"])
        self.assertTrue(clock["misalignedPriceTelemetryRetained"])
        self.assertFalse(clock["misalignedPriceEvidenceEligible"])
        self.assertFalse(clock["misalignedPricePromotionAllowed"])
        self.assertEqual(
            clock["hypotheticalEntryPrice"],
            "PATH_EVENT_PRICE_AT_RAW_CONFIRMED_PASS",
        )
        self.assertFalse(
            clock["activeAdmissionRejectOutcomeRequiresLifecycleClosure"]
        )
        self.assertEqual(
            episode["policyEventTimeSource"], "candidateObservationTimeMs"
        )
        self.assertFalse(episode["policyEventTimeFallbackAllowed"])
        self.assertTrue(
            episode["activeAdmissionRejectOriginalOutcomeMaturesAtSignalPlus4h"]
        )
        self.assertEqual(
            episode["policyObservationPriceContract"]["batchPrimary"],
            "analysisPrice WHEN candidateObservationTimeMs == batchEffectiveTimeMs",
        )
        self.assertTrue(
            episode["policyObservationPriceContract"]
            ["batchCurrentPriceNeverOverridesAlignedAnalysisPrice"]
        )
        self.assertEqual(
            episode["policyObservationPriceContract"]["livePrimary"],
            "currentPrice",
        )
        self.assertEqual(
            episode["policyObservationPriceContract"]
            ["requiredEvidenceTimestamp"],
            "currentPriceObservedAtMs == candidateObservationTimeMs",
        )

    def test_evidence_and_untouched_validation_locks_are_exact(self):
        locks = self.release["hardLocks"]
        evidence_counts = ROLE_POLICY_EVIDENCE_MANIFEST[
            "frozenEvidenceCounts"
        ]
        self.assertFalse(
            ROLE_POLICY_EVIDENCE_MANIFEST["untouchedValidationMayOpen"]
        )
        self.assertFalse(locks["untouchedValidationMayOpen"])
        for field in (
            "requiredDecisiveN",
            "requiredUniqueSymbolN",
            "requiredUniqueSymbolDayN",
        ):
            self.assertIsNone(evidence_counts[field])
            self.assertIsNone(locks["requiredEvidenceCounts"][field])
            self.assertIsNone(
                evidence_counts["rejectComparatorArm"][field]
            )
        self.assertFalse(
            evidence_counts["recalculationAfterUntouchedOpenAllowed"]
        )
        self.assertFalse(
            locks[
                "requiredEvidenceCountsMayBeRecalculatedAfterUntouchedOpen"
            ]
        )
        self.assertEqual(
            ROLE_POLICY_EVIDENCE_MANIFEST["promotion"]["currentStatus"],
            "NO_CLASS_PROMOTED",
        )
        self.assertFalse(locks["crossClassEvidenceReuseAllowed"])
        self.assertEqual(locks["rejectInterventionScope"], "ADMISSION_ONLY")
        self.assertFalse(locks["dynamicRejectEvidenceReusableForAdmission"])
        self.assertTrue(locks["legacyPassThroughComparatorPromotionBlocked"])
        self.assertFalse(locks["legacyPassThroughComparatorDefinitionFrozen"])

        untouched = self.release["untouchedExecutionLock"]
        self.assertEqual(untouched["status"], "BLOCKED_PREREG_NOT_READY")
        self.assertTrue(untouched["metadataOnly"])
        self.assertFalse(untouched["episodeInspectionAllowed"])
        self.assertFalse(untouched["outcomeRequestsAllowed"])
        self.assertFalse(untouched["bootstrapAllowed"])
        self.assertFalse(untouched["hypothesisResultsAllowed"])

    def test_intrabar_causality_never_silently_rounds(self):
        market_data = self.release["marketDataCausality"]
        self.assertEqual(market_data["outcomeCandleGridMinutes"], 15)
        self.assertFalse(market_data["nonGridAnchorRoundingAllowed"])
        self.assertEqual(
            market_data["nonGridAnchorWithoutIntrabarData"],
            "INTRABAR_MARKET_DATA_REQUIRED",
        )
        self.assertTrue(market_data["telemetryAndPathRetention"])
        self.assertFalse(market_data["evidenceEligibleWithoutIntrabarData"])
        self.assertTrue(market_data["livePromotionBlocked"])
        self.assertTrue(market_data["alignedBatchOfflineSupported"])

    def test_prod4_is_long_only_and_consumer_universe_is_retained(self):
        prod4 = self.release["decisionImpact"]["prod4"]
        isolation = self.release["consumerIsolation"]
        self.assertEqual(prod4["consumerScope"], "LONG_ENTRY_ONLY")
        self.assertEqual(
            prod4["unionExpression"],
            "Conservative OR M2 OR PathExtreme OR FastRelMismatch",
        )
        self.assertFalse(prod4["canonicalCandidateDeletion"])
        self.assertFalse(prod4["postEntrySuppression"])
        self.assertFalse(prod4["reverseShortSuppression"])
        self.assertTrue(isolation["longSuppressionRetainsMarketEpisode"])
        self.assertTrue(isolation["longSuppressionRetainsPostEntryTracking"])
        self.assertTrue(isolation["longSuppressionRetainsReverseShortInput"])
        self.assertEqual(
            isolation["reverseShortFork"], "BEFORE_LONG_ENTRY_POLICIES"
        )

    def test_v0_parity_is_projection_preservation_with_additive_extension(self):
        parity = self.release["parityBoundary"]
        self.assertTrue(parity["researchV0FrozenProjectionFieldsByteEquivalent"])
        self.assertFalse(
            parity["researchV0ContainingSchemaClosedToAdditiveExpansion"]
        )
        self.assertEqual(
            parity["releaseBResearchExtension"],
            "EXPLICITLY_NAMESPACED_ALLOWLISTED_SHARED_KERNEL_EXTENSION",
        )
        self.assertTrue(parity["approvedAdditiveFieldsExcluded"])
        self.assertFalse(parity["wholeArtifactByteEquivalent"])

    def test_reject_sacrifice_capture_is_superset_only(self):
        validation = self.release["validationContract"]
        reject = ROLE_POLICY_OBSERVE_MANIFEST["validation"][
            "actionSpecificEndpoints"
        ]["REJECT"]
        self.assertEqual(
            validation["rejectSacrificeCaptureUniverse"],
            "ALL_APPLICABLE_CANDIDATES_VERIFIED_SUPERSET_ONLY",
        )
        self.assertEqual(
            reject["primarySacrificeCaptureUniverseComparator"],
            "ALL_APPLICABLE_CANDIDATES",
        )
        self.assertFalse(
            reject["disjointComparatorSacrificeCaptureDenominatorsAllowed"]
        )
        self.assertEqual(
            validation["establishedComparatorRole"],
            "DISJOINT_CONTEXTUAL_ARM_RATES_ONLY",
        )
        self.assertEqual(
            validation["rejectComparatorArmFrozenSupportRequired"],
            [
                "requiredDecisiveN",
                "requiredUniqueSymbolN",
                "requiredUniqueSymbolDayN",
            ],
        )


if __name__ == "__main__":
    unittest.main()
