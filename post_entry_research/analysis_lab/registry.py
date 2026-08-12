"""Explicit Stage-8 feature and future-label registries.

Only registry names may be used by an experiment.  This is the physical X/Y
separation boundary: Stage-6 and Stage-7 evaluation values are labels, never X.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True, slots=True)
class RegistryItem:
    name: str
    origin_stage: int
    path: str
    family: str
    causal_or_future: str
    value_type: str
    quality_dependency: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name, "originStage": self.origin_stage, "path": self.path,
            "family": self.family, "causalOrFuture": self.causal_or_future,
            "type": self.value_type, "qualityDependency": self.quality_dependency,
        }


def _feature(name: str, stage: int, path: str, family: str, value_type: str = "NUMBER", quality: str | None = None) -> RegistryItem:
    return RegistryItem(name, stage, path, family, "CAUSAL", value_type, quality)


FEATURE_REGISTRY: dict[str, RegistryItem] = {
    # Stage 4 current-time primitives
    "priceChange1hPct": _feature("priceChange1hPct", 4, "feature.features.priceChange1hPct", "PRICE_MOMENTUM"),
    "atrPct1h": _feature("atrPct1h", 4, "feature.features.atrPct1h", "VOLATILITY"),
    "normalizedMove1h": _feature("normalizedMove1h", 4, "feature.features.normalizedMove1h", "PRICE_MOMENTUM"),
    "relativeVolume15m": _feature("relativeVolume15m", 4, "feature.features.relativeVolume15m", "VOLUME_RVOL"),
    "openInterestChange1hPct": _feature("openInterestChange1hPct", 4, "feature.features.openInterestChange1hPct", "OPEN_INTEREST"),
    "fundingRatePct": _feature("fundingRatePct", 4, "feature.features.fundingRatePct", "FUNDING"),
    "cvdDeltaRatio1hPct": _feature("cvdDeltaRatio1hPct", 4, "feature.features.cvdDeltaRatio1hPct", "ORDER_FLOW"),
    "emaDistanceAtr": _feature("emaDistanceAtr", 4, "feature.features.emaDistanceAtr", "EMA_TREND"),
    "breakoutFreshness": _feature("breakoutFreshness", 4, "feature.features.breakoutFreshness", "BREAKOUT"),
    "legacyScore": _feature("legacyScore", 4, "feature.features.score", "SCORES"),
    "opportunityScore": _feature("opportunityScore", 4, "feature.features.scores.opportunity", "SCORES"),
    "setupQualityScore": _feature("setupQualityScore", 4, "feature.features.scores.setupQuality", "SCORES"),
    "riskScore": _feature("riskScore", 4, "feature.features.scores.risk", "SCORES"),
    "confidenceScore": _feature("confidenceScore", 4, "feature.features.scores.confidence", "SCORES"),
    "price1h1_0": _feature("price1h1_0", 4, "feature.thresholdMembership.price1h1_0", "SCANNER_ELIGIBILITY", "BOOLEAN"),
    "minutesSinceEntry": _feature("minutesSinceEntry", 4, "identity.minutesSinceEntry", "TIME_SINCE_ENTRY", "NUMBER"),
    # Stage 5 causal running state and transitions
    "runningMfePct": _feature("runningMfePct", 5, "derived.runningState.runningMfePct", "RUNNING_STATE", quality="runningState=COMPLETE"),
    "runningMaePct": _feature("runningMaePct", 5, "derived.runningState.runningMaePct", "RUNNING_STATE", quality="runningState=COMPLETE"),
    "givebackFromPeakPctPoints": _feature("givebackFromPeakPctPoints", 5, "derived.runningState.givebackFromPeakPctPoints", "RUNNING_STATE", quality="runningState=COMPLETE"),
    "minutesSinceRunningPeak": _feature("minutesSinceRunningPeak", 5, "derived.runningState.minutesSinceRunningPeak", "RUNNING_STATE", quality="runningState=COMPLETE"),
    "priceChange1hDelta15m": _feature("priceChange1hDelta15m", 5, "derived.deltas.15m.priceChange1hPct", "TEMPORAL_DELTAS", quality="delta15m=COMPLETE"),
    "relativeVolumeDelta15m": _feature("relativeVolumeDelta15m", 5, "derived.deltas.15m.relativeVolume15m", "TEMPORAL_DELTAS", quality="delta15m=COMPLETE"),
    "oiChangeDelta15m": _feature("oiChangeDelta15m", 5, "derived.deltas.15m.openInterestChange1hPct", "TEMPORAL_DELTAS", quality="delta15m=COMPLETE"),
    "cvdDelta15m": _feature("cvdDelta15m", 5, "derived.deltas.15m.cvdDeltaRatio1hPct", "TEMPORAL_DELTAS", quality="delta15m=COMPLETE"),
    "legacyScoreDelta15m": _feature("legacyScoreDelta15m", 5, "derived.deltas.15m.legacyScore", "TEMPORAL_DELTAS", quality="delta15m=COMPLETE"),
    "marketPhase": _feature("marketPhase", 5, "derived.temporalMarketPhase.phase", "MARKET_PHASE", "CATEGORY", "derivedQuality.marketPhaseReplay=COMPLETE"),
    "eligibilityLostThisBar": _feature("eligibilityLostThisBar", 5, "derived.transitions.scannerEligibility.eligibilityLostThisBar", "TEMPORAL_TRANSITIONS", "BOOLEAN"),
    "eligibilityRegainedThisBar": _feature("eligibilityRegainedThisBar", 5, "derived.transitions.scannerEligibility.regainedThisBar", "TEMPORAL_TRANSITIONS", "BOOLEAN"),
    # Stage-4 current-time MarketStructure primitives and Stage-5 causal transitions.
    "resistanceDistanceAtr15m": _feature("resistanceDistanceAtr15m", 4, "feature.marketStructureSummary.semantic.15m.activeResistanceDistanceAtr", "MARKET_STRUCTURE_SR"),
    "supportDistanceAtr15m": _feature("supportDistanceAtr15m", 4, "feature.marketStructureSummary.semantic.15m.activeSupportDistanceAtr", "MARKET_STRUCTURE_SR"),
    "insideResistance15m": _feature("insideResistance15m", 4, "feature.marketStructureSummary.semantic.15m.insideActiveResistance", "MARKET_STRUCTURE_SR", "BOOLEAN"),
    "insideSupport15m": _feature("insideSupport15m", 4, "feature.marketStructureSummary.semantic.15m.insideActiveSupport", "MARKET_STRUCTURE_SR", "BOOLEAN"),
    "directionalResistanceDistanceAtr15m": _feature("directionalResistanceDistanceAtr15m", 4, "feature.marketStructureSummary.semantic.15m.directionalResistanceDistanceAtr", "MARKET_STRUCTURE_SR"),
    "directionalSupportDistanceAtr15m": _feature("directionalSupportDistanceAtr15m", 4, "feature.marketStructureSummary.semantic.15m.directionalSupportDistanceAtr", "MARKET_STRUCTURE_SR"),
    "insideDirectionalResistance15m": _feature("insideDirectionalResistance15m", 4, "feature.marketStructureSummary.semantic.15m.insideDirectionalResistance", "MARKET_STRUCTURE_SR", "BOOLEAN"),
    "insideDirectionalSupport15m": _feature("insideDirectionalSupport15m", 4, "feature.marketStructureSummary.semantic.15m.insideDirectionalSupport", "MARKET_STRUCTURE_SR", "BOOLEAN"),
    "insideBearishFvg15m": _feature("insideBearishFvg15m", 4, "feature.marketStructureSummary.semantic.15m.imbalance.insideBearishActionableFvg", "MARKET_STRUCTURE_FVG", "BOOLEAN"),
    "insideBullishFvg15m": _feature("insideBullishFvg15m", 4, "feature.marketStructureSummary.semantic.15m.imbalance.insideBullishActionableFvg", "MARKET_STRUCTURE_FVG", "BOOLEAN"),
    "relevantKeyLevelCount15m": _feature("relevantKeyLevelCount15m", 4, "feature.marketStructureSummary.semantic.15m.relevantKeyLevelCount", "MARKET_STRUCTURE_SR"),
    "directionalSupportCount15m": _feature("directionalSupportCount15m", 4, "feature.marketStructureSummary.semantic.15m.directionalSupportCount", "MARKET_STRUCTURE_SR"),
    "directionalResistanceCount15m": _feature("directionalResistanceCount15m", 4, "feature.marketStructureSummary.semantic.15m.directionalResistanceCount", "MARKET_STRUCTURE_SR"),
    "actionableBullishFvgCount15m": _feature("actionableBullishFvgCount15m", 4, "feature.marketStructureSummary.semantic.15m.imbalance.actionableBullishCount", "MARKET_STRUCTURE_FVG"),
    "actionableBearishFvgCount15m": _feature("actionableBearishFvgCount15m", 4, "feature.marketStructureSummary.semantic.15m.imbalance.actionableBearishCount", "MARKET_STRUCTURE_FVG"),
    "liquidityVoidCount15m": _feature("liquidityVoidCount15m", 4, "feature.marketStructureSummary.semantic.15m.imbalance.liquidityVoidCount", "MARKET_STRUCTURE_IMBALANCE"),
    "dormantImbalanceCount15m": _feature("dormantImbalanceCount15m", 4, "feature.marketStructureSummary.semantic.15m.imbalance.dormantImbalanceCount", "MARKET_STRUCTURE_IMBALANCE"),
    "resistanceDistanceAtr1h": _feature("resistanceDistanceAtr1h", 4, "feature.marketStructureSummary.semantic.1h.activeResistanceDistanceAtr", "MARKET_STRUCTURE_SR"),
    "supportDistanceAtr1h": _feature("supportDistanceAtr1h", 4, "feature.marketStructureSummary.semantic.1h.activeSupportDistanceAtr", "MARKET_STRUCTURE_SR"),
    "directionalResistanceDistanceAtr1h": _feature("directionalResistanceDistanceAtr1h", 4, "feature.marketStructureSummary.semantic.1h.directionalResistanceDistanceAtr", "MARKET_STRUCTURE_SR"),
    "directionalSupportDistanceAtr1h": _feature("directionalSupportDistanceAtr1h", 4, "feature.marketStructureSummary.semantic.1h.directionalSupportDistanceAtr", "MARKET_STRUCTURE_SR"),
    "relevantKeyLevelCount1h": _feature("relevantKeyLevelCount1h", 4, "feature.marketStructureSummary.semantic.1h.relevantKeyLevelCount", "MARKET_STRUCTURE_SR"),
    "liquidityVoidCount1h": _feature("liquidityVoidCount1h", 4, "feature.marketStructureSummary.semantic.1h.imbalance.liquidityVoidCount", "MARKET_STRUCTURE_IMBALANCE"),
    "dormantImbalanceCount1h": _feature("dormantImbalanceCount1h", 4, "feature.marketStructureSummary.semantic.1h.imbalance.dormantImbalanceCount", "MARKET_STRUCTURE_IMBALANCE"),
    "resistanceDistanceAtrDelta15m": _feature("resistanceDistanceAtrDelta15m", 5, "derived.deltas.15m.resistanceDistanceAtr15m", "MARKET_STRUCTURE_SR", quality="delta15m=COMPLETE"),
    "supportDistanceAtrDelta15m": _feature("supportDistanceAtrDelta15m", 5, "derived.deltas.15m.supportDistanceAtr15m", "MARKET_STRUCTURE_SR", quality="delta15m=COMPLETE"),
    "directionalResistanceDistanceAtrDelta15m": _feature("directionalResistanceDistanceAtrDelta15m", 5, "derived.deltas.15m.directionalResistanceDistanceAtr15m", "MARKET_STRUCTURE_SR", quality="delta15m=COMPLETE"),
    "directionalSupportDistanceAtrDelta15m": _feature("directionalSupportDistanceAtrDelta15m", 5, "derived.deltas.15m.directionalSupportDistanceAtr15m", "MARKET_STRUCTURE_SR", quality="delta15m=COMPLETE"),
    "insideBearishFvgChanged15m": _feature("insideBearishFvgChanged15m", 5, "derived.transitions.marketStructure.15m.insideBearishFvg.changed", "MARKET_STRUCTURE_FVG", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    "insideSupportChanged15m": _feature("insideSupportChanged15m", 5, "derived.transitions.marketStructure.15m.insideSupport.changed", "MARKET_STRUCTURE_SR", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    "insideDirectionalSupportChanged15m": _feature("insideDirectionalSupportChanged15m", 5, "derived.transitions.marketStructure.15m.insideDirectionalSupport.changed", "MARKET_STRUCTURE_SR", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    # Stage-3 native liquidity pools and causal sweep/reclaim lifecycle.
    "liquidity.buySideDistanceAtr15m": _feature("liquidity.buySideDistanceAtr15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.buySideLiquidityDistanceAtr", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.sellSideDistanceAtr15m": _feature("liquidity.sellSideDistanceAtr15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.sellSideLiquidityDistanceAtr", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.buySideDistanceAtr1h": _feature("liquidity.buySideDistanceAtr1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.buySideLiquidityDistanceAtr", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.sellSideDistanceAtr1h": _feature("liquidity.sellSideDistanceAtr1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.sellSideLiquidityDistanceAtr", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.buySideSweep15m": _feature("liquidity.buySideSweep15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.buySideSweep", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.sellSideSweep15m": _feature("liquidity.sellSideSweep15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.sellSideSweep", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.buySideSweep1h": _feature("liquidity.buySideSweep1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.buySideSweep", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.sellSideSweep1h": _feature("liquidity.sellSideSweep1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.sellSideSweep", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.buySideReclaim15m": _feature("liquidity.buySideReclaim15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.buySideReclaim", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.sellSideReclaim15m": _feature("liquidity.sellSideReclaim15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.sellSideReclaim", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.buySideReclaim1h": _feature("liquidity.buySideReclaim1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.buySideReclaim", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.sellSideReclaim1h": _feature("liquidity.sellSideReclaim1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.sellSideReclaim", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.buySideTaken15m": _feature("liquidity.buySideTaken15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.buySideTaken", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.sellSideTaken15m": _feature("liquidity.sellSideTaken15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.sellSideTaken", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.buySideTaken1h": _feature("liquidity.buySideTaken1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.buySideTaken", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.sellSideTaken1h": _feature("liquidity.sellSideTaken1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.sellSideTaken", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN"),
    "liquidity.barsSinceBuySideSweep15m": _feature("liquidity.barsSinceBuySideSweep15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.barsSinceBuySideSweep", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.barsSinceSellSideSweep15m": _feature("liquidity.barsSinceSellSideSweep15m", 4, "feature.marketStructureSummary.semantic.15m.liquidity.barsSinceSellSideSweep", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.barsSinceBuySideSweep1h": _feature("liquidity.barsSinceBuySideSweep1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.barsSinceBuySideSweep", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.barsSinceSellSideSweep1h": _feature("liquidity.barsSinceSellSideSweep1h", 4, "feature.marketStructureSummary.semantic.1h.liquidity.barsSinceSellSideSweep", "MARKET_STRUCTURE_LIQUIDITY"),
    "liquidity.buySideLiquidityDistanceAtrDelta": _feature("liquidity.buySideLiquidityDistanceAtrDelta", 5, "derived.deltas.15m.buySideLiquidityDistanceAtr15m", "MARKET_STRUCTURE_LIQUIDITY", quality="delta15m=COMPLETE"),
    "liquidity.sellSideLiquidityDistanceAtrDelta": _feature("liquidity.sellSideLiquidityDistanceAtrDelta", 5, "derived.deltas.15m.sellSideLiquidityDistanceAtr15m", "MARKET_STRUCTURE_LIQUIDITY", quality="delta15m=COMPLETE"),
    "liquidity.buySideSweepCountDelta": _feature("liquidity.buySideSweepCountDelta", 5, "derived.deltas.15m.buySideSweepCount15m", "MARKET_STRUCTURE_LIQUIDITY", quality="delta15m=COMPLETE"),
    "liquidity.sellSideSweepCountDelta": _feature("liquidity.sellSideSweepCountDelta", 5, "derived.deltas.15m.sellSideSweepCount15m", "MARKET_STRUCTURE_LIQUIDITY", quality="delta15m=COMPLETE"),
    "liquidity.buySideReclaimCountDelta": _feature("liquidity.buySideReclaimCountDelta", 5, "derived.deltas.15m.buySideReclaimCount15m", "MARKET_STRUCTURE_LIQUIDITY", quality="delta15m=COMPLETE"),
    "liquidity.sellSideReclaimCountDelta": _feature("liquidity.sellSideReclaimCountDelta", 5, "derived.deltas.15m.sellSideReclaimCount15m", "MARKET_STRUCTURE_LIQUIDITY", quality="delta15m=COMPLETE"),
    "liquidity.buySideSweepTransition15m": _feature("liquidity.buySideSweepTransition15m", 5, "derived.transitions.marketStructure.15m.buySideSweep", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    "liquidity.sellSideSweepTransition15m": _feature("liquidity.sellSideSweepTransition15m", 5, "derived.transitions.marketStructure.15m.sellSideSweep", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    "liquidity.buySideReclaimTransition15m": _feature("liquidity.buySideReclaimTransition15m", 5, "derived.transitions.marketStructure.15m.buySideReclaim", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    "liquidity.sellSideReclaimTransition15m": _feature("liquidity.sellSideReclaimTransition15m", 5, "derived.transitions.marketStructure.15m.sellSideReclaim", "MARKET_STRUCTURE_LIQUIDITY", "BOOLEAN", "marketStructureTransitions=COMPLETE"),
    # V1.3.5 research-only FVG origin cleanliness. Classification is unchanged.
    "nearestBullishFvgOriginCleanliness15m": _feature(
        "nearestBullishFvgOriginCleanliness15m", 4,
        "feature.marketStructureSummary.semantic.15m.imbalance.nearestBullishFvg.originCleanliness",
        "MARKET_STRUCTURE_FVG_ORIGIN", "CATEGORY"
    ),
    "nearestBearishFvgOriginCleanliness15m": _feature(
        "nearestBearishFvgOriginCleanliness15m", 4,
        "feature.marketStructureSummary.semantic.15m.imbalance.nearestBearishFvg.originCleanliness",
        "MARKET_STRUCTURE_FVG_ORIGIN", "CATEGORY"
    ),
    "nearestBullishFvgPriorOverlapPct15m": _feature(
        "nearestBullishFvgPriorOverlapPct15m", 4,
        "feature.marketStructureSummary.semantic.15m.imbalance.nearestBullishFvg.originPriorOverlapPct",
        "MARKET_STRUCTURE_FVG_ORIGIN"
    ),
    "nearestBearishFvgPriorOverlapPct15m": _feature(
        "nearestBearishFvgPriorOverlapPct15m", 4,
        "feature.marketStructureSummary.semantic.15m.imbalance.nearestBearishFvg.originPriorOverlapPct",
        "MARKET_STRUCTURE_FVG_ORIGIN"
    ),
    "nearestBullishFvgOriginCleanliness1h": _feature(
        "nearestBullishFvgOriginCleanliness1h", 4,
        "feature.marketStructureSummary.semantic.1h.imbalance.nearestBullishFvg.originCleanliness",
        "MARKET_STRUCTURE_FVG_ORIGIN", "CATEGORY"
    ),
    "nearestBearishFvgOriginCleanliness1h": _feature(
        "nearestBearishFvgOriginCleanliness1h", 4,
        "feature.marketStructureSummary.semantic.1h.imbalance.nearestBearishFvg.originCleanliness",
        "MARKET_STRUCTURE_FVG_ORIGIN", "CATEGORY"
    ),
    "nearestBullishFvgPriorOverlapPct1h": _feature(
        "nearestBullishFvgPriorOverlapPct1h", 4,
        "feature.marketStructureSummary.semantic.1h.imbalance.nearestBullishFvg.originPriorOverlapPct",
        "MARKET_STRUCTURE_FVG_ORIGIN"
    ),
    "nearestBearishFvgPriorOverlapPct1h": _feature(
        "nearestBearishFvgPriorOverlapPct1h", 4,
        "feature.marketStructureSummary.semantic.1h.imbalance.nearestBearishFvg.originPriorOverlapPct",
        "MARKET_STRUCTURE_FVG_ORIGIN"
    ),
    # Frozen-entry resistance interaction trajectory.
    "upsideBarrierState15m": _feature(
        "upsideBarrierState15m", 5, "derived.structureInteraction.timeframes.15m.state",
        "MARKET_STRUCTURE_INTERACTION", "CATEGORY"
    ),
    "upsideBarrierState1h": _feature(
        "upsideBarrierState1h", 5, "derived.structureInteraction.timeframes.1h.state",
        "MARKET_STRUCTURE_INTERACTION", "CATEGORY"
    ),
    "upsideBarrierEntryContext15m": _feature(
        "upsideBarrierEntryContext15m", 5, "derived.structureInteraction.timeframes.15m.entryContext",
        "MARKET_STRUCTURE_INTERACTION", "CATEGORY"
    ),
    "upsideBarrierEntryContext1h": _feature(
        "upsideBarrierEntryContext1h", 5, "derived.structureInteraction.timeframes.1h.entryContext",
        "MARKET_STRUCTURE_INTERACTION", "CATEGORY"
    ),
    "upsideBarrierAcceptedAbove15m": _feature(
        "upsideBarrierAcceptedAbove15m", 5, "derived.structureInteraction.timeframes.15m.everAcceptedAbove",
        "MARKET_STRUCTURE_INTERACTION", "BOOLEAN"
    ),
    "upsideBarrierFailedBreak15m": _feature(
        "upsideBarrierFailedBreak15m", 5, "derived.structureInteraction.timeframes.15m.everFailedBreak",
        "MARKET_STRUCTURE_INTERACTION", "BOOLEAN"
    ),
    "upsideBarrierRejectedBelow15m": _feature(
        "upsideBarrierRejectedBelow15m", 5, "derived.structureInteraction.timeframes.15m.everRejectedBelow",
        "MARKET_STRUCTURE_INTERACTION", "BOOLEAN"
    ),
    "upsideBarrierAcceptedAbove1h": _feature(
        "upsideBarrierAcceptedAbove1h", 5, "derived.structureInteraction.timeframes.1h.everAcceptedAbove",
        "MARKET_STRUCTURE_INTERACTION", "BOOLEAN"
    ),
    "upsideBarrierFailedBreak1h": _feature(
        "upsideBarrierFailedBreak1h", 5, "derived.structureInteraction.timeframes.1h.everFailedBreak",
        "MARKET_STRUCTURE_INTERACTION", "BOOLEAN"
    ),
    "upsideBarrierRejectedBelow1h": _feature(
        "upsideBarrierRejectedBelow1h", 5, "derived.structureInteraction.timeframes.1h.everRejectedBelow",
        "MARKET_STRUCTURE_INTERACTION", "BOOLEAN"
    ),
}

# Additive, decision-neutral MarketStructure formation/validation research
# features. Keeping these generated from an explicit mapping avoids four-way
# support/resistance and bullish/bearish copy drift while preserving stable
# registry names and paths.
_SR_VALIDATION_FEATURES = {
    "touchCount": "NUMBER",
    "reactionCount": "NUMBER",
    "pivotIsPrevious20Extreme": "BOOLEAN",
    "pivotDistanceBeyondPreviousExtremeAtr": "NUMBER",
    "touchEpisodeCount20": "NUMBER",
    "reactionCount20": "NUMBER",
    "maxReactionAtr20": "NUMBER",
    "breakCount20": "NUMBER",
    "reclaimCount20": "NUMBER",
    "roleFlipCount20": "NUMBER",
    "validatedAtMs": "NUMBER",
    "validationClass": "CATEGORY",
}
for _timeframe in ("15m", "1h"):
    for _role in ("Support", "Resistance"):
        _selector = f"nearestActive{_role}"
        for _field, _value_type in _SR_VALIDATION_FEATURES.items():
            _name = f"active{_role}{_field[0].upper()}{_field[1:]}{_timeframe}"
            FEATURE_REGISTRY[_name] = _feature(
                _name,
                4,
                f"feature.marketStructureSummary.semantic.{_timeframe}.{_selector}.{_field}",
                "MARKET_STRUCTURE_SR_VALIDATION",
                _value_type,
            )

    # Legacy directional-position selectors are retained for the requested
    # above/below FVG-to-outcome projections. A null status/distance means no
    # matching active FVG at that snapshot.
    for _direction, _position in (("Bullish", "Below"), ("Bearish", "Above")):
        _selector = f"nearest{_direction}Fvg{_position}"
        for _field, _value_type in (
            ("status", "CATEGORY"),
            ("distanceAtr", "NUMBER"),
            ("validationClass", "CATEGORY"),
        ):
            _name = f"{_selector}{_field[0].upper()}{_field[1:]}{_timeframe}"
            FEATURE_REGISTRY[_name] = _feature(
                _name,
                4,
                f"feature.marketStructureSummary.{_timeframe}.{_selector}.{_field}",
                "MARKET_STRUCTURE_FVG_POSITION",
                _value_type,
            )

_FVG_VALIDATION_FEATURES = {
    "bCandleRangePercentile20": "NUMBER",
    "bCandleVolumePercentile20": "NUMBER",
    "bCandleBreaksPrevious20Extreme": "BOOLEAN",
    "barsToFirstTouch": "NUMBER",
    "firstTouchMitigationPct": "NUMBER",
    "reactionAtr5Bars": "NUMBER",
    "reactionAtr10Bars": "NUMBER",
    "reactionAtr20Bars": "NUMBER",
    "maxReactionAtrBeforeInvalidation": "NUMBER",
    "barsToFullMitigation": "NUMBER",
    "barsToInvalidation": "NUMBER",
    "validationClass": "CATEGORY",
}
for _timeframe in ("15m", "1h"):
    for _direction in ("Bullish", "Bearish"):
        _selector = f"nearest{_direction}Fvg"
        for _field, _value_type in _FVG_VALIDATION_FEATURES.items():
            _name = f"nearest{_direction}Fvg{_field[0].upper()}{_field[1:]}{_timeframe}"
            FEATURE_REGISTRY[_name] = _feature(
                _name,
                4,
                (
                    f"feature.marketStructureSummary.semantic.{_timeframe}."
                    f"imbalance.{_selector}.{_field}"
                ),
                "MARKET_STRUCTURE_FVG_VALIDATION",
                _value_type,
            )


def _label(name: str, path: str, family: str, value_type: str = "NUMBER", quality: str | None = None) -> RegistryItem:
    return RegistryItem(name, 6, path, family, "FUTURE_LABEL", value_type, quality)


LABEL_REGISTRY: dict[str, RegistryItem] = {
    "fixed60m.longMfePct": _label("fixed60m.longMfePct", "label.fixedHorizons.60m.longMfePct", "LONG_CONTINUATION", quality="fixed60m=COMPLETE"),
    "fixed60m.longMaePct": _label("fixed60m.longMaePct", "label.fixedHorizons.60m.longMaePct", "LONG_TAIL_RISK", quality="fixed60m=COMPLETE"),
    "fixed60m.shortMfePct": _label("fixed60m.shortMfePct", "label.fixedHorizons.60m.shortMfePct", "SHORT_REVERSAL", quality="fixed60m=COMPLETE"),
    "fixed60m.shortMaePct": _label("fixed60m.shortMaePct", "label.fixedHorizons.60m.shortMaePct", "SHORT_REVERSAL", quality="fixed60m=COMPLETE"),
    "fixed120m.longMfePct": _label("fixed120m.longMfePct", "label.fixedHorizons.120m.longMfePct", "LONG_CONTINUATION", quality="fixed120m=COMPLETE"),
    "fixed120m.longMaePct": _label("fixed120m.longMaePct", "label.fixedHorizons.120m.longMaePct", "LONG_TAIL_RISK", quality="fixed120m=COMPLETE"),
    "fixed120m.shortMfePct": _label("fixed120m.shortMfePct", "label.fixedHorizons.120m.shortMfePct", "SHORT_REVERSAL", quality="fixed120m=COMPLETE"),
    "fixed120m.shortMaePct": _label("fixed120m.shortMaePct", "label.fixedHorizons.120m.shortMaePct", "SHORT_REVERSAL", quality="fixed120m=COMPLETE"),
    "remainingTrackedPath.remainingLongMfePct": _label("remainingTrackedPath.remainingLongMfePct", "label.remainingTrackedPath.remainingLongMfePct", "LONG_CONTINUATION", quality="remainingTrackedPath=COMPLETE"),
    "remainingTrackedPath.remainingLongMaePct": _label("remainingTrackedPath.remainingLongMaePct", "label.remainingTrackedPath.remainingLongMaePct", "LONG_TAIL_RISK", quality="remainingTrackedPath=COMPLETE"),
    "longThresholdHits.1pct.hit": _label("longThresholdHits.1pct.hit", "label.longThresholdHits.1pct.hit", "LONG_CONTINUATION", "BOOLEAN", "longThresholdHits=COMPLETE"),
    "longThresholdHits.2pct.hit": _label("longThresholdHits.2pct.hit", "label.longThresholdHits.2pct.hit", "LONG_CONTINUATION", "BOOLEAN", "longThresholdHits=COMPLETE"),
    "longThresholdHits.3pct.hit": _label("longThresholdHits.3pct.hit", "label.longThresholdHits.3pct.hit", "LONG_CONTINUATION", "BOOLEAN", "longThresholdHits=COMPLETE"),
    "longThresholdHits.3pct.firstHitObservedAtMs": _label("longThresholdHits.3pct.firstHitObservedAtMs", "label.longThresholdHits.3pct.firstHitObservedAtMs", "LONG_CONTINUATION", quality="longThresholdHits=COMPLETE"),
    "shortThresholdHits.1pct.hit": _label("shortThresholdHits.1pct.hit", "label.shortThresholdHits.1pct.hit", "SHORT_REVERSAL", "BOOLEAN", "shortThresholdHits=COMPLETE"),
    "shortThresholdHits.2pct.hit": _label("shortThresholdHits.2pct.hit", "label.shortThresholdHits.2pct.hit", "SHORT_REVERSAL", "BOOLEAN", "shortThresholdHits=COMPLETE"),
    "shortThresholdHits.3pct.hit": _label("shortThresholdHits.3pct.hit", "label.shortThresholdHits.3pct.hit", "SHORT_REVERSAL", "BOOLEAN", "shortThresholdHits=COMPLETE"),
    "shortThresholdHits.3pct.firstHitObservedAtMs": _label("shortThresholdHits.3pct.firstHitObservedAtMs", "label.shortThresholdHits.3pct.firstHitObservedAtMs", "SHORT_REVERSAL", quality="shortThresholdHits=COMPLETE"),
    "peakLabels.futureAdditionalRunningMfePctPoints": _label("peakLabels.futureAdditionalRunningMfePctPoints", "label.peakLabels.futureAdditionalRunningMfePctPoints", "PEAK", quality="peakLabels=COMPLETE"),
    "peakLabels.finalPeakAlreadyObserved": _label("peakLabels.finalPeakAlreadyObserved", "label.peakLabels.finalPeakAlreadyObserved", "PEAK", "BOOLEAN", "peakLabels=COMPLETE"),
    "givebackLabels.additionalGivebackRiskPctPoints": _label("givebackLabels.additionalGivebackRiskPctPoints", "label.givebackLabels.additionalGivebackRiskPctPoints", "GIVEBACK", quality="givebackLabels=COMPLETE"),
}


def require_feature(name: str) -> RegistryItem:
    try:
        return FEATURE_REGISTRY[name]
    except KeyError as error:
        raise ValueError(f"Stage8 feature registry dışı veya future origin feature: {name}") from error


def require_label(name: str) -> RegistryItem:
    try:
        return LABEL_REGISTRY[name]
    except KeyError as error:
        raise ValueError(f"Stage8 label registry dışı: {name}") from error


def registry_manifest() -> dict[str, object]:
    return {
        "featureRegistry": [FEATURE_REGISTRY[key].to_dict() for key in sorted(FEATURE_REGISTRY)],
        "labelRegistry": [LABEL_REGISTRY[key].to_dict() for key in sorted(LABEL_REGISTRY)],
    }
