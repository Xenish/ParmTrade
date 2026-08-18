"""Canonical policy-path episode reducer.

An episode is a research identity, not a production signal lifecycle.  It keeps
every scanner evaluation while allowing at most one hypothetical delayed entry
and one delayed outcome.
"""

from __future__ import annotations

from copy import deepcopy
from enum import Enum
from typing import Any, Mapping

from .policy import CONSUMER_SCOPE, POLICY_MODE, POLICY_VERSION, DesiredDecision


# Standalone ``role_policy_observations.jsonl`` rows are durable source events
# for later provenance consumers.  This schema identity is telemetry-only: it
# does not change selector, kernel or role-policy decision semantics.
ROLE_POLICY_OBSERVATION_SCHEMA_VERSION = "role-policy-observation-v1.1.0"


class PolicyReleaseReason(str, Enum):
    ROLE_CONFIRMED = "ROLE_CONFIRMED"
    ROLE_RETESTED = "ROLE_RETESTED"
    SUPPORT_CHANGED = "SUPPORT_CHANGED"
    NO_APPLICABLE_SUPPORT = "NO_APPLICABLE_SUPPORT"
    SELECTOR_FALLBACK = "SELECTOR_FALLBACK"
    RESEARCH_DATA_ERROR = "RESEARCH_DATA_ERROR"
    CONTESTATION_OBSERVE_ONLY = "CONTESTATION_OBSERVE_ONLY"


_PASS_DECISIONS = frozenset(
    {DesiredDecision.PASS.value, DesiredDecision.OBSERVE_ONLY.value}
)


def _required_int(value: Any, name: str) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer timestamp") from exc
    if result < 0:
        raise ValueError(f"{name} must be non-negative")
    return result


def _required_price(value: Any, name: str = "price") -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if result <= 0:
        raise ValueError(f"{name} must be positive")
    return result


def _path_event(observation: Mapping[str, Any]) -> dict[str, Any]:
    time_ms = _required_int(observation.get("timeMs"), "timeMs")
    price = _required_price(observation.get("price"))
    desired = str(observation.get("desiredDecision") or "OBSERVE_ONLY")
    raw_status = str(observation.get("rawSignalStatus") or "UNKNOWN")
    policy_mode = str(observation.get("policyMode") or POLICY_MODE).upper()
    consumer_scope = str(
        observation.get("consumerScope") or CONSUMER_SCOPE
    ).upper()
    effective_decision = str(
        observation.get("effectiveDecision") or "PASS_THROUGH"
    ).upper()
    evidence_gate_status = str(
        observation.get("evidenceGateStatus")
        or (
            "NOT_REQUIRED"
            if desired in _PASS_DECISIONS
            else "NOT_PASSED"
        )
    ).upper()
    policy_status_cap = observation.get("policyStatusCap")
    if policy_mode != POLICY_MODE:
        raise ValueError("policy path events must remain OBSERVE-only")
    if consumer_scope != CONSUMER_SCOPE:
        raise ValueError("policy path events must remain LONG_ENTRY scoped")
    if effective_decision != "PASS_THROUGH":
        raise ValueError("OBSERVE policy events must remain PASS_THROUGH")
    if evidence_gate_status != "PASSED" and effective_decision != "PASS_THROUGH":
        raise ValueError("a non-passed gate cannot change the effective decision")
    if policy_status_cap is not None:
        raise ValueError("OBSERVE policy events cannot apply a status cap")
    if desired == DesiredDecision.FORCE_WATCH.value:
        hypothetical = "WATCH"
    elif desired == DesiredDecision.REJECT.value:
        hypothetical = "REJECTED"
    else:
        hypothetical = raw_status
    return {
        "rolePolicyObservationSchemaVersion": observation.get(
            "rolePolicyObservationSchemaVersion"
        ),
        "timeMs": time_ms,
        "batchEffectiveTimeMs": observation.get("batchEffectiveTimeMs"),
        "observationTimeMatchesBatchEffective": observation.get(
            "observationTimeMatchesBatchEffective"
        ),
        "candidateObservationId": observation.get("candidateObservationId"),
        "selectedSupportId": observation.get("selectedSupportId"),
        "selectedTimeframe": observation.get("selectedTimeframe"),
        "selectedDistancePct": observation.get("selectedDistancePct"),
        "selectedSignedDistancePct": observation.get(
            "selectedSignedDistancePct"
        ),
        "selectedInsideZone": observation.get("selectedInsideZone"),
        "candidateCount": observation.get("candidateCount"),
        "roleLifecycleStage": observation.get("roleLifecycleStage"),
        "contestationState": observation.get("contestationState", "NORMAL"),
        "desiredDecision": desired,
        "evidenceGateHypothesisId": observation.get(
            "evidenceGateHypothesisId"
        ),
        "evidenceGateStatus": evidence_gate_status,
        "evidenceGateVersion": observation.get("evidenceGateVersion"),
        "effectiveDecision": effective_decision,
        "policyStatusCap": policy_status_cap,
        "policyVersion": str(
            observation.get("policyVersion") or POLICY_VERSION
        ),
        "policyMode": policy_mode,
        "consumerScope": consumer_scope,
        "rolePolicySemanticManifestHash": observation.get(
            "rolePolicySemanticManifestHash"
        ),
        "roleLifecycleKernelVersion": observation.get(
            "roleLifecycleKernelVersion"
        ),
        "roleLifecycleKernelSemanticManifestHash": observation.get(
            "roleLifecycleKernelSemanticManifestHash"
        ),
        "geometricSupportSelectorVersion": observation.get(
            "geometricSupportSelectorVersion"
        ),
        "geometricSupportSelectorSemanticManifestHash": observation.get(
            "geometricSupportSelectorSemanticManifestHash"
        ),
        "rolePolicyVersion": observation.get("rolePolicyVersion"),
        "rawSignalStatus": raw_status,
        "hypotheticalEffectiveSignalStatus": hypothetical,
        "price": price,
        "policyObservationPriceSource": observation.get(
            "policyObservationPriceSource"
        ),
        "policyObservationPriceEvidenceEligible": observation.get(
            "policyObservationPriceEvidenceEligible"
        ),
        "policyObservationPriceObservedAtMs": observation.get(
            "policyObservationPriceObservedAtMs"
        ),
        "selectorOutcome": observation.get("selectorOutcome"),
        "researchDataError": bool(observation.get("researchDataError", False)),
    }


