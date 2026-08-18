"""Timeline orchestration for OBSERVE policy episodes and artifacts."""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from datetime import datetime
from typing import Any

from .episodes import (
    ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
    close_policy_episode,
    open_policy_episode,
    reduce_policy_observation,
)
from .outcomes import FOUR_HOURS_MS, evaluate_original_and_delayed
from .validation import (
    build_reject_four_day_blocks,
    build_four_day_blocks,
    evidence_sample_counts,
    force_watch_cluster_validation,
    four_day_block_stability,
    paired_force_watch_endpoint,
    reject_cluster_validation,
    reject_endpoint,
)


ROLE_POLICY_EPISODE_SCHEMA_VERSION = "role-policy-episode-v1.4.0"
ROLE_POLICY_OUTCOME_SCHEMA_VERSION = "role-policy-counterfactual-outcome-v1.3.0"
ROLE_POLICY_VALIDATION_SCHEMA_VERSION = "role-policy-validation-v1.5.0"
ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION = (
    "CANONICAL_BASE_LIFECYCLE_SIGNAL_ID_TIME_PRICE_V2"
)
_POLICY_STAGES = (
    "FRESH_UNPROVEN",
    "NEW_ROLE_UNCONFIRMED",
    "NEW_ROLE_RETESTED",
    "NEW_ROLE_CONFIRMED",
    "ESTABLISHED_CURRENT_ROLE",
    "FAILED_CURRENT_ROLE",
)


def _time_ms(row: Mapping[str, Any]) -> int:
    return int(datetime.fromisoformat(str(row["effectiveTimeUtc"])).timestamp() * 1000)


def _iso_time_ms(value: Any) -> int:
    return int(datetime.fromisoformat(str(value)).timestamp() * 1000)


def _candidate_observation_time_ms(candidate: Mapping[str, Any]) -> int:
    """Return the sole policy-event clock; legacy/time fallbacks are forbidden."""

    value = candidate.get("candidateObservationTimeMs")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(
            "role policy requires non-negative int candidateObservationTimeMs"
        )
    return value


def _candidate_observation_timing_status(
    candidate: Mapping[str, Any],
) -> str:
    source = candidate.get("candidateObservationTimeSource")
    eligible = candidate.get("candidateObservationEvidenceEligible")
    if eligible is False or source in {
        "LEGACY_SIGNAL_TIME", "LEGACY_SIGNAL_CANDLE_CLOSE_TIME",
    }:
        return "LEGACY_TIME_FALLBACK_EVIDENCE_INELIGIBLE"
    return "VALID"


def _history_by_market_episode(
    canonical_history: Mapping[str, Any] | None,
) -> dict[str, Mapping[str, Any]]:
    return {
        str(record.get("signalId")): record
        for record in (canonical_history or {}).get("signals", [])
        if isinstance(record, Mapping) and record.get("signalId") is not None
    }


def _bind_canonical_anchor(
    episode: MutableMapping[str, Any], record: Mapping[str, Any] | None,
) -> None:
    if not isinstance(record, Mapping):
        episode["canonicalSignalAnchorStatus"] = "MISSING_HISTORY_ANCHOR"
        episode["policyObservationLagMs"] = None
        return
    canonical_time = record.get("signalTimeMs")
    canonical_price = record.get("signalPrice")
    persisted_time = episode.get("marketEpisodeSignalTimeMs")
    persisted_price = episode.get("marketEpisodeSignalPrice")
    valid = (
        isinstance(canonical_time, int)
        and not isinstance(canonical_time, bool)
        and canonical_time >= 0
        and isinstance(canonical_price, (int, float))
        and not isinstance(canonical_price, bool)
        and float(canonical_price) > 0
        and isinstance(persisted_time, int)
        and not isinstance(persisted_time, bool)
        and persisted_time == canonical_time
        and isinstance(persisted_price, (int, float))
        and not isinstance(persisted_price, bool)
        and float(persisted_price) == float(canonical_price)
        and canonical_time <= int(episode["startedAtMs"])
    )
    if not valid:
        episode["canonicalSignalAnchorStatus"] = "INVALID_HISTORY_ANCHOR"
        episode["policyObservationLagMs"] = None
        return
    episode["signalTimeMs"] = int(canonical_time)
    episode["signalPrice"] = float(canonical_price)
    episode["policyObservationLagMs"] = (
        int(episode["startedAtMs"]) - int(canonical_time)
    )
    episode["canonicalSignalAnchorStatus"] = "BOUND_TO_HISTORY"


