"""GENESIS_V1 pure classifier.

The classifier is intentionally limited to the canonical, causal pre-entry
feature contract declared by ``GENESIS_REQUIRED_FEATURES``.  Unknown input
keys are ignored and therefore cannot influence any component or final state.
"""

from __future__ import annotations

import math
import hashlib
import json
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

# Frozen GENESIS_V1 semantics.  The classifier and the scientific manifest
# deliberately share these exact constants so a threshold/operator/priority
# change cannot leave the provenance hash stale.
GENESIS_THRESHOLDS = {
    "participationPositive": 0.0,
    "impulseHighRecent30Min": 2.85,
    "acceleratingMin": 1.4,
    "deceleratingMax": -1.0,
    "recoveryLowMax": 3.0,
    "recoveryMidMax": 6.0,
    "weakMarketCandidateReturnMaxExclusive": 2.0,
    "weakMarketMedianRvolMaxExclusive": 1.0,
}
GENESIS_COMPARISON_OPERATORS = {
    "participationPositive": ">",
    "impulseHigh": ">=",
    "accelerating": ">=",
    "decelerating": "<=",
    "recoveryLow": "<=",
    "recoveryMid": "<=",
    "weakMarketCandidateReturn": "<",
    "weakMarketMedianRvol": "<",
}
GENESIS_STATE_IDS = (
    "WEAK_MARKET_GENESIS",
    "FRONT_LOADED_DECEL",
    "HIGH_OVEREXTENDED",
    "HIGH_CLEAN_BUILD",
    "UNDERDEVELOPED_BUILD",
    "MIXED_OTHER",
)
GENESIS_STATE_PRIORITY = GENESIS_STATE_IDS
GENESIS_STATE_PREDICATES = {
    "WEAK_MARKET_GENESIS": {"marketClass": ("WEAK_MARKET",)},
    "FRONT_LOADED_DECEL": {"phaseClass": ("DECELERATING",)},
    "HIGH_OVEREXTENDED": {
        "impulseClass": ("HIGH",),
        "recoveryClass": ("OVEREXTENDED",),
    },
    "HIGH_CLEAN_BUILD": {
        "impulseClass": ("HIGH",),
        "recoveryClass": ("MID",),
        "participationClass": tuple(sorted(_BUILD_PARTICIPATION_CLASSES)),
    },
    "UNDERDEVELOPED_BUILD": {
        "impulseClass": ("NORMAL",),
        "phaseClass": ("ACCELERATING",),
        "recoveryClass": ("LOW", "MID"),
        "participationClass": tuple(sorted(_BUILD_PARTICIPATION_CLASSES)),
    },
    "MIXED_OTHER": {"fallback": True},
}
GENESIS_STATE_REASON_CODES = {
    "WEAK_MARKET_GENESIS": "STATE_WEAK_MARKET",
    "FRONT_LOADED_DECEL": "STATE_DECELERATING_PHASE",
    "HIGH_OVEREXTENDED": "STATE_HIGH_IMPULSE_OVEREXTENDED",
    "HIGH_CLEAN_BUILD": "STATE_HIGH_IMPULSE_MID_RECOVERY_BUILD_PARTICIPATION",
    "UNDERDEVELOPED_BUILD": "STATE_NORMAL_IMPULSE_ACCELERATING_LOW_MID_RECOVERY_BUILD_PARTICIPATION",
    "MIXED_OTHER": "STATE_MIXED_OTHER_FALLBACK",
}
GENESIS_MISSING_INPUT_BEHAVIOR = {
    "requiredMissingDataQuality": "PARTIAL",
    "requiredMissingGenesisState": None,
    "participationMissingClass": None,
    "independentComponentClassesPreservedWhenComputable": True,
}
GENESIS_MISSING_INPUT_SEMANTICS = {
    "nonFiniteBooleanStringNullAbsent": "MISSING",
    "missingParticipationInput": "PARTICIPATION_CLASS_NULL_NOT_NEGATIVE",
    "anyRequiredFeatureMissing": "genesisDataQuality=PARTIAL;genesisState=null",
    "independentComponentClasses": "PRESERVED_WHEN_COMPUTABLE",
    "machineReadableBehavior": dict(GENESIS_MISSING_INPUT_BEHAVIOR),
}


def _compare(left: float, operator: str, right: float) -> bool:
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    raise ValueError(f"Unsupported GENESIS comparison operator: {operator}")