def open_policy_episode(
    *,
    policy_episode_id: str,
    candidate_observation_id: str,
    market_episode_id: str,
    symbol: str,
    observation: Mapping[str, Any],
) -> dict[str, Any]:
    """Open a canonical episode and immediately reduce its first observation."""

    if not all((policy_episode_id, candidate_observation_id, market_episode_id, symbol)):
        raise ValueError("episode identities and symbol are required")
    first = _path_event(observation)
    episode = {
        "policyEpisodeId": str(policy_episode_id),
        "candidateObservationId": str(candidate_observation_id),
        "marketEpisodeId": str(market_episode_id),
        "symbol": str(symbol),
        "startedAtMs": first["timeMs"],
        "signalTimeMs": first["timeMs"],
        "signalPrice": first["price"],
        "initialSupportId": first["selectedSupportId"],
        "counterfactualPolicyPathEvents": [],
        "firstPolicyPassAtMs": None,
        "firstPolicyPassPrice": None,
        "firstUncappedObservationAtMs": None,
        "firstUncappedObservationPrice": None,
        "rawStatusAtFirstUncappedObservation": None,
        "rawStatusAtPolicyPass": None,
        "wouldBecomeConfirmedAtPolicyPass": None,
        "policyReleaseReason": None,
        "releaseSupportId": None,
        "sameSupportAtRelease": None,
        "firstHypotheticalEntryAtMs": None,
        "firstHypotheticalEntryPrice": None,
        "firstForceWatchBlockAtMs": None,
        "firstForceWatchBlockPrice": None,
        "supportIdAtFirstForceWatchBlock": None,
        "roleLifecycleStageAtFirstForceWatchBlock": None,
        "contestationStateAtFirstForceWatchBlock": None,
        "watchDurationMinutes": None,
        "timeToHypotheticalEntryMinutes": None,
        "postReleaseWaitMinutes": None,
        "wouldNeverReleaseWithinLifecycle": False,
        "wouldNeverEnterWithinLifecycle": False,
        "releaseObservationCensoring": None,
        "entryObservationCensoring": None,
        "lifecycleClosedAtMs": None,
        "lifecycleClosureReason": None,
        "delayedOutcome": None,
    }
    return reduce_policy_observation(episode, first)


