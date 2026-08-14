"""GENESIS_V1 pure classifier.

The classifier is intentionally limited to the canonical, causal pre-entry
feature contract declared by ``GENESIS_REQUIRED_FEATURES``.  Unknown input
keys are ignored and therefore cannot influence any component or final state.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


GENESIS_CLASSIFIER_VERSION = "GENESIS_V1"

GENESIS_REQUIRED_FEATURES = (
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

GENESIS_OUTPUT_FIELDS = (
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
_BUILD_PARTICIPATION_CLASSES = frozenset(("BROAD_BUILD", "BUILD_BIASED"))

# Values inside this distance of a recovery boundary are assigned to the
# boundary's inclusive lower bucket.  This prevents representation noise from
# moving nominal 3.0/6.0 observations into the next class.
RECOVERY_BOUNDARY_EPSILON = 1e-9


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _participation_class(values: Mapping[str, float]) -> str:
    positive_count = sum(values[field] > 0.0 for field in _PARTICIPATION_FEATURES)
    return {
        3: "BROAD_BUILD",
        2: "BUILD_BIASED",
        1: "FADE_BIASED",
        0: "BROAD_FADE",
    }[positive_count]


def _impulse_class(recent_30_return: float) -> str:
    return "HIGH" if recent_30_return >= 2.85 else "NORMAL"


def _phase_class(acceleration: float) -> str:
    if acceleration >= 1.4:
        return "ACCELERATING"
    if acceleration <= -1.0:
        return "DECELERATING"
    return "MIXED_STEADY"


def _recovery_class(recovery: float) -> str:
    if recovery <= 3.0 + RECOVERY_BOUNDARY_EPSILON:
        return "LOW"
    if recovery <= 6.0 + RECOVERY_BOUNDARY_EPSILON:
        return "MID"
    return "OVEREXTENDED"


def _market_class(candidate_return_1h: float, market_median_rvol_15m: float) -> str:
    if candidate_return_1h < 2.0 and market_median_rvol_15m < 1.0:
        return "WEAK_MARKET"
    return "NORMAL_MARKET"


def _final_state(
    *,
    participation_class: str,
    impulse_class: str,
    phase_class: str,
    recovery_class: str,
    market_class: str,
) -> tuple[str, str]:
    """Apply the frozen GENESIS_V1 state predicates in priority order."""

    if market_class == "WEAK_MARKET":
        return "WEAK_MARKET_GENESIS", "STATE_WEAK_MARKET"
    if phase_class == "DECELERATING":
        return "FRONT_LOADED_DECEL", "STATE_DECELERATING_PHASE"
    if impulse_class == "HIGH" and recovery_class == "OVEREXTENDED":
        return "HIGH_OVEREXTENDED", "STATE_HIGH_IMPULSE_OVEREXTENDED"
    if (
        impulse_class == "HIGH"
        and recovery_class == "MID"
        and participation_class in _BUILD_PARTICIPATION_CLASSES
    ):
        return (
            "HIGH_CLEAN_BUILD",
            "STATE_HIGH_IMPULSE_MID_RECOVERY_BUILD_PARTICIPATION",
        )
    if (
        impulse_class == "NORMAL"
        and phase_class == "ACCELERATING"
        and recovery_class in {"LOW", "MID"}
        and participation_class in _BUILD_PARTICIPATION_CLASSES
    ):
        return (
            "UNDERDEVELOPED_BUILD",
            "STATE_NORMAL_IMPULSE_ACCELERATING_LOW_MID_RECOVERY_BUILD_PARTICIPATION",
        )
    return "MIXED_OTHER", "STATE_MIXED_OTHER_FALLBACK"


def classify_genesis(features: Mapping[str, Any]) -> dict[str, Any]:
    """Classify one canonical pre-entry observation.

    Non-finite values, booleans, strings, explicit nulls, and absent keys are
    treated as missing.  A missing participation input is never counted as a
    negative observation: the participation component becomes null instead.
    Any missing required feature makes the overall record ``PARTIAL`` and the
    final state null, while independently computable component classes remain
    available for diagnostics.
    """

    if not isinstance(features, Mapping):
        raise TypeError("features must be a mapping")

    values = {
        field: _finite_number(features.get(field))
        for field in GENESIS_REQUIRED_FEATURES
    }
    missing_features = [
        field for field in GENESIS_REQUIRED_FEATURES if values[field] is None
    ]

    participation_class = None
    if all(values[field] is not None for field in _PARTICIPATION_FEATURES):
        participation_class = _participation_class(values)  # type: ignore[arg-type]

    impulse_class = None
    if values["recent30Return"] is not None:
        impulse_class = _impulse_class(values["recent30Return"])

    phase_class = None
    if values["nonOverlapping30mAccelerationPctPoints"] is not None:
        phase_class = _phase_class(
            values["nonOverlapping30mAccelerationPctPoints"]
        )

    recovery_45_class = None
    if values["recoveryFromRecentLowPct"] is not None:
        recovery_45_class = _recovery_class(values["recoveryFromRecentLowPct"])

    market_class = None
    if (
        values["candidateReturn1h"] is not None
        and values["marketMedianRvol15m"] is not None
    ):
        market_class = _market_class(
            values["candidateReturn1h"], values["marketMedianRvol15m"]
        )

    component_classes = (
        ("PARTICIPATION", participation_class),
        ("IMPULSE", impulse_class),
        ("PHASE", phase_class),
        ("RECOVERY_45", recovery_45_class),
        ("MARKET", market_class),
    )
    reason_codes = [
        f"{component}_{value}"
        for component, value in component_classes
        if value is not None
    ]

    genesis_state = None
    if missing_features:
        data_quality = "PARTIAL"
        reason_codes.append("PARTIAL_REQUIRED_FEATURES_MISSING")
        reason_codes.extend(
            f"MISSING_REQUIRED_FEATURE:{field}" for field in missing_features
        )
    else:
        data_quality = "COMPLETE"
        genesis_state, state_reason = _final_state(
            participation_class=participation_class,
            impulse_class=impulse_class,
            phase_class=phase_class,
            recovery_class=recovery_45_class,
            market_class=market_class,
        )
        reason_codes.append(state_reason)

    return {
        "genesisClassifierVersion": GENESIS_CLASSIFIER_VERSION,
        "candidateReturn1h": values["candidateReturn1h"],
        "rvolDelta30m": values["rvolDelta30m"],
        "oiDelta30m": values["oiDelta30m"],
        "takerBuyShareDelta30m": values["takerBuyShareDelta30m"],
        "recent30Return": values["recent30Return"],
        "prior30Return": values["prior30Return"],
        "acceleration30": values["nonOverlapping30mAccelerationPctPoints"],
        "recoveryFromRecentLowPct": values["recoveryFromRecentLowPct"],
        "marketMedianRvol15m": values["marketMedianRvol15m"],
        "participationClass": participation_class,
        "impulseClass": impulse_class,
        "phaseClass": phase_class,
        "recovery45Class": recovery_45_class,
        "marketClass": market_class,
        "genesisState": genesis_state,
        "genesisDataQuality": data_quality,
        "genesisMissingFeatures": missing_features,
        "genesisReasonCodes": reason_codes,
    }
