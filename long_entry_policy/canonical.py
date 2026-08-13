"""Canonical candidate observation identity and consumer isolation contracts."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any


CANDIDATE_OBSERVATION_VERSION = "canonical-candidate-observation-v1.1.0"

_EVIDENCE_ELIGIBLE_TIME_SOURCES = frozenset({
    "EXPLICIT_CANDIDATE_OBSERVATION_TIME",
    "ANALYSIS_TIME",
})


def _nonnegative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative int")
    return value


def _observation_time(candidate: Mapping[str, Any]) -> tuple[int, str]:
    """Resolve the causal evaluation clock without confusing it with entry time.

    ``analysisTimeMs`` is the current scanner/backtest as-of clock.  The signal
    time belongs to the longer-lived market episode and is retained only as an
    explicitly evidence-ineligible compatibility path for old artifacts.
    """

    explicit = candidate.get("candidateObservationTimeMs")
    if explicit is not None:
        source = str(
            candidate.get("candidateObservationTimeSource")
            or "EXPLICIT_CANDIDATE_OBSERVATION_TIME"
        )
        return _nonnegative_int(explicit, "candidateObservationTimeMs"), source
    analysis_time = candidate.get("analysisTimeMs")
    if analysis_time is not None:
        return _nonnegative_int(analysis_time, "analysisTimeMs"), "ANALYSIS_TIME"
    signal_time = candidate.get("signalTimeMs")
    if signal_time is not None:
        return _nonnegative_int(signal_time, "signalTimeMs"), "LEGACY_SIGNAL_TIME"
    candle_close = candidate.get("signalCandleCloseTime")
    if candle_close is not None:
        return (
            _nonnegative_int(candle_close, "signalCandleCloseTime"),
            "LEGACY_SIGNAL_CANDLE_CLOSE_TIME",
        )
    raise ValueError(
        "candidate observation requires candidateObservationTimeMs or analysisTimeMs"
    )


def candidate_observation_id(candidate: Mapping[str, Any]) -> str:
    existing = candidate.get("candidateObservationId")
    if existing:
        return str(existing)
    symbol = str(candidate.get("symbol") or "UNKNOWN")
    time_ms, _ = _observation_time(candidate)
    return f"CANDIDATE_OBSERVATION_V2:{symbol}:{time_ms}"


def build_candidate_observation(
    candidate: Mapping[str, Any],
    *,
    canonical_lifecycle: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a detached immutable-at-boundary observation contract.

    The returned mapping may be serialized by callers.  No nested object is
    shared with the source candidate.
    """

    result = copy.deepcopy(dict(candidate))
    observation_time_ms, observation_time_source = _observation_time(result)
    observation_id = candidate_observation_id(result)
    canonical_signal_id = (
        canonical_lifecycle.get("signalId")
        if isinstance(canonical_lifecycle, Mapping)
        else result.get("signalId")
    )
    market_episode_signal_time_ms = result.get("marketEpisodeSignalTimeMs")
    market_episode_signal_price = result.get("marketEpisodeSignalPrice")
    if isinstance(canonical_lifecycle, Mapping):
        canonical_time = canonical_lifecycle.get("signalTimeMs")
        if canonical_time is not None:
            market_episode_signal_time_ms = canonical_time
        canonical_price = canonical_lifecycle.get("signalPrice")
        if canonical_price is not None:
            market_episode_signal_price = canonical_price
    if market_episode_signal_price is None:
        market_episode_signal_price = result.get("signalPrice")
    evidence_eligible = (
        observation_time_source in _EVIDENCE_ELIGIBLE_TIME_SOURCES
    )
    result.update({
        "candidateObservationVersion": CANDIDATE_OBSERVATION_VERSION,
        "candidateObservationId": observation_id,
        "candidateObservationTimeMs": observation_time_ms,
        "candidateObservationTimeSource": observation_time_source,
        "candidateObservationEvidenceEligible": evidence_eligible,
        "currentPriceObservedAtMs": result.get("currentPriceObservedAtMs"),
        "marketEpisodeId": canonical_signal_id or observation_id,
        "marketEpisodeSignalTimeMs": (
            None
            if market_episode_signal_time_ms is None
            else int(market_episode_signal_time_ms)
        ),
        "marketEpisodeSignalPrice": (
            None
            if market_episode_signal_price is None
            else float(market_episode_signal_price)
        ),
        "marketEpisodeIdentitySource": (
            "CANONICAL_BASE_LIFECYCLE_SIGNAL_ID"
            if canonical_signal_id else "CANDIDATE_OBSERVATION_PENDING_LIFECYCLE_BIND"
        ),
    })
    result.setdefault("reverseShortEligibility", {
        "sourceUniverseEligible": True,
        "decision": "UNAFFECTED_BY_LONG_ENTRY_POLICIES",
    })
    visibility = result.setdefault("candidateVisibility", {})
    visibility.update({
        "rawCandidate": True,
        "researchVisible": True,
        "reverseShortVisible": True,
    })
    result.setdefault("isolationInvariants", {}).update({
        "canonicalCandidateRetained": True,
        "postEntryTrackingContinues": True,
        "reverseShortInputRetained": True,
        "marketEpisodeIdentityRetained": True,
    })
    return result