GENESIS_V1_SEMANTIC_MANIFEST = {
    "classifierVersion": GENESIS_CLASSIFIER_VERSION,
    "requiredFeatures": list(GENESIS_REQUIRED_FEATURES),
    "thresholds": dict(GENESIS_THRESHOLDS),
    "comparisonOperators": dict(GENESIS_COMPARISON_OPERATORS),
    "recoveryBoundaryEpsilon": RECOVERY_BOUNDARY_EPSILON,
    "stateIds": list(GENESIS_STATE_IDS),
    "statePriority": list(GENESIS_STATE_PRIORITY),
    "statePredicates": {
        state: {key: (list(value) if isinstance(value, tuple) else value) for key, value in predicate.items()}
        for state, predicate in GENESIS_STATE_PREDICATES.items()
    },
    "stateReasonCodes": dict(GENESIS_STATE_REASON_CODES),
    "missingInputSemantics": dict(GENESIS_MISSING_INPUT_SEMANTICS),
}


def compute_genesis_spec_hash(manifest: Mapping[str, Any] | None = None) -> str:
    value = GENESIS_V1_SEMANTIC_MANIFEST if manifest is None else manifest
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


GENESIS_V1_SPEC_HASH = compute_genesis_spec_hash()


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _participation_class(values: Mapping[str, float]) -> str:
    positive_count = sum(
        _compare(
            values[field],
            GENESIS_COMPARISON_OPERATORS["participationPositive"],
            GENESIS_THRESHOLDS["participationPositive"],
        )
        for field in _PARTICIPATION_FEATURES
    )
    return {
        3: "BROAD_BUILD",
        2: "BUILD_BIASED",
        1: "FADE_BIASED",
        0: "BROAD_FADE",
    }[positive_count]


def _impulse_class(recent_30_return: float) -> str:
    return "HIGH" if _compare(
        recent_30_return,
        GENESIS_COMPARISON_OPERATORS["impulseHigh"],
        GENESIS_THRESHOLDS["impulseHighRecent30Min"],
    ) else "NORMAL"


def _phase_class(acceleration: float) -> str:
    if _compare(
        acceleration, GENESIS_COMPARISON_OPERATORS["accelerating"],
        GENESIS_THRESHOLDS["acceleratingMin"],
    ):
        return "ACCELERATING"
    if _compare(
        acceleration, GENESIS_COMPARISON_OPERATORS["decelerating"],
        GENESIS_THRESHOLDS["deceleratingMax"],
    ):
        return "DECELERATING"
    return "MIXED_STEADY"


def _recovery_class(recovery: float) -> str:
    if _compare(
        recovery, GENESIS_COMPARISON_OPERATORS["recoveryLow"],
        GENESIS_THRESHOLDS["recoveryLowMax"] + RECOVERY_BOUNDARY_EPSILON,
    ):
        return "LOW"
    if _compare(
        recovery, GENESIS_COMPARISON_OPERATORS["recoveryMid"],
        GENESIS_THRESHOLDS["recoveryMidMax"] + RECOVERY_BOUNDARY_EPSILON,
    ):
        return "MID"
    return "OVEREXTENDED"


def _market_class(candidate_return_1h: float, market_median_rvol_15m: float) -> str:
    if _compare(
        candidate_return_1h,
        GENESIS_COMPARISON_OPERATORS["weakMarketCandidateReturn"],
        GENESIS_THRESHOLDS["weakMarketCandidateReturnMaxExclusive"],
    ) and _compare(
        market_median_rvol_15m,
        GENESIS_COMPARISON_OPERATORS["weakMarketMedianRvol"],
        GENESIS_THRESHOLDS["weakMarketMedianRvolMaxExclusive"],
    ):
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

    components = {
        "participationClass": participation_class,
        "impulseClass": impulse_class,
        "phaseClass": phase_class,
        "recoveryClass": recovery_class,
        "marketClass": market_class,
    }
    for state in GENESIS_STATE_PRIORITY:
        predicate = GENESIS_STATE_PREDICATES[state]
        if predicate.get("fallback") is True:
            return state, GENESIS_STATE_REASON_CODES[state]
        if all(components[key] in allowed for key, allowed in predicate.items()):
            return state, GENESIS_STATE_REASON_CODES[state]
    raise RuntimeError("GENESIS_V1 state priority has no fallback")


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

    genesis_state = GENESIS_MISSING_INPUT_BEHAVIOR["requiredMissingGenesisState"]
    if missing_features:
        data_quality = GENESIS_MISSING_INPUT_BEHAVIOR["requiredMissingDataQuality"]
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