def _policy_observation(
    candidate: Mapping[str, Any],
    time_ms: int,
    *,
    batch_effective_time_ms: int | None = None,
) -> dict[str, Any]:
    policy = candidate.get("marketStructureRolePolicy")
    if not isinstance(policy, Mapping):
        policy = {}
    selected = policy.get("selectedSupport")
    selected = selected if isinstance(selected, Mapping) else {}
    selector_telemetry = policy.get("selectorTelemetry")
    selector_telemetry = (
        selector_telemetry if isinstance(selector_telemetry, Mapping) else {}
    )

    def valid_price(value: Any) -> bool:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            and float(value) > 0
        )

    analysis_price = candidate.get("analysisPrice")
    batch_aligned = (
        batch_effective_time_ms is not None
        and time_ms == batch_effective_time_ms
    )
    if batch_aligned and valid_price(analysis_price):
        # Historical candidates also carry ``currentPrice=latest_close`` but
        # that value has no independent observation timestamp.  The frozen
        # batch clock is the row effective time, so its aligned analysisPrice
        # is the sole evidence-eligible batch path price.
        price = float(analysis_price)
        price_source = "ANALYSIS_PRICE_AT_BATCH_EFFECTIVE_TIME"
        price_evidence_eligible = True
    else:
        current_price = candidate.get("currentPrice")
        if (
            "currentPrice" in candidate
            and current_price is not None
            and not valid_price(current_price)
        ):
            raise ValueError(
                "currentPrice must be finite and positive when present"
            )
    if not batch_aligned and valid_price(candidate.get("currentPrice")):
        current_price = candidate.get("currentPrice")
        price = float(current_price)
        observed_at = candidate.get("currentPriceObservedAtMs")
        price_evidence_eligible = (
            isinstance(observed_at, int)
            and not isinstance(observed_at, bool)
            and observed_at == time_ms
        )
        price_source = (
            "CURRENT_PRICE_AT_EXACT_OBSERVATION_TIME"
            if price_evidence_eligible
            else "CURRENT_PRICE_UNTIMESTAMPED_OR_MISALIGNED"
        )
    elif not (batch_aligned and valid_price(analysis_price)):
        if valid_price(analysis_price):
            price = float(analysis_price)
            price_source = "ANALYSIS_PRICE_FALLBACK"
            price_evidence_eligible = False
        else:
            signal_price = candidate.get("signalPrice")
            if not valid_price(signal_price):
                raise ValueError("policy observation requires a positive finite price")
            price = float(signal_price)
            price_source = "SIGNAL_PRICE_LEGACY_FALLBACK"
            price_evidence_eligible = False
    return {
        "rolePolicyObservationSchemaVersion": (
            ROLE_POLICY_OBSERVATION_SCHEMA_VERSION
        ),
        "timeMs": time_ms,
        "batchEffectiveTimeMs": batch_effective_time_ms,
        "observationTimeMatchesBatchEffective": (
            None
            if batch_effective_time_ms is None
            else time_ms == batch_effective_time_ms
        ),
        "price": price,
        "policyObservationPriceSource": price_source,
        "policyObservationPriceEvidenceEligible": price_evidence_eligible,
        "policyObservationPriceObservedAtMs": candidate.get(
            "currentPriceObservedAtMs"
        ),
        "selectedSupportId": policy.get("selectedSupportId"),
        "selectedTimeframe": selected.get("timeframe"),
        "selectedDistancePct": selected.get("distancePct"),
        "selectedSignedDistancePct": selected.get("signedDistancePct"),
        "selectedInsideZone": selected.get("insideZone"),
        "candidateCount": selector_telemetry.get("candidateCount"),
        "roleLifecycleStage": policy.get(
            "roleLifecycleStage", selected.get("roleLifecycleStage")
        ),
        "contestationState": policy.get(
            "contestationState", selected.get("contestationState", "NORMAL")
        ),
        "desiredDecision": policy.get("desiredDecision", "OBSERVE_ONLY"),
        "evidenceGateHypothesisId": policy.get(
            "evidenceGateHypothesisId"
        ),
        "evidenceGateStatus": policy.get("evidenceGateStatus"),
        "evidenceGateVersion": policy.get("evidenceGateVersion"),
        "effectiveDecision": policy.get("effectiveDecision"),
        "policyStatusCap": policy.get("policyStatusCap"),
        "policyVersion": policy.get("policyVersion"),
        "policyMode": policy.get("policyMode"),
        "consumerScope": policy.get("consumerScope"),
        "rolePolicySemanticManifestHash": policy.get(
            "rolePolicySemanticManifestHash"
        ),
        "roleLifecycleKernelVersion": policy.get(
            "roleLifecycleKernelVersion"
        ),
        "roleLifecycleKernelSemanticManifestHash": policy.get(
            "roleLifecycleKernelSemanticManifestHash"
        ),
        "geometricSupportSelectorVersion": selector_telemetry.get(
            "selectorVersion"
        ),
        "geometricSupportSelectorSemanticManifestHash": selector_telemetry.get(
            "selectorSemanticManifestHash"
        ),
        "rolePolicyVersion": policy.get("policyVersion"),
        "rawSignalStatus": candidate.get(
            "rawSignalStatus", policy.get("rawSignalStatus", candidate.get("signalStatus"))
        ),
        "selectorOutcome": policy.get("selectorOutcome"),
        "researchDataError": bool(policy.get("researchDataError", False)),
        "candidateObservationId": candidate.get("candidateObservationId"),
    }


def _record_policy_observation_price_quality(
    episode: MutableMapping[str, Any], observation: Mapping[str, Any],
) -> None:
    if observation.get("policyObservationPriceEvidenceEligible") is True:
        episode.setdefault("policyObservationPriceStatus", "VALID")
        episode.setdefault("policyObservationPriceIssues", [])
        return
    episode["policyObservationPriceStatus"] = (
        "EVIDENCE_INELIGIBLE_PRICE_TIME_ALIGNMENT"
    )
    issues = list(episode.get("policyObservationPriceIssues") or [])
    issues.append({
        "timeMs": observation.get("timeMs"),
        "candidateObservationId": observation.get("candidateObservationId"),
        "policyObservationPriceSource": observation.get(
            "policyObservationPriceSource"
        ),
        "policyObservationPriceObservedAtMs": observation.get(
            "policyObservationPriceObservedAtMs"
        ),
    })
    episode["policyObservationPriceIssues"] = issues


