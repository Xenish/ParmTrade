"""Frozen CHARACTER_REVERSAL_ENTRY_V0.2-shadow Full Feature Path replay.

The producer is artifact-only and causal. It reads immutable Stage-4 closed 15m
snapshots, writes a separate bridge sidecar, and never consults scanner matches,
future labels, S/R, FVG, scores, funding, opportunity type or setup type.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path

from artifact_catalog import artifact_exists, open_artifact_text
from typing import Iterable, Mapping

from .collector import FEATURE_PATH_FILENAME, validate_post_entry_feature_record


MINUTE_MS = 60_000
INTERVAL_15M_MS = 15 * MINUTE_MS
V02_RULE_VERSION = "0.2-shadow"
V02_SCHEMA_VERSION = "1.1"
V02_ENGINE_VERSION = "character-reversal-entry-v0.2-shadow"
V02_PATH_FILENAME = "post_entry_reversal_v02_path.jsonl"

UNARMED = "UNARMED"
EXPANSION = "EXPANSION"
DECELERATION = "DECELERATION"
STALL = "STALL"
GIVEBACK = "GIVEBACK"
BREAKDOWN = "BREAKDOWN"
REVERSAL_IMPULSE = "REVERSAL_IMPULSE"
EXPANSION_RECOVERED = "EXPANSION_RECOVERED"

_ACTIVE_EPISODE_STATES = frozenset({DECELERATION, STALL, GIVEBACK, BREAKDOWN, REVERSAL_IMPULSE})
_PRE_BREAKDOWN_STATES = frozenset({DECELERATION, STALL, GIVEBACK})
_REQUIRED_FEATURES = (
    "priceChange1hPct", "normalizedMove1h", "relativeVolume15m",
    "openInterestChange1hPct", "takerBuyShare1hPct",
)


class V02ReversalContractError(ValueError):
    pass


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _canonical(payload: Mapping) -> str:
    return json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _atomic_jsonl(path: Path, rows: Iterable[Mapping]) -> None:
    payload = "".join(_canonical(row) + "\n" for row in rows).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def build_episode_id(lifecycle_id: str, episode_time_ms: int) -> str:
    return f"{lifecycle_id}:{episode_time_ms}"


@dataclass(slots=True)
class _LifecycleState:
    lifecycle_id: str
    symbol: str
    entry_price: float
    entry_time_ms: int
    state: str = UNARMED
    state_entered_at_ms: int | None = None
    episode_time_ms: int | None = None
    running_peak_price: float = 0.0
    running_peak_observed_at_ms: int = 0
    stall_time_ms: int | None = None
    breakdown_confirmation_count: int = 0
    breakdown_recovery_count: int = 0
    history: dict[int, dict[str, float | bool | None]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.running_peak_price = self.entry_price
        self.running_peak_observed_at_ms = self.entry_time_ms


def _observation(row: Mapping, state: _LifecycleState) -> dict[str, object]:
    analysis_time = row.get("analysisTimeMs")
    if isinstance(analysis_time, bool) or not isinstance(analysis_time, int):
        raise V02ReversalContractError("analysisTimeMs int olmalıdır.")
    features = row.get("features")
    bar = row.get("latestClosed15mBar")
    if not isinstance(features, Mapping) or not isinstance(bar, Mapping):
        raise V02ReversalContractError("Full Feature Path features/bar mapping gerektirir.")
    close = _finite(bar.get("close"))
    high = _finite(bar.get("high"))
    values = {name: _finite(features.get(name)) for name in _REQUIRED_FEATURES}
    is_entry = row.get("isEntrySnapshot") is True
    complete = bool(
        row.get("dataQuality") == "COMPLETE"
        and not is_entry and close is not None and high is not None
        and all(value is not None for value in values.values())
    )
    new_high = False
    if complete and high > state.running_peak_price:
        state.running_peak_price = high
        state.running_peak_observed_at_ms = analysis_time
        new_high = True
    peak_return = (state.running_peak_price / state.entry_price - 1.0) * 100.0
    current_return = (
        None if close is None else (close / state.entry_price - 1.0) * 100.0
    )
    giveback = None if current_return is None else peak_return - current_return
    fraction = (
        None if giveback is None or peak_return <= 0.0 else giveback / peak_return
    )
    reference = state.history.get(analysis_time - 30 * MINUTE_MS)

    def delta(name: str) -> float | None:
        if reference is None or reference.get("complete") is not True:
            return None
        current = values.get(name)
        previous = reference.get(name)
        return None if current is None or previous is None else current - previous

    peak_progress = (
        None if reference is None or reference.get("complete") is not True
        or reference.get("runningPeakReturnPct") is None
        else peak_return - float(reference["runningPeakReturnPct"])
    )
    result = {
        "analysisTimeMs": analysis_time,
        "close": close,
        "high": high,
        **values,
        "complete": complete,
        "newRunningHigh": new_high,
        "runningPeakPrice": state.running_peak_price,
        "runningPeakReturnPct": peak_return,
        "runningPeakObservedAtMs": state.running_peak_observed_at_ms,
        "peakAgeMinutes": (analysis_time - state.running_peak_observed_at_ms) // MINUTE_MS,
        "peakProgress30m": peak_progress,
        "currentReturnPct": current_return,
        "givebackPctPoints": giveback,
        "givebackFraction": fraction,
        "rolling1hMomentumDelta30mPctPoints": delta("priceChange1hPct"),
        "normalizedMoveDelta30m": delta("normalizedMove1h"),
        "oiDelta30m": delta("openInterestChange1hPct"),
        "rvolDelta30m": delta("relativeVolume15m"),
    }
    state.history[analysis_time] = {
        "complete": complete,
        "runningPeakReturnPct": peak_return if complete else None,
        **values,
    }
    return result


def _transition(state: _LifecycleState, observation: Mapping) -> tuple[list[str], bool, bool]:
    events: list[str] = []
    fast_giveback = False
    fast_breakdown = False
    if observation["complete"] is not True:
        return events, fast_giveback, fast_breakdown

    now = int(observation["analysisTimeMs"])
    peak_return = float(observation["runningPeakReturnPct"])
    peak_progress = observation["peakProgress30m"]
    giveback = observation["givebackPctPoints"]
    fraction = observation["givebackFraction"]

    def enter(name: str) -> None:
        state.state = name
        state.state_entered_at_ms = now
        events.append(name)

    if state.state == UNARMED and peak_return >= 3.0:
        enter(EXPANSION)

    if state.state in _PRE_BREAKDOWN_STATES:
        recovered = bool(
            observation["newRunningHigh"] is True
            and peak_progress is not None and float(peak_progress) >= 1.0
        )
        if recovered:
            events.extend((EXPANSION_RECOVERED, EXPANSION))
            state.state = EXPANSION
            state.state_entered_at_ms = now
            state.stall_time_ms = None
            state.breakdown_confirmation_count = 0
            return events, fast_giveback, fast_breakdown

    if state.state == EXPANSION:
        auxiliary_damage = sum((
            observation["normalizedMoveDelta30m"] is not None
            and float(observation["normalizedMoveDelta30m"]) <= -0.30,
            observation["oiDelta30m"] is not None
            and float(observation["oiDelta30m"]) <= -0.30,
            observation["rvolDelta30m"] is not None
            and float(observation["rvolDelta30m"]) <= -0.50,
        ))
        if (
            observation["rolling1hMomentumDelta30mPctPoints"] is not None
            and float(
                observation["rolling1hMomentumDelta30mPctPoints"]
            ) <= -1.50
            and auxiliary_damage >= 1
        ):
            state.episode_time_ms = now
            state.stall_time_ms = None
            state.breakdown_confirmation_count = 0
            state.breakdown_recovery_count = 0
            enter(DECELERATION)

    if state.state == DECELERATION and (
        int(observation["peakAgeMinutes"]) >= 30
        and peak_progress is not None and float(peak_progress) <= 0.50
    ):
        state.stall_time_ms = now
        enter(STALL)

    if state.state == STALL and (
        giveback is not None and float(giveback) >= 1.50
        and fraction is not None and float(fraction) >= 0.35
    ):
        enter(GIVEBACK)
        fast_giveback = bool(
            state.stall_time_ms is not None
            and 0 <= now - state.stall_time_ms <= 15 * MINUTE_MS
        )

    if state.state == GIVEBACK:
        fast_breakdown = bool(
            float(observation["priceChange1hPct"]) <= -1.0
            and float(observation["openInterestChange1hPct"]) <= 0.0
            and fraction is not None and float(fraction) >= 0.50
        )
        damage = sum((
            float(observation["openInterestChange1hPct"]) <= 0.0,
            int(observation["peakAgeMinutes"]) >= 45,
            fraction is not None and float(fraction) >= 0.50,
            observation["currentReturnPct"] is not None
            and float(observation["currentReturnPct"]) <= 1.0,
        ))
        normal_breakdown = bool(
            float(observation["priceChange1hPct"]) <= 0.0 and damage >= 2
        )
        state.breakdown_confirmation_count = (
            state.breakdown_confirmation_count + 1 if normal_breakdown else 0
        )
        if fast_breakdown or state.breakdown_confirmation_count >= 2:
            enter(BREAKDOWN)
            state.breakdown_recovery_count = 0

    if state.state == BREAKDOWN:
        recovering = bool(
            float(observation["priceChange1hPct"]) > 0.0
            and float(observation["openInterestChange1hPct"]) >= 0.0
            and observation["newRunningHigh"] is True
        )
        state.breakdown_recovery_count = (
            state.breakdown_recovery_count + 1 if recovering else 0
        )
        if state.breakdown_recovery_count >= 2:
            events.extend((EXPANSION_RECOVERED, EXPANSION))
            state.state = EXPANSION
            state.state_entered_at_ms = now
            state.stall_time_ms = None
            state.breakdown_confirmation_count = 0
        else:
            confirmations = sum((
                observation["currentReturnPct"] is not None
                and float(observation["currentReturnPct"]) <= 1.0,
                float(observation["openInterestChange1hPct"]) <= 0.0,
                float(observation["takerBuyShare1hPct"]) < 50.0,
            ))
            if (
                int(observation["peakAgeMinutes"]) >= 45
                and fraction is not None and float(fraction) >= 0.50
                and confirmations >= 2
            ):
                enter(REVERSAL_IMPULSE)

    return events, fast_giveback, fast_breakdown


def build_v02_reversal_path(feature_rows: Iterable[Mapping]) -> list[dict[str, object]]:
    """Replay ordered closed 15m Full Feature Path rows without look-ahead."""
    grouped: dict[str, list[Mapping]] = {}
    for raw in feature_rows:
        row = copy.deepcopy(dict(raw))
        lifecycle_id = row.get("lifecycleId")
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            raise V02ReversalContractError("lifecycleId non-empty str olmalıdır.")
        grouped.setdefault(lifecycle_id, []).append(row)

    output: list[dict[str, object]] = []
    for lifecycle_id in sorted(grouped):
        rows = sorted(grouped[lifecycle_id], key=lambda item: int(item["analysisTimeMs"]))
        first = rows[0]
        entry_price = _finite(first.get("entryPrice"))
        entry_time = first.get("entryTimeMs")
        symbol = first.get("symbol")
        if entry_price is None or entry_price <= 0 or not isinstance(entry_time, int):
            raise V02ReversalContractError("Lifecycle entry anchor bozuk.")
        if not isinstance(symbol, str) or not symbol:
            raise V02ReversalContractError("symbol non-empty str olmalıdır.")
        state = _LifecycleState(lifecycle_id, symbol, entry_price, entry_time)
        previous_time = None
        for row in rows:
            analysis_time = int(row["analysisTimeMs"])
            if previous_time is not None and analysis_time <= previous_time:
                raise V02ReversalContractError("Lifecycle analysisTime strictly increasing olmalıdır.")
            if row.get("entryPrice") != first.get("entryPrice") or row.get("symbol") != symbol:
                raise V02ReversalContractError("Lifecycle immutable identity değişti.")
            observation = _observation(row, state)
            events, fast_giveback, fast_breakdown = _transition(state, observation)
            episode_id = (
                None if state.episode_time_ms is None
                else build_episode_id(lifecycle_id, state.episode_time_ms)
            )
            bridge = {
                "ruleVersion": V02_RULE_VERSION,
                "state": state.state,
                "stateEvents": events,
                "decelerationStarted": DECELERATION in events,
                "episodeId": episode_id,
                "episodeTimeMs": state.episode_time_ms,
                "stateEnteredAtMs": state.state_entered_at_ms,
                "analysisPrice": observation["close"],
                "originalLongEntryPrice": entry_price,
                "runningPeakPrice": observation["runningPeakPrice"],
                "runningPeakReturnPct": observation["runningPeakReturnPct"],
                "runningPeakObservedAtMs": observation["runningPeakObservedAtMs"],
                "peakAgeMinutes": observation["peakAgeMinutes"],
                "peakProgress30m": observation["peakProgress30m"],
                "currentReturnPct": observation["currentReturnPct"],
                "givebackPctPoints": observation["givebackPctPoints"],
                "givebackFraction": observation["givebackFraction"],
                "rolling1hMomentumDelta30mPctPoints": observation[
                    "rolling1hMomentumDelta30mPctPoints"
                ],
                "normalizedMoveDelta30m": observation["normalizedMoveDelta30m"],
                "oiDelta30m": observation["oiDelta30m"],
                "rvolDelta30m": observation["rvolDelta30m"],
                "fastGiveback": fast_giveback,
                "fastGivebackTimeMs": analysis_time if fast_giveback else None,
                "fastGivebackEntryPrice": observation["close"] if fast_giveback else None,
                "fastBreakdown": fast_breakdown,
                "dataQuality": "COMPLETE" if observation["complete"] else "PARTIAL",
            }
            output.append({
                "schemaVersion": V02_SCHEMA_VERSION,
                "engineVersion": V02_ENGINE_VERSION,
                "pathSnapshotId": row.get("pathSnapshotId"),
                "lifecycleId": lifecycle_id,
                "symbol": symbol,
                "analysisTimeMs": analysis_time,
                "microReversalV02": bridge,
            })
            previous_time = analysis_time
    return sorted(output, key=lambda item: (int(item["analysisTimeMs"]), str(item["lifecycleId"])))


def run_v02_reversal_producer(
    *, feature_path: str | Path, output_path: str | Path,
) -> list[dict[str, object]]:
    """Validate the durable source, replay V0.2, and atomically write its sidecar."""
    source = Path(feature_path)
    rows = []
    with open_artifact_text(source) as handle:
        for number, raw in enumerate(handle, 1):
            if not raw.strip():
                raise V02ReversalContractError(f"Feature path {number}: boş satır")
            row = json.loads(raw)
            validate_post_entry_feature_record(row)
            rows.append(row)
    produced = build_v02_reversal_path(rows)
    _atomic_jsonl(Path(output_path), produced)
    return produced


def run_v02_reversal_producer_for_run(run_dir: str | Path) -> list[dict[str, object]]:
    root = Path(run_dir)
    feature_path = root / FEATURE_PATH_FILENAME
    if not artifact_exists(feature_path):
        return []
    return run_v02_reversal_producer(
        feature_path=feature_path, output_path=root / V02_PATH_FILENAME,
    )
