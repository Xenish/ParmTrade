"""Frozen Stage5-derived V1 first-touch attestation for Q09.

This module never mutates or reinterprets Stage5. It projects the frozen
FRESH_REJECTION_PRE_FAILURE_UNWIND_V1 specification over validated Stage5 causal
rows and persists only exact positive first-touch events.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Mapping, Sequence

from artifact_catalog import artifact_exists, logical_artifact_sha256
from post_entry_research.artifacts import _JsonlIdentityStore
from post_entry_research.collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from post_entry_research.derived import (
    load_and_validate_stage4_inputs,
    load_and_validate_stage5_outputs,
)
from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME, write_json_atomic
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.universal_5m import (
    UNIVERSAL_5M_PATH_RELATIVE,
    load_and_validate_universal_5m_outputs,
)

V1_STATE_ID = "FRESH_REJECTION_PRE_FAILURE_UNWIND_V1"
V1_STATE_VERSION = "1.0.0"
V1_TRIGGER_SCHEMA_VERSION = "1.0"
V1_TRIGGER_ENGINE_VERSION = "1.0-stage5-first-touch"
V1_TRIGGER_FILENAME = "profit_management_v1_triggers.jsonl"
V1_TRIGGER_SUMMARY_FILENAME = "profit_management_v1_trigger_summary.json"

TRIGGERED = "TRIGGERED"
NOT_TRIGGERED = "NOT_TRIGGERED"
NOT_EVALUABLE = "NOT_EVALUABLE"
V1_ROW_STATUSES = frozenset({TRIGGERED, NOT_TRIGGERED, NOT_EVALUABLE})
V1_FIRST_TOUCH_UNRESOLVED = "V1_FIRST_TOUCH_UNRESOLVED"

_STATE_SPEC = {
    "stateId": V1_STATE_ID,
    "stateVersion": V1_STATE_VERSION,
    "conditions": [
        ["runningMfePct", ">=", 1.00],
        ["givebackFromPeakPctPoints", ">=", 0.75],
        ["givebackRatio", "<", 0.50],
        ["minutesSinceRunningPeak", "<=", 15],
        ["delta30.priceChange1hPct", "<", 0.0],
        ["delta30.takerBuyShare1hPct", "<", 0.0],
        ["delta30.openInterestChange1hPct", "<", 0.0],
        ["temporalMarketPhase.quality", "==", "COMPLETE"],
        ["temporalMarketPhase.phase", "!=", "FAILED"],
    ],
    "triStateRule": (
        "any known false => NOT_TRIGGERED; all known true => TRIGGERED; "
        "otherwise NOT_EVALUABLE"
    ),
    "firstTouchRule": (
        "current TRIGGERED and every prior Stage5 row NOT_TRIGGERED; any prior "
        "NOT_EVALUABLE makes later observed trigger unresolved"
    ),
}
V1_STATE_SPEC_HASH = hashlib.sha256(
    json.dumps(_STATE_SPEC, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
).hexdigest()


class V1TriggerError(RuntimeError):
    pass


class V1TriggerArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="canonicalV1DecisionId", validator=validate_v1_trigger_record)


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise V1TriggerError(f"{name} non-empty str olmalıdır.")
    return value


def _decision_id(dataset_id: str, lifecycle_id: str, path_snapshot_id: str, analysis_time_ms: int) -> str:
    payload = f"{dataset_id}|{lifecycle_id}|{V1_STATE_ID}|{V1_STATE_VERSION}|{path_snapshot_id}|{analysis_time_ms}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def evaluate_v1_stage5_row(row: Mapping) -> str:
    """Evaluate frozen V1 with conjunctive tri-state observability."""
    running = row.get("runningState") if isinstance(row, Mapping) else None
    deltas = row.get("deltas") if isinstance(row, Mapping) else None
    delta30 = deltas.get("30m") if isinstance(deltas, Mapping) else None
    phase = row.get("temporalMarketPhase") if isinstance(row, Mapping) else None
    derived_quality = row.get("derivedQuality") if isinstance(row, Mapping) else None

    conditions: list[bool | None] = []

    running_complete = isinstance(derived_quality, Mapping) and derived_quality.get("runningState") == "COMPLETE"
    if not isinstance(running, Mapping) or not running_complete:
        conditions.extend([None, None, None, None])
    else:
        values = (
            _finite(running.get("runningMfePct")),
            _finite(running.get("givebackFromPeakPctPoints")),
            _finite(running.get("givebackRatio")),
            _finite(running.get("minutesSinceRunningPeak")),
        )
        conditions.extend([
            None if values[0] is None else values[0] >= 1.00,
            None if values[1] is None else values[1] >= 0.75,
            None if values[2] is None else values[2] < 0.50,
            None if values[3] is None else values[3] <= 15.0,
        ])

    delta_available = isinstance(delta30, Mapping) and delta30.get("available") is True
    for field in ("priceChange1hPct", "takerBuyShare1hPct", "openInterestChange1hPct"):
        value = _finite(delta30.get(field)) if delta_available else None
        conditions.append(None if value is None else value < 0.0)

    if not isinstance(phase, Mapping) or phase.get("quality") != "COMPLETE":
        conditions.extend([None, None])
    else:
        conditions.append(True)  # quality == COMPLETE is already known true
        phase_name = phase.get("phase")
        conditions.append(None if not isinstance(phase_name, str) or not phase_name else phase_name != "FAILED")

    if any(value is False for value in conditions):
        return NOT_TRIGGERED
    if all(value is True for value in conditions):
        return TRIGGERED
    return NOT_EVALUABLE


def _anchor_from_tracker(tracker) -> dict[str, object]:
    return {
        "lifecycleId": tracker.lifecycle_id,
        "symbol": tracker.symbol,
        "sourceDirection": tracker.source_direction,
        "entryTimeMs": tracker.entry_time_ms,
        "entryPrice": float(tracker.entry_price),
    }


def _anchor_from_t0(rows: Sequence[Mapping], source: str) -> dict[str, object]:
    if not rows:
        raise V1TriggerError(f"{source} lifecycle rows eksik.")
    entry_time = rows[0].get("entryTimeMs")
    candidates = [row for row in rows if row.get("analysisTimeMs") == entry_time]
    if len(candidates) != 1:
        raise V1TriggerError(f"{source} exact T0 row gerektirir.")
    row = candidates[0]
    return {key: row.get(key) for key in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice")}


def _assert_anchor_equal(*anchors: Mapping) -> None:
    first = anchors[0]
    for other in anchors[1:]:
        for field in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
            left, right = first.get(field), other.get(field)
            equal = float(left) == float(right) if field == "entryPrice" else left == right
            if not equal:
                raise V1TriggerError(f"V1_ANCHOR_MISMATCH {field}: {left!r} != {right!r}")


def _group(rows: Sequence[Mapping]) -> dict[str, list[Mapping]]:
    result: dict[str, list[Mapping]] = defaultdict(list)
    for row in rows:
        lifecycle_id = _nonempty(row.get("lifecycleId"), "lifecycleId")
        result[lifecycle_id].append(row)
    for values in result.values():
        values.sort(key=lambda item: int(item["analysisTimeMs"]))
    return dict(result)


def _run_dataset_id(root: Path) -> str:
    try:
        metadata = json.loads((root / "run_metadata.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise V1TriggerError(f"V1 run_metadata okunamadı: {error}") from error
    return _nonempty(metadata.get("datasetId") if isinstance(metadata, Mapping) else None, "datasetId")


def validate_v1_trigger_record(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "stateId", "stateVersion", "stateSpecHash",
        "datasetId", "lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice",
        "canonicalV1DecisionId", "pathSnapshotId", "v1FirstTouchAnalysisTimeMs",
        "minutesSinceEntry", "sourceStage4ArtifactSha256", "sourceStage5ArtifactSha256",
        "requiredFeatureQuality", "triggerStatus",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("V1 trigger record contract bozuk.")
    if row["schemaVersion"] != V1_TRIGGER_SCHEMA_VERSION or row["engineVersion"] != V1_TRIGGER_ENGINE_VERSION:
        raise ValueError("V1 trigger version contract bozuk.")
    if row["stateId"] != V1_STATE_ID or row["stateVersion"] != V1_STATE_VERSION or row["stateSpecHash"] != V1_STATE_SPEC_HASH:
        raise ValueError("V1 state freeze contract bozuk.")
    if row["triggerStatus"] != TRIGGERED or row["requiredFeatureQuality"] != "COMPLETE":
        raise ValueError("V1 trigger JSONL yalnız exact positive first-touch records taşıyabilir.")
    for field in ("datasetId", "lifecycleId", "symbol", "sourceDirection", "canonicalV1DecisionId", "pathSnapshotId", "sourceStage4ArtifactSha256", "sourceStage5ArtifactSha256"):
        if not isinstance(row[field], str) or not row[field]:
            raise ValueError(f"V1 trigger {field} non-empty olmalıdır.")
    if row["sourceDirection"] != "LONG":
        raise ValueError("V1 current contract LONG lifecycle gerektirir.")
    if isinstance(row["v1FirstTouchAnalysisTimeMs"], bool) or not isinstance(row["v1FirstTouchAnalysisTimeMs"], int):
        raise ValueError("V1 trigger time int olmalıdır.")
    expected_id = _decision_id(row["datasetId"], row["lifecycleId"], row["pathSnapshotId"], row["v1FirstTouchAnalysisTimeMs"])
    if row["canonicalV1DecisionId"] != expected_id:
        raise ValueError("V1 canonicalV1DecisionId deterministic identity ile uyuşmuyor.")


def build_v1_first_touch_events(*, repository, stage4_rows: Sequence[Mapping], stage5_rows: Sequence[Mapping], universal_rows: Sequence[Mapping], dataset_id: str, source_stage4_sha: str, source_stage5_sha: str) -> tuple[list[dict], dict[str, object]]:
    dataset_id = _nonempty(dataset_id, "datasetId")
    stage4 = _group(stage4_rows)
    stage5 = _group(stage5_rows)
    universal = _group(universal_rows)
    tracker_ids = {tracker.lifecycle_id for tracker in repository.all()}
    if not (tracker_ids == set(stage4) == set(stage5) == set(universal)):
        raise V1TriggerError("V1 source lifecycle universe mismatch.")

    events: list[dict] = []
    exact_ids: list[str] = []
    never_ids: list[str] = []
    unresolved_ids: list[str] = []
    incomplete_ids: list[str] = []
    evaluation_status_counts = {TRIGGERED: 0, NOT_TRIGGERED: 0, NOT_EVALUABLE: 0}

    for tracker in repository.all():
        lifecycle_id = tracker.lifecycle_id
        _assert_anchor_equal(
            _anchor_from_tracker(tracker),
            _anchor_from_t0(stage4[lifecycle_id], "Stage4"),
            _anchor_from_t0(stage5[lifecycle_id], "Stage5"),
            _anchor_from_t0(universal[lifecycle_id], "Universal5m"),
        )
        expected_times = list(tracker.plan.planned_snapshot_times_ms)
        actual_times = [int(row["analysisTimeMs"]) for row in stage5[lifecycle_id]]
        if actual_times != expected_times:
            raise V1TriggerError(f"Stage5 lifecycle exact schedule mismatch: {lifecycle_id}")
        statuses = [evaluate_v1_stage5_row(row) for row in stage5[lifecycle_id]]
        for status in statuses:
            evaluation_status_counts[status] += 1
        first_trigger_index = next((i for i, status in enumerate(statuses) if status == TRIGGERED), None)
        if first_trigger_index is None:
            if all(status == NOT_TRIGGERED for status in statuses):
                never_ids.append(lifecycle_id)
            else:
                incomplete_ids.append(lifecycle_id)
            continue
        prior = statuses[:first_trigger_index]
        if any(status == NOT_EVALUABLE for status in prior):
            unresolved_ids.append(lifecycle_id)
            continue
        if any(status != NOT_TRIGGERED for status in prior):
            raise V1TriggerError("V1 first-touch prior-state contract bozuk.")
        row = stage5[lifecycle_id][first_trigger_index]
        event = {
            "schemaVersion": V1_TRIGGER_SCHEMA_VERSION,
            "engineVersion": V1_TRIGGER_ENGINE_VERSION,
            "stateId": V1_STATE_ID,
            "stateVersion": V1_STATE_VERSION,
            "stateSpecHash": V1_STATE_SPEC_HASH,
            "datasetId": dataset_id,
            "lifecycleId": lifecycle_id,
            "symbol": tracker.symbol,
            "sourceDirection": tracker.source_direction,
            "entryTimeMs": tracker.entry_time_ms,
            "entryPrice": float(tracker.entry_price),
            "canonicalV1DecisionId": _decision_id(dataset_id, lifecycle_id, row["pathSnapshotId"], row["analysisTimeMs"]),
            "pathSnapshotId": row["pathSnapshotId"],
            "v1FirstTouchAnalysisTimeMs": row["analysisTimeMs"],
            "minutesSinceEntry": row["minutesSinceEntry"],
            "sourceStage4ArtifactSha256": source_stage4_sha,
            "sourceStage5ArtifactSha256": source_stage5_sha,
            "requiredFeatureQuality": "COMPLETE",
            "triggerStatus": TRIGGERED,
        }
        validate_v1_trigger_record(event)
        events.append(event)
        exact_ids.append(lifecycle_id)

    events.sort(key=lambda row: (row["v1FirstTouchAnalysisTimeMs"], row["lifecycleId"]))
    metadata = {
        "totalCanonicalLifecycles": len(tracker_ids),
        "v1ExactTriggeredLifecycleIds": sorted(exact_ids),
        "v1NeverTriggeredCompleteLifecycleIds": sorted(never_ids),
        "v1FirstTouchUnresolvedLifecycleIds": sorted(unresolved_ids),
        "v1EvaluationIncompleteLifecycleIds": sorted(incomplete_ids),
        "evaluationStatusCounts": evaluation_status_counts,
    }
    return events, metadata


def _summary(*, root: Path, events: Sequence[Mapping], metadata: Mapping, dataset_id: str, source_stage4_sha: str, source_stage5_sha: str) -> dict[str, object]:
    return {
        "schemaVersion": V1_TRIGGER_SCHEMA_VERSION,
        "engineVersion": V1_TRIGGER_ENGINE_VERSION,
        "stateId": V1_STATE_ID,
        "stateVersion": V1_STATE_VERSION,
        "stateSpecHash": V1_STATE_SPEC_HASH,
        "datasetId": dataset_id,
        "totalCanonicalLifecycles": metadata["totalCanonicalLifecycles"],
        "v1ExactTriggeredLifecycleCount": len(metadata["v1ExactTriggeredLifecycleIds"]),
        "v1NeverTriggeredCompleteLifecycleCount": len(metadata["v1NeverTriggeredCompleteLifecycleIds"]),
        "v1FirstTouchUnresolvedLifecycleCount": len(metadata["v1FirstTouchUnresolvedLifecycleIds"]),
        "v1EvaluationIncompleteLifecycleCount": len(metadata["v1EvaluationIncompleteLifecycleIds"]),
        "v1ExactTriggeredLifecycleIds": list(metadata["v1ExactTriggeredLifecycleIds"]),
        "sourceStage4ArtifactSha256": source_stage4_sha,
        "sourceStage5ArtifactSha256": source_stage5_sha,
        "triggerArtifactSha256": logical_artifact_sha256(root / V1_TRIGGER_FILENAME),
        "triggerRecordCount": len(events),
        "evaluationStatusCounts": dict(metadata["evaluationStatusCounts"]),
        "triggerArtifactSemantics": "EVENT_ONLY_EXACT_POSITIVE_FIRST_TOUCH",
    }


def run_v1_trigger_projection(run_dir: str | Path) -> dict[str, object]:
    root = Path(run_dir)
    dataset_id = _run_dataset_id(root)
    repository = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json").load()
    stage4_rows, _ = load_and_validate_stage4_inputs(root / FEATURE_PATH_FILENAME, root / MARKET_STRUCTURE_RAW_FILENAME)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    stage4_sha = logical_artifact_sha256(root / FEATURE_PATH_FILENAME)
    stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
    events, metadata = build_v1_first_touch_events(
        repository=repository, stage4_rows=stage4_rows, stage5_rows=stage5_rows,
        universal_rows=universal_rows, dataset_id=dataset_id,
        source_stage4_sha=stage4_sha, source_stage5_sha=stage5_sha,
    )
    store = V1TriggerArtifactStore(root / V1_TRIGGER_FILENAME)
    store.append_many(events)
    store.ensure_exists()
    durable = store.payloads_in_file_order()
    if durable != events:
        raise V1TriggerError("V1 trigger durable rows generated rows ile exact uyuşmuyor.")
    summary = _summary(root=root, events=durable, metadata=metadata, dataset_id=dataset_id, source_stage4_sha=stage4_sha, source_stage5_sha=stage5_sha)
    write_json_atomic(root / V1_TRIGGER_SUMMARY_FILENAME, summary)
    load_and_validate_v1_trigger_outputs(root)
    return summary


def load_and_validate_v1_trigger_outputs(run_dir: str | Path) -> tuple[list[dict], dict]:
    root = Path(run_dir)
    if not artifact_exists(root / V1_TRIGGER_FILENAME):
        raise V1TriggerError("Canonical V1 trigger artifact bulunamadı.")
    rows = V1TriggerArtifactStore(root / V1_TRIGGER_FILENAME).payloads_in_file_order()
    dataset_id = _run_dataset_id(root)
    repository = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json").load()
    stage4_rows, _ = load_and_validate_stage4_inputs(root / FEATURE_PATH_FILENAME, root / MARKET_STRUCTURE_RAW_FILENAME)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    stage4_sha = logical_artifact_sha256(root / FEATURE_PATH_FILENAME)
    stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
    expected, metadata = build_v1_first_touch_events(
        repository=repository, stage4_rows=stage4_rows, stage5_rows=stage5_rows,
        universal_rows=universal_rows, dataset_id=dataset_id,
        source_stage4_sha=stage4_sha, source_stage5_sha=stage5_sha,
    )
    if rows != expected:
        raise V1TriggerError("Persisted V1 trigger artifact authoritative Stage5 first-touch projection ile uyuşmuyor.")
    try:
        summary = json.loads((root / V1_TRIGGER_SUMMARY_FILENAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise V1TriggerError(f"V1 trigger summary okunamadı: {error}") from error
    expected_summary = _summary(root=root, events=rows, metadata=metadata, dataset_id=dataset_id, source_stage4_sha=stage4_sha, source_stage5_sha=stage5_sha)
    if summary != expected_summary:
        raise V1TriggerError("V1 trigger summary authoritative projection ile uyuşmuyor.")
    return rows, summary