def rebuild_policy_episodes(
    timeline: Sequence[Mapping[str, Any]],
    *,
    canonical_history: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Reduce every scanner evaluation into one episode per market episode."""

    episodes: dict[str, dict[str, Any]] = {}
    histories = _history_by_market_episode(canonical_history)
    observations: dict[str, list[tuple[int, int, Mapping[str, Any]]]] = {}
    for row in sorted(timeline, key=lambda value: str(value.get("effectiveTimeUtc", ""))):
        if row.get("status") != "COMPLETED":
            continue
        batch_effective_time_ms = _time_ms(row)
        for candidate in row.get("candidateObservations", []):
            if not isinstance(candidate, Mapping):
                continue
            policy = candidate.get("marketStructureRolePolicy")
            if not isinstance(policy, Mapping):
                continue
            market_episode_id = candidate.get("marketEpisodeId")
            if not market_episode_id:
                continue
            observation_time_ms = _candidate_observation_time_ms(candidate)
            observations.setdefault(str(market_episode_id), []).append(
                (observation_time_ms, batch_effective_time_ms, candidate)
            )

    for market_episode_id, values in sorted(observations.items()):
        values.sort(
            key=lambda pair: (pair[0], str(pair[2].get("candidateObservationId")))
        )
        episode: dict[str, Any] | None = None
        for observation_time_ms, batch_effective_time_ms, candidate in values:
            observation = _policy_observation(
                candidate,
                observation_time_ms,
                batch_effective_time_ms=batch_effective_time_ms,
            )
            if episode is None:
                # Open at the canonical first scanner observation even when no
                # support applies.  Waiting for a later support and then using
                # its class to withhold the earlier signal would leak future
                # information into the intervention.  Fail-open at admission is
                # itself part of the single causal policy path.
                episode = open_policy_episode(
                    policy_episode_id=f"ROLE_POLICY_EPISODE_V1:{market_episode_id}",
                    candidate_observation_id=str(
                        candidate.get("candidateObservationId")
                    ),
                    market_episode_id=market_episode_id,
                    symbol=str(candidate.get("symbol")),
                    observation=observation,
                )
                episode["policyEpisodeSchemaVersion"] = (
                    ROLE_POLICY_EPISODE_SCHEMA_VERSION
                )
                # The canonical history binding below owns the static signal
                # anchor.  Keep an explicit fallback quality state so a legacy
                # row can be persisted but never mistaken for frozen evidence.
                episode["canonicalSignalAnchorStatus"] = "CANDIDATE_FALLBACK"
                episode["marketEpisodeSignalTimeMs"] = candidate.get(
                    "marketEpisodeSignalTimeMs"
                )
                episode["marketEpisodeSignalPrice"] = candidate.get(
                    "marketEpisodeSignalPrice", candidate.get("signalPrice")
                )
                candidate_signal_time = candidate.get("signalTimeMs")
                episode["signalTimeMs"] = int(
                    observation_time_ms
                    if candidate_signal_time is None
                    else candidate_signal_time
                )
                episode["signalPrice"] = float(
                    candidate.get("signalPrice", candidate.get("analysisPrice"))
                )
                episode["initialRoleLifecycleStage"] = observation.get(
                    "roleLifecycleStage"
                )
                episode["initialContestationState"] = observation.get(
                    "contestationState"
                )
                episode["initialDesiredDecision"] = observation.get(
                    "desiredDecision"
                )
                episode["initialRawSignalStatus"] = observation.get(
                    "rawSignalStatus"
                )
            else:
                episode = reduce_policy_observation(episode, observation)
            _record_policy_observation_price_quality(episode, observation)
            timing_status = _candidate_observation_timing_status(candidate)
            if observation_time_ms != batch_effective_time_ms:
                episode["policyObservationTimingStatus"] = (
                    "INVALID_BATCH_EFFECTIVE_TIME_MISMATCH"
                )
                mismatches = list(
                    episode.get("policyObservationTimingMismatches") or []
                )
                mismatches.append({
                    "candidateObservationId": candidate.get(
                        "candidateObservationId"
                    ),
                    "candidateObservationTimeMs": observation_time_ms,
                    "batchEffectiveTimeMs": batch_effective_time_ms,
                })
                episode["policyObservationTimingMismatches"] = mismatches
            elif episode.get("policyObservationTimingStatus") in (None, "VALID"):
                episode["policyObservationTimingStatus"] = timing_status
                episode.setdefault("policyObservationTimingMismatches", [])
        if episode is not None:
            episodes[market_episode_id] = episode

    for market_episode_id, episode in list(episodes.items()):
        record = histories.get(market_episode_id)
        if not isinstance(record, Mapping):
            continue
        _bind_canonical_anchor(episode, record)
        closed_at = record.get("closedAt")
        lifecycle_status = str(record.get("lifecycleStatus") or "")
        if closed_at is None and lifecycle_status != "ACTIVE_AT_RANGE_END":
            continue
        if closed_at is None:
            event_times = episode.get("counterfactualPolicyPathEvents") or []
            closed_ms = int(event_times[-1]["timeMs"])
            end_of_data = True
            reason = "ACTIVE_AT_RANGE_END"
        else:
            closed_ms = int(datetime.fromisoformat(str(closed_at)).timestamp() * 1000)
            end_of_data = False
            reason = str(record.get("closedReason") or lifecycle_status or "EXPIRED")
        episodes[market_episode_id] = close_policy_episode(
            episode,
            closed_at_ms=closed_ms,
            reason=reason,
            end_of_data=end_of_data,
        )
    return sorted(
        episodes.values(),
        key=lambda item: (int(item["signalTimeMs"]), item["symbol"], item["policyEpisodeId"]),
    )


def update_live_policy_episodes(
    candidates: Sequence[Mapping[str, Any]],
    *,
    canonical_history: Mapping[str, Any],
    persisted_episodes: Sequence[Mapping[str, Any]] = (),
    evaluation_time_ms: int,
) -> list[dict[str, Any]]:
    """Durably reducible live counterpart of ``rebuild_policy_episodes``.

    It touches only detached policy episode objects. Canonical candidates,
    scanner lifecycle/history and post-entry state are never mutated.
    Replaying the same candidate observation is idempotent.
    """

    if (
        isinstance(evaluation_time_ms, bool)
        or not isinstance(evaluation_time_ms, int)
        or evaluation_time_ms < 0
    ):
        raise ValueError("evaluation_time_ms must be a non-negative int")
    episodes = {
        str(item["marketEpisodeId"]): copy.deepcopy(dict(item))
        for item in persisted_episodes
        if isinstance(item, Mapping) and item.get("marketEpisodeId")
    }
    histories = _history_by_market_episode(canonical_history)
    ordered_candidates = sorted(
        (
            item for item in candidates
            if isinstance(item, Mapping)
            and isinstance(item.get("marketStructureRolePolicy"), Mapping)
            and item.get("marketEpisodeId")
        ),
        key=lambda item: (
            _candidate_observation_time_ms(item),
            str(item.get("candidateObservationId") or ""),
        ),
    )
    for candidate in ordered_candidates:
        policy = candidate.get("marketStructureRolePolicy")
        market_episode_id = candidate.get("marketEpisodeId")
        if not isinstance(policy, Mapping) or not market_episode_id:
            continue
        key = str(market_episode_id)
        observation_time = _candidate_observation_time_ms(candidate)
        if observation_time > evaluation_time_ms:
            raise ValueError(
                "candidateObservationTimeMs cannot be after evaluation_time_ms"
            )
        observation = _policy_observation(candidate, observation_time)
        episode = episodes.get(key)
        if episode is None:
            episode = open_policy_episode(
                policy_episode_id=f"ROLE_POLICY_EPISODE_V1:{key}",
                candidate_observation_id=str(candidate.get("candidateObservationId")),
                market_episode_id=key,
                symbol=str(candidate.get("symbol")),
                observation=observation,
            )
            episode["policyEpisodeSchemaVersion"] = ROLE_POLICY_EPISODE_SCHEMA_VERSION
            episode["initialRoleLifecycleStage"] = observation.get(
                "roleLifecycleStage"
            )
            episode["initialContestationState"] = observation.get(
                "contestationState"
            )
            episode["initialDesiredDecision"] = observation.get(
                "desiredDecision"
            )
            episode["initialRawSignalStatus"] = observation.get(
                "rawSignalStatus"
            )
            episode["marketEpisodeSignalTimeMs"] = candidate.get(
                "marketEpisodeSignalTimeMs"
            )
            episode["marketEpisodeSignalPrice"] = candidate.get(
                "marketEpisodeSignalPrice", candidate.get("signalPrice")
            )
            episode["policyObservationTimingStatus"] = (
                _candidate_observation_timing_status(candidate)
            )
            episode["policyObservationTimingMismatches"] = []
            _record_policy_observation_price_quality(episode, observation)
            _bind_canonical_anchor(episode, histories.get(key))
            episodes[key] = episode
            continue
        if episode.get("lifecycleClosedAtMs") is not None:
            continue
        prior_events = episode.get("counterfactualPolicyPathEvents") or []
        if prior_events:
            latest = prior_events[-1]
            same_observation = (
                int(latest["timeMs"]) == observation_time
                and latest.get("candidateObservationId")
                == candidate.get("candidateObservationId")
            )
            if same_observation:
                continue
        episodes[key] = reduce_policy_observation(episode, observation)
        _record_policy_observation_price_quality(episodes[key], observation)

    # Canonical lifecycle closure is the sole authority for closing the policy
    # observation path. Outcome tracking remains independent after entry.
    for key, episode in list(episodes.items()):
        if episode.get("lifecycleClosedAtMs") is not None:
            continue
        record = histories.get(key)
        if not isinstance(record, Mapping) or record.get("closedAt") is None:
            continue
        episodes[key] = close_policy_episode(
            episode,
            closed_at_ms=_iso_time_ms(record["closedAt"]),
            reason=str(record.get("closedReason") or record.get("lifecycleStatus") or "EXPIRED"),
            end_of_data=False,
        )
    return sorted(
        episodes.values(),
        key=lambda item: (
            int(item.get("signalTimeMs") or item["startedAtMs"]),
            str(item.get("symbol") or ""),
            str(item.get("policyEpisodeId") or ""),
        ),
    )


def evaluate_live_policy_episodes(
    episodes: Sequence[Mapping[str, Any]],
    *,
    prior_evaluated_episodes: Sequence[Mapping[str, Any]] = (),
    server_time_ms: int,
    candle_provider: Callable[[str, int, int, int], Sequence[Any]],
) -> list[dict[str, Any]]:
    """Advance only mature live outcomes; keep active policy paths PENDING."""

    prior = {
        str(item.get("policyEpisodeId")): item
        for item in prior_evaluated_episodes
        if isinstance(item, Mapping) and item.get("policyEpisodeId")
    }
    output: list[dict[str, Any]] = []
    for source in episodes:
        row = copy.deepcopy(dict(source))
        old = prior.get(str(row.get("policyEpisodeId")))
        entry_time = row.get("firstHypotheticalEntryAtMs")
        admission_reject = row.get("initialDesiredDecision") == "REJECT"
        path_open = (
            not admission_reject
            and
            row.get("lifecycleClosedAtMs") is None
            and entry_time is None
        )
        due_time = int(row["signalTimeMs"]) + FOUR_HOURS_MS
        force_watch_time = row.get("firstForceWatchBlockAtMs")
        if force_watch_time is not None:
            due_time = max(due_time, int(force_watch_time) + FOUR_HOURS_MS)
        if entry_time is not None:
            due_time = max(due_time, int(entry_time) + FOUR_HOURS_MS)
        if path_open:
            row["counterfactualOutcomeStatus"] = "PENDING_POLICY_PATH"
            row["counterfactualOutcomeDueAtMs"] = None
        elif int(server_time_ms) < due_time:
            row["counterfactualOutcomeStatus"] = "PENDING_OUTCOME_WINDOW"
            row["counterfactualOutcomeDueAtMs"] = due_time
        elif (
            isinstance(old, Mapping)
            and old.get("counterfactualOutcomeStatus") == "COMPLETE"
            and old.get("firstHypotheticalEntryAtMs") == entry_time
            and old.get("firstHypotheticalEntryPrice")
            == row.get("firstHypotheticalEntryPrice")
            and old.get("firstForceWatchBlockAtMs")
            == row.get("firstForceWatchBlockAtMs")
            and old.get("firstForceWatchBlockPrice")
            == row.get("firstForceWatchBlockPrice")
            and old.get("firstPolicyPassAtMs")
            == row.get("firstPolicyPassAtMs")
            and old.get("lifecycleClosedAtMs")
            == row.get("lifecycleClosedAtMs")
            and old.get("releaseObservationCensoring")
            == row.get("releaseObservationCensoring")
            and old.get("entryObservationCensoring")
            == row.get("entryObservationCensoring")
        ):
            for field in (
                "originalEntryOutcome", "forceWatchBaselineOutcome",
                "delayedEntryOutcome",
                "forceWatchBaselineEntryAnchorValid",
                "delayedOutcomeEntryAnchorValid", "mfeBeforePolicyPass",
                "maeBeforePolicyPass", "tp1TouchedBeforePolicyPass",
                "tp2TouchedBeforePolicyPass", "tp3TouchedBeforePolicyPass",
                "prePolicyPassPathStatus", "prePolicyPassPathReason",
                "prePolicyPassExpectedCandleCount",
                "prePolicyPassEvaluatedCandleCount",
                "counterfactualOutcomeStatus", "counterfactualOutcomeError",
            ):
                if field in old:
                    row[field] = copy.deepcopy(old[field])
            row["counterfactualOutcomeDueAtMs"] = due_time
        else:
            row = evaluate_policy_episodes(
                [row], server_time_ms=server_time_ms,
                candle_provider=candle_provider,
            )[0]
            row["counterfactualOutcomeDueAtMs"] = due_time
        row["policyOutcomeSchemaVersion"] = ROLE_POLICY_OUTCOME_SCHEMA_VERSION
        output.append(row)
    return output


def evaluate_policy_episodes(
    episodes: Sequence[Mapping[str, Any]],
    *,
    server_time_ms: int,
    candle_provider: Callable[[str, int, int, int], Sequence[Any]],
) -> list[dict[str, Any]]:
    """Evaluate original and delayed anchors; failures become censored rows."""

    output: list[dict[str, Any]] = []
    for source in episodes:
        row = copy.deepcopy(dict(source))
        start = int(row["signalTimeMs"])
        force_watch = row.get("firstForceWatchBlockAtMs")
        delayed = row.get("firstHypotheticalEntryAtMs")
        end = max(
            start,
            int(force_watch) if force_watch is not None else start,
            int(delayed) if delayed is not None else start,
        ) + FOUR_HOURS_MS
        try:
            candles = candle_provider(row["symbol"], start, end, int(server_time_ms))
            outcomes = evaluate_original_and_delayed(row, candles)
            row.update(outcomes)
            original_complete = (
                outcomes["originalEntryOutcome"].get("outcomeTrackingStatus")
                == "COMPLETE"
            )
            delayed_outcome = outcomes.get("delayedEntryOutcome")
            delayed_complete = (
                delayed_outcome is None
                or delayed_outcome.get("outcomeTrackingStatus") == "COMPLETE"
            )
            force_watch_baseline = outcomes.get("forceWatchBaselineOutcome")
            force_watch_baseline_required = (
                row.get("firstForceWatchBlockAtMs") is not None
            )
            force_watch_baseline_complete = (
                not force_watch_baseline_required
                or (
                    isinstance(force_watch_baseline, Mapping)
                    and force_watch_baseline.get("outcomeTrackingStatus")
                    == "COMPLETE"
                    and outcomes.get("forceWatchBaselineEntryAnchorValid") is True
                )
            )
            release_path_complete = not (
                row.get("releaseObservationCensoring") == "END_OF_DATA_CENSORED"
            )
            entry_path_complete = not (
                row.get("entryObservationCensoring") == "END_OF_DATA_CENSORED"
            )
            anchor_valid = outcomes.get("delayedOutcomeEntryAnchorValid") is True
            pre_policy_pass_complete = (
                not force_watch_baseline_required
                or outcomes.get("prePolicyPassPathStatus") == "COMPLETE"
            )
            row["counterfactualOutcomeStatus"] = (
                "COMPLETE"
                if original_complete and delayed_complete
                and force_watch_baseline_complete and release_path_complete
                and entry_path_complete and anchor_valid
                and pre_policy_pass_complete
                else "POLICY_OUTCOME_CENSORED"
            )
            row["counterfactualOutcomeError"] = None
        except Exception as error:
            if type(error).__name__ == "QuotaEmergencyError":
                raise
            row.update({
                "originalEntryOutcome": None,
                "forceWatchBaselineOutcome": None,
                "forceWatchBaselineEntryAnchorValid": False,
                "delayedEntryOutcome": None,
                "delayedOutcomeEntryAnchorValid": False,
                "counterfactualOutcomeStatus": "POLICY_OUTCOME_CENSORED",
                "counterfactualOutcomeError": (
                    f"{type(error).__name__}: {error}"
                ),
            })
        row["policyOutcomeSchemaVersion"] = ROLE_POLICY_OUTCOME_SCHEMA_VERSION
        output.append(row)
    return output


def build_policy_validation_report(
    evaluated_episodes: Sequence[Mapping[str, Any]],
    *,
    bootstrap_iterations: int = 10_000,
) -> dict[str, Any]:
    """Build action-specific OBSERVE evidence without promoting any class."""

    if bootstrap_iterations < 0:
        raise ValueError("bootstrap_iterations must be non-negative")
    run_cluster_bootstrap = bootstrap_iterations > 0
    rows = list(evaluated_episodes)
    by_stage: dict[str, list[Mapping[str, Any]]] = {}
    observation_stage_distribution: dict[str, int] = {}
    observation_contestation_distribution: dict[str, int] = {}
    observation_selector_outcome_distribution: dict[str, int] = {}
    observation_stage_reachability: dict[str, dict[str, Any]] = {}
    for row in rows:
        by_stage.setdefault(str(row.get("initialRoleLifecycleStage")), []).append(row)
        for event_index, event in enumerate(
            row.get("counterfactualPolicyPathEvents") or []
        ):
            if not isinstance(event, Mapping):
                continue
            stage = str(event.get("roleLifecycleStage") or "NO_SELECTED_STAGE")
            contestation = str(event.get("contestationState") or "NORMAL")
            selector_outcome = str(event.get("selectorOutcome") or "UNSPECIFIED")
            observation_stage_distribution[stage] = (
                observation_stage_distribution.get(stage, 0) + 1
            )
            observation_contestation_distribution[contestation] = (
                observation_contestation_distribution.get(contestation, 0) + 1
            )
            observation_selector_outcome_distribution[selector_outcome] = (
                observation_selector_outcome_distribution.get(selector_outcome, 0) + 1
            )
            stage_reachability = observation_stage_reachability.setdefault(
                stage, {"reachableBySelector": False, "observationN": 0}
            )
            stage_reachability["observationN"] += 1
            stage_reachability["reachableBySelector"] = (
                stage_reachability["reachableBySelector"]
                or selector_outcome == "SELECTED"
            )
    def admission_is_selected_applicable(row: Mapping[str, Any]) -> bool:
        events = row.get("counterfactualPolicyPathEvents") or []
        if not events or not isinstance(events[0], Mapping):
            return False
        first = events[0]
        return (
            first.get("selectorOutcome") == "SELECTED"
            and bool(first.get("roleLifecycleStage"))
            and not bool(first.get("researchDataError", False))
        )

    anchor_valid_rows = [
        row for row in rows
        if row.get("canonicalSignalAnchorStatus") == "BOUND_TO_HISTORY"
    ]
    evidence_rows = [
        row for row in anchor_valid_rows
        if row.get("policyObservationTimingStatus") == "VALID"
        and row.get("policyObservationPriceStatus") == "VALID"
    ]
    exact_admission_rows = [
        row for row in evidence_rows
        if isinstance(row.get("policyObservationLagMs"), int)
        and not isinstance(row.get("policyObservationLagMs"), bool)
        and row.get("policyObservationLagMs") == 0
    ]
    all_applicable = [
        row for row in exact_admission_rows
        if admission_is_selected_applicable(row)
    ]
    post_admission_dynamic_failed_observation_n = sum(
        event_index > 0
        and isinstance(event, Mapping)
        and event.get("roleLifecycleStage") == "FAILED_CURRENT_ROLE"
        for row in evidence_rows
        for event_index, event in enumerate(
            row.get("counterfactualPolicyPathEvents") or []
        )
    )
    late_discovered_failed_observation_n = sum(
        isinstance(row.get("policyObservationLagMs"), (int, float))
        and not isinstance(row.get("policyObservationLagMs"), bool)
        and row.get("policyObservationLagMs") > 0
        and row.get("initialRoleLifecycleStage") == "FAILED_CURRENT_ROLE"
        and row.get("initialDesiredDecision") == "REJECT"
        and admission_is_selected_applicable(row)
        for row in evidence_rows
    )
    dynamic_or_late_failed_observation_n = (
        post_admission_dynamic_failed_observation_n
        + late_discovered_failed_observation_n
    )
    lagged_admission_observation_n = sum(
        isinstance(row.get("policyObservationLagMs"), (int, float))
        and not isinstance(row.get("policyObservationLagMs"), bool)
        and row.get("policyObservationLagMs") > 0
        for row in evidence_rows
    )
    missing_or_invalid_admission_lag_n = sum(
        not (
            isinstance(row.get("policyObservationLagMs"), int)
            and not isinstance(row.get("policyObservationLagMs"), bool)
            and row.get("policyObservationLagMs") == 0
        )
        and not (
            isinstance(row.get("policyObservationLagMs"), (int, float))
            and not isinstance(row.get("policyObservationLagMs"), bool)
            and row.get("policyObservationLagMs") > 0
        )
        for row in evidence_rows
    )
    admission_exclusion_reason_counts = {
        "LAGGED_FIRST_OBSERVATION_NOT_ADMISSION": (
            lagged_admission_observation_n
        ),
        "MISSING_OR_INVALID_POLICY_OBSERVATION_LAG": (
            missing_or_invalid_admission_lag_n
        ),
    }
    exclusion_reason_counts = {
        "INVALID_CANONICAL_SIGNAL_ANCHOR": sum(
            row.get("canonicalSignalAnchorStatus") != "BOUND_TO_HISTORY"
            for row in rows
        ),
        "INVALID_POLICY_OBSERVATION_TIMING": sum(
            row.get("canonicalSignalAnchorStatus") == "BOUND_TO_HISTORY"
            and row.get("policyObservationTimingStatus") != "VALID"
            for row in rows
        ),
        "INVALID_POLICY_OBSERVATION_PRICE_ALIGNMENT": sum(
            row.get("canonicalSignalAnchorStatus") == "BOUND_TO_HISTORY"
            and row.get("policyObservationTimingStatus") == "VALID"
            and row.get("policyObservationPriceStatus") != "VALID"
            for row in rows
        ),
    }
    non_grid_force_watch_entry_n = sum(
        row.get("firstForceWatchBlockAtMs") is not None
        and int(row["firstForceWatchBlockAtMs"]) % (15 * 60 * 1000) != 0
        for row in evidence_rows
    )
    # Stage and action are separate dimensions.  In particular, a heavily
    # contested FRESH/FAILED level is OBSERVE_ONLY and must never contaminate a
    # FORCE_WATCH/REJECT intervention cohort merely because its stage matches.
    established = [
        row for row in all_applicable
        if row.get("initialRoleLifecycleStage") == "ESTABLISHED_CURRENT_ROLE"
        and row.get("initialDesiredDecision") == "PASS"
    ]
    hypotheses: dict[str, Any] = {}
    for stage in ("FRESH_UNPROVEN", "NEW_ROLE_UNCONFIRMED"):
        cohort = [
            row for row in evidence_rows
            if row.get("roleLifecycleStageAtFirstForceWatchBlock") == stage
            and row.get("firstForceWatchBlockAtMs") is not None
        ]
        metrics = paired_force_watch_endpoint(cohort)
        blocks = build_four_day_blocks(cohort, paired_force_watch_endpoint)
        hypotheses[f"{stage}_FORCE_WATCH"] = {
            "action": "FORCE_WATCH",
            "primaryEstimand": (
                "PAIRED_FIRST_FORCE_WATCH_BLOCK_VS_DELAYED_ENTRY"
            ),
            "sampleSupport": evidence_sample_counts(cohort),
            "metrics": metrics,
            "originalEntryContextualComparators": {
                "estimandRole": (
                    "SECONDARY_NON_PROMOTIONAL_STATIC_CONTEXT"
                ),
                "establishedComparator": {
                    "status": "AVAILABLE" if established else "NO_DATA",
                    "metrics": reject_endpoint(cohort, established),
                },
                "allApplicableComparator": {
                    "status": "AVAILABLE" if all_applicable else "NO_DATA",
                    "metrics": reject_endpoint(cohort, all_applicable),
                },
                "legacyPassThroughComparator": {
                    "status": "UNAVAILABLE",
                    "reason": (
                        "FROZEN_EXACT_DEFINITION_AND_ROW_TAG_NOT_AVAILABLE"
                    ),
                    "promotionBlocked": True,
                    "metrics": reject_endpoint(cohort, []),
                },
            },
            "clusteredBootstrap": force_watch_cluster_validation(
                cohort, iterations=bootstrap_iterations
            ) if run_cluster_bootstrap and metrics["pairedDecisiveN"] else None,
            "fourDayBlockStability": four_day_block_stability(
                blocks, minimum_decisive_n=20
            ),
            "evidenceGateStatus": "NOT_PASSED",
            "evidenceGateReason": "UNTOUCHED_VALIDATION_NOT_PROMOTED",
        }
    failed = [
        row for row in all_applicable
        if row.get("initialRoleLifecycleStage") == "FAILED_CURRENT_ROLE"
        and row.get("initialDesiredDecision") == "REJECT"
    ]
    reject_blocks = build_reject_four_day_blocks(failed, established)
    hypotheses["FAILED_CURRENT_ROLE_REJECT"] = {
        "action": "REJECT",
        "rejectInterventionScope": "ADMISSION_ONLY",
        "dynamicEligibilityLossEvidenceReusableForAdmission": False,
        "sampleSupport": evidence_sample_counts(failed),
        "establishedComparatorSampleSupport": evidence_sample_counts(
            established
        ),
        "allApplicableComparatorSampleSupport": evidence_sample_counts(
            all_applicable
        ),
        "establishedComparator": reject_endpoint(failed, established),
        "allApplicableComparator": reject_endpoint(
            failed,
            all_applicable,
            sacrifice_capture_universe=True,
        ),
        "legacyPassThroughComparator": {
            "status": "UNAVAILABLE",
            "reason": "FROZEN_EXACT_DEFINITION_AND_ROW_TAG_NOT_AVAILABLE",
            "promotionBlocked": True,
            "metrics": reject_endpoint(failed, []),
        },
        "clusteredBootstrap": reject_cluster_validation(
            failed, established, iterations=bootstrap_iterations
        ) if run_cluster_bootstrap and failed and established else None,
        "fourDayBlockStability": four_day_block_stability(
            reject_blocks, minimum_decisive_n=20
        ),
        "evidenceGateStatus": "NOT_PASSED",
        "evidenceGateReason": "UNTOUCHED_VALIDATION_NOT_PROMOTED",
    }
    return {
        "validationSchemaVersion": ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
        "validationStatus": "OBSERVE_EVIDENCE_ONLY",
        "enforcementAllowed": False,
        "clusteredBootstrapStatus": (
            "EVALUATED" if run_cluster_bootstrap
            else "DEFERRED_TO_BATCH_OR_UNTOUCHED_VALIDATION"
        ),
        "episodeN": len(rows),
        "evidenceEligibleEpisodeN": len(evidence_rows),
        "admissionEvidenceEligibleEpisodeN": len(exact_admission_rows),
        "allApplicableCandidateN": len(all_applicable),
        "excludedLaggedAdmissionObservationN": (
            lagged_admission_observation_n
        ),
        "excludedMissingOrInvalidAdmissionLagN": (
            missing_or_invalid_admission_lag_n
        ),
        "admissionEvidenceExclusionReasonCounts": (
            admission_exclusion_reason_counts
        ),
        "excludedEvidenceEpisodeN": len(rows) - len(evidence_rows),
        "excludedInvalidCanonicalAnchorN": exclusion_reason_counts[
            "INVALID_CANONICAL_SIGNAL_ANCHOR"
        ],
        "excludedInvalidPolicyObservationTimingN": exclusion_reason_counts[
            "INVALID_POLICY_OBSERVATION_TIMING"
        ],
        "excludedInvalidPolicyObservationPriceN": exclusion_reason_counts[
            "INVALID_POLICY_OBSERVATION_PRICE_ALIGNMENT"
        ],
        "policyObservationPriceEvidenceStatus": (
            "BLOCKED_PRICE_TIME_ALIGNMENT"
            if exclusion_reason_counts[
                "INVALID_POLICY_OBSERVATION_PRICE_ALIGNMENT"
            ]
            else "VALID_FOR_ELIGIBLE_ROWS"
        ),
        "invalidPriceTimedEpisodePromotionAllowed": False,
        "evidenceExclusionReasonCounts": exclusion_reason_counts,
        "nonGridForceWatchEntryN": non_grid_force_watch_entry_n,
        "nonGridForceWatchEvidenceStatus": (
            "BLOCKED_INTRABAR_MARKET_DATA_REQUIRED"
            if non_grid_force_watch_entry_n
            else "NOT_APPLICABLE"
        ),
        "nonGridForceWatchPromotionAllowed": False,
        "selectedStageDistribution": {
            **{stage: len(by_stage.get(stage, [])) for stage in _POLICY_STAGES},
            "NO_SELECTED_STAGE": len(by_stage.get("None", [])),
        },
        "observationLevelStageDistribution": dict(
            sorted(observation_stage_distribution.items())
        ),
        "observationLevelContestationStateDistribution": dict(
            sorted(observation_contestation_distribution.items())
        ),
        "observationLevelSelectorOutcomeDistribution": dict(
            sorted(observation_selector_outcome_distribution.items())
        ),
        "observationLevelStageReachability": {
            stage: observation_stage_reachability.get(stage, {
                "reachableBySelector": False, "observationN": 0,
            })
            for stage in (*_POLICY_STAGES, "NO_SELECTED_STAGE")
        },
        "postAdmissionDynamicFailedObservationN": (
            post_admission_dynamic_failed_observation_n
        ),
        "lateDiscoveredFailedObservationN": (
            late_discovered_failed_observation_n
        ),
        "dynamicOrLateFailedObservationN": (
            dynamic_or_late_failed_observation_n
        ),
        # Compatibility telemetry now deliberately includes a lagged first
        # FAILED observation so the value cannot misleadingly report zero.
        "dynamicFailedObservationN": dynamic_or_late_failed_observation_n,
        "rejectInterventionScope": "ADMISSION_ONLY",
        "rejectAdmissionRequiresPolicyObservationLagMs": 0,
        "dynamicEligibilityLossEvidenceReusableForAdmission": False,
        "classReachability": {
            stage: {
                "reachableBySelector": bool(by_stage.get(stage)),
                "N": len(by_stage.get(stage, [])),
            }
            for stage in _POLICY_STAGES
        },
        "multipleTesting": {
            "method": "HOLM",
            "familyAlpha": 0.05,
            "status": "NOT_EVALUATED_UNTOUCHED_VALIDATION_NOT_OPEN",
        },
        "powerRequirements": {
            "status": "AWAITING_FROZEN_CLUSTER_POWER_REQUIREMENTS",
            "requiredDecisiveN": None,
            "requiredUniqueSymbolN": None,
            "requiredUniqueSymbolDayN": None,
        },
        "contestationStateDistribution": {
            state: sum(row.get("initialContestationState") == state for row in rows)
            for state in ("NORMAL", "HEAVILY_CONTESTED")
        },
        "hypotheses": hypotheses,
    }


__all__ = [
    "ROLE_POLICY_OBSERVATION_SCHEMA_VERSION",
    "ROLE_POLICY_EPISODE_SCHEMA_VERSION",
    "ROLE_POLICY_OUTCOME_SCHEMA_VERSION",
    "ROLE_POLICY_VALIDATION_SCHEMA_VERSION",
    "ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION",
    "build_policy_validation_report",
    "evaluate_live_policy_episodes",
    "evaluate_policy_episodes",
    "rebuild_policy_episodes",
    "update_live_policy_episodes",
]
