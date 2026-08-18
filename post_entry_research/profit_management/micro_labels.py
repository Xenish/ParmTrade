"""PHASE 5 Q09 execution-aware future/Y labels.

This module evaluates the frozen static PEAK_FRACTION_PROTECT_50_V2 contract
against already-materialized causal sources.  It is deliberately not an
execution engine and performs no market-data I/O.  Phase4 X remains immutable.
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
from post_entry_research.derived import load_and_validate_stage5_outputs
from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME, write_json_atomic
from post_entry_research.label_math import close_returns, future_excursion
from post_entry_research.universal_5m import (
    UNIVERSAL_5M_PATH_RELATIVE,
    load_and_validate_universal_5m_outputs,
)
from .micro_burst import (
    V1_MICRO_PATH_RELATIVE,
    load_and_validate_v1_micro_1m_outputs,
)
from .v1_state import (
    V1_STATE_ID,
    V1_STATE_SPEC_HASH,
    V1_STATE_VERSION,
    V1_TRIGGER_FILENAME,
    load_and_validate_v1_trigger_outputs,
)

MINUTE_MS = 60_000
FIFTEEN_MINUTES_MS = 15 * MINUTE_MS
TRACKED_HORIZON_MINUTES = 240
TRACKED_HORIZON_MS = TRACKED_HORIZON_MINUTES * MINUTE_MS

POLICY_LABEL_FAMILY = "PEAK_FRACTION_PROTECT_50_V2"
PROTECTED_PEAK_FRACTION = 0.50
LABEL_SCHEMA_VERSION = "1.1"
LABEL_ENGINE_VERSION = "1.0-static-peaklock50-y"
LABEL_DEFINITION_VERSION = "1.0"
LABEL_PATH_RELATIVE = Path("micro_1m") / "v1_micro_execution_labels.jsonl"
LABEL_SUMMARY_RELATIVE = Path("micro_1m") / "v1_micro_execution_labels_summary.json"

QUALITY_COMPLETE = "COMPLETE"
QUALITY_PARTIAL = "PARTIAL"
QUALITY_VALUES = frozenset({QUALITY_COMPLETE, QUALITY_PARTIAL})

TOUCH_MARKETABLE_AT_OPEN = "MARKETABLE_AT_OPEN"
TOUCH_INTRABAR_LOW_CROSS = "INTRABAR_LOW_CROSS"
TOUCH_NO_TOUCH = "NO_TOUCH"
NO_TOUCH_WITHIN_HORIZON = "NO_TOUCH_WITHIN_HORIZON"
PREFIX_INCOMPLETE = "PREFIX_INCOMPLETE_BEFORE_OBSERVED_TOUCH"
INCOMPLETE_SCHEDULE = "INCOMPLETE_SOURCE_SCHEDULE"
EXIT_PROTECTION_STOP = "PEAK_FRACTION_PROTECT_50_STOP"
EXIT_HOLD_T240 = "HOLD_TO_T240"

DEFERRED_POLICY_FAMILIES = {
    "RATCHET_PEAK_LOCK_50": "DEFERRED_NO_FROZEN_DEFINITION",
}
SPEC_UNRESOLVED_LABEL_FAMILIES = {
    "AFTER_TOUCH_REMAINING": "SPEC_UNRESOLVED",
    "POST_TOUCH_NEW_PEAK": "SPEC_UNRESOLVED",
    "POST_TOUCH_FINAL_RETURN": "SPEC_UNRESOLVED",
    "MINUTES_UNTIL_NEW_PEAK": "SPEC_UNRESOLVED",
}

_POLICY_SPEC = {
    "policyLabelFamily": POLICY_LABEL_FAMILY,
    "protectedPeakFraction": PROTECTED_PEAK_FRACTION,
    "lockedReturnFormula": "0.50 * Stage5(T*).runningState.runningMfePct",
    "decisionAnchor": "CANONICAL_V1_FIRST_TOUCH",
    "activationRule": "NEXT_ACTUAL_SOURCE_BAR_OPEN",
    "firstEligibleInterval": "[T*,T*+1m)",
    "gapRule": "LONG_STOP_OPEN_LE_STOP_FILL_AT_OPEN",
    "intrabarRule": "LONG_STOP_LOW_LE_STOP_FILL_AT_STOP",
    "evaluationEnd": "ENTRY_T0_PLUS_240_MINUTES",
    "sourceSchedule": "PHASE4_1M_TSTAR_TO_TSTAR_PLUS15_THEN_UNIVERSAL5M",
    "costTreatment": "GROSS_PRICE_PATH_ONLY",
}
POLICY_SPEC_HASH = hashlib.sha256(
    json.dumps(_POLICY_SPEC, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
).hexdigest()


class V1MicroExecutionLabelError(RuntimeError):
    pass


class V1MicroExecutionLabelStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="labelRecordId", validator=validate_v1_micro_execution_label_record)


def _finite(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise V1MicroExecutionLabelError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0):
        raise V1MicroExecutionLabelError(f"{name} finite{' ve >0' if positive else ''} olmalıdır.")
    return number


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise V1MicroExecutionLabelError(f"{name} non-empty str olmalıdır.")
    return value


def _group(rows: Sequence[Mapping]) -> dict[str, list[Mapping]]:
    grouped: dict[str, list[Mapping]] = defaultdict(list)
    for row in rows:
        grouped[_nonempty(row.get("lifecycleId"), "lifecycleId")].append(row)
    for values in grouped.values():
        values.sort(key=lambda row: int(row["analysisTimeMs"]))
    return dict(grouped)


def _record_id(dataset_id: str, lifecycle_id: str, decision_id: str) -> str:
    payload = f"{dataset_id}|{lifecycle_id}|{decision_id}|{POLICY_LABEL_FAMILY}|{POLICY_SPEC_HASH}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _assert_trigger_grid(trigger: Mapping) -> tuple[int, int, int]:
    entry = int(trigger["entryTimeMs"])
    t_star = int(trigger["v1FirstTouchAnalysisTimeMs"])
    delta = t_star - entry
    if delta < 0 or delta > TRACKED_HORIZON_MS or delta % FIFTEEN_MINUTES_MS:
        raise V1MicroExecutionLabelError("PHASE5_V1_TRIGGER_GRID_MISMATCH")
    return entry, t_star, entry + TRACKED_HORIZON_MS


def _find_exact(rows: Sequence[Mapping], analysis_time_ms: int, source: str) -> Mapping:
    matches = [row for row in rows if int(row["analysisTimeMs"]) == analysis_time_ms]
    if len(matches) != 1:
        raise V1MicroExecutionLabelError(f"{source} exact analysisTimeMs row gerektirir: {analysis_time_ms}")
    return matches[0]


def _is_finite_positive(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _price_complete(bar: object) -> bool:
    if not isinstance(bar, Mapping):
        return False
    values = [bar.get(name) for name in ("open", "high", "low", "close")]
    if not all(_is_finite_positive(value) for value in values):
        return False
    return float(bar["high"]) + 1e-12 >= float(bar["low"])


def _source_observation(*, resolution: str, boundary: int, row: Mapping, bar: object, price_quality: object, flow_quality: object) -> dict[str, object]:
    interval = MINUTE_MS if resolution == "1m" else 5 * MINUTE_MS
    expected_open = boundary - interval
    if isinstance(bar, Mapping):
        if int(bar.get("openTimeMs")) != expected_open or int(bar.get("closeBoundaryMs")) != boundary:
            raise V1MicroExecutionLabelError("PHASE5_SOURCE_INTERVAL_CLOCK_MISMATCH")
    return {
        "resolution": resolution,
        "openTimeMs": expected_open,
        "closeBoundaryMs": boundary,
        "bar": bar,
        "observed": isinstance(bar, Mapping),
        "priceComplete": price_quality == QUALITY_COMPLETE and _price_complete(bar),
        "flowComplete": flow_quality == QUALITY_COMPLETE and isinstance(bar, Mapping),
        "sourceRow": row,
    }


def _hybrid_schedule(*, trigger: Mapping, micro_rows: Sequence[Mapping], universal_rows: Sequence[Mapping]) -> tuple[list[dict], int]:
    _, t_star, evaluation_end = _assert_trigger_grid(trigger)
    micro_by_time = {int(row["analysisTimeMs"]): row for row in micro_rows}
    universal_by_time = {int(row["analysisTimeMs"]): row for row in universal_rows}
    schedule: list[dict] = []

    micro_end = min(t_star + 15 * MINUTE_MS, evaluation_end)
    boundary = t_star + MINUTE_MS
    while boundary <= micro_end:
        if boundary not in micro_by_time:
            raise V1MicroExecutionLabelError("PHASE5_MICRO_SCHEDULE_ROW_MISSING")
        row = micro_by_time[boundary]
        schedule.append(_source_observation(
            resolution="1m", boundary=boundary, row=row, bar=row.get("closed1mBar"),
            price_quality=(row.get("qualityByFamily") or {}).get("price1m"),
            flow_quality=(row.get("qualityByFamily") or {}).get("taker"),
        ))
        boundary += MINUTE_MS

    boundary = t_star + 20 * MINUTE_MS
    while boundary <= evaluation_end:
        if boundary not in universal_by_time:
            raise V1MicroExecutionLabelError("PHASE5_UNIVERSAL_SCHEDULE_ROW_MISSING")
        row = universal_by_time[boundary]
        schedule.append(_source_observation(
            resolution="5m", boundary=boundary, row=row, bar=row.get("closed5mBar"),
            price_quality=(row.get("qualityByFamily") or {}).get("price5m"),
            flow_quality=(row.get("qualityByFamily") or {}).get("taker"),
        ))
        boundary += 5 * MINUTE_MS

    previous_close = t_star
    for obs in schedule:
        if obs["openTimeMs"] != previous_close:
            raise V1MicroExecutionLabelError("PHASE5_HYBRID_SOURCE_GAP_OR_OVERLAP")
        previous_close = int(obs["closeBoundaryMs"])
    if previous_close != evaluation_end:
        raise V1MicroExecutionLabelError("PHASE5_HYBRID_SOURCE_END_MISMATCH")
    return schedule, evaluation_end


def _touch_payload(schedule: Sequence[Mapping], protection_price: float) -> dict[str, object]:
    prefix_complete = True
    for obs in schedule:
        bar = obs["bar"]
        if not obs["priceComplete"] or not isinstance(bar, Mapping):
            prefix_complete = False
            continue
        open_price = float(bar["open"])
        low_price = float(bar["low"])
        if open_price <= protection_price:
            if not prefix_complete:
                return {
                    "quality": QUALITY_PARTIAL, "touch": None,
                    "firstTouchObservedAtMs": None, "firstTouchResolution": None,
                    "touchBarOpenTimeMs": None, "touchBarCloseBoundaryMs": None,
                    "touchMode": None, "executionPrice": None, "reason": PREFIX_INCOMPLETE,
                }
            return {
                "quality": QUALITY_COMPLETE, "touch": True,
                "firstTouchObservedAtMs": int(obs["openTimeMs"]),
                "firstTouchResolution": obs["resolution"],
                "touchBarOpenTimeMs": int(obs["openTimeMs"]),
                "touchBarCloseBoundaryMs": int(obs["closeBoundaryMs"]),
                "touchMode": TOUCH_MARKETABLE_AT_OPEN,
                "executionPrice": open_price, "reason": None,
            }
        if low_price <= protection_price:
            if not prefix_complete:
                return {
                    "quality": QUALITY_PARTIAL, "touch": None,
                    "firstTouchObservedAtMs": None, "firstTouchResolution": None,
                    "touchBarOpenTimeMs": None, "touchBarCloseBoundaryMs": None,
                    "touchMode": None, "executionPrice": None, "reason": PREFIX_INCOMPLETE,
                }
            return {
                "quality": QUALITY_COMPLETE, "touch": True,
                "firstTouchObservedAtMs": int(obs["closeBoundaryMs"]),
                "firstTouchResolution": obs["resolution"],
                "touchBarOpenTimeMs": int(obs["openTimeMs"]),
                "touchBarCloseBoundaryMs": int(obs["closeBoundaryMs"]),
                "touchMode": TOUCH_INTRABAR_LOW_CROSS,
                "executionPrice": protection_price, "reason": None,
            }
    if prefix_complete:
        return {
            "quality": QUALITY_COMPLETE, "touch": False,
            "firstTouchObservedAtMs": None, "firstTouchResolution": None,
            "touchBarOpenTimeMs": None, "touchBarCloseBoundaryMs": None,
            "touchMode": TOUCH_NO_TOUCH, "executionPrice": None,
            "reason": NO_TOUCH_WITHIN_HORIZON,
        }
    return {
        "quality": QUALITY_PARTIAL, "touch": None,
        "firstTouchObservedAtMs": None, "firstTouchResolution": None,
        "touchBarOpenTimeMs": None, "touchBarCloseBoundaryMs": None,
        "touchMode": None, "executionPrice": None, "reason": INCOMPLETE_SCHEDULE,
    }


def _pre_touch_counts(schedule: Sequence[Mapping], touch: Mapping) -> dict[str, object]:
    if touch["quality"] != QUALITY_COMPLETE:
        return {
            "quality": QUALITY_PARTIAL,
            "preTouchObservationCount": None,
            "preTouchMicroObservationCount": None,
            "preTouchCompletePriceObservationCount": None,
            "preTouchCompleteFlowObservationCount": None,
        }

    if touch["touch"] is False:
        eligible = list(schedule)
    else:
        open_time = int(touch["touchBarOpenTimeMs"])
        if touch["touchMode"] == TOUCH_MARKETABLE_AT_OPEN:
            eligible = [obs for obs in schedule if int(obs["closeBoundaryMs"]) < open_time]
        else:
            eligible = [obs for obs in schedule if int(obs["closeBoundaryMs"]) <= open_time]
    observed = [obs for obs in eligible if obs["observed"]]
    return {
        "quality": QUALITY_COMPLETE,
        "preTouchObservationCount": len(observed),
        "preTouchMicroObservationCount": sum(1 for obs in observed if obs["resolution"] == "1m"),
        "preTouchCompletePriceObservationCount": sum(1 for obs in eligible if obs["priceComplete"]),
        "preTouchCompleteFlowObservationCount": sum(1 for obs in eligible if obs["flowComplete"]),
    }


def _endpoint_price(schedule: Sequence[Mapping], decision_price: float) -> tuple[str, float | None]:
    if not schedule:
        return QUALITY_COMPLETE, decision_price
    last = schedule[-1]
    bar = last["bar"]
    if not isinstance(bar, Mapping) or not _is_finite_positive(bar.get("close")):
        return QUALITY_PARTIAL, None
    return QUALITY_COMPLETE, float(bar["close"])


def _remaining_from_decision(*, schedule: Sequence[Mapping], t_star: int, evaluation_end: int, decision_price: float) -> dict[str, object]:
    observed_count = sum(1 for obs in schedule if obs["observed"])
    if not schedule:
        excursion_quality = QUALITY_COMPLETE
        mfe = mae = 0.0
    elif all(obs["priceComplete"] for obs in schedule):
        excursion_quality = QUALITY_COMPLETE
        result = future_excursion(decision_price, [obs["bar"] for obs in schedule])
        mfe = result["longMfePct"]
        mae = result["longMaePct"]
    else:
        excursion_quality = QUALITY_PARTIAL
        mfe = mae = None
    endpoint_quality, endpoint_price = _endpoint_price(schedule, decision_price)
    close_return = None if endpoint_price is None else close_returns(decision_price, endpoint_price)["longCloseReturnPct"]
    return {
        "anchorTimeMs": t_star,
        "referencePrice": decision_price,
        "evaluationEndMs": evaluation_end,
        "expectedSourceIntervalCount": len(schedule),
        "observedSourceIntervalCount": observed_count,
        "excursionQuality": excursion_quality,
        "endpointQuality": endpoint_quality,
        "longMfePct": mfe,
        "longMaePct": mae,
        "closeReturnPct": close_return,
    }


def _hold_endpoint(*, schedule: Sequence[Mapping], entry_price: float, decision_price: float, evaluation_end: int) -> dict[str, object]:
    quality, endpoint_price = _endpoint_price(schedule, decision_price)
    gross = None if endpoint_price is None else close_returns(entry_price, endpoint_price)["longCloseReturnPct"]
    return {
        "quality": quality,
        "observedAtMs": evaluation_end if quality == QUALITY_COMPLETE else None,
        "price": endpoint_price,
        "grossReturnPct": gross,
    }


def _policy_outcome(*, touch: Mapping, hold_endpoint: Mapping, entry_price: float) -> dict[str, object]:
    if touch["quality"] != QUALITY_COMPLETE:
        return {
            "quality": QUALITY_PARTIAL, "exitReason": None, "exitObservedAtMs": None,
            "executionPrice": None, "grossReturnPct": None, "touchMode": None,
        }
    if touch["touch"] is True:
        execution_price = _finite(touch["executionPrice"], "touch executionPrice", positive=True)
        return {
            "quality": QUALITY_COMPLETE,
            "exitReason": EXIT_PROTECTION_STOP,
            "exitObservedAtMs": touch["firstTouchObservedAtMs"],
            "executionPrice": execution_price,
            "grossReturnPct": close_returns(entry_price, execution_price)["longCloseReturnPct"],
            "touchMode": touch["touchMode"],
        }
    if hold_endpoint["quality"] != QUALITY_COMPLETE:
        return {
            "quality": QUALITY_PARTIAL,
            "exitReason": EXIT_HOLD_T240,
            "exitObservedAtMs": None,
            "executionPrice": None,
            "grossReturnPct": None,
            "touchMode": TOUCH_NO_TOUCH,
        }
    return {
        "quality": QUALITY_COMPLETE,
        "exitReason": EXIT_HOLD_T240,
        "exitObservedAtMs": hold_endpoint["observedAtMs"],
        "executionPrice": hold_endpoint["price"],
        "grossReturnPct": hold_endpoint["grossReturnPct"],
        "touchMode": TOUCH_NO_TOUCH,
    }


def _project_record(*, trigger: Mapping, stage5_rows: Sequence[Mapping], micro_rows: Sequence[Mapping], universal_rows: Sequence[Mapping], source_stage5_sha: str, source_trigger_sha: str, source_micro_sha: str, source_universal_sha: str) -> dict[str, object]:
    entry, t_star, evaluation_end = _assert_trigger_grid(trigger)
    stage5_t = _find_exact(stage5_rows, t_star, "Stage5")
    universal_t = _find_exact(universal_rows, t_star, "Universal5m")
    for field in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
        values = (trigger[field], stage5_t[field], universal_t[field])
        equal = float(values[0]) == float(values[1]) == float(values[2]) if field == "entryPrice" else values[0] == values[1] == values[2]
        if not equal:
            raise V1MicroExecutionLabelError(f"PHASE5_ANCHOR_MISMATCH {field}")
    if trigger["sourceDirection"] != "LONG":
        raise V1MicroExecutionLabelError("PHASE5 current contract LONG gerektirir.")

    decision_price = _finite(stage5_t.get("analysisPrice"), "Stage5(T*).analysisPrice", positive=True)
    universal_decision_price = _finite(universal_t.get("analysisPrice"), "Universal5m(T*).analysisPrice", positive=True)
    if not math.isclose(decision_price, universal_decision_price, rel_tol=0.0, abs_tol=1e-9):
        raise V1MicroExecutionLabelError("PHASE5_DECISION_PRICE_SOURCE_MISMATCH")
    running = stage5_t.get("runningState")
    if not isinstance(running, Mapping):
        raise V1MicroExecutionLabelError("Stage5(T*) runningState missing.")
    decision_mfe = _finite(running.get("runningMfePct"), "Stage5(T*).runningMfePct")
    if decision_mfe < 0:
        raise V1MicroExecutionLabelError("Stage5 runningMfePct negatif olamaz.")
    locked_return = PROTECTED_PEAK_FRACTION * decision_mfe
    entry_price = _finite(trigger["entryPrice"], "entryPrice", positive=True)
    protection_price = entry_price * (1.0 + locked_return / 100.0)
    if not protection_price < decision_price - 1e-12:
        raise V1MicroExecutionLabelError("PHASE5_PROTECTION_ALREADY_MARKETABLE_AT_DECISION")

    schedule, end = _hybrid_schedule(trigger=trigger, micro_rows=micro_rows, universal_rows=universal_rows)
    if end != evaluation_end:
        raise V1MicroExecutionLabelError("PHASE5 evaluation end mismatch.")
    touch = _touch_payload(schedule, protection_price)
    counts = _pre_touch_counts(schedule, touch)
    remaining = _remaining_from_decision(schedule=schedule, t_star=t_star, evaluation_end=evaluation_end, decision_price=decision_price)
    hold_endpoint = _hold_endpoint(schedule=schedule, entry_price=entry_price, decision_price=decision_price, evaluation_end=evaluation_end)
    policy_outcome = _policy_outcome(touch=touch, hold_endpoint=hold_endpoint, entry_price=entry_price)

    quality = {
        "staticTouch": touch["quality"],
        "preTouchCounts": counts["quality"],
        "remainingExcursion": remaining["excursionQuality"],
        "decisionEndpoint": remaining["endpointQuality"],
        "holdToT240Endpoint": hold_endpoint["quality"],
        "staticPolicyOutcome": policy_outcome["quality"],
    }
    reasons = []
    if touch["quality"] != QUALITY_COMPLETE:
        reasons.append(touch["reason"] or "STATIC_TOUCH_PARTIAL")
    if remaining["excursionQuality"] != QUALITY_COMPLETE:
        reasons.append("REMAINING_EXCURSION_SOURCE_INCOMPLETE")
    if remaining["endpointQuality"] != QUALITY_COMPLETE:
        reasons.append("DECISION_ENDPOINT_UNAVAILABLE")
    if hold_endpoint["quality"] != QUALITY_COMPLETE:
        reasons.append("HOLD_T240_ENDPOINT_UNAVAILABLE")

    record = {
        "schemaVersion": LABEL_SCHEMA_VERSION,
        "engineVersion": LABEL_ENGINE_VERSION,
        "labelDefinitionVersion": LABEL_DEFINITION_VERSION,
        "labelRecordId": _record_id(trigger["datasetId"], trigger["lifecycleId"], trigger["canonicalV1DecisionId"]),
        "datasetId": trigger["datasetId"],
        "lifecycleId": trigger["lifecycleId"],
        "symbol": trigger["symbol"],
        "sourceDirection": trigger["sourceDirection"],
        "entryTimeMs": entry,
        "entryPrice": entry_price,
        "canonicalV1DecisionId": trigger["canonicalV1DecisionId"],
        "v1FirstTouchAnalysisTimeMs": t_star,
        "policyLabelFamily": POLICY_LABEL_FAMILY,
        "policySpecHash": POLICY_SPEC_HASH,
        "decisionTimeMs": t_star,
        "effectiveSourceBarOpenTimeMs": t_star,
        "evaluationStartMs": t_star,
        "evaluationEndMs": evaluation_end,
        "decisionAnalysisPrice": decision_price,
        "expectedSourceIntervalCount": len(schedule),
        "observedSourceIntervalCount": sum(1 for obs in schedule if obs["observed"]),
        "staticPeakLock50": {
            "decisionRunningMfePct": decision_mfe,
            "lockedReturnPct": locked_return,
            "protectionPrice": protection_price,
            "touch": touch,
        },
        "preTouchCountQuality": counts["quality"],
        "preTouchObservationCount": counts["preTouchObservationCount"],
        "preTouchMicroObservationCount": counts["preTouchMicroObservationCount"],
        "preTouchCompletePriceObservationCount": counts["preTouchCompletePriceObservationCount"],
        "preTouchCompleteFlowObservationCount": counts["preTouchCompleteFlowObservationCount"],
        "remainingFromV1Decision": remaining,
        "holdToT240EntryReturnPct": hold_endpoint["grossReturnPct"],
        "holdToT240Endpoint": hold_endpoint,
        "staticPolicyOutcome": policy_outcome,
        "qualityByFamily": quality,
        "qualityReasons": list(dict.fromkeys(reasons)),
        "sourceStage5ArtifactSha256": source_stage5_sha,
        "sourceV1TriggerArtifactSha256": source_trigger_sha,
        "sourceMicro1mArtifactSha256": source_micro_sha,
        "sourceUniversal5mArtifactSha256": source_universal_sha,
    }
    validate_v1_micro_execution_label_record(record)
    return record


def build_v1_micro_execution_labels(*, trigger_rows: Sequence[Mapping], stage5_rows: Sequence[Mapping], micro_rows: Sequence[Mapping], universal_rows: Sequence[Mapping], source_stage5_sha: str, source_trigger_sha: str, source_micro_sha: str, source_universal_sha: str) -> list[dict]:
    stage5_by = _group(stage5_rows)
    micro_by = _group(micro_rows)
    universal_by = _group(universal_rows)
    trigger_ids = {str(row["lifecycleId"]) for row in trigger_rows}
    if len(trigger_ids) != len(trigger_rows):
        raise V1MicroExecutionLabelError("PHASE5 duplicate V1 trigger lifecycle.")
    if set(micro_by) != trigger_ids:
        raise V1MicroExecutionLabelError("PHASE5 micro lifecycle universe exact trigger universe ile uyuşmuyor.")
    if not trigger_ids.issubset(stage5_by) or not trigger_ids.issubset(universal_by):
        raise V1MicroExecutionLabelError("PHASE5 Stage5/Universal trigger lifecycle eksik.")
    records = [
        _project_record(
            trigger=trigger,
            stage5_rows=stage5_by[str(trigger["lifecycleId"])],
            micro_rows=micro_by[str(trigger["lifecycleId"])],
            universal_rows=universal_by[str(trigger["lifecycleId"])],
            source_stage5_sha=source_stage5_sha,
            source_trigger_sha=source_trigger_sha,
            source_micro_sha=source_micro_sha,
            source_universal_sha=source_universal_sha,
        )
        for trigger in trigger_rows
    ]
    records.sort(key=lambda row: (row["v1FirstTouchAnalysisTimeMs"], row["lifecycleId"], row["policyLabelFamily"]))
    return records


def validate_v1_micro_execution_label_record(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "labelDefinitionVersion", "labelRecordId",
        "datasetId", "lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice",
        "canonicalV1DecisionId", "v1FirstTouchAnalysisTimeMs", "policyLabelFamily", "policySpecHash",
        "decisionTimeMs", "effectiveSourceBarOpenTimeMs", "evaluationStartMs", "evaluationEndMs", "decisionAnalysisPrice",
        "expectedSourceIntervalCount", "observedSourceIntervalCount", "staticPeakLock50",
        "preTouchCountQuality", "preTouchObservationCount", "preTouchMicroObservationCount",
        "preTouchCompletePriceObservationCount", "preTouchCompleteFlowObservationCount",
        "remainingFromV1Decision", "holdToT240EntryReturnPct", "holdToT240Endpoint", "staticPolicyOutcome",
        "qualityByFamily", "qualityReasons", "sourceStage5ArtifactSha256",
        "sourceV1TriggerArtifactSha256", "sourceMicro1mArtifactSha256", "sourceUniversal5mArtifactSha256",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("Phase5 execution label top-level contract bozuk.")
    if row["schemaVersion"] != LABEL_SCHEMA_VERSION or row["engineVersion"] != LABEL_ENGINE_VERSION or row["labelDefinitionVersion"] != LABEL_DEFINITION_VERSION:
        raise ValueError("Phase5 execution label version contract bozuk.")
    for field in ("datasetId", "lifecycleId", "symbol", "sourceDirection", "canonicalV1DecisionId", "labelRecordId", "policyLabelFamily", "policySpecHash", "sourceStage5ArtifactSha256", "sourceV1TriggerArtifactSha256", "sourceMicro1mArtifactSha256", "sourceUniversal5mArtifactSha256"):
        if not isinstance(row[field], str) or not row[field]:
            raise ValueError(f"Phase5 {field} non-empty olmalıdır.")
    if row["sourceDirection"] != "LONG" or row["policyLabelFamily"] != POLICY_LABEL_FAMILY or row["policySpecHash"] != POLICY_SPEC_HASH:
        raise ValueError("Phase5 frozen policy contract bozuk.")
    if row["labelRecordId"] != _record_id(row["datasetId"], row["lifecycleId"], row["canonicalV1DecisionId"]):
        raise ValueError("Phase5 labelRecordId deterministic identity ile uyuşmuyor.")
    entry = int(row["entryTimeMs"]); t_star = int(row["v1FirstTouchAnalysisTimeMs"])
    if row["decisionTimeMs"] != t_star or row["effectiveSourceBarOpenTimeMs"] != t_star:
        raise ValueError("Phase5 decision/activation clock contract bozuk.")
    if row["evaluationStartMs"] != t_star or row["evaluationEndMs"] != entry + TRACKED_HORIZON_MS:
        raise ValueError("Phase5 evaluation horizon contract bozuk.")
    delta = t_star - entry
    if delta < 0 or delta > TRACKED_HORIZON_MS or delta % FIFTEEN_MINUTES_MS:
        raise ValueError("Phase5 trigger grid contract bozuk.")
    expected_count = 0 if t_star == entry + TRACKED_HORIZON_MS else 15 + max(0, (entry + TRACKED_HORIZON_MS - (t_star + 15 * MINUTE_MS)) // (5 * MINUTE_MS))
    if row["expectedSourceIntervalCount"] != expected_count:
        raise ValueError("Phase5 expectedSourceIntervalCount contract bozuk.")
    if not isinstance(row["observedSourceIntervalCount"], int) or not 0 <= row["observedSourceIntervalCount"] <= expected_count:
        raise ValueError("Phase5 observedSourceIntervalCount contract bozuk.")
    peak = row["staticPeakLock50"]
    if not isinstance(peak, Mapping) or set(peak) != {"decisionRunningMfePct", "lockedReturnPct", "protectionPrice", "touch"}:
        raise ValueError("Phase5 staticPeakLock50 contract bozuk.")
    mfe = _finite(peak["decisionRunningMfePct"], "decisionRunningMfePct")
    locked = _finite(peak["lockedReturnPct"], "lockedReturnPct")
    if not math.isclose(locked, PROTECTED_PEAK_FRACTION * mfe, rel_tol=0.0, abs_tol=1e-12):
        raise ValueError("Phase5 lockedReturn formula bozuk.")
    protection = _finite(peak["protectionPrice"], "protectionPrice", positive=True)
    decision_price = _finite(row["decisionAnalysisPrice"], "decisionAnalysisPrice", positive=True)
    if protection >= decision_price - 1e-12:
        raise ValueError("Phase5 protection decision anında marketable olamaz.")
    touch = peak["touch"]
    touch_keys = {"quality", "touch", "firstTouchObservedAtMs", "firstTouchResolution", "touchBarOpenTimeMs", "touchBarCloseBoundaryMs", "touchMode", "executionPrice", "reason"}
    if not isinstance(touch, Mapping) or set(touch) != touch_keys or touch["quality"] not in QUALITY_VALUES:
        raise ValueError("Phase5 static touch contract bozuk.")
    for key in ("preTouchObservationCount", "preTouchMicroObservationCount", "preTouchCompletePriceObservationCount", "preTouchCompleteFlowObservationCount"):
        value = row[key]
        if row["preTouchCountQuality"] == QUALITY_PARTIAL:
            if value is not None:
                raise ValueError("Phase5 unresolved preTouch counts null olmalıdır.")
        elif not isinstance(value, int) or value < 0:
            raise ValueError("Phase5 exact preTouch count non-negative int olmalıdır.")
    if row["preTouchCountQuality"] not in QUALITY_VALUES:
        raise ValueError("Phase5 preTouchCountQuality bozuk.")
    remaining = row["remainingFromV1Decision"]
    remaining_keys = {"anchorTimeMs", "referencePrice", "evaluationEndMs", "expectedSourceIntervalCount", "observedSourceIntervalCount", "excursionQuality", "endpointQuality", "longMfePct", "longMaePct", "closeReturnPct"}
    if not isinstance(remaining, Mapping) or set(remaining) != remaining_keys:
        raise ValueError("Phase5 remainingFromV1Decision contract bozuk.")
    hold_endpoint = row["holdToT240Endpoint"]
    if not isinstance(hold_endpoint, Mapping) or set(hold_endpoint) != {"quality", "observedAtMs", "price", "grossReturnPct"} or hold_endpoint["quality"] not in QUALITY_VALUES:
        raise ValueError("Phase5 holdToT240Endpoint contract bozuk.")
    hold_scalar = row["holdToT240EntryReturnPct"]
    hold_gross = hold_endpoint["grossReturnPct"]
    if hold_endpoint["quality"] == QUALITY_COMPLETE:
        if isinstance(hold_scalar, bool) or not isinstance(hold_scalar, (int, float)) or not math.isfinite(float(hold_scalar)):
            raise ValueError("Phase5 holdToT240EntryReturnPct complete endpointte finite numeric olmalıdır.")
        if isinstance(hold_gross, bool) or not isinstance(hold_gross, (int, float)) or not math.isfinite(float(hold_gross)):
            raise ValueError("Phase5 holdToT240Endpoint.grossReturnPct complete endpointte finite numeric olmalıdır.")
        if not math.isclose(float(hold_scalar), float(hold_gross), rel_tol=0.0, abs_tol=1e-12):
            raise ValueError("Phase5 holdToT240EntryReturnPct endpoint gross return ile uyuşmuyor.")
    elif hold_scalar is not None:
        raise ValueError("Phase5 holdToT240EntryReturnPct incomplete endpointte null olmalıdır.")
    outcome = row["staticPolicyOutcome"]
    if not isinstance(outcome, Mapping) or set(outcome) != {"quality", "exitReason", "exitObservedAtMs", "executionPrice", "grossReturnPct", "touchMode"} or outcome["quality"] not in QUALITY_VALUES:
        raise ValueError("Phase5 staticPolicyOutcome contract bozuk.")
    quality = row["qualityByFamily"]
    expected_quality_keys = {"staticTouch", "preTouchCounts", "remainingExcursion", "decisionEndpoint", "holdToT240Endpoint", "staticPolicyOutcome"}
    if not isinstance(quality, Mapping) or set(quality) != expected_quality_keys or any(value not in QUALITY_VALUES for value in quality.values()):
        raise ValueError("Phase5 qualityByFamily contract bozuk.")
    if not isinstance(row["qualityReasons"], list):
        raise ValueError("Phase5 qualityReasons list olmalıdır.")
    # A5 exact zero-window freeze.
    if t_star == entry + TRACKED_HORIZON_MS:
        if expected_count != 0 or touch != {
            "quality": QUALITY_COMPLETE, "touch": False,
            "firstTouchObservedAtMs": None, "firstTouchResolution": None,
            "touchBarOpenTimeMs": None, "touchBarCloseBoundaryMs": None,
            "touchMode": TOUCH_NO_TOUCH, "executionPrice": None,
            "reason": NO_TOUCH_WITHIN_HORIZON,
        }:
            raise ValueError("Phase5 T240 zero-window touch contract bozuk.")
        if any(row[key] != 0 for key in ("preTouchObservationCount", "preTouchMicroObservationCount", "preTouchCompletePriceObservationCount", "preTouchCompleteFlowObservationCount")):
            raise ValueError("Phase5 T240 zero-window counts sıfır olmalıdır.")
        if any(abs(float(remaining[key])) > 1e-12 for key in ("longMfePct", "longMaePct", "closeReturnPct")):
            raise ValueError("Phase5 T240 zero-window remaining metrics sıfır olmalıdır.")
        if outcome["exitReason"] != EXIT_HOLD_T240 or outcome["quality"] != QUALITY_COMPLETE:
            raise ValueError("Phase5 T240 static policy HOLD_TO_T240 olmalıdır.")
    json.dumps(dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _summary(*, root: Path, records: Sequence[Mapping], trigger_summary: Mapping, source_stage5_sha: str, source_trigger_sha: str, source_micro_sha: str, source_universal_sha: str) -> dict[str, object]:
    if len(records) != int(trigger_summary["v1ExactTriggeredLifecycleCount"]):
        raise V1MicroExecutionLabelError("Phase5 record count exact-trigger count ile uyuşmuyor.")
    complete_touch = sum(1 for row in records if row["qualityByFamily"]["staticTouch"] == QUALITY_COMPLETE)
    touch_count = sum(1 for row in records if row["staticPeakLock50"]["touch"]["touch"] is True)
    no_touch_count = sum(1 for row in records if row["staticPeakLock50"]["touch"]["touch"] is False)
    unresolved_touch = len(records) - complete_touch
    return {
        "schemaVersion": LABEL_SCHEMA_VERSION,
        "engineVersion": LABEL_ENGINE_VERSION,
        "labelDefinitionVersion": LABEL_DEFINITION_VERSION,
        "policyLabelFamily": POLICY_LABEL_FAMILY,
        "policySpecHash": POLICY_SPEC_HASH,
        "datasetId": trigger_summary["datasetId"],
        "exactTriggeredLifecycleCount": trigger_summary["v1ExactTriggeredLifecycleCount"],
        "labelRecordCount": len(records),
        "touchCount": touch_count,
        "noTouchWithinHorizonCount": no_touch_count,
        "unresolvedTouchCount": unresolved_touch,
        "apiRequestCount": 0,
        "sourceStage5ArtifactSha256": source_stage5_sha,
        "sourceV1TriggerArtifactSha256": source_trigger_sha,
        "sourceMicro1mArtifactSha256": source_micro_sha,
        "sourceUniversal5mArtifactSha256": source_universal_sha,
        "executionLabelArtifactSha256": logical_artifact_sha256(root / LABEL_PATH_RELATIVE),
        "deferredPolicyFamilies": dict(DEFERRED_POLICY_FAMILIES),
        "specUnresolvedLabelFamilies": dict(SPEC_UNRESOLVED_LABEL_FAMILIES),
        "sourceScheduleContract": "Phase4 1m [T*,T*+15); then Universal5m [T*+15,T0+240); no overlap/backfill/resampling",
        "costContract": "GROSS_PRICE_PATH_ONLY; no commission/slippage/funding",
        "futureLabelSeparation": "Y_ONLY; Phase4 causal X and Stage7 execution state are immutable inputs/non-inputs respectively",
    }


def run_v1_micro_execution_label_artifacts(run_dir: str | Path) -> dict[str, object]:
    root = Path(run_dir)
    triggers, trigger_summary = load_and_validate_v1_trigger_outputs(root)
    micro_rows, _ = load_and_validate_v1_micro_1m_outputs(root)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
    trigger_sha = logical_artifact_sha256(root / V1_TRIGGER_FILENAME)
    micro_sha = logical_artifact_sha256(root / V1_MICRO_PATH_RELATIVE)
    universal_sha = logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE)
    records = build_v1_micro_execution_labels(
        trigger_rows=triggers, stage5_rows=stage5_rows, micro_rows=micro_rows, universal_rows=universal_rows,
        source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha, source_micro_sha=micro_sha,
        source_universal_sha=universal_sha,
    )
    store = V1MicroExecutionLabelStore(root / LABEL_PATH_RELATIVE)
    store.append_many(records); store.ensure_exists()
    durable = store.payloads_in_file_order()
    if durable != records:
        raise V1MicroExecutionLabelError("Phase5 durable records generated records ile exact uyuşmuyor.")
    summary = _summary(root=root, records=durable, trigger_summary=trigger_summary,
                       source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha,
                       source_micro_sha=micro_sha, source_universal_sha=universal_sha)
    write_json_atomic(root / LABEL_SUMMARY_RELATIVE, summary)
    load_and_validate_v1_micro_execution_label_outputs(root)
    return summary


def load_and_validate_v1_micro_execution_label_outputs(run_dir: str | Path) -> tuple[list[dict], dict]:
    root = Path(run_dir)
    if not artifact_exists(root / LABEL_PATH_RELATIVE):
        raise V1MicroExecutionLabelError("Phase5 execution label artifact bulunamadı.")
    triggers, trigger_summary = load_and_validate_v1_trigger_outputs(root)
    micro_rows, _ = load_and_validate_v1_micro_1m_outputs(root)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
    trigger_sha = logical_artifact_sha256(root / V1_TRIGGER_FILENAME)
    micro_sha = logical_artifact_sha256(root / V1_MICRO_PATH_RELATIVE)
    universal_sha = logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE)
    expected = build_v1_micro_execution_labels(
        trigger_rows=triggers, stage5_rows=stage5_rows, micro_rows=micro_rows, universal_rows=universal_rows,
        source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha, source_micro_sha=micro_sha,
        source_universal_sha=universal_sha,
    )
    rows = V1MicroExecutionLabelStore(root / LABEL_PATH_RELATIVE).payloads_in_file_order()
    if rows != expected:
        raise V1MicroExecutionLabelError("Persisted Phase5 Y authoritative source re-projection ile uyuşmuyor.")
    try:
        summary = json.loads((root / LABEL_SUMMARY_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise V1MicroExecutionLabelError(f"Phase5 summary okunamadı: {error}") from error
    expected_summary = _summary(root=root, records=rows, trigger_summary=trigger_summary,
                                source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha,
                                source_micro_sha=micro_sha, source_universal_sha=universal_sha)
    if summary != expected_summary:
        raise V1MicroExecutionLabelError("Phase5 summary authoritative projection ile uyuşmuyor.")
    return rows, summary
