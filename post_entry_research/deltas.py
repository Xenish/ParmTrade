"""Exact-time numeric deltas for Stage-5 derived research."""
from __future__ import annotations

import math
from typing import Mapping

LEGACY_NUMERIC_DELTA_FIELDS = (
    "priceChange1hPct",
    "normalizedMove1h",
    "relativeVolume15m",
    "breakoutCandleRvol15m",
    "takerBuyShare15mPct",
    "takerBuyShare1hPct",
    "cvdProxy1hQuote",
    "cvdDeltaRatio1hPct",
    "openInterestChange1hPct",
    "fundingRatePct",
    "emaDistanceAtr",
    "legacyScore",
    "opportunityScore",
    "setupQualityScore",
    "riskScore",
    "confidenceScore",
    "supportDistanceAtr15m",
    "resistanceDistanceAtr15m",
    "supportDistanceAtr1h",
    "resistanceDistanceAtr1h",
)

PRE_LIQUIDITY_SEMANTIC_NUMERIC_DELTA_FIELDS = (
    "directionalSupportCount15m",
    "directionalResistanceCount15m",
    "relevantKeyLevelCount15m",
    "actionableBullishCount15m",
    "actionableBearishCount15m",
    "liquidityVoidCount15m",
    "dormantImbalanceCount15m",
    "directionalSupportCount1h",
    "directionalResistanceCount1h",
    "relevantKeyLevelCount1h",
    "liquidityVoidCount1h",
    "dormantImbalanceCount1h",
)

LIQUIDITY_NUMERIC_DELTA_FIELDS = (
    "buySideLiquidityDistanceAtr15m",
    "sellSideLiquidityDistanceAtr15m",
    "buySideSweepCount15m",
    "sellSideSweepCount15m",
    "buySideReclaimCount15m",
    "sellSideReclaimCount15m",
    "buySideLiquidityDistanceAtr1h",
    "sellSideLiquidityDistanceAtr1h",
    "buySideSweepCount1h",
    "sellSideSweepCount1h",
    "buySideReclaimCount1h",
    "sellSideReclaimCount1h",
)

PRE_LIQUIDITY_NUMERIC_DELTA_FIELDS = (
    LEGACY_NUMERIC_DELTA_FIELDS + PRE_LIQUIDITY_SEMANTIC_NUMERIC_DELTA_FIELDS
)
PRE_ACTIVE_NUMERIC_DELTA_FIELDS = (
    PRE_LIQUIDITY_NUMERIC_DELTA_FIELDS + LIQUIDITY_NUMERIC_DELTA_FIELDS
)
ACTIVE_DIRECTIONAL_NUMERIC_DELTA_FIELDS = (
    "directionalSupportDistanceAtr15m",
    "directionalResistanceDistanceAtr15m",
    "directionalSupportDistanceAtr1h",
    "directionalResistanceDistanceAtr1h",
)
ACTIVE_GENERIC_DISTANCE_FIELDS = frozenset({
    "supportDistanceAtr15m", "resistanceDistanceAtr15m",
    "supportDistanceAtr1h", "resistanceDistanceAtr1h",
})
NUMERIC_DELTA_FIELDS = (
    PRE_ACTIVE_NUMERIC_DELTA_FIELDS + ACTIVE_DIRECTIONAL_NUMERIC_DELTA_FIELDS
)


