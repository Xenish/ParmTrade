"""Independent canonical oracle for the GENESIS_V1 research contract.

This module deliberately does not import ``genesis.classifier`` or any other
production classifier code.  It is the standalone research definition used to
build and verify frozen expected-output fixtures.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


ORACLE_VERSION = "GENESIS_V1_CANONICAL_ORACLE_V1"
CLASSIFIER_VERSION = "GENESIS_V1"
RECOVERY_BOUNDARY_EPSILON = 1e-9

REQUIRED_FEATURES = (
    "candidateReturn1h",
    "rvolDelta30m",
    "oiDelta30m",
    "takerBuyShareDelta30m",
    "recent30Return",
    "prior30Return",
    "nonOverlapping30mAccelerationPctPoints",
    "recoveryFromRecentLowPct",
    "marketMedianRvol15m",
)

OUTPUT_FIELDS = (
    "genesisClassifierVersion",
    "candidateReturn1h",
    "rvolDelta30m",
    "oiDelta30m",
    "takerBuyShareDelta30m",
    "recent30Return",
    "prior30Return",
    "acceleration30",
    "recoveryFromRecentLowPct",
    "marketMedianRvol15m",
    "participationClass",
    "impulseClass",
    "phaseClass",
    "recovery45Class",
    "marketClass",
    "genesisState",
    "genesisDataQuality",
    "genesisMissingFeatures",
    "genesisReasonCodes",
)

_PARTICIPATION_FEATURES = (
    "rvolDelta30m",
    "oiDelta30m",
    "takerBuyShareDelta30m",
)
_BUILD_PARTICIPATION = frozenset(("BROAD_BUILD", "BUILD_BIASED"))


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _canonical_state(
    participation: str,
    impulse: str,
    phase: str,
    recovery: str,
    market: str,
) -> tuple[str, str]:
    if market == "WEAK_MARKET":
        return "WEAK_MARKET_GENESIS", "STATE_WEAK_MARKET"
    if phase == "DECELERATING":
        return "FRONT_LOADED_DECEL", "STATE_DECELERATING_PHASE"
    if impulse == "HIGH" and recovery == "OVEREXTENDED":
        return "HIGH_OVEREXTENDED", "STATE_HIGH_IMPULSE_OVEREXTENDED"
    if impulse == "HIGH" and recovery == "MID" and participation in _BUILD_PARTICIPATION:
        return (
            "HIGH_CLEAN_BUILD",
            "STATE_HIGH_IMPULSE_MID_RECOVERY_BUILD_PARTICIPATION",
        )
    if (
        impulse == "NORMAL"
        and phase == "ACCELERATING"
        and recovery in {"LOW", "MID"}
        and participation in _BUILD_PARTICIPATION
    ):
        return (
            "UNDERDEVELOPED_BUILD",
            "STATE_NORMAL_IMPULSE_ACCELERATING_LOW_MID_RECOVERY_BUILD_PARTICIPATION",
        )
    return "MIXED_OTHER", "STATE_MIXED_OTHER_FALLBACK"


def classify_canonical_genesis_v1(features: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate the standalone canonical GENESIS_V1 research definition."""

    if not isinstance(features, Mapping):
        raise TypeError("features must be a mapping")
    values = {field: _finite(features.get(field)) for field in REQUIRED_FEATURES}
    missing = [field for field in REQUIRED_FEATURES if values[field] is None]

    participation = None
    if all(values[field] is not None for field in _PARTICIPATION_FEATURES):
        positive_count = sum(values[field] > 0.0 for field in _PARTICIPATION_FEATURES)
        participation = {
            3: "BROAD_BUILD",
            2: "BUILD_BIASED",
            1: "FADE_BIASED",
            0: "BROAD_FADE",
        }[positive_count]

    recent_30 = values["recent30Return"]
    impulse = None if recent_30 is None else (
        "HIGH" if recent_30 >= 2.85 else "NORMAL"
    )

    acceleration = values["nonOverlapping30mAccelerationPctPoints"]
    phase = None
    if acceleration is not None:
        phase = (
            "ACCELERATING" if acceleration >= 1.4 else
            "DECELERATING" if acceleration <= -1.0 else
            "MIXED_STEADY"
        )

    recovery_value = values["recoveryFromRecentLowPct"]
    recovery = None
    if recovery_value is not None:
        recovery = (
            "LOW" if recovery_value <= 3.0 + RECOVERY_BOUNDARY_EPSILON else
            "MID" if recovery_value <= 6.0 + RECOVERY_BOUNDARY_EPSILON else
            "OVEREXTENDED"
        )

    candidate_return = values["candidateReturn1h"]
    median_rvol = values["marketMedianRvol15m"]
    market = None
    if candidate_return is not None and median_rvol is not None:
        market = (
            "WEAK_MARKET"
            if candidate_return < 2.0 and median_rvol < 1.0
            else "NORMAL_MARKET"
        )

    components = (
        ("PARTICIPATION", participation),
        ("IMPULSE", impulse),
        ("PHASE", phase),
        ("RECOVERY_45", recovery),
        ("MARKET", market),
    )
    reason_codes = [
        f"{component}_{value}"
        for component, value in components
        if value is not None
    ]

    state = None
    if missing:
        quality = "PARTIAL"
        reason_codes.append("PARTIAL_REQUIRED_FEATURES_MISSING")
        reason_codes.extend(f"MISSING_REQUIRED_FEATURE:{field}" for field in missing)
    else:
        quality = "COMPLETE"
        state, state_reason = _canonical_state(
            participation, impulse, phase, recovery, market
        )
        reason_codes.append(state_reason)

    return {
        "genesisClassifierVersion": CLASSIFIER_VERSION,
        "candidateReturn1h": values["candidateReturn1h"],
        "rvolDelta30m": values["rvolDelta30m"],
        "oiDelta30m": values["oiDelta30m"],
        "takerBuyShareDelta30m": values["takerBuyShareDelta30m"],
        "recent30Return": values["recent30Return"],
        "prior30Return": values["prior30Return"],
        "acceleration30": acceleration,
        "recoveryFromRecentLowPct": values["recoveryFromRecentLowPct"],
        "marketMedianRvol15m": values["marketMedianRvol15m"],
        "participationClass": participation,
        "impulseClass": impulse,
        "phaseClass": phase,
        "recovery45Class": recovery,
        "marketClass": market,
        "genesisState": state,
        "genesisDataQuality": quality,
        "genesisMissingFeatures": missing,
        "genesisReasonCodes": reason_codes,
    }


__all__ = [
    "CLASSIFIER_VERSION",
    "ORACLE_VERSION",
    "OUTPUT_FIELDS",
    "REQUIRED_FEATURES",
    "classify_canonical_genesis_v1",
]