def _release_reason(event: Mapping[str, Any], episode: Mapping[str, Any]) -> str:
    if event.get("researchDataError"):
        return PolicyReleaseReason.RESEARCH_DATA_ERROR.value
    selector = str(event.get("selectorOutcome") or "").upper()
    if selector == "RESEARCH_DATA_ERROR":
        return PolicyReleaseReason.RESEARCH_DATA_ERROR.value
    if selector == "SELECTOR_FALLBACK":
        return PolicyReleaseReason.SELECTOR_FALLBACK.value
    if selector == "NO_APPLICABLE_SUPPORT":
        return PolicyReleaseReason.NO_APPLICABLE_SUPPORT.value
    support = event.get("selectedSupportId")
    reference_support = (
        episode.get("supportIdAtFirstForceWatchBlock")
        if episode.get("firstForceWatchBlockAtMs") is not None
        else episode.get("initialSupportId")
    )
    if support != reference_support:
        return PolicyReleaseReason.SUPPORT_CHANGED.value
    stage = str(event.get("roleLifecycleStage") or "").upper()
    if "RETESTED" in stage:
        return PolicyReleaseReason.ROLE_RETESTED.value
    if "CONFIRMED" in stage or stage in {"ESTABLISHED", "ESTABLISHED_CURRENT_ROLE"}:
        return PolicyReleaseReason.ROLE_CONFIRMED.value
    if str(event.get("contestationState") or "NORMAL").upper() == "HEAVILY_CONTESTED":
        return PolicyReleaseReason.CONTESTATION_OBSERVE_ONLY.value
    # Unknown pass-through states are selector fallbacks, never successful role
    # confirmations.  This keeps fail-open releases out of confirmation rates.
    return PolicyReleaseReason.SELECTOR_FALLBACK.value


def reduce_policy_observation(
    episode: Mapping[str, Any], observation: Mapping[str, Any]
) -> dict[str, Any]:
    """Return a new episode containing one ordered scanner evaluation.

    ``effectiveDecision`` is intentionally irrelevant here.  This reducer
    simulates the desired FORCE_WATCH path while production remains pass-through.
    """

    result = deepcopy(dict(episode))
    if result.get("lifecycleClosedAtMs") is not None:
        raise ValueError("cannot append an observation after lifecycle closure")
    event = _path_event(observation)
    events = list(result.get("counterfactualPolicyPathEvents") or [])
    if events and event["timeMs"] <= int(events[-1]["timeMs"]):
        raise ValueError("policy observations must be strictly time ordered")
    if event["timeMs"] < int(result["startedAtMs"]):
        raise ValueError("observation precedes episode start")
    events.append(event)
    result["counterfactualPolicyPathEvents"] = events

    policy_pass = event["desiredDecision"] in _PASS_DECISIONS
    if policy_pass and result.get("firstUncappedObservationAtMs") is None:
        result["firstUncappedObservationAtMs"] = event["timeMs"]
        result["firstUncappedObservationPrice"] = event["price"]
        result["rawStatusAtFirstUncappedObservation"] = event[
            "rawSignalStatus"
        ]
    if (
        event["desiredDecision"] == DesiredDecision.FORCE_WATCH.value
        and event["rawSignalStatus"] == "CONFIRMED"
        and result.get("firstHypotheticalEntryAtMs") is None
        and result.get("firstForceWatchBlockAtMs") is None
    ):
        result["firstForceWatchBlockAtMs"] = event["timeMs"]
        result["firstForceWatchBlockPrice"] = event["price"]
        result["supportIdAtFirstForceWatchBlock"] = event.get(
            "selectedSupportId"
        )
        result["roleLifecycleStageAtFirstForceWatchBlock"] = event.get(
            "roleLifecycleStage"
        )
        result["contestationStateAtFirstForceWatchBlock"] = event.get(
            "contestationState"
        )
    block_time = result.get("firstForceWatchBlockAtMs")
    post_block_policy_pass = (
        block_time is not None
        and event["timeMs"] > int(block_time)
        and policy_pass
    )
    generic_actionable_pass = (
        block_time is None
        and policy_pass
        and event["rawSignalStatus"] == "CONFIRMED"
    )
    if (
        (post_block_policy_pass or generic_actionable_pass)
        and result.get("firstPolicyPassAtMs") is None
    ):
        result["firstPolicyPassAtMs"] = event["timeMs"]
        result["firstPolicyPassPrice"] = event["price"]
        result["rawStatusAtPolicyPass"] = event["rawSignalStatus"]
        result["wouldBecomeConfirmedAtPolicyPass"] = (
            event["rawSignalStatus"] == "CONFIRMED"
        )
        result["policyReleaseReason"] = _release_reason(event, result)
        result["releaseSupportId"] = event.get("selectedSupportId")
        release_reference_support = (
            result.get("supportIdAtFirstForceWatchBlock")
            if block_time is not None
            else result.get("initialSupportId")
        )
        result["sameSupportAtRelease"] = (
            event.get("selectedSupportId")
            == release_reference_support
        )
        result["watchDurationMinutes"] = (
            None
            if block_time is None
            else (event["timeMs"] - int(block_time)) / 60_000.0
        )

    if (
        policy_pass
        and event["rawSignalStatus"] == "CONFIRMED"
        and (block_time is None or event["timeMs"] > int(block_time))
        and result.get("firstHypotheticalEntryAtMs") is None
    ):
        result["firstHypotheticalEntryAtMs"] = event["timeMs"]
        result["firstHypotheticalEntryPrice"] = event["price"]
        force_watch_started = result.get("firstForceWatchBlockAtMs")
        result["timeToHypotheticalEntryMinutes"] = (
            None
            if force_watch_started is None
            else (event["timeMs"] - int(force_watch_started)) / 60_000.0
        )
        policy_pass_time = result.get("firstPolicyPassAtMs")
        result["postReleaseWaitMinutes"] = (
            None
            if policy_pass_time is None
            else (event["timeMs"] - int(policy_pass_time)) / 60_000.0
        )
    return result