def _numeric(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _uses_active_distance_semantics(row: Mapping) -> bool:
    summary = row.get("marketStructureSummary") if isinstance(row, Mapping) else None
    semantic = summary.get("semantic") if isinstance(summary, Mapping) else None
    if not isinstance(semantic, Mapping):
        return False
    return all(
        isinstance(semantic.get(timeframe), Mapping)
        and "activeSupportDistanceAtr" in semantic[timeframe]
        and "activeResistanceDistanceAtr" in semantic[timeframe]
        for timeframe in ("15m", "1h")
    )


def extract_numeric_delta_values(stage4_row: Mapping) -> dict[str, float | None]:
    features = stage4_row.get("features") if isinstance(stage4_row, Mapping) else None
    summary = stage4_row.get("marketStructureSummary") if isinstance(stage4_row, Mapping) else None
    if not isinstance(features, Mapping):
        raise TypeError("Stage-4 features mapping olmalıdır.")
    if not isinstance(summary, Mapping):
        raise TypeError("Stage-4 marketStructureSummary mapping olmalıdır.")
    scores = features.get("scores") if isinstance(features.get("scores"), Mapping) else {}
    semantic = summary.get("semantic") if isinstance(summary.get("semantic"), Mapping) else None
    uses_semantic = semantic is not None
    source = semantic if uses_semantic else summary
    tf15 = source.get("15m") if isinstance(source.get("15m"), Mapping) else {}
    tf1h = source.get("1h") if isinstance(source.get("1h"), Mapping) else {}
    im15 = tf15.get("imbalance") if isinstance(tf15.get("imbalance"), Mapping) else {}
    im1h = tf1h.get("imbalance") if isinstance(tf1h.get("imbalance"), Mapping) else {}
    liq15 = tf15.get("liquidity") if isinstance(tf15.get("liquidity"), Mapping) else {}
    liq1h = tf1h.get("liquidity") if isinstance(tf1h.get("liquidity"), Mapping) else {}
    uses_active = uses_semantic and (
        "activeSupportDistanceAtr" in tf15 or "activeResistanceDistanceAtr" in tf15
    )
    return {
        "priceChange1hPct": _numeric(features.get("priceChange1hPct")),
        "normalizedMove1h": _numeric(features.get("normalizedMove1h")),
        "relativeVolume15m": _numeric(features.get("relativeVolume15m")),
        "breakoutCandleRvol15m": _numeric(features.get("breakoutCandleRvol15m")),
        "takerBuyShare15mPct": _numeric(features.get("takerBuyShare15mPct")),
        "takerBuyShare1hPct": _numeric(features.get("takerBuyShare1hPct")),
        "cvdProxy1hQuote": _numeric(features.get("cvdProxy1hQuote")),
        "cvdDeltaRatio1hPct": _numeric(features.get("cvdDeltaRatio1hPct")),
        "openInterestChange1hPct": (
            _numeric(features.get("openInterestChange1hPct"))
            if features.get("oiChangeAvailable") is True else None
        ),
        "fundingRatePct": _numeric(features.get("fundingRatePct")),
        "emaDistanceAtr": _numeric(features.get("emaDistanceAtr")),
        "legacyScore": _numeric(features.get("legacyScore")),
        "opportunityScore": _numeric(scores.get("opportunity")),
        "setupQualityScore": _numeric(scores.get("setupQuality")),
        "riskScore": _numeric(scores.get("risk")),
        "confidenceScore": _numeric(scores.get("confidence")),
        "supportDistanceAtr15m": _numeric(tf15.get(
            "activeSupportDistanceAtr" if uses_active
            else "directionalSupportDistanceAtr" if uses_semantic
            else "supportDistanceAtr"
        )),
        "resistanceDistanceAtr15m": _numeric(tf15.get(
            "activeResistanceDistanceAtr" if uses_active
            else "directionalResistanceDistanceAtr" if uses_semantic
            else "resistanceDistanceAtr"
        )),
        "supportDistanceAtr1h": _numeric(tf1h.get(
            "activeSupportDistanceAtr" if uses_active
            else "directionalSupportDistanceAtr" if uses_semantic
            else "supportDistanceAtr"
        )),
        "resistanceDistanceAtr1h": _numeric(tf1h.get(
            "activeResistanceDistanceAtr" if uses_active
            else "directionalResistanceDistanceAtr" if uses_semantic
            else "resistanceDistanceAtr"
        )),
        "directionalSupportDistanceAtr15m": _numeric(tf15.get("directionalSupportDistanceAtr")),
        "directionalResistanceDistanceAtr15m": _numeric(tf15.get("directionalResistanceDistanceAtr")),
        "directionalSupportDistanceAtr1h": _numeric(tf1h.get("directionalSupportDistanceAtr")),
        "directionalResistanceDistanceAtr1h": _numeric(tf1h.get("directionalResistanceDistanceAtr")),
        "directionalSupportCount15m": _numeric(tf15.get("directionalSupportCount")),
        "directionalResistanceCount15m": _numeric(tf15.get("directionalResistanceCount")),
        "relevantKeyLevelCount15m": _numeric(tf15.get("relevantKeyLevelCount")),
        "actionableBullishCount15m": _numeric(im15.get("actionableBullishCount")),
        "actionableBearishCount15m": _numeric(im15.get("actionableBearishCount")),
        "liquidityVoidCount15m": _numeric(im15.get("liquidityVoidCount")),
        "dormantImbalanceCount15m": _numeric(im15.get("dormantImbalanceCount")),
        "directionalSupportCount1h": _numeric(tf1h.get("directionalSupportCount")),
        "directionalResistanceCount1h": _numeric(tf1h.get("directionalResistanceCount")),
        "relevantKeyLevelCount1h": _numeric(tf1h.get("relevantKeyLevelCount")),
        "liquidityVoidCount1h": _numeric(im1h.get("liquidityVoidCount")),
        "dormantImbalanceCount1h": _numeric(im1h.get("dormantImbalanceCount")),
        "buySideLiquidityDistanceAtr15m": _numeric(liq15.get("buySideLiquidityDistanceAtr")),
        "sellSideLiquidityDistanceAtr15m": _numeric(liq15.get("sellSideLiquidityDistanceAtr")),
        "buySideSweepCount15m": _numeric(liq15.get("buySideSweepCount")),
        "sellSideSweepCount15m": _numeric(liq15.get("sellSideSweepCount")),
        "buySideReclaimCount15m": _numeric(liq15.get("buySideReclaimCount")),
        "sellSideReclaimCount15m": _numeric(liq15.get("sellSideReclaimCount")),
        "buySideLiquidityDistanceAtr1h": _numeric(liq1h.get("buySideLiquidityDistanceAtr")),
        "sellSideLiquidityDistanceAtr1h": _numeric(liq1h.get("sellSideLiquidityDistanceAtr")),
        "buySideSweepCount1h": _numeric(liq1h.get("buySideSweepCount")),
        "sellSideSweepCount1h": _numeric(liq1h.get("sellSideSweepCount")),
        "buySideReclaimCount1h": _numeric(liq1h.get("buySideReclaimCount")),
        "sellSideReclaimCount1h": _numeric(liq1h.get("sellSideReclaimCount")),
    }


def build_delta_window(current_row: Mapping, past_row: Mapping | None, *, missing_reason: str | None = None) -> dict[str, object]:
    summary = current_row.get("marketStructureSummary") if isinstance(current_row, Mapping) else None
    semantic = summary.get("semantic") if isinstance(summary, Mapping) else None
    tf15 = semantic.get("15m") if isinstance(semantic, Mapping) else None
    fields = (
        NUMERIC_DELTA_FIELDS
        if isinstance(tf15, Mapping) and "activeSupportDistanceAtr" in tf15
        else PRE_ACTIVE_NUMERIC_DELTA_FIELDS
        if isinstance(tf15, Mapping) and isinstance(tf15.get("liquidity"), Mapping)
        else PRE_LIQUIDITY_NUMERIC_DELTA_FIELDS
        if isinstance(semantic, Mapping)
        else LEGACY_NUMERIC_DELTA_FIELDS
    )
    if past_row is None:
        return {
            "available": False,
            "missingReason": missing_reason or "NO_EXACT_PRIOR_SNAPSHOT",
            **{field: None for field in fields},
        }
    current = extract_numeric_delta_values(current_row)
    past = extract_numeric_delta_values(past_row)
    distance_basis_matches = (
        _uses_active_distance_semantics(current_row)
        == _uses_active_distance_semantics(past_row)
    )
    values = {}
    for field in fields:
        left, right = current[field], past[field]
        values[field] = (
            None
            if (
                left is None or right is None
                or (field in ACTIVE_GENERIC_DISTANCE_FIELDS and not distance_basis_matches)
            )
            else left - right
        )
    return {"available": True, "missingReason": None, **values}


def build_numeric_deltas(
    current_row: Mapping,
    rows_by_time: Mapping[int, Mapping],
    *,
    windows_minutes: tuple[int, ...],
) -> dict[str, dict[str, object]]:
    analysis_time = current_row.get("analysisTimeMs")
    if isinstance(analysis_time, bool) or not isinstance(analysis_time, int):
        raise TypeError("analysisTimeMs int olmalıdır.")
    output = {}
    for window in windows_minutes:
        target = analysis_time - window * 60_000
        prior = rows_by_time.get(target)
        if target < current_row.get("entryTimeMs", 0):
            reason = "NO_PRIOR_SNAPSHOT"
        elif prior is None:
            reason = "MISSING_EXACT_PRIOR_SNAPSHOT"
        else:
            reason = None
        output[f"{window}m"] = build_delta_window(current_row, prior, missing_reason=reason)
    return output
