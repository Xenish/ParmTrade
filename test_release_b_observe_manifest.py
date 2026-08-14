from __future__ import annotations

import hashlib
import json
from pathlib import Path
from collections import Counter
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
    compute_rolling_1h_momentum_delta_30m_pct_points,
    evaluate_prod4,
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
PROD4_HISTORICAL_FIXTURE_PATH = (
    BASE_DIR / "fixtures" / "prod4_historical_preentry_v1.json"
)
RESEARCH_V0_MANIFEST_PATH = (
    BASE_DIR / "MARKET_STRUCTURE_RESEARCH_V0_FREEZE_MANIFEST.json"
)
RESEARCH_V1_MANIFEST_PATH = (
    BASE_DIR / "MARKET_STRUCTURE_RESEARCH_V1_FREEZE_MANIFEST.json"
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
        cls.research_v1 = json.loads(
            RESEARCH_V1_MANIFEST_PATH.read_text(encoding="utf-8")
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
        market_structure = identities["marketStructureCurrent"]
        reconciliation = self.release["legacyConfigIdentityReconciliation"]
        research_v1_refreeze = self.release["releaseChain"][
            "marketStructureResearchV1Refreeze"
        ]

        self.assertEqual(
            identities["legacyConfigHash"], main.build_config_hash()
        )
        self.assertEqual(self.release["manifestVersion"], "1.2.0")
        self.assertEqual(
            reconciliation["previousLegacyConfigHash"],
            "28738efdf14bebc5fca287fc02e2481bf672f10b4312c73941e0015fc3db1c2d",
        )
        self.assertEqual(
            reconciliation["currentLegacyConfigHash"],
            identities["legacyConfigHash"],
        )
        self.assertEqual(reconciliation["hashProjectionMember"], "marketStructure")
        self.assertEqual(reconciliation["decisionImpact"], "SHADOW_ONLY")
        self.assertEqual(reconciliation["productionDifferenceCount"], 0)
        self.assertEqual(reconciliation["futureLeakageCount"], 0)
        self.assertFalse(reconciliation["rolePolicyModeChanged"])
        self.assertFalse(reconciliation["rolePolicyEnforcementChanged"])
        self.assertEqual(
            hashlib.sha256(RESEARCH_V1_MANIFEST_PATH.read_bytes()).hexdigest(),
            reconciliation["sourceFreezeManifestSha256"],
        )
        self.assertEqual(
            research_v1_refreeze["manifestFileSha256"],
            reconciliation["sourceFreezeManifestSha256"],
        )
        self.assertEqual(research_v1_refreeze["status"], "FROZEN")
        self.assertEqual(research_v1_refreeze["decisionImpact"], "SHADOW_ONLY")
        self.assertEqual(research_v1_refreeze["productionDifferenceCount"], 0)
        self.assertEqual(research_v1_refreeze["futureLeakageCount"], 0)
        self.assertEqual(
            market_structure["engineVersion"],
            main.MARKET_STRUCTURE_ENGINE_VERSION,
        )
        self.assertEqual(
            market_structure["schemaVersion"],
            main.MARKET_STRUCTURE_SCHEMA_VERSION,
        )
        self.assertEqual(
            market_structure["projectionVersion"],
            main.MARKET_STRUCTURE_PROJECTION_VERSION,
        )
        self.assertEqual(
            market_structure["integrationVersion"],
            main.MARKET_STRUCTURE_INTEGRATION_VERSION,
        )
        self.assertEqual(
            market_structure["researchVersion"],
            main.MARKET_STRUCTURE_RESEARCH_VERSION,
        )
        self.assertEqual(
            market_structure["configHash"],
            main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        self.assertEqual(market_structure["decisionImpact"], "SHADOW_ONLY")
        self.assertFalse(market_structure["productionConsumersAllowed"])
        self.assertEqual(
            self.research_v1["versions"]["marketStructureEngineVersion"],
            market_structure["engineVersion"],
        )
        self.assertEqual(
            self.research_v1["versions"]["marketStructureSchemaVersion"],
            market_structure["schemaVersion"],
        )
        self.assertEqual(
            self.research_v1["versions"]["marketStructureProjectionVersion"],
            market_structure["projectionVersion"],
        )
        self.assertEqual(
            self.research_v1["versions"]["marketStructureResearchVersion"],
            market_structure["researchVersion"],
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
        self.assertFalse(prod4["defaultEnforcementEnabled"])
        self.assertFalse(
            get_prod4_filter_manifest()["enforcementSwitch"]["defaultEnabled"]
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

    def test_prod4_historical_parity_gate_replays_frozen_source_fixture(self):
        gate = self.release["prod4HistoricalParityGate"]
        self.assertTrue(gate["requiredBeforeEnforcement"])
        self.assertEqual(
            gate["status"],
            "PASSED_FROZEN_374_LIFECYCLE_REGRESSION",
        )
        self.assertTrue(gate["sourceArtifactBundled"])
        self.assertFalse(gate["sourceArchiveRequiredAtTestTime"])
        self.assertFalse(gate["fixtureContainsOutcomeFields"])
        self.assertFalse(gate["syntheticRowsMaySatisfyGate"])
        self.assertEqual(
            gate["fixturePath"],
            "fixtures/prod4_historical_preentry_v1.json",
        )
        self.assertEqual(
            hashlib.sha256(PROD4_HISTORICAL_FIXTURE_PATH.read_bytes()).hexdigest(),
            gate["fixtureSha256"],
        )
        fixture = json.loads(
            PROD4_HISTORICAL_FIXTURE_PATH.read_text(encoding="utf-8")
        )
        self.assertEqual(fixture["fixtureVersion"], gate["fixtureVersion"])
        self.assertEqual(fixture["dataClass"], gate["fixtureDataClass"])
        self.assertEqual(fixture["sourceBlocks"], gate["sourceBlocks"])
        expected_columns = [
            "blockId",
            "lifecycleId",
            "symbol",
            "signalTimeMs",
            "relativeVolume15m",
            "setupType",
            "recoveryFromRecentLowAtr",
            "openInterestChange1hPct",
            "spotConfirmation",
            "normalizedMove1h",
            "priceChange1hPct",
            "takerBuyShare1hPct",
            "priceChange45mPct",
            "momentum1hNowPct",
            "momentum1h30mAgoPct",
            "spotToFuturesRvolRatio",
        ]
        self.assertEqual(fixture["columnOrder"], expected_columns)
        self.assertNotIn("momentumDelta30m", fixture["columnOrder"])
        self.assertEqual(len(fixture["rows"]), 374)

        overall = Counter()
        blocks: dict[str, Counter] = {"A": Counter(), "B": Counter()}
        lifecycle_ids: set[str] = set()
        identity_fields = {"blockId", "lifecycleId", "symbol", "signalTimeMs"}
        for values in fixture["rows"]:
            self.assertEqual(len(values), len(expected_columns))
            row = dict(zip(expected_columns, values))
            lifecycle_id = row["lifecycleId"]
            self.assertNotIn(lifecycle_id, lifecycle_ids)
            lifecycle_ids.add(lifecycle_id)
            block = blocks[row["blockId"]]
            features = {
                key: value for key, value in row.items() if key not in identity_fields
            }
            features["rolling1hMomentumDelta30mPctPoints"] = (
                compute_rolling_1h_momentum_delta_30m_pct_points(
                    features.pop("momentum1hNowPct"),
                    features.pop("momentum1h30mAgoPct"),
                )
            )
            evaluation = evaluate_prod4(features)
            conservative = evaluation["filters"][0]
            overall["total"] += 1
            overall["P0"] += int(conservative["patterns"][0]["matched"])
            overall["P1"] += int(conservative["patterns"][1]["matched"])
            overall["fourFilterFlag"] += int(evaluation["fourFilterFlag"])
            overall["pass"] += int(not evaluation["fourFilterFlag"])
            block["total"] += 1
            block["reject"] += int(evaluation["fourFilterFlag"])
            block["pass"] += int(not evaluation["fourFilterFlag"])
            for result in evaluation["filters"]:
                if result["matched"]:
                    overall[result["filterId"]] += 1
                    if result["filterId"] == "PathExtreme":
                        block["PathExtreme"] += 1

        self.assertEqual(gate["expectedOverall"], {
            "total": 374,
            "P0": 18,
            "P1": 32,
            "Conservative": 49,
            "M2": 28,
            "PathExtreme": 6,
            "FastRelMismatch": 7,
            "fourFilterFlag": 67,
            "pass": 307,
        })
        self.assertEqual(dict(overall), gate["expectedOverall"])
        self.assertEqual(gate["expectedBlocks"]["A"], {
            "total": 220, "reject": 36, "pass": 184, "PathExtreme": 3,
        })
        self.assertEqual(gate["expectedBlocks"]["B"], {
            "total": 154, "reject": 31, "pass": 123, "PathExtreme": 3,
        })
        self.assertEqual(dict(blocks["A"]), gate["expectedBlocks"]["A"])
        self.assertEqual(dict(blocks["B"]), gate["expectedBlocks"]["B"])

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