def close_policy_episode(
    episode: Mapping[str, Any],
    *,
    closed_at_ms: int,
    reason: str,
    end_of_data: bool = False,
) -> dict[str, Any]:
    """Close scanner observation without truncating an opened trade's 4h path."""

    result = deepcopy(dict(episode))
    closed_at = _required_int(closed_at_ms, "closed_at_ms")
    events = result.get("counterfactualPolicyPathEvents") or []
    if events and closed_at < int(events[-1]["timeMs"]):
        raise ValueError("closure precedes the last policy observation")
    if result.get("lifecycleClosedAtMs") is not None:
        raise ValueError("policy episode is already closed")
    result["lifecycleClosedAtMs"] = closed_at
    result["lifecycleClosureReason"] = str(reason)
    policy_released = result.get("firstPolicyPassAtMs") is not None
    hypothetical_entry = result.get("firstHypotheticalEntryAtMs") is not None
    if not policy_released:
        if end_of_data:
            result["wouldNeverReleaseWithinLifecycle"] = False
            result["releaseObservationCensoring"] = "END_OF_DATA_CENSORED"
        else:
            result["wouldNeverReleaseWithinLifecycle"] = True
            result["releaseObservationCensoring"] = None
    if not hypothetical_entry:
        if end_of_data:
            result["wouldNeverEnterWithinLifecycle"] = False
            result["entryObservationCensoring"] = "END_OF_DATA_CENSORED"
        else:
            result["wouldNeverEnterWithinLifecycle"] = True
            result["entryObservationCensoring"] = None
    # An entry creates an independent counterfactual trade.  No outcome fields
    # are changed here, even if the scanner lifecycle closes immediately.
    return result


def attach_delayed_outcome(
    episode: Mapping[str, Any], outcome: Mapping[str, Any]
) -> dict[str, Any]:
    """Attach exactly one delayed 4h outcome with entry identity invariants."""

    result = deepcopy(dict(episode))
    entry_time = result.get("firstHypotheticalEntryAtMs")
    entry_price = result.get("firstHypotheticalEntryPrice")
    if entry_time is None or entry_price is None:
        raise ValueError("cannot attach delayed outcome without hypothetical entry")
    if result.get("delayedOutcome") is not None:
        raise ValueError("one policy episode permits only one delayed outcome")
    if int(outcome.get("entryTimeMs")) != int(entry_time):
        raise ValueError("delayedOutcome.entryTime must equal firstHypotheticalEntryAtMs")
    if float(outcome.get("entryPrice")) != float(entry_price):
        raise ValueError("delayedOutcome.entryPrice must equal firstHypotheticalEntryPrice")
    result["delayedOutcome"] = deepcopy(dict(outcome))
    return result
