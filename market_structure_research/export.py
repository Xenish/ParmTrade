from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from typing import Any


MARKET_STRUCTURE_MEMORY_RESEARCH_COLUMNS = (
    "signalId", "symbol", "signalTimeMs", "signalPrice",
    "marketStructureResearchVersion", "researchSemanticManifestHash",
    "historyCoverageDays", "historyExhaustiveFromListing", "listingStartMs",
    "coverage15mStatus", "coverage15mRequestedRangeComplete",
    "coverage1hStatus", "coverage1hRequestedRangeComplete",
    "coverage4hStatus", "coverage4hRequestedRangeComplete",
    "observedHistoryHigh", "observedHistoryLow", "entryAboveObservedHigh",
    "tp3AboveObservedHigh", "observedHistoryCompleteThroughSignalStart",
    "allTimeHighKnown", "recentRawObstructionTp3",
    "recentLocalEvidenceStatus", "recentLocalAbsenceInterpretable",
    "recentResearch30dRequestedRangeComplete",
    "olderPriceCoverageTp3", "olderPriceCoverageObservedTp3",
    "olderPriceCoverageEvidenceStatusTp3",
    "olderPriceCoverageAbsenceInterpretableTp3",
    "olderTradingEpisodeCountTp3", "olderTradingEpisodeCountObservedTp3",
    "qualifiedMacroReferenceExistsTp3", "qualifiedMacroReferenceObservedTp3",
    "macroReferenceEvidenceStatusTp3",
    "macroReferenceAbsenceInterpretableTp3", "macroSupportExistsTp3",
    "macroSupportObservedTp3", "macroSupportEvidenceStatusTp3",
    "macroSupportAbsenceInterpretableTp3",
    "macroResistanceExistsTp3", "macroResistanceObservedTp3",
    "macroResistanceEvidenceStatusTp3",
    "macroResistanceAbsenceInterpretableTp3",
    "macroResistanceCountTp3", "macroResistanceCountObservedTp3",
    "historicalLevelRegistryStatus", "historicalLevelRegistryVersion",
    "historicalLevelRegistryHistoryCandleCount1h",
    "historicalLevelRegistryLevelCount1h",
    "historicalLevelRegistryMergedLevelCount1h",
    "historicalLevelRegistryHistoricalOnlyLevelCount1h",
    "historicalLevelRegistryCacheHit",
    "historicalLevelRegistryCoverageClassification",
    "historicalLevelRegistryAbsenceInterpretable",
    "nearestMacroResistancePrice", "nearestMacroResistanceAgeDays",
    "nearestMacroResistanceLastInteractionAgeDays",
    "nearestMacroResistanceObservedPrice",
    "nearestMacroResistanceObservedAgeDays",
    "nearestMacroResistanceObservedLastInteractionAgeDays",
    "structureCoverageState",
    "searchedHistorySufficient", "structureCoverageClassificationReasons",
    "hMs1EligibilityStatus", "hMs1Eligible",
    "hMs2EligibilityStatus", "hMs2Eligible",
    "hMs3EligibilityStatus", "hMs3Eligible",
    "hMs4EligibilityStatus", "hMs4Eligible",
    "hMs5EdgeEligibilityStatus", "hMs5EdgeEligible",
    "hMs5PriceDiscoveryEligibilityStatus", "hMs5PriceDiscoveryEligible",
    "hR1EligibilityStatus", "hR1Eligible",
    "hR2EligibilityStatus", "hR2Eligible",
    "hR3EligibilityStatus", "hR3Eligible",
    "hR4EligibilityStatus", "hR4Eligible",
    "nearestGeometricSupportDistancePct", "nearestDirectionalSupportDistancePct",
    "nearestGeometricSupportLegacyEligible", "nearestGeometricSupportLegacyRejectReason",
    "nearestGeometricSupportLegacySuppressed",
    "nearestGeometricSupportHistoricalImportance",
    "nearestGeometricSupportLevelSource",
    "nearestGeometricSupportHistoricalRegistryVersion",
    "nearestGeometricSupportCurrentRole", "nearestGeometricSupportPreviousRole",
    "nearestGeometricSupportRoleTransitionType",
    "nearestGeometricSupportHistoricalInteractionBeforeCurrentRole",
    "hR5SuppressedHistoricalRToSSupportExists",
    "hR5SuppressedHistoricalRToSSupportCount",
    "hR5NearestSuppressedHistoricalRToSDistancePct",
    "hR5EligibilityStatus", "hR5Eligible",
    "zoneAgeHours", "currentRoleAgeHours", "touchCount", "reactionCount",
    "roleFlipCount", "touchCountSinceCurrentRole", "reactionCountSinceCurrentRole",
    "roleLifecycleClass", "directionalEligibleLegacy",
    "directionalEligibleShadowV2", "directionalConfidenceShadow",
    "roleLifecycleStage", "roleResolutionState", "contestationState",
    "kernelRoleTransitionType",
    "roleEpisodeOrigin", "roleEpisodeOriginEvidence",
    "historicalRoleEpisode", "roleEpisodeOriginVersion",
    "roleEpisodeOriginSemanticManifestHash",
    "nearestGeometricSupportAvailabilityTimestampKnown",
    "nearestGeometricSupportAvailableAtAnalysis",
    "nearestGeometricSupportAvailabilityExclusionReason",
    "unknownAvailabilityExcludedSupportCount",
    "futureAvailabilityExcludedSupportCount",
    "unknownAvailabilityExcludedResistanceCount",
    "futureAvailabilityExcludedResistanceCount",
    "kernelDirectionalEligible", "kernelDirectionalConfidence",
    "kernelSupportLifecycleStage", "kernelRoleResolutionState",
    "kernelContestationState", "kernelDirectionalSemanticManifestHash",
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _known_presence(
    observed: Any, absence_interpretable: Any,
) -> bool | None:
    """Return true/false only when presence or absence is actually known."""

    if observed is True:
        return True
    if absence_interpretable is True:
        return False
    return None


def flatten_market_structure_research_row(item: Mapping[str, Any]) -> dict[str, Any] | None:
    research = _mapping(item.get("marketStructureResearch"))
    if not research:
        return None
    coverage = _mapping(research.get("historyCoverageContext"))
    coverage_15m = _mapping(coverage.get("coverage15m"))
    coverage_1h = _mapping(coverage.get("coverage1h"))
    coverage_4h = _mapping(coverage.get("coverage4h"))
    observed = _mapping(research.get("observedHistoryRange"))
    historical = _mapping(research.get("historicalPriceCoverage"))
    historical_tp3 = _mapping(_mapping(historical.get("targets")).get("tp3"))
    macro = _mapping(research.get("macroStructureMemory"))
    historical_registry = _mapping(
        research.get("historicalLevelRegistry")
    )
    historical_registry_merge = _mapping(
        historical_registry.get("merge")
    )
    macro_tp3 = _mapping(
        _mapping(_mapping(macro.get("targetContext")).get("targets")).get("tp3")
    )
    nearest_macro = _mapping(macro_tp3.get("nearestMacroResistance"))
    nearest_macro_observed = _mapping(
        macro_tp3.get(
            "nearestMacroResistanceObserved",
            macro_tp3.get("nearestMacroResistance"),
        )
    )
    role = _mapping(research.get("roleLifecycleContext"))
    support_availability = _mapping(
        role.get("geometricSupportAvailability")
    )
    resistance_availability = _mapping(
        role.get("geometricResistanceAvailability")
    )
    hypothesis_eligibility = _mapping(
        _mapping(research.get("frozenHypothesisEligibility")).get("hypotheses")
    )

    def hypothesis(hypothesis_id: str) -> Mapping[str, Any]:
        return _mapping(hypothesis_eligibility.get(hypothesis_id))

    geometric = _mapping(role.get("nearestGeometricSupport"))
    directional = _mapping(role.get("nearestDirectionalSupport"))
    suppressed_supports = [
        value for value in role.get("suppressedSupports", [])
        if isinstance(value, Mapping)
    ]
    suppressed_support_ids = {
        str(value.get("zoneId"))
        for value in suppressed_supports
        if value.get("zoneId") is not None
    }
    h_r5_supports = [
        value for value in suppressed_supports
        if value.get("historicalImportance") in {"HIGH", "KEY_LEVEL"}
        and value.get("roleTransitionType") == "RESISTANCE_TO_SUPPORT"
        and value.get("historicalInteractionBeforeCurrentRole") is True
    ]
    h_r5_hypothesis = hypothesis("H-R5")
    h_r5_status = h_r5_hypothesis.get("evaluationStatus")
    h_r5_evaluated = h_r5_status in {"ELIGIBLE", "NOT_ELIGIBLE"}
    recent = _mapping(research.get("recentStructureContext"))
    recent_evidence = _mapping(recent.get("evidenceAvailability"))
    older_presence = _known_presence(
        historical_tp3.get(
            "hasOlderPriceCoverageObserved",
            historical_tp3.get("hasOlderPriceCoverage"),
        ),
        historical_tp3.get("absenceInterpretable"),
    )
    macro_resistance_presence = _known_presence(
        macro_tp3.get(
            "macroResistanceObserved",
            macro_tp3.get("macroResistanceExists"),
        ),
        macro_tp3.get("macroResistanceAbsenceInterpretable"),
    )
    return {
        "marketStructureResearchVersion": research.get(
            "marketStructureResearchVersion"
        ),
        "researchSemanticManifestHash": _mapping(
            research.get("metadata")
        ).get("semanticManifestHash"),
        "signalId": item.get("signalId"),
        "symbol": item.get("symbol"),
        "signalTimeMs": item.get("signalTimeMs"),
        "signalPrice": item.get("signalPrice"),
        "historyCoverageDays": max(
            (
                float(value)
                for value in (
                    coverage_1h.get("historyCoverageDays"),
                    coverage_4h.get("historyCoverageDays"),
                )
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
            ),
            default=None,
        ),
        "historyExhaustiveFromListing": coverage.get("historyExhaustiveFromListing"),
        "listingStartMs": coverage.get("listingStartMs"),
        "coverage15mStatus": coverage_15m.get("status"),
        "coverage15mRequestedRangeComplete": coverage_15m.get(
            "requestedRangeComplete"
        ),
        "coverage1hStatus": coverage_1h.get("status"),
        "coverage1hRequestedRangeComplete": coverage_1h.get(
            "requestedRangeComplete"
        ),
        "coverage4hStatus": coverage_4h.get("status"),
        "coverage4hRequestedRangeComplete": coverage_4h.get(
            "requestedRangeComplete"
        ),
        "observedHistoryHigh": observed.get("observedHistoryHigh"),
        "observedHistoryLow": observed.get("observedHistoryLow"),
        "entryAboveObservedHigh": observed.get("entryAboveObservedHigh"),
        "tp3AboveObservedHigh": observed.get("tp3AboveObservedHigh"),
        "observedHistoryCompleteThroughSignalStart": observed.get(
            "observedHistoryCompleteThroughSignalStart"
        ),
        "allTimeHighKnown": observed.get("allTimeHighKnown"),
        "recentRawObstructionTp3": recent.get("rawObstructionCountToTP3"),
        "recentLocalEvidenceStatus": recent_evidence.get("status"),
        "recentLocalAbsenceInterpretable": recent_evidence.get(
            "absenceInterpretable"
        ),
        "recentResearch30dRequestedRangeComplete": recent.get(
            "research30dRequestedRangeComplete"
        ),
        "olderPriceCoverageTp3": older_presence,
        "olderPriceCoverageObservedTp3": historical_tp3.get(
            "hasOlderPriceCoverageObserved",
            historical_tp3.get("hasOlderPriceCoverage"),
        ),
        "olderPriceCoverageEvidenceStatusTp3": historical_tp3.get(
            "coverageEvidenceStatus"
        ),
        "olderPriceCoverageAbsenceInterpretableTp3": historical_tp3.get(
            "absenceInterpretable"
        ),
        "olderTradingEpisodeCountTp3": (
            historical_tp3.get("olderDistinctTradingEpisodes")
            if older_presence is not None else None
        ),
        "olderTradingEpisodeCountObservedTp3": historical_tp3.get(
            "olderDistinctTradingEpisodesObserved",
            historical_tp3.get("olderDistinctTradingEpisodes"),
        ),
        "qualifiedMacroReferenceExistsTp3": _known_presence(
            macro_tp3.get(
                "qualifiedMacroReferenceObserved",
                macro_tp3.get("qualifiedMacroReferenceExists"),
            ),
            macro_tp3.get("macroReferenceAbsenceInterpretable"),
        ),
        "qualifiedMacroReferenceObservedTp3": macro_tp3.get(
            "qualifiedMacroReferenceObserved",
            macro_tp3.get("qualifiedMacroReferenceExists"),
        ),
        "macroReferenceEvidenceStatusTp3": macro_tp3.get(
            "macroReferenceEvidenceStatus"
        ),
        "macroReferenceAbsenceInterpretableTp3": macro_tp3.get(
            "macroReferenceAbsenceInterpretable"
        ),
        "macroSupportExistsTp3": _known_presence(
            macro_tp3.get(
                "macroSupportObserved",
                macro_tp3.get("macroSupportExists"),
            ),
            macro_tp3.get("macroSupportAbsenceInterpretable"),
        ),
        "macroSupportObservedTp3": macro_tp3.get(
            "macroSupportObserved", macro_tp3.get("macroSupportExists")
        ),
        "macroSupportEvidenceStatusTp3": macro_tp3.get(
            "macroSupportEvidenceStatus"
        ),
        "macroSupportAbsenceInterpretableTp3": macro_tp3.get(
            "macroSupportAbsenceInterpretable"
        ),
        "macroResistanceExistsTp3": macro_resistance_presence,
        "macroResistanceObservedTp3": macro_tp3.get(
            "macroResistanceObserved",
            macro_tp3.get("macroResistanceExists"),
        ),
        "macroResistanceEvidenceStatusTp3": macro_tp3.get(
            "macroResistanceEvidenceStatus"
        ),
        "macroResistanceAbsenceInterpretableTp3": macro_tp3.get(
            "macroResistanceAbsenceInterpretable"
        ),
        "macroResistanceCountTp3": (
            macro_tp3.get("macroResistanceCount")
            if macro_resistance_presence is not None else None
        ),
        "macroResistanceCountObservedTp3": macro_tp3.get(
            "macroResistanceCountObserved",
            macro_tp3.get("macroResistanceCount"),
        ),
        "historicalLevelRegistryStatus": historical_registry.get("status"),
        "historicalLevelRegistryVersion": historical_registry.get(
            "registryVersion"
        ),
        "historicalLevelRegistryHistoryCandleCount1h": (
            historical_registry.get("historyCandleCount1h")
        ),
        "historicalLevelRegistryLevelCount1h": historical_registry.get(
            "levelCount1h"
        ),
        "historicalLevelRegistryMergedLevelCount1h": (
            historical_registry_merge.get("mergedLevelCount1h")
        ),
        "historicalLevelRegistryHistoricalOnlyLevelCount1h": len(
            historical_registry_merge.get("historicalOnlyZoneIds", [])
        ),
        "historicalLevelRegistryCacheHit": historical_registry.get(
            "cacheHit"
        ),
        "historicalLevelRegistryCoverageClassification": (
            historical_registry.get("coverageClassification")
        ),
        "historicalLevelRegistryAbsenceInterpretable": (
            historical_registry.get("absenceInterpretable")
        ),
        "nearestMacroResistancePrice": nearest_macro.get("center"),
        "nearestMacroResistanceAgeDays": nearest_macro.get("ageDays"),
        "nearestMacroResistanceLastInteractionAgeDays": nearest_macro.get("lastInteractionAgeDays"),
        "nearestMacroResistanceObservedPrice": nearest_macro_observed.get(
            "center"
        ),
        "nearestMacroResistanceObservedAgeDays": nearest_macro_observed.get(
            "ageDays"
        ),
        "nearestMacroResistanceObservedLastInteractionAgeDays": (
            nearest_macro_observed.get("lastInteractionAgeDays")
        ),
        "structureCoverageState": research.get("structureCoverageState"),
        "searchedHistorySufficient": _mapping(
            research.get("structureCoverageClassificationEvidence")
        ).get("searchedHistorySufficient"),
        "structureCoverageClassificationReasons": "|".join(
            str(value)
            for value in research.get(
                "structureCoverageClassificationReasons", []
            )
        ),
        "hMs1EligibilityStatus": hypothesis("H-MS1").get("evaluationStatus"),
        "hMs1Eligible": hypothesis("H-MS1").get("eligible"),
        "hMs2EligibilityStatus": hypothesis("H-MS2").get("evaluationStatus"),
        "hMs2Eligible": hypothesis("H-MS2").get("eligible"),
        "hMs3EligibilityStatus": hypothesis("H-MS3").get("evaluationStatus"),
        "hMs3Eligible": hypothesis("H-MS3").get("eligible"),
        "hMs4EligibilityStatus": hypothesis("H-MS4").get("evaluationStatus"),
        "hMs4Eligible": hypothesis("H-MS4").get("eligible"),
        "hMs5EdgeEligibilityStatus": hypothesis("H-MS5-EDGE").get(
            "evaluationStatus"
        ),
        "hMs5EdgeEligible": hypothesis("H-MS5-EDGE").get("eligible"),
        "hMs5PriceDiscoveryEligibilityStatus": hypothesis(
            "H-MS5-PRICE_DISCOVERY"
        ).get("evaluationStatus"),
        "hMs5PriceDiscoveryEligible": hypothesis(
            "H-MS5-PRICE_DISCOVERY"
        ).get("eligible"),
        "hR1EligibilityStatus": hypothesis("H-R1").get("evaluationStatus"),
        "hR1Eligible": hypothesis("H-R1").get("eligible"),
        "hR2EligibilityStatus": hypothesis("H-R2").get("evaluationStatus"),
        "hR2Eligible": hypothesis("H-R2").get("eligible"),
        "hR3EligibilityStatus": hypothesis("H-R3").get("evaluationStatus"),
        "hR3Eligible": hypothesis("H-R3").get("eligible"),
        "hR4EligibilityStatus": hypothesis("H-R4").get("evaluationStatus"),
        "hR4Eligible": hypothesis("H-R4").get("eligible"),
        "nearestGeometricSupportDistancePct": geometric.get("distancePct"),
        "nearestDirectionalSupportDistancePct": directional.get("distancePct"),
        "nearestGeometricSupportLegacyEligible": geometric.get("directionalEligibleLegacy"),
        "nearestGeometricSupportLegacyRejectReason": geometric.get("directionalRejectReasonLegacy"),
        "nearestGeometricSupportLegacySuppressed": bool(
            geometric
            and str(geometric.get("zoneId")) in suppressed_support_ids
        ),
        "nearestGeometricSupportHistoricalImportance": geometric.get(
            "historicalImportance"
        ),
        "nearestGeometricSupportLevelSource": geometric.get(
            "researchLevelSource"
        ),
        "nearestGeometricSupportHistoricalRegistryVersion": geometric.get(
            "historicalRegistryVersion"
        ),
        "nearestGeometricSupportCurrentRole": geometric.get("currentRole"),
        "nearestGeometricSupportPreviousRole": geometric.get("previousRole"),
        "nearestGeometricSupportRoleTransitionType": geometric.get(
            "roleTransitionType"
        ),
        "nearestGeometricSupportHistoricalInteractionBeforeCurrentRole": (
            geometric.get("historicalInteractionBeforeCurrentRole")
        ),
        "hR5SuppressedHistoricalRToSSupportExists": (
            h_r5_hypothesis.get("eligible")
            if h_r5_status is not None else bool(h_r5_supports)
        ),
        "hR5SuppressedHistoricalRToSSupportCount": (
            len(h_r5_supports) if h_r5_evaluated or h_r5_status is None else None
        ),
        "hR5NearestSuppressedHistoricalRToSDistancePct": min(
            (
                float(value["distancePct"])
                for value in h_r5_supports
                if isinstance(value.get("distancePct"), (int, float))
                and not isinstance(value.get("distancePct"), bool)
            ),
            default=None,
        ),
        "hR5EligibilityStatus": h_r5_status,
        "hR5Eligible": h_r5_hypothesis.get("eligible"),
        "zoneAgeHours": geometric.get("zoneAgeHours"),
        "currentRoleAgeHours": geometric.get("currentRoleAgeHours"),
        "touchCount": geometric.get("touchCount"),
        "reactionCount": geometric.get("reactionCount"),
        "roleFlipCount": geometric.get("roleFlipCount"),
        "touchCountSinceCurrentRole": geometric.get("touchCountSinceCurrentRole"),
        "reactionCountSinceCurrentRole": geometric.get("reactionCountSinceCurrentRole"),
        "roleLifecycleClass": geometric.get("roleLifecycleClass"),
        "directionalEligibleLegacy": geometric.get("directionalEligibleLegacy"),
        "directionalEligibleShadowV2": geometric.get("directionalEligibleShadowV2"),
        "directionalConfidenceShadow": geometric.get("directionalConfidenceShadow"),
        "roleLifecycleStage": geometric.get("roleLifecycleStage"),
        "roleResolutionState": geometric.get("roleResolutionState"),
        "contestationState": geometric.get("contestationState"),
        "kernelRoleTransitionType": geometric.get(
            "kernelRoleTransitionType"
        ),
        "roleEpisodeOrigin": geometric.get("roleEpisodeOrigin"),
        "roleEpisodeOriginEvidence": geometric.get(
            "roleEpisodeOriginEvidence"
        ),
        "historicalRoleEpisode": geometric.get("historicalRoleEpisode"),
        "roleEpisodeOriginVersion": geometric.get(
            "roleEpisodeOriginVersion"
        ),
        "roleEpisodeOriginSemanticManifestHash": geometric.get(
            "roleEpisodeOriginSemanticManifestHash"
        ),
        "nearestGeometricSupportAvailabilityTimestampKnown": geometric.get(
            "availabilityTimestampKnown"
        ),
        "nearestGeometricSupportAvailableAtAnalysis": geometric.get(
            "availableAtAnalysis"
        ),
        "nearestGeometricSupportAvailabilityExclusionReason": geometric.get(
            "availabilityExclusionReason"
        ),
        "unknownAvailabilityExcludedSupportCount": support_availability.get(
            "unknownAvailabilityExcludedCount"
        ),
        "futureAvailabilityExcludedSupportCount": support_availability.get(
            "futureAvailabilityExcludedCount"
        ),
        "unknownAvailabilityExcludedResistanceCount": (
            resistance_availability.get(
                "unknownAvailabilityExcludedCount"
            )
        ),
        "futureAvailabilityExcludedResistanceCount": (
            resistance_availability.get(
                "futureAvailabilityExcludedCount"
            )
        ),
        "kernelDirectionalEligible": geometric.get("kernelDirectionalEligible"),
        "kernelDirectionalConfidence": geometric.get(
            "kernelDirectionalConfidence"
        ),
        "kernelSupportLifecycleStage": geometric.get(
            "kernelSupportLifecycleStage"
        ),
        "kernelRoleResolutionState": geometric.get(
            "kernelRoleResolutionState"
        ),
        "kernelContestationState": geometric.get(
            "kernelContestationState"
        ),
        "kernelDirectionalSemanticManifestHash": geometric.get(
            "kernelDirectionalSemanticManifestHash"
        ),
    }


def iter_market_structure_memory_research_csv(items):
    """Yield CSV chunks while retaining at most one hydrated research row."""

    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=list(MARKET_STRUCTURE_MEMORY_RESEARCH_COLUMNS),
        lineterminator="\n",
    )
    writer.writeheader()
    yield output.getvalue()
    for item in items:
        output.seek(0)
        output.truncate(0)
        row = flatten_market_structure_research_row(item)
        if row is not None:
            writer.writerow(row)
            yield output.getvalue()


def build_market_structure_memory_research_csv(items: Sequence[Mapping[str, Any]]) -> str:
    return "".join(iter_market_structure_memory_research_csv(items))
