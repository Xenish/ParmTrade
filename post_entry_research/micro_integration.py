"""Runtime bridge from explicit V0.2 lifecycle payloads to the micro engine.

The bridge is additive: it reads ``microReversalV02`` from lifecycle results,
writes only micro artifacts, and never mutates timeline/lifecycle/15m artifacts.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from artifact_catalog import artifact_exists
from typing import Mapping, Sequence

from .collector import FEATURE_PATH_FILENAME
from .micro_comparison import write_micro_reversal_comparison
from .micro_fast_giveback import (
    MICRO_REVERSAL_SIGNALS_FILENAME,
    MicroReversalSignalStore,
    V02FastGivebackEvent,
    evaluate_signal_outcomes,
    run_micro_fast_giveback_cycle,
)
from .micro_reversal import (
    MICRO_REVERSAL_5M_PATH_FILENAME,
    MICRO_REVERSAL_WATCH_STATE_FILENAME,
    Micro5mProvider,
    MicroReversal5mArtifactStore,
    MicroReversalDecelerationEvent,
    MicroReversalWatchStateStore,
    build_watch_id,
)
from .v02_reversal import run_v02_reversal_producer_for_run
from .v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
    run_v02_outcome_cycle,
)
from .reversal_5m_research import (
    REVERSAL_5M_RESEARCH_PATH_FILENAME,
    Reversal5mResearchPathStore,
    record_reversal_5m_research_path,
)


MICRO_V02_BRIDGE_FIELD = "microReversalV02"
_EXPIRING_STATES = frozenset({
    "EXPANSION", "EXPANSION_RECOVERED", "RECOVERY", "FAILED",
    "BREAKDOWN", "REVERSAL_IMPULSE",
})


class MicroV02BridgeContractError(ValueError):
    pass


def _required(payload: Mapping, name: str):
    value = payload.get(name)
    if value is None:
        raise MicroV02BridgeContractError(f"microReversalV02.{name} eksik.")
    return value


def _bridge_rows(lifecycle_results: Sequence[Mapping]) -> list[tuple[Mapping, Mapping]]:
    rows = []
    for result in lifecycle_results:
        bridge = result.get(MICRO_V02_BRIDGE_FIELD)
        if bridge is None:
            continue
        if not isinstance(bridge, Mapping):
            raise MicroV02BridgeContractError("microReversalV02 mapping olmalıdır.")
        rows.append((result, bridge))
    return rows


def _full_path_bridge_timeline(run_dir: str | Path) -> list[dict[str, object]]:
    produced = run_v02_reversal_producer_for_run(run_dir)
    grouped: dict[int, list[dict[str, object]]] = {}
    for row in produced:
        bridge = row["microReversalV02"]
        if bridge.get("episodeTimeMs") is None:
            continue
        grouped.setdefault(int(row["analysisTimeMs"]), []).append({
            "signalId": row["lifecycleId"],
            "symbol": row["symbol"],
            MICRO_V02_BRIDGE_FIELD: bridge,
        })
    return [
        {
            "effectiveTimeUtc": datetime.fromtimestamp(
                analysis_time / 1000, timezone.utc
            ).isoformat(timespec="seconds"),
            "status": "COMPLETED",
            "lifecycleResults": sorted(
                results, key=lambda result: str(result["signalId"])
            ),
        }
        for analysis_time, results in sorted(grouped.items())
    ]


def run_micro_reversal_research_pass(
    *, timeline: Sequence[Mapping], run_dir: str | Path,
    provider: Micro5mProvider, allow_timeline_bridge_fallback: bool = False,
    outcome_as_of_time_ms: int | None = None,
) -> dict[str, int]:
    """Replay Full Feature Path V0.2 bridges and service watches with real 5m data.

    ``timeline`` is accepted only behind an explicit test/compatibility switch.
    Production bridges come exclusively from the durable Full Post-Entry
    Feature Path; scanner lifecycle results are never a fallback source.
    """
    root = Path(run_dir)
    full_path_exists = artifact_exists(root / FEATURE_PATH_FILENAME)
    source_timeline = _full_path_bridge_timeline(root)
    if not full_path_exists and allow_timeline_bridge_fallback:
        source_timeline = list(timeline)
    state_store = MicroReversalWatchStateStore(root / MICRO_REVERSAL_WATCH_STATE_FILENAME)
    repository = state_store.load()
    path_store = MicroReversal5mArtifactStore(root / MICRO_REVERSAL_5M_PATH_FILENAME)
    signal_store = MicroReversalSignalStore(root / MICRO_REVERSAL_SIGNALS_FILENAME)
    v02_outcome_store = V02Reversal5mOutcomeStore(
        root / V02_REVERSAL_5M_OUTCOMES_FILENAME
    )
    research_path_store = Reversal5mResearchPathStore(
        root / REVERSAL_5M_RESEARCH_PATH_FILENAME
    )
    comparators: list[V02FastGivebackEvent] = []
    state_history: dict[str, list[tuple[int, str]]] = {}
    totals = {
        "openedWatchCount": 0, "writtenPathRowCount": 0,
        "writtenSignalCount": 0, "writtenV02OutcomeCount": 0,
        "updatedV02OutcomeCount": 0, "finalOutcomeUpdatedSignalCount": 0,
        "research5mWrittenRowCount": 0,
        "research5mUnavailableEpisodeCount": 0,
    }

    # PHASE 7 source-adapter hook: when the provider supports canonical range
    # planning, union/coalesce all DECELERATION episode windows before the
    # legacy per-episode readers touch the cache.  Generic providers keep the
    # exact legacy behavior because this hook is optional.
    prepare_windows = getattr(provider, "prepare_episode_windows", None)
    if (
        getattr(provider, "is_q10_canonical_source_adapter", False) is True
        and callable(prepare_windows)
        and outcome_as_of_time_ms is not None
    ):
        windows: set[tuple[str, int]] = set()
        for point in source_timeline:
            if point.get("status") != "COMPLETED":
                continue
            for result, bridge in _bridge_rows(point.get("lifecycleResults") or ()):
                if bridge.get("decelerationStarted") is True:
                    windows.add((str(_required(result, "symbol")), int(_required(bridge, "episodeTimeMs"))))
        prepare_windows(sorted(windows), as_of_time_ms=outcome_as_of_time_ms)

    for point in sorted(source_timeline, key=lambda row: str(row.get("effectiveTimeUtc") or "")):
        if point.get("status") != "COMPLETED":
            continue
        point_time = int(datetime.fromisoformat(point["effectiveTimeUtc"]).timestamp() * 1000)
        decelerations = []
        pending_state_updates: list[tuple[str, str]] = []
        for result, bridge in _bridge_rows(point.get("lifecycleResults") or ()):
            lifecycle_id = str(_required(result, "signalId"))
            symbol = str(_required(result, "symbol"))
            state_15m = str(_required(bridge, "state"))
            episode_time = int(_required(bridge, "episodeTimeMs"))
            watch_id = build_watch_id(lifecycle_id, episode_time)
            history = state_history.setdefault(watch_id, [])
            observation = (point_time, state_15m)
            if history and history[-1][0] == point_time:
                if history[-1] != observation:
                    raise MicroV02BridgeContractError(
                        "Aynı watch/time için farklı V0.2 state üretildi."
                    )
            elif not history or history[-1] != observation:
                history.append(observation)
            # Watch registration is an edge-triggered episode event.  A lifecycle
            # can remain in DECELERATION for multiple 15m snapshots, whose live
            # analysis price may change; replaying those level-state snapshots as
            # new events would violate the immutable activation payload for the
            # existing watchId.
            if bridge.get("decelerationStarted") is True:
                decelerations.append(MicroReversalDecelerationEvent(
                    lifecycle_id=lifecycle_id, symbol=symbol,
                    episode_time_ms=episode_time,
                    deceleration_price=float(_required(bridge, "analysisPrice")),
                    original_long_entry_price=float(_required(bridge, "originalLongEntryPrice")),
                    running_peak_price_at_activation=float(_required(bridge, "runningPeakPrice")),
                    running_peak_return_pct_at_activation=float(_required(bridge, "runningPeakReturnPct")),
                    running_peak_observed_at_ms=int(
                        _required(bridge, "runningPeakObservedAtMs")
                    ),
                ))
            pending_state_updates.append((lifecycle_id, state_15m))
            if bridge.get("fastGiveback") is True:
                comparators.append(V02FastGivebackEvent(
                    watch_id=watch_id, lifecycle_id=lifecycle_id, symbol=symbol,
                    episode_time_ms=episode_time,
                    signal_time_ms=int(_required(bridge, "fastGivebackTimeMs")),
                    entry_price=float(_required(bridge, "fastGivebackEntryPrice")),
                ))

        def v02_state_at(signal_watch_id: str, signal_time_ms: int) -> str:
            eligible = [
                state_name for effective_time, state_name
                in state_history.get(signal_watch_id, ())
                if effective_time <= signal_time_ms
            ]
            if not eligible:
                raise MicroV02BridgeContractError(
                    "Micro signal zamanında bilinen V0.2 state bulunamadı."
                )
            return eligible[-1]

        result = run_micro_fast_giveback_cycle(
            repository=repository, state_store=state_store, path_store=path_store,
            signal_store=signal_store, deceleration_events=decelerations,
            v02_fast_giveback_events=comparators,
            v02_state_at_trigger=v02_state_at, provider=provider,
            as_of_time_ms=point_time, evaluate_outcomes=True,
        )
        totals["openedWatchCount"] += result.watch_cycle.opened_watch_count
        totals["writtenPathRowCount"] += result.watch_cycle.written_row_count
        totals["writtenSignalCount"] += result.written_signal_count
        written_v02, updated_v02 = run_v02_outcome_cycle(
            store=v02_outcome_store, events=comparators,
            provider=provider, as_of_time_ms=point_time,
        )
        totals["writtenV02OutcomeCount"] += written_v02
        totals["updatedV02OutcomeCount"] += updated_v02
        repository_state_changed = False
        for lifecycle_id, state_15m in pending_state_updates:
            repository_state_changed |= bool(repository.update_lifecycle_v02_state(
                lifecycle_id, state_15m, expire=state_15m in _EXPIRING_STATES
            ))
        if repository_state_changed:
            state_store.save(repository)
    if outcome_as_of_time_ms is not None:
        if (
            isinstance(outcome_as_of_time_ms, bool)
            or not isinstance(outcome_as_of_time_ms, int)
            or outcome_as_of_time_ms < 0
        ):
            raise TypeError("outcome_as_of_time_ms non-negative int/None olmalıdır.")
        latest_replay_time = max((
            int(datetime.fromisoformat(point["effectiveTimeUtc"]).timestamp() * 1000)
            for point in source_timeline if point.get("status") == "COMPLETED"
        ), default=0)
        if outcome_as_of_time_ms < latest_replay_time:
            raise ValueError(
                "outcome_as_of_time_ms replay zamanından önce olamaz."
            )
        totals["finalOutcomeUpdatedSignalCount"] += evaluate_signal_outcomes(
            store=signal_store, provider=provider,
            as_of_time_ms=outcome_as_of_time_ms,
        )
        written_v02, updated_v02 = run_v02_outcome_cycle(
            store=v02_outcome_store, events=comparators,
            provider=provider, as_of_time_ms=outcome_as_of_time_ms,
        )
        totals["writtenV02OutcomeCount"] += written_v02
        totals["updatedV02OutcomeCount"] += updated_v02
        research_summary = record_reversal_5m_research_path(
            repository=repository, state_history=state_history,
            store=research_path_store, provider=provider,
            as_of_time_ms=outcome_as_of_time_ms,
        )
        totals["research5mWrittenRowCount"] += research_summary["writtenRowCount"]
        totals["research5mUnavailableEpisodeCount"] = research_summary[
            "unavailableEpisodeCount"
        ]
    write_micro_reversal_comparison(root)
    return totals
