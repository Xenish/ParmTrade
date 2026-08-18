"""Phase6 mixed-resolution causal execution-source adapter.

This module projects already-persisted causal X into an execution schedule.  It never
fetches market data and contains no execution/fill logic.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..derived import load_and_validate_stage5_outputs
from ..profit_management.micro_burst import load_and_validate_v1_micro_1m_outputs
from ..profit_management.v1_state import load_and_validate_v1_trigger_outputs
from ..universal_5m import load_and_validate_universal_5m_outputs

MINUTE_MS = 60_000
MICRO_EXECUTION_SCHEDULE_TYPE = "MICRO_EXECUTION_SCHEDULE_V3"
MICRO_EXECUTION_SCHEDULE_VERSION = "1.0"
RESOLUTION_STAGE5 = "15m"
RESOLUTION_MICRO_1M = "1m"
RESOLUTION_UNIVERSAL_5M = "5m"


class MicroExecutionScheduleError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ExecutionSourceStep:
    source_observation_id: str
    source_resolution: str
    analysis_time_ms: int
    open_time_ms: int
    close_boundary_ms: int
    bar: Mapping[str, Any] | None
    causal_payload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class MicroExecutionSchedule:
    schedule_type: str
    schedule_version: str
    entry_source_observation_id: str
    initial_source_observation_id: str
    initial_source_resolution: str
    initial_analysis_time_ms: int
    initial_payload: Mapping[str, Any]
    steps: tuple[ExecutionSourceStep, ...]
    evaluation_end_ms: int


def _anchor(row: Mapping) -> tuple:
    return (
        str(row["lifecycleId"]), str(row["symbol"]), str(row["sourceDirection"]),
        int(row["entryTimeMs"]), float(row["entryPrice"]),
    )


def build_micro_execution_schedule(*, trigger: Mapping, micro_rows: Sequence[Mapping],
                                   universal_rows: Sequence[Mapping], stage5_rows: Sequence[Mapping]) -> MicroExecutionSchedule:
    lifecycle_id = str(trigger["lifecycleId"])
    t_star = int(trigger["v1FirstTouchAnalysisTimeMs"])
    entry_time = int(trigger["entryTimeMs"])
    evaluation_end = entry_time + 240 * MINUTE_MS
    if (t_star - entry_time) % (15 * MINUTE_MS) != 0 or not (entry_time <= t_star <= evaluation_end):
        raise MicroExecutionScheduleError("Canonical V1 T* Stage5 15m grid dışında.")

    srows = sorted((r for r in stage5_rows if str(r["lifecycleId"]) == lifecycle_id), key=lambda r: int(r["analysisTimeMs"]))
    mrows = sorted((r for r in micro_rows if str(r["lifecycleId"]) == lifecycle_id), key=lambda r: int(r["analysisTimeMs"]))
    urows = sorted((r for r in universal_rows if str(r["lifecycleId"]) == lifecycle_id), key=lambda r: int(r["analysisTimeMs"]))
    if not srows or not urows:
        raise MicroExecutionScheduleError("Stage5/Universal lifecycle source eksik.")
    stage5_t = next((r for r in srows if int(r["analysisTimeMs"]) == t_star), None)
    universal_t0 = next((r for r in urows if int(r["analysisTimeMs"]) == entry_time), None)
    universal_t = next((r for r in urows if int(r["analysisTimeMs"]) == t_star), None)
    if stage5_t is None or universal_t is None or universal_t0 is None:
        raise MicroExecutionScheduleError("T* Stage5/Universal anchor eksik.")
    expected_anchor = _anchor(trigger)
    if _anchor(stage5_t) != expected_anchor or _anchor(universal_t) != expected_anchor:
        raise MicroExecutionScheduleError("Trigger/Stage5/Universal anchor mismatch.")
    if str(trigger.get("pathSnapshotId")) != str(stage5_t.get("pathSnapshotId")):
        raise MicroExecutionScheduleError("Trigger pathSnapshotId Stage5 T* ile uyuşmuyor.")

    expected_micro_times = [t_star + i * MINUTE_MS for i in range(1, 16)]
    if [int(r["analysisTimeMs"]) for r in mrows] != expected_micro_times:
        raise MicroExecutionScheduleError("Phase4 micro grid exact T*+1..T*+15 olmalıdır.")
    for row in mrows:
        if _anchor(row) != expected_anchor or row.get("canonicalV1DecisionId") != trigger.get("canonicalV1DecisionId"):
            raise MicroExecutionScheduleError("Micro row anchor/V1 identity mismatch.")

    steps: list[ExecutionSourceStep] = []
    for row in mrows:
        analysis = int(row["analysisTimeMs"])
        if analysis > evaluation_end:
            continue
        bar = row.get("closed1mBar")
        open_time = analysis - MINUTE_MS
        if bar is not None:
            if int(bar["openTimeMs"]) != open_time or int(bar["closeBoundaryMs"]) != analysis:
                raise MicroExecutionScheduleError("1m source bar timestamp contract bozuk.")
        steps.append(ExecutionSourceStep(
            source_observation_id=str(row["microSnapshotId"]), source_resolution=RESOLUTION_MICRO_1M,
            analysis_time_ms=analysis, open_time_ms=open_time, close_boundary_ms=analysis,
            bar=bar, causal_payload=row,
        ))

    # The T*+15 Universal row covers [T*+10,T*+15) already owned by the 1m burst.
    # First eligible 5m execution interval is [T*+15,T*+20), observed at T*+20.
    for row in urows:
        analysis = int(row["analysisTimeMs"])
        if analysis <= t_star + 15 * MINUTE_MS or analysis > evaluation_end:
            continue
        if _anchor(row) != expected_anchor:
            raise MicroExecutionScheduleError("Universal row anchor mismatch.")
        bar = row.get("closed5mBar")
        open_time = analysis - 5 * MINUTE_MS
        if bar is not None:
            if int(bar["openTimeMs"]) != open_time or int(bar["closeBoundaryMs"]) != analysis:
                raise MicroExecutionScheduleError("5m source bar timestamp contract bozuk.")
        steps.append(ExecutionSourceStep(
            source_observation_id=str(row["pathSnapshotId"]), source_resolution=RESOLUTION_UNIVERSAL_5M,
            analysis_time_ms=analysis, open_time_ms=open_time, close_boundary_ms=analysis,
            bar=bar, causal_payload=row,
        ))

    times = [s.analysis_time_ms for s in steps]
    if times != sorted(times) or len(times) != len(set(times)):
        raise MicroExecutionScheduleError("Micro execution schedule duplicate/non-monotonic boundary içeriyor.")
    # No source interval may overlap another interval.
    previous_close = t_star
    for step in steps:
        if step.open_time_ms < previous_close:
            raise MicroExecutionScheduleError("Micro execution source interval overlap.")
        previous_close = step.close_boundary_ms

    initial_payload = dict(stage5_t)
    initial_payload["canonicalV1DecisionId"] = trigger["canonicalV1DecisionId"]
    initial_payload["datasetId"] = trigger["datasetId"]
    return MicroExecutionSchedule(
        schedule_type=MICRO_EXECUTION_SCHEDULE_TYPE, schedule_version=MICRO_EXECUTION_SCHEDULE_VERSION,
        entry_source_observation_id=str(universal_t0["pathSnapshotId"]),
        initial_source_observation_id=str(trigger["pathSnapshotId"]), initial_source_resolution=RESOLUTION_STAGE5,
        initial_analysis_time_ms=t_star, initial_payload=initial_payload, steps=tuple(steps), evaluation_end_ms=evaluation_end,
    )


def load_micro_execution_schedule(*, run_dir: str | Path, lifecycle_id: str) -> MicroExecutionSchedule:
    root = Path(run_dir)
    triggers, _ = load_and_validate_v1_trigger_outputs(root)
    micro_rows, _ = load_and_validate_v1_micro_1m_outputs(root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    matches = [row for row in triggers if str(row["lifecycleId"]) == lifecycle_id]
    if len(matches) != 1:
        raise MicroExecutionScheduleError("Lifecycle exact one canonical V1 trigger gerektirir.")
    return build_micro_execution_schedule(
        trigger=matches[0], micro_rows=micro_rows, universal_rows=universal_rows, stage5_rows=stage5_rows,
    )


__all__ = [
    "MICRO_EXECUTION_SCHEDULE_TYPE", "MICRO_EXECUTION_SCHEDULE_VERSION",
    "RESOLUTION_STAGE5", "RESOLUTION_MICRO_1M", "RESOLUTION_UNIVERSAL_5M",
    "ExecutionSourceStep", "MicroExecutionSchedule", "MicroExecutionScheduleError",
    "build_micro_execution_schedule", "load_micro_execution_schedule",
]
