"""Stage-6 offline future research label generation.

This module intentionally consumes future Stage-4/Stage-5 rows.  Its output is
research ground truth only and must never be imported by Stage 0-5 runtime code.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path

from artifact_catalog import open_artifact_text
from typing import Mapping, Sequence

from .collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME, validate_post_entry_feature_record
from .derived import (
    PostEntryDerivedIntegrityError,
    load_and_validate_stage4_inputs,
    load_and_validate_stage5_outputs,
    validate_lifecycle_derived_sequence,
    validate_post_entry_derived_record,
)
from .derived_artifacts import DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME
from .durability import fsync_parent_directory
from .future_label_artifacts import (
    FUTURE_LABEL_PATH_FILENAME,
    FUTURE_LABEL_SUMMARY_FILENAME,
    CANONICAL_LIFECYCLE_OUTCOMES_FILENAME,
    CANONICAL_LIFECYCLE_OUTCOMES_SUMMARY_FILENAME,
    CanonicalLifecycleOutcomeArtifactStore,
    PostEntryFutureLabelArtifactStore,
    sha256_file,
    write_json_atomic,
)
from .future_label_config import (
    DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
    POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
    POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
    PostEntryFutureLabelConfig,
    post_entry_future_label_config_hash,
    validate_future_label_source_schedule,
    CANONICAL_OUTCOME_SCHEMA_VERSION,
    CANONICAL_OUTCOME_ENGINE_VERSION,
    CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION,
    CANONICAL_OUTCOME_HORIZONS_MINUTES,
    CANONICAL_OUTCOME_MFE_THRESHOLDS_PCT,
    CANONICAL_OUTCOME_MAE_THRESHOLDS_PCT,
    CANONICAL_OUTCOME_BARRIER_FAMILIES,
)
from .label_math import (
    QUALITY_COMPLETE as OUTCOME_QUALITY_COMPLETE,
    QUALITY_PARTIAL as OUTCOME_QUALITY_PARTIAL,
    QUALITY_UNAVAILABLE as OUTCOME_QUALITY_UNAVAILABLE,
    barrier_first_touch_on_schedule, close_returns, endpoint_return_on_schedule,
    excursion_on_schedule, first_threshold_hit, first_threshold_touch_on_schedule,
    future_excursion,
)


from .state_store import PostEntryTrackerStateStore
from .tracker import PostEntryTrackerRepository
from .universal_5m import (
    UNIVERSAL_5M_PATH_RELATIVE, UNIVERSAL_5M_SUMMARY_RELATIVE,
    load_and_validate_universal_5m_outputs, validate_universal_5m_row,
)

MINUTE_MS = 60_000
_EPS = 1e-9
_QUALITY = {"COMPLETE", "PARTIAL", "UNAVAILABLE"}

_FIXED_KEYS = {
    "available", "quality", "missingReason", "expectedFutureBarCount", "observedFutureBarCount",
    "longMfePct", "longMaePct", "shortMfePct", "shortMaePct",
    "longCloseReturnPct", "shortCloseReturnPct",
}
_REMAINING_KEYS = {
    "quality", "missingReason", "remainingTrackedMinutes", "expectedFutureBarCount", "observedFutureBarCount",
    "remainingLongMfePct", "remainingLongMaePct", "remainingShortMfePct", "remainingShortMaePct",
    "remainingLongCloseReturnPct", "remainingShortCloseReturnPct",
}
_HIT_ITEM_KEYS = {"hit", "firstHitObservedAtMs", "minutesToFirstHitObservation"}
_PEAK_KEYS = {
    "quality", "missingReason", "finalRunningMfePct", "futureAdditionalRunningMfePctPoints",
    "finalPeakObservedAtMs", "finalPeakAlreadyObserved", "minutesUntilFinalPeakObservation",
    "willSetNewRunningPeak",
}
_TROUGH_KEYS = {
    "quality", "missingReason", "finalRunningMaePct", "futureAdditionalRunningMaePctPoints",
    "finalTroughObservedAtMs", "finalTroughAlreadyObserved", "minutesUntilFinalTroughObservation",
    "willSetNewRunningTrough",
}
_GIVEBACK_KEYS = {
    "quality", "missingReason", "maxGivebackThroughTrackEndPctPoints",
    "maxGivebackRatioThroughTrackEnd", "finalGivebackPctPoints", "additionalGivebackRiskPctPoints",
}
_TOP_KEYS = {
    "schemaVersion", "engineVersion", "configHash",
    "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection",
    "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry", "referencePrice",
    "trackedEndTimeMs", "remainingTrackedMinutes", "futureScheduledBarCount", "futureObservedBarCount",
    "fixedHorizons", "remainingTrackedPath", "longThresholdHits", "shortThresholdHits",
    "peakLabels", "troughLabels", "givebackLabels", "labelQuality", "missingLabels",
}


class PostEntryFutureLabelIntegrityError(RuntimeError):
    pass


def _canonical_json(payload: Mapping) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _finite(value, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır; bool kabul edilmez.")
    numeric = float(value)
    if not math.isfinite(numeric) or (positive and numeric <= 0.0):
        raise ValueError(f"{name} finite{' ve > 0' if positive else ''} olmalıdır.")
    return numeric


def _non_negative_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError(f"{name} non-negative int olmalıdır.")
    return value


def _optional_nonempty_str(value, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{name} non-empty str/None olmalıdır.")
    return value


def _load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        with open_artifact_text(path) as handle:
            for line_number, raw in enumerate(handle, 1):
                if not raw.strip():
                    raise PostEntryFutureLabelIntegrityError(f"{path.name}:{line_number} boş satır.")
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError as error:
                    raise PostEntryFutureLabelIntegrityError(f"{path.name}:{line_number} bozuk JSON: {error}") from error
                if not isinstance(row, dict):
                    raise PostEntryFutureLabelIntegrityError(f"{path.name}:{line_number} dict olmalıdır.")
                rows.append(row)
    except OSError as error:
        raise PostEntryFutureLabelIntegrityError(f"{path} okunamadı: {error}") from error
    return rows


def _threshold_key(value: float) -> str:
    numeric = float(value)
    if numeric.is_integer():
        return f"{int(numeric)}pct"
    return f"{str(numeric).replace('.', '_')}pct"


def _horizon_key(minutes: int) -> str:
    return f"{minutes}m"


def _expected_times(start_ms: int, end_ms: int, interval_minutes: int) -> tuple[int, ...]:
    if end_ms <= start_ms:
        return ()
    step = interval_minutes * MINUTE_MS
    return tuple(range(start_ms + step, end_ms + 1, step))


def _usable_price_bar(row: Mapping) -> bool:
    bar = row.get("latestClosed15mBar")
    if not isinstance(bar, Mapping):
        return False
    try:
        _finite(bar.get("high"), "future.high", positive=True)
        _finite(bar.get("low"), "future.low", positive=True)
    except (TypeError, ValueError):
        return False
    return True


def _future_row_view(row: Mapping) -> dict[str, object]:
    return {
        "analysisTimeMs": row["analysisTimeMs"],
        "latestClosed15mBar": row["latestClosed15mBar"],
    }


def _price_path_payload(
    *, current: Mapping, by_time: Mapping[int, Mapping], end_time_ms: int,
    config: PostEntryFutureLabelConfig, fixed_horizon_minutes: int | None = None,
) -> dict[str, object]:
    analysis = current["analysisTimeMs"]
    reference = _finite(current["features"]["analysisPrice"], "referencePrice", positive=True)
    if fixed_horizon_minutes is None:
        target_end = end_time_ms
        prefix = "remaining"
    else:
        target_end = analysis + fixed_horizon_minutes * MINUTE_MS
        prefix = "fixed"
    expected = _expected_times(analysis, target_end, config.interval_minutes)
    observed_rows = [by_time[t] for t in expected if t in by_time]
    observed_count = len(observed_rows)

    if fixed_horizon_minutes is not None and target_end > end_time_ms:
        return {
            "available": False,
            "quality": "UNAVAILABLE",
            "missingReason": "INSUFFICIENT_TRACKED_FUTURE_HORIZON",
            "expectedFutureBarCount": len(expected),
            "observedFutureBarCount": observed_count,
            "longMfePct": None, "longMaePct": None,
            "shortMfePct": None, "shortMaePct": None,
            "longCloseReturnPct": None, "shortCloseReturnPct": None,
        }

    missing = [t for t in expected if t not in by_time]
    if missing:
        return {
            "available": False,
            "quality": "PARTIAL",
            "missingReason": "MISSING_FUTURE_SCHEDULED_SNAPSHOT",
            "expectedFutureBarCount": len(expected),
            "observedFutureBarCount": observed_count,
            "longMfePct": None, "longMaePct": None,
            "shortMfePct": None, "shortMaePct": None,
            "longCloseReturnPct": None, "shortCloseReturnPct": None,
        }
    if any(not _usable_price_bar(row) for row in observed_rows):
        return {
            "available": False,
            "quality": "PARTIAL",
            "missingReason": "MISSING_FUTURE_PRICE_EXTREMA",
            "expectedFutureBarCount": len(expected),
            "observedFutureBarCount": observed_count,
            "longMfePct": None, "longMaePct": None,
            "shortMfePct": None, "shortMaePct": None,
            "longCloseReturnPct": None, "shortCloseReturnPct": None,
        }

    if not expected:
        excursion = {"longMfePct": 0.0, "longMaePct": 0.0, "shortMfePct": 0.0, "shortMaePct": 0.0}
        closes = {"longCloseReturnPct": 0.0, "shortCloseReturnPct": 0.0}
    else:
        bars = [row["latestClosed15mBar"] for row in observed_rows]
        excursion = future_excursion(reference, bars)
        closes = close_returns(reference, by_time[target_end]["features"]["analysisPrice"])
    return {
        "available": True,
        "quality": "COMPLETE",
        "missingReason": None,
        "expectedFutureBarCount": len(expected),
        "observedFutureBarCount": observed_count,
        **excursion,
        **closes,
    }


def _remaining_payload(current: Mapping, by_time: Mapping[int, Mapping], end_time_ms: int, config: PostEntryFutureLabelConfig) -> dict[str, object]:
    base = _price_path_payload(current=current, by_time=by_time, end_time_ms=end_time_ms, config=config)
    remaining = (end_time_ms - current["analysisTimeMs"]) // MINUTE_MS
    return {
        "quality": base["quality"],
        "missingReason": base["missingReason"],
        "remainingTrackedMinutes": remaining,
        "expectedFutureBarCount": base["expectedFutureBarCount"],
        "observedFutureBarCount": base["observedFutureBarCount"],
        "remainingLongMfePct": base["longMfePct"],
        "remainingLongMaePct": base["longMaePct"],
        "remainingShortMfePct": base["shortMfePct"],
        "remainingShortMaePct": base["shortMaePct"],
        "remainingLongCloseReturnPct": base["longCloseReturnPct"],
        "remainingShortCloseReturnPct": base["shortCloseReturnPct"],
    }


def _threshold_payload(
    *, side: str, current: Mapping, by_time: Mapping[int, Mapping], end_time_ms: int,
    remaining_quality: str, config: PostEntryFutureLabelConfig,
) -> dict[str, object]:
    keys = [_threshold_key(x) for x in config.thresholds_pct]
    if remaining_quality != "COMPLETE":
        result: dict[str, object] = {"quality": "PARTIAL", "missingReason": "INCOMPLETE_REMAINING_FUTURE_PATH"}
        for key in keys:
            result[key] = {"hit": None, "firstHitObservedAtMs": None, "minutesToFirstHitObservation": None}
        return result
    times = _expected_times(current["analysisTimeMs"], end_time_ms, config.interval_minutes)
    future_rows = [_future_row_view(by_time[t]) for t in times]
    result = {"quality": "COMPLETE", "missingReason": None}
    for threshold, key in zip(config.thresholds_pct, keys):
        result[key] = first_threshold_hit(
            reference_price=current["features"]["analysisPrice"], future_rows=future_rows,
            threshold_pct=threshold, side=side, current_analysis_time_ms=current["analysisTimeMs"],
        )
    return result


def _partial_extrema(kind: str, reason: str) -> dict[str, object]:
    if kind == "peak":
        return {
            "quality": "PARTIAL", "missingReason": reason,
            "finalRunningMfePct": None, "futureAdditionalRunningMfePctPoints": None,
            "finalPeakObservedAtMs": None, "finalPeakAlreadyObserved": None,
            "minutesUntilFinalPeakObservation": None, "willSetNewRunningPeak": None,
        }
    return {
        "quality": "PARTIAL", "missingReason": reason,
        "finalRunningMaePct": None, "futureAdditionalRunningMaePctPoints": None,
        "finalTroughObservedAtMs": None, "finalTroughAlreadyObserved": None,
        "minutesUntilFinalTroughObservation": None, "willSetNewRunningTrough": None,
    }


def _extrema_labels(current: Mapping, final: Mapping | None) -> tuple[dict[str, object], dict[str, object]]:
    if final is None:
        return _partial_extrema("peak", "MISSING_FINAL_DERIVED_SNAPSHOT"), _partial_extrema("trough", "MISSING_FINAL_DERIVED_SNAPSHOT")
    cstate = current["runningState"]; fstate = final["runningState"]
    if not cstate["runningStateHistoryComplete"] or not fstate["runningStateHistoryComplete"]:
        return _partial_extrema("peak", "RUNNING_STATE_HISTORY_INCOMPLETE"), _partial_extrema("trough", "RUNNING_STATE_HISTORY_INCOMPLETE")

    final_mfe = _finite(fstate["runningMfePct"], "finalRunningMfePct")
    current_mfe = _finite(cstate["runningMfePct"], "currentRunningMfePct")
    add_mfe = final_mfe - current_mfe
    if add_mfe < -_EPS:
        raise PostEntryFutureLabelIntegrityError("final MFE current MFE'den küçük olamaz.")
    add_mfe = max(0.0, add_mfe)
    peak_time = _non_negative_int(fstate["runningPeakObservedAtMs"], "finalPeakObservedAtMs")
    peak_already = peak_time <= current["analysisTimeMs"]
    peak_minutes = None if peak_already else (peak_time - current["analysisTimeMs"]) // MINUTE_MS

    final_mae = _finite(fstate["runningMaePct"], "finalRunningMaePct")
    current_mae = _finite(cstate["runningMaePct"], "currentRunningMaePct")
    add_mae = final_mae - current_mae
    if add_mae > _EPS:
        raise PostEntryFutureLabelIntegrityError("final MAE current MAE'den yukarı olamaz.")
    add_mae = min(0.0, add_mae)
    trough_time = _non_negative_int(fstate["runningTroughObservedAtMs"], "finalTroughObservedAtMs")
    trough_already = trough_time <= current["analysisTimeMs"]
    trough_minutes = None if trough_already else (trough_time - current["analysisTimeMs"]) // MINUTE_MS
    return (
        {
            "quality": "COMPLETE", "missingReason": None,
            "finalRunningMfePct": final_mfe,
            "futureAdditionalRunningMfePctPoints": add_mfe,
            "finalPeakObservedAtMs": peak_time,
            "finalPeakAlreadyObserved": peak_already,
            "minutesUntilFinalPeakObservation": peak_minutes,
            "willSetNewRunningPeak": add_mfe > _EPS,
        },
        {
            "quality": "COMPLETE", "missingReason": None,
            "finalRunningMaePct": final_mae,
            "futureAdditionalRunningMaePctPoints": add_mae,
            "finalTroughObservedAtMs": trough_time,
            "finalTroughAlreadyObserved": trough_already,
            "minutesUntilFinalTroughObservation": trough_minutes,
            "willSetNewRunningTrough": add_mae < -_EPS,
        },
    )


def _giveback_labels(
    current: Mapping, derived_by_time: Mapping[int, Mapping], end_time_ms: int,
    config: PostEntryFutureLabelConfig,
) -> dict[str, object]:
    times = (current["analysisTimeMs"],) + _expected_times(current["analysisTimeMs"], end_time_ms, config.interval_minutes)
    if any(t not in derived_by_time for t in times):
        return {
            "quality": "PARTIAL", "missingReason": "MISSING_FUTURE_DERIVED_SNAPSHOT",
            "maxGivebackThroughTrackEndPctPoints": None, "maxGivebackRatioThroughTrackEnd": None,
            "finalGivebackPctPoints": None, "additionalGivebackRiskPctPoints": None,
        }
    rows = [derived_by_time[t] for t in times]
    if any(not row["runningState"]["runningStateHistoryComplete"] for row in rows):
        return {
            "quality": "PARTIAL", "missingReason": "RUNNING_STATE_HISTORY_INCOMPLETE",
            "maxGivebackThroughTrackEndPctPoints": None, "maxGivebackRatioThroughTrackEnd": None,
            "finalGivebackPctPoints": None, "additionalGivebackRiskPctPoints": None,
        }
    givebacks = [_finite(row["runningState"]["givebackFromPeakPctPoints"], "giveback") for row in rows]
    ratios = [row["runningState"]["givebackRatio"] for row in rows]
    finite_ratios = [_finite(x, "givebackRatio") for x in ratios if x is not None]
    maximum = max(givebacks)
    current_giveback = givebacks[0]
    additional = maximum - current_giveback
    if additional < -_EPS:
        raise PostEntryFutureLabelIntegrityError("additional giveback risk negatif olamaz.")
    return {
        "quality": "COMPLETE", "missingReason": None,
        "maxGivebackThroughTrackEndPctPoints": maximum,
        "maxGivebackRatioThroughTrackEnd": max(finite_ratios) if finite_ratios else None,
        "finalGivebackPctPoints": givebacks[-1],
        "additionalGivebackRiskPctPoints": max(0.0, additional),
    }


def _identity_match(feature: Mapping, derived: Mapping) -> None:
    for key in ("pathSnapshotId", "lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry"):
        if feature[key] != derived[key]:
            raise PostEntryFutureLabelIntegrityError(f"Stage4/Stage5 identity mismatch: {key}")
    reference = _finite(feature["features"]["analysisPrice"], "Stage4 analysisPrice", positive=True)
    derived_price = _finite(derived["analysisPrice"], "Stage5 analysisPrice", positive=True)
    if not math.isclose(reference, derived_price, rel_tol=0.0, abs_tol=1e-12):
        raise PostEntryFutureLabelIntegrityError("Stage4 referencePrice Stage5 analysisPrice ile uyuşmuyor.")


def _label_quality(record: Mapping, config: PostEntryFutureLabelConfig) -> dict[str, str]:
    quality: dict[str, str] = {}
    for horizon in config.horizons_minutes:
        quality[f"fixed{horizon}m"] = record["fixedHorizons"][_horizon_key(horizon)]["quality"]
    quality.update({
        "remainingTrackedPath": record["remainingTrackedPath"]["quality"],
        "longThresholdHits": record["longThresholdHits"]["quality"],
        "shortThresholdHits": record["shortThresholdHits"]["quality"],
        "peakLabels": record["peakLabels"]["quality"],
        "troughLabels": record["troughLabels"]["quality"],
        "givebackLabels": record["givebackLabels"]["quality"],
    })
    return quality


def _build_one_label(
    *, current_feature: Mapping, current_derived: Mapping,
    feature_by_time: Mapping[int, Mapping], derived_by_time: Mapping[int, Mapping],
    end_time_ms: int, config: PostEntryFutureLabelConfig,
) -> dict[str, object]:
    analysis = current_feature["analysisTimeMs"]
    reference = _finite(current_feature["features"]["analysisPrice"], "referencePrice", positive=True)
    fixed: dict[str, object] = {}
    for horizon in config.horizons_minutes:
        fixed[_horizon_key(horizon)] = _price_path_payload(
            current=current_feature, by_time=feature_by_time, end_time_ms=end_time_ms,
            config=config, fixed_horizon_minutes=horizon,
        )
    remaining = _remaining_payload(current_feature, feature_by_time, end_time_ms, config)
    long_hits = _threshold_payload(
        side="LONG", current=current_feature, by_time=feature_by_time, end_time_ms=end_time_ms,
        remaining_quality=remaining["quality"], config=config,
    )
    short_hits = _threshold_payload(
        side="SHORT", current=current_feature, by_time=feature_by_time, end_time_ms=end_time_ms,
        remaining_quality=remaining["quality"], config=config,
    )
    final_derived = derived_by_time.get(end_time_ms)
    peak, trough = _extrema_labels(current_derived, final_derived)
    giveback = _giveback_labels(current_derived, derived_by_time, end_time_ms, config)
    future_times = _expected_times(analysis, end_time_ms, config.interval_minutes)
    record: dict[str, object] = {
        "schemaVersion": POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
        "configHash": post_entry_future_label_config_hash(config),
        "pathSnapshotId": current_feature["pathSnapshotId"],
        "lifecycleId": current_feature["lifecycleId"],
        "symbol": current_feature["symbol"],
        "sourceDirection": current_feature["sourceDirection"],
        "entryTimeMs": current_feature["entryTimeMs"],
        "entryPrice": current_feature["entryPrice"],
        "analysisTimeMs": analysis,
        "minutesSinceEntry": current_feature["minutesSinceEntry"],
        "referencePrice": reference,
        "trackedEndTimeMs": end_time_ms,
        "remainingTrackedMinutes": (end_time_ms - analysis) // MINUTE_MS,
        "futureScheduledBarCount": len(future_times),
        "futureObservedBarCount": sum(1 for t in future_times if t in feature_by_time),
        "fixedHorizons": fixed,
        "remainingTrackedPath": remaining,
        "longThresholdHits": long_hits,
        "shortThresholdHits": short_hits,
        "peakLabels": peak,
        "troughLabels": trough,
        "givebackLabels": giveback,
        "labelQuality": {},
        "missingLabels": [],
    }
    record["labelQuality"] = _label_quality(record, config)
    record["missingLabels"] = sorted(key for key, value in record["labelQuality"].items() if value != "COMPLETE")
    return record


def build_post_entry_future_label_rows(
    feature_rows: Sequence[Mapping], derived_rows: Sequence[Mapping],
    *, config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
    _sources_validated: bool = False,
) -> list[dict[str, object]]:
    validate_future_label_source_schedule(config)
    if not isinstance(config, PostEntryFutureLabelConfig):
        raise TypeError("config PostEntryFutureLabelConfig olmalıdır.")
    if not _sources_validated:
        for row in feature_rows:
            validate_post_entry_feature_record(row)
        for row in derived_rows:
            validate_post_entry_derived_record(row)
    feature_ids = [row["pathSnapshotId"] for row in feature_rows]
    derived_ids = [row["pathSnapshotId"] for row in derived_rows]
    if len(set(feature_ids)) != len(feature_ids) or len(set(derived_ids)) != len(derived_ids):
        raise PostEntryFutureLabelIntegrityError("Source duplicate pathSnapshotId içeriyor.")
    if feature_ids != derived_ids:
        raise PostEntryFutureLabelIntegrityError("Stage4/Stage5 pathSnapshotId order/set exact uyuşmuyor.")
    derived_by_id = {row["pathSnapshotId"]: row for row in derived_rows}
    groups: dict[str, list[Mapping]] = {}
    derived_groups: dict[str, list[Mapping]] = {}
    for feature in feature_rows:
        derived = derived_by_id[feature["pathSnapshotId"]]
        _identity_match(feature, derived)
        groups.setdefault(feature["lifecycleId"], []).append(feature)
        derived_groups.setdefault(feature["lifecycleId"], []).append(derived)
    for lifecycle_id, rows in derived_groups.items():
        validate_lifecycle_derived_sequence(
            rows, _records_validated=_sources_validated
        )
        if lifecycle_id not in groups:
            raise PostEntryFutureLabelIntegrityError("Derived lifecycle Stage4 source'da yok.")

    labels_by_id: dict[str, dict[str, object]] = {}
    for lifecycle_id, lifecycle_rows in groups.items():
        lifecycle_rows = sorted(lifecycle_rows, key=lambda row: row["analysisTimeMs"])
        drows = sorted(derived_groups[lifecycle_id], key=lambda row: row["analysisTimeMs"])
        if not lifecycle_rows:
            continue
        first = lifecycle_rows[0]
        end_time = first["entryTimeMs"] + config.tracked_horizon_minutes * MINUTE_MS
        feature_by_time = {row["analysisTimeMs"]: row for row in lifecycle_rows}
        derived_by_time = {row["analysisTimeMs"]: row for row in drows}
        for current in lifecycle_rows:
            derived = derived_by_id[current["pathSnapshotId"]]
            labels_by_id[current["pathSnapshotId"]] = _build_one_label(
                current_feature=current, current_derived=derived,
                feature_by_time=feature_by_time, derived_by_time=derived_by_time,
                end_time_ms=end_time, config=config,
            )
        validate_lifecycle_future_label_sequence(
            [labels_by_id[row["pathSnapshotId"]] for row in lifecycle_rows], config=config,
        )
    return [labels_by_id[path_id] for path_id in feature_ids]


def _validate_fixed(value: Mapping, *, analysis_time_ms: int, end_time_ms: int, horizon: int, config: PostEntryFutureLabelConfig) -> None:
    if not isinstance(value, Mapping) or set(value) != _FIXED_KEYS:
        raise ValueError("fixed horizon contract bozuk.")
    if type(value["available"]) is not bool or value["quality"] not in _QUALITY:
        raise ValueError("fixed horizon availability/quality bozuk.")
    reason = _optional_nonempty_str(value["missingReason"], "fixed.missingReason")
    expected_count = _non_negative_int(value["expectedFutureBarCount"], "expectedFutureBarCount")
    observed_count = _non_negative_int(value["observedFutureBarCount"], "observedFutureBarCount")
    expected_bars = horizon // config.interval_minutes
    if expected_count != expected_bars or observed_count > expected_count:
        raise ValueError("fixed horizon bar count contract bozuk.")
    beyond = analysis_time_ms + horizon * MINUTE_MS > end_time_ms
    numeric_keys = ("longMfePct", "longMaePct", "shortMfePct", "shortMaePct", "longCloseReturnPct", "shortCloseReturnPct")
    if beyond:
        if value["available"] or value["quality"] != "UNAVAILABLE" or reason != "INSUFFICIENT_TRACKED_FUTURE_HORIZON":
            raise ValueError("Beyond-track fixed horizon UNAVAILABLE olmalıdır.")
        if any(value[k] is not None for k in numeric_keys):
            raise ValueError("UNAVAILABLE fixed horizon numeric outcome taşıyamaz.")
        return
    if value["quality"] == "COMPLETE":
        if not value["available"] or reason is not None or observed_count != expected_count:
            raise ValueError("COMPLETE fixed horizon coverage contract bozuk.")
        lmfe = _finite(value["longMfePct"], "longMfePct")
        lmae = _finite(value["longMaePct"], "longMaePct")
        smfe = _finite(value["shortMfePct"], "shortMfePct")
        smae = _finite(value["shortMaePct"], "shortMaePct")
        lclose = _finite(value["longCloseReturnPct"], "longCloseReturnPct")
        sclose = _finite(value["shortCloseReturnPct"], "shortCloseReturnPct")
        if lmfe < -_EPS or lmae > _EPS or smfe < -_EPS or smae > _EPS:
            raise ValueError("Fixed horizon directional sign contract bozuk.")
        if not math.isclose(smfe, -lmae, abs_tol=1e-9, rel_tol=0.0) or not math.isclose(smae, -lmfe, abs_tol=1e-9, rel_tol=0.0) or not math.isclose(sclose, -lclose, abs_tol=1e-9, rel_tol=0.0):
            raise ValueError("Fixed horizon LONG/SHORT symmetry bozuk.")
    elif value["quality"] == "PARTIAL":
        if value["available"] or reason not in {"MISSING_FUTURE_SCHEDULED_SNAPSHOT", "MISSING_FUTURE_PRICE_EXTREMA"}:
            raise ValueError("PARTIAL fixed horizon contract bozuk.")
        if any(value[k] is not None for k in numeric_keys):
            raise ValueError("PARTIAL fixed horizon numeric ground truth taşıyamaz.")
    else:
        raise ValueError("Within-track fixed horizon UNAVAILABLE olamaz.")


def _validate_remaining(value: Mapping, *, top_remaining: int, scheduled: int, observed: int) -> None:
    if not isinstance(value, Mapping) or set(value) != _REMAINING_KEYS:
        raise ValueError("remainingTrackedPath contract bozuk.")
    if value["quality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("remainingTrackedPath quality COMPLETE/PARTIAL olmalıdır.")
    if value["remainingTrackedMinutes"] != top_remaining or value["expectedFutureBarCount"] != scheduled or value["observedFutureBarCount"] != observed:
        raise ValueError("remainingTrackedPath coverage top-level ile uyuşmuyor.")
    keys = (
        "remainingLongMfePct", "remainingLongMaePct", "remainingShortMfePct", "remainingShortMaePct",
        "remainingLongCloseReturnPct", "remainingShortCloseReturnPct",
    )
    reason = _optional_nonempty_str(value["missingReason"], "remaining.missingReason")
    if value["quality"] == "PARTIAL":
        if reason not in {"MISSING_FUTURE_SCHEDULED_SNAPSHOT", "MISSING_FUTURE_PRICE_EXTREMA"} or any(value[k] is not None for k in keys):
            raise ValueError("PARTIAL remaining path strict-null contract bozuk.")
        return
    if reason is not None or observed != scheduled:
        raise ValueError("COMPLETE remaining path coverage bozuk.")
    lmfe = _finite(value["remainingLongMfePct"], "remainingLongMfePct")
    lmae = _finite(value["remainingLongMaePct"], "remainingLongMaePct")
    smfe = _finite(value["remainingShortMfePct"], "remainingShortMfePct")
    smae = _finite(value["remainingShortMaePct"], "remainingShortMaePct")
    lclose = _finite(value["remainingLongCloseReturnPct"], "remainingLongCloseReturnPct")
    sclose = _finite(value["remainingShortCloseReturnPct"], "remainingShortCloseReturnPct")
    if lmfe < -_EPS or lmae > _EPS or smfe < -_EPS or smae > _EPS:
        raise ValueError("remaining path directional sign contract bozuk.")
    if not math.isclose(smfe, -lmae, abs_tol=1e-9, rel_tol=0.0) or not math.isclose(smae, -lmfe, abs_tol=1e-9, rel_tol=0.0) or not math.isclose(sclose, -lclose, abs_tol=1e-9, rel_tol=0.0):
        raise ValueError("remaining path LONG/SHORT symmetry bozuk.")
    if top_remaining == 0 and any(abs(x) > _EPS for x in (lmfe, lmae, smfe, smae, lclose, sclose)):
        raise ValueError("T+240 remaining outcomes sıfır olmalıdır.")


def _validate_thresholds(value: Mapping, *, analysis: int, end_time: int, config: PostEntryFutureLabelConfig) -> None:
    expected_keys = {"quality", "missingReason"} | {_threshold_key(x) for x in config.thresholds_pct}
    if not isinstance(value, Mapping) or set(value) != expected_keys:
        raise ValueError("threshold hit contract bozuk.")
    if value["quality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("threshold quality COMPLETE/PARTIAL olmalıdır.")
    reason = _optional_nonempty_str(value["missingReason"], "threshold.missingReason")
    for key in expected_keys - {"quality", "missingReason"}:
        item = value[key]
        if not isinstance(item, Mapping) or set(item) != _HIT_ITEM_KEYS:
            raise ValueError("threshold item contract bozuk.")
        if value["quality"] == "PARTIAL":
            if reason != "INCOMPLETE_REMAINING_FUTURE_PATH" or any(item[k] is not None for k in _HIT_ITEM_KEYS):
                raise ValueError("PARTIAL threshold strict-null contract bozuk.")
            continue
        if reason is not None or type(item["hit"]) is not bool:
            raise ValueError("COMPLETE threshold hit bool/reason contract bozuk.")
        if item["hit"]:
            at = _non_negative_int(item["firstHitObservedAtMs"], "firstHitObservedAtMs")
            minutes = _non_negative_int(item["minutesToFirstHitObservation"], "minutesToFirstHitObservation")
            if not (analysis < at <= end_time) or minutes != (at - analysis) // MINUTE_MS:
                raise ValueError("threshold hit observation time contract bozuk.")
        elif item["firstHitObservedAtMs"] is not None or item["minutesToFirstHitObservation"] is not None:
            raise ValueError("threshold hit=false iken timestamps null olmalıdır.")
    if value["quality"] == "COMPLETE" and analysis == end_time:
        for key in expected_keys - {"quality", "missingReason"}:
            if value[key]["hit"]:
                raise ValueError("Final snapshot threshold hit false olmalıdır.")


def _validate_peak(value: Mapping, analysis: int, end_time: int) -> None:
    if not isinstance(value, Mapping) or set(value) != _PEAK_KEYS:
        raise ValueError("peakLabels contract bozuk.")
    if value["quality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("peakLabels quality bozuk.")
    reason = _optional_nonempty_str(value["missingReason"], "peak.missingReason")
    numeric = ("finalRunningMfePct", "futureAdditionalRunningMfePctPoints", "finalPeakObservedAtMs", "finalPeakAlreadyObserved", "minutesUntilFinalPeakObservation", "willSetNewRunningPeak")
    if value["quality"] == "PARTIAL":
        if reason not in {"MISSING_FINAL_DERIVED_SNAPSHOT", "RUNNING_STATE_HISTORY_INCOMPLETE"} or any(value[k] is not None for k in numeric):
            raise ValueError("PARTIAL peak label strict-null contract bozuk.")
        return
    if reason is not None:
        raise ValueError("COMPLETE peak missingReason null olmalıdır.")
    final_mfe = _finite(value["finalRunningMfePct"], "finalRunningMfePct")
    additional = _finite(value["futureAdditionalRunningMfePctPoints"], "futureAdditionalRunningMfePctPoints")
    at = _non_negative_int(value["finalPeakObservedAtMs"], "finalPeakObservedAtMs")
    if final_mfe < -_EPS or additional < -_EPS or not (at <= end_time):
        raise ValueError("peak label sign/time contract bozuk.")
    if type(value["finalPeakAlreadyObserved"]) is not bool or type(value["willSetNewRunningPeak"]) is not bool:
        raise TypeError("peak flags bool olmalıdır.")
    expected_already = at <= analysis
    if value["finalPeakAlreadyObserved"] != expected_already or value["willSetNewRunningPeak"] != (additional > _EPS):
        raise ValueError("peak flags derived semantics ile uyuşmuyor.")
    minutes = value["minutesUntilFinalPeakObservation"]
    if expected_already:
        if minutes is not None:
            raise ValueError("Peak already observed iken minutesUntil null olmalıdır.")
    elif _non_negative_int(minutes, "minutesUntilFinalPeakObservation") != (at - analysis) // MINUTE_MS:
        raise ValueError("minutesUntilFinalPeakObservation bozuk.")


def _validate_trough(value: Mapping, analysis: int, end_time: int) -> None:
    if not isinstance(value, Mapping) or set(value) != _TROUGH_KEYS:
        raise ValueError("troughLabels contract bozuk.")
    if value["quality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("troughLabels quality bozuk.")
    reason = _optional_nonempty_str(value["missingReason"], "trough.missingReason")
    fields = ("finalRunningMaePct", "futureAdditionalRunningMaePctPoints", "finalTroughObservedAtMs", "finalTroughAlreadyObserved", "minutesUntilFinalTroughObservation", "willSetNewRunningTrough")
    if value["quality"] == "PARTIAL":
        if reason not in {"MISSING_FINAL_DERIVED_SNAPSHOT", "RUNNING_STATE_HISTORY_INCOMPLETE"} or any(value[k] is not None for k in fields):
            raise ValueError("PARTIAL trough strict-null contract bozuk.")
        return
    if reason is not None:
        raise ValueError("COMPLETE trough missingReason null olmalıdır.")
    final_mae = _finite(value["finalRunningMaePct"], "finalRunningMaePct")
    additional = _finite(value["futureAdditionalRunningMaePctPoints"], "futureAdditionalRunningMaePctPoints")
    at = _non_negative_int(value["finalTroughObservedAtMs"], "finalTroughObservedAtMs")
    if final_mae > _EPS or additional > _EPS or at > end_time:
        raise ValueError("trough label sign/time contract bozuk.")
    if type(value["finalTroughAlreadyObserved"]) is not bool or type(value["willSetNewRunningTrough"]) is not bool:
        raise TypeError("trough flags bool olmalıdır.")
    expected_already = at <= analysis
    if value["finalTroughAlreadyObserved"] != expected_already or value["willSetNewRunningTrough"] != (additional < -_EPS):
        raise ValueError("trough flags derived semantics ile uyuşmuyor.")
    minutes = value["minutesUntilFinalTroughObservation"]
    if expected_already:
        if minutes is not None:
            raise ValueError("Trough already observed iken minutesUntil null olmalıdır.")
    elif _non_negative_int(minutes, "minutesUntilFinalTroughObservation") != (at - analysis) // MINUTE_MS:
        raise ValueError("minutesUntilFinalTroughObservation bozuk.")


def _validate_giveback(value: Mapping) -> None:
    if not isinstance(value, Mapping) or set(value) != _GIVEBACK_KEYS:
        raise ValueError("givebackLabels contract bozuk.")
    if value["quality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("givebackLabels quality bozuk.")
    reason = _optional_nonempty_str(value["missingReason"], "giveback.missingReason")
    fields = ("maxGivebackThroughTrackEndPctPoints", "maxGivebackRatioThroughTrackEnd", "finalGivebackPctPoints", "additionalGivebackRiskPctPoints")
    if value["quality"] == "PARTIAL":
        if reason not in {"MISSING_FUTURE_DERIVED_SNAPSHOT", "RUNNING_STATE_HISTORY_INCOMPLETE"} or any(value[k] is not None for k in fields):
            raise ValueError("PARTIAL giveback strict-null contract bozuk.")
        return
    if reason is not None:
        raise ValueError("COMPLETE giveback missingReason null olmalıdır.")
    maximum = _finite(value["maxGivebackThroughTrackEndPctPoints"], "maxGiveback")
    final = _finite(value["finalGivebackPctPoints"], "finalGiveback")
    additional = _finite(value["additionalGivebackRiskPctPoints"], "additionalGivebackRisk")
    ratio = value["maxGivebackRatioThroughTrackEnd"]
    if ratio is not None:
        _finite(ratio, "maxGivebackRatio")
    if maximum < -_EPS or final < -_EPS or additional < -_EPS or maximum + _EPS < final:
        raise ValueError("giveback label sign/order contract bozuk.")


def validate_post_entry_future_label_record(record: Mapping, *, config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG) -> None:
    validate_future_label_source_schedule(config)
    if not isinstance(record, Mapping) or set(record) != _TOP_KEYS:
        raise ValueError("Post-entry future-label top-level key contract bozuk.")
    if (record["schemaVersion"], record["engineVersion"]) not in {
        (
            POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
            POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
        ),
        ("1.0", "1.0-research"),  # frozen pre-storage fixture projection only
    }:
        raise ValueError("Future-label version contract uyuşmuyor.")
    if record["configHash"] != post_entry_future_label_config_hash(config):
        raise ValueError("Future-label configHash uyuşmuyor.")
    for key in ("pathSnapshotId", "lifecycleId", "symbol"):
        if not isinstance(record[key], str) or not record[key].strip():
            raise TypeError(f"{key} non-empty str olmalıdır.")
    if record["sourceDirection"] != "LONG":
        raise ValueError("Future-label sourceDirection şu an LONG olmalıdır.")
    entry_time = _non_negative_int(record["entryTimeMs"], "entryTimeMs")
    analysis = _non_negative_int(record["analysisTimeMs"], "analysisTimeMs")
    minutes = _non_negative_int(record["minutesSinceEntry"], "minutesSinceEntry")
    entry_price = _finite(record["entryPrice"], "entryPrice", positive=True)
    reference = _finite(record["referencePrice"], "referencePrice", positive=True)
    if analysis < entry_time or (analysis - entry_time) % MINUTE_MS != 0 or minutes != (analysis - entry_time) // MINUTE_MS:
        raise ValueError("Future-label time identity bozuk.")
    expected_id = f"{record['lifecycleId']}:{analysis}"
    if record["pathSnapshotId"] != expected_id:
        raise ValueError("Future-label pathSnapshotId deterministic identity ile uyuşmuyor.")
    end_time = _non_negative_int(record["trackedEndTimeMs"], "trackedEndTimeMs")
    expected_end = entry_time + config.tracked_horizon_minutes * MINUTE_MS
    if end_time != expected_end or analysis > end_time:
        raise ValueError("trackedEndTimeMs config/analysis ile uyuşmuyor.")
    remaining = _non_negative_int(record["remainingTrackedMinutes"], "remainingTrackedMinutes")
    if remaining != (end_time - analysis) // MINUTE_MS:
        raise ValueError("remainingTrackedMinutes bozuk.")
    scheduled = _non_negative_int(record["futureScheduledBarCount"], "futureScheduledBarCount")
    observed = _non_negative_int(record["futureObservedBarCount"], "futureObservedBarCount")
    if scheduled != remaining // config.interval_minutes or observed > scheduled:
        raise ValueError("Future coverage top-level count contract bozuk.")
    fixed = record["fixedHorizons"]
    expected_horizon_keys = {_horizon_key(h) for h in config.horizons_minutes}
    if not isinstance(fixed, Mapping) or set(fixed) != expected_horizon_keys:
        raise ValueError("fixedHorizons key contract bozuk.")
    for horizon in config.horizons_minutes:
        _validate_fixed(fixed[_horizon_key(horizon)], analysis_time_ms=analysis, end_time_ms=end_time, horizon=horizon, config=config)
    _validate_remaining(record["remainingTrackedPath"], top_remaining=remaining, scheduled=scheduled, observed=observed)
    _validate_thresholds(record["longThresholdHits"], analysis=analysis, end_time=end_time, config=config)
    _validate_thresholds(record["shortThresholdHits"], analysis=analysis, end_time=end_time, config=config)
    _validate_peak(record["peakLabels"], analysis, end_time)
    _validate_trough(record["troughLabels"], analysis, end_time)
    _validate_giveback(record["givebackLabels"])

    expected_quality_keys = {f"fixed{h}m" for h in config.horizons_minutes} | {
        "remainingTrackedPath", "longThresholdHits", "shortThresholdHits", "peakLabels", "troughLabels", "givebackLabels",
    }
    quality = record["labelQuality"]
    if not isinstance(quality, Mapping) or set(quality) != expected_quality_keys or any(value not in _QUALITY for value in quality.values()):
        raise ValueError("labelQuality contract bozuk.")
    expected_quality = _label_quality(record, config)
    if dict(quality) != expected_quality:
        raise ValueError("labelQuality nested label quality ile uyuşmuyor.")
    missing = record["missingLabels"]
    if not isinstance(missing, list) or any(not isinstance(x, str) or not x for x in missing):
        raise TypeError("missingLabels list[str] olmalıdır.")
    expected_missing = sorted(key for key, value in expected_quality.items() if value != "COMPLETE")
    if missing != expected_missing:
        raise ValueError("missingLabels labelQuality'den yeniden türetim ile uyuşmuyor.")
    _canonical_json(record)


def validate_lifecycle_future_label_sequence(records: Sequence[Mapping], *, config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG) -> None:
    validate_future_label_source_schedule(config)
    if not records:
        return
    rows = sorted(records, key=lambda row: row["analysisTimeMs"])
    if list(records) != rows:
        raise ValueError("Future-label lifecycle sequence analysisTime ASC olmalıdır.")
    if len({row["analysisTimeMs"] for row in rows}) != len(rows):
        raise ValueError("Future-label lifecycle duplicate analysisTime içeremez.")
    lifecycle = rows[0]["lifecycleId"]
    for row in rows:
        validate_post_entry_future_label_record(row, config=config)
        if row["lifecycleId"] != lifecycle:
            raise ValueError("Future-label sequence tek lifecycle içermelidir.")
    previous_add_mfe: float | None = None
    previous_add_mae: float | None = None
    peak_seen = False
    trough_seen = False
    final_mfe: float | None = None
    final_peak_time: int | None = None
    for row in rows:
        peak = row["peakLabels"]
        if peak["quality"] == "COMPLETE":
            if final_mfe is None:
                final_mfe = peak["finalRunningMfePct"]
                final_peak_time = peak["finalPeakObservedAtMs"]
            elif not math.isclose(peak["finalRunningMfePct"], final_mfe, abs_tol=1e-9, rel_tol=0.0) or peak["finalPeakObservedAtMs"] != final_peak_time:
                raise ValueError("Future-label final peak truth lifecycle boyunca sabit olmalıdır.")
            add = peak["futureAdditionalRunningMfePctPoints"]
            if previous_add_mfe is not None and add > previous_add_mfe + _EPS:
                raise ValueError("futureAdditionalRunningMfe complete path'te artamaz.")
            previous_add_mfe = add
            if peak_seen and not peak["finalPeakAlreadyObserved"]:
                raise ValueError("finalPeakAlreadyObserved true olduktan sonra false olamaz.")
            peak_seen = peak_seen or peak["finalPeakAlreadyObserved"]
        trough = row["troughLabels"]
        if trough["quality"] == "COMPLETE":
            add_mae = trough["futureAdditionalRunningMaePctPoints"]
            if previous_add_mae is not None and add_mae < previous_add_mae - _EPS:
                raise ValueError("futureAdditionalRunningMae complete path'te daha negative olamaz.")
            previous_add_mae = add_mae
            if trough_seen and not trough["finalTroughAlreadyObserved"]:
                raise ValueError("finalTroughAlreadyObserved true olduktan sonra false olamaz.")
            trough_seen = trough_seen or trough["finalTroughAlreadyObserved"]
        remaining = row["remainingTrackedPath"]
        minutes = row["remainingTrackedMinutes"]
        if minutes in config.horizons_minutes:
            fixed = row["fixedHorizons"][_horizon_key(minutes)]
            if remaining["quality"] == fixed["quality"] == "COMPLETE":
                pairs = (
                    ("remainingLongMfePct", "longMfePct"), ("remainingLongMaePct", "longMaePct"),
                    ("remainingShortMfePct", "shortMfePct"), ("remainingShortMaePct", "shortMaePct"),
                    ("remainingLongCloseReturnPct", "longCloseReturnPct"), ("remainingShortCloseReturnPct", "shortCloseReturnPct"),
                )
                for rkey, fkey in pairs:
                    if not math.isclose(remaining[rkey], fixed[fkey], abs_tol=1e-9, rel_tol=0.0):
                        raise ValueError("Remaining/fixed matching-horizon parity bozuk.")
    final = rows[-1]
    if final["analysisTimeMs"] == final["trackedEndTimeMs"]:
        if final["remainingTrackedMinutes"] != 0 or final["futureScheduledBarCount"] != 0:
            raise ValueError("Final future-label row coverage sıfır olmalıdır.")
        if final["peakLabels"]["quality"] == "COMPLETE" and (abs(final["peakLabels"]["futureAdditionalRunningMfePctPoints"]) > _EPS or final["peakLabels"]["willSetNewRunningPeak"]):
            raise ValueError("Final peak additional MFE sıfır/false olmalıdır.")
        if final["troughLabels"]["quality"] == "COMPLETE" and (abs(final["troughLabels"]["futureAdditionalRunningMaePctPoints"]) > _EPS or final["troughLabels"]["willSetNewRunningTrough"]):
            raise ValueError("Final trough additional MAE sıfır/false olmalıdır.")
        if final["givebackLabels"]["quality"] == "COMPLETE" and abs(final["givebackLabels"]["additionalGivebackRiskPctPoints"]) > _EPS:
            raise ValueError("Final additional giveback risk sıfır olmalıdır.")


def validate_future_label_against_sources(
    label: Mapping, *, lifecycle_feature_rows: Sequence[Mapping], lifecycle_derived_rows: Sequence[Mapping],
    config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
) -> None:
    feature_by_id = {row["pathSnapshotId"]: row for row in lifecycle_feature_rows}
    derived_by_id = {row["pathSnapshotId"]: row for row in lifecycle_derived_rows}
    path_id = label.get("pathSnapshotId")
    if path_id not in feature_by_id or path_id not in derived_by_id:
        raise PostEntryFutureLabelIntegrityError("Future label source pathSnapshotId bulunamadı.")
    feature_by_time = {row["analysisTimeMs"]: row for row in lifecycle_feature_rows}
    derived_by_time = {row["analysisTimeMs"]: row for row in lifecycle_derived_rows}
    end_time = label["entryTimeMs"] + config.tracked_horizon_minutes * MINUTE_MS
    expected = _build_one_label(
        current_feature=feature_by_id[path_id], current_derived=derived_by_id[path_id],
        feature_by_time=feature_by_time, derived_by_time=derived_by_time,
        end_time_ms=end_time, config=config,
    )
    if (label.get("schemaVersion"), label.get("engineVersion")) == (
        "1.0", "1.0-research"
    ):
        expected["schemaVersion"] = "1.0"
        expected["engineVersion"] = "1.0-research"
    if _canonical_json(label) != _canonical_json(expected):
        raise PostEntryFutureLabelIntegrityError("Persisted future-label source artifacts'tan yeniden türetilen payload ile uyuşmuyor.")


def load_and_validate_stage6_sources(
    *, run_dir: str | Path,
) -> tuple[list[dict], list[dict], dict]:
    run_dir = Path(run_dir)
    feature_path = run_dir / FEATURE_PATH_FILENAME
    raw_path = run_dir / MARKET_STRUCTURE_RAW_FILENAME
    feature_rows, _ = load_and_validate_stage4_inputs(feature_path, raw_path)
    derived_rows, derived_summary = load_and_validate_stage5_outputs(run_dir=run_dir)
    if derived_summary["inputFeatureArtifactSha256"] != sha256_file(feature_path):
        raise PostEntryFutureLabelIntegrityError("Stage5 summary Stage4 feature SHA binding uyuşmuyor.")
    if derived_summary["derivedArtifactSha256"] != sha256_file(run_dir / DERIVED_PATH_FILENAME):
        raise PostEntryFutureLabelIntegrityError("Stage5 derived SHA binding uyuşmuyor.")
    if [row["pathSnapshotId"] for row in feature_rows] != [row["pathSnapshotId"] for row in derived_rows]:
        raise PostEntryFutureLabelIntegrityError("Stage4/Stage5 source row order/identity uyuşmuyor.")
    for feature, derived in zip(feature_rows, derived_rows):
        _identity_match(feature, derived)
    return feature_rows, derived_rows, derived_summary


def _future_label_summary(
    *, rows: Sequence[Mapping], feature_path: Path, derived_path: Path, label_path: Path,
    config: PostEntryFutureLabelConfig,
) -> dict[str, object]:
    availability = {_horizon_key(h): 0 for h in config.horizons_minutes}
    remaining_complete = peak_complete = trough_complete = giveback_complete = 0
    lifecycle_ids = set()
    for row in rows:
        lifecycle_ids.add(row["lifecycleId"])
        for horizon in config.horizons_minutes:
            if row["fixedHorizons"][_horizon_key(horizon)]["quality"] == "COMPLETE":
                availability[_horizon_key(horizon)] += 1
        remaining_complete += row["remainingTrackedPath"]["quality"] == "COMPLETE"
        peak_complete += row["peakLabels"]["quality"] == "COMPLETE"
        trough_complete += row["troughLabels"]["quality"] == "COMPLETE"
        giveback_complete += row["givebackLabels"]["quality"] == "COMPLETE"
    return {
        "schemaVersion": POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
        "configHash": post_entry_future_label_config_hash(config),
        "lifecycleCount": len(lifecycle_ids),
        "labelRowCount": len(rows),
        "fixedHorizonAvailability": availability,
        "remainingPathCompleteCount": remaining_complete,
        "remainingPathPartialCount": len(rows) - remaining_complete,
        "peakLabelCompleteCount": peak_complete,
        "peakLabelPartialCount": len(rows) - peak_complete,
        "troughLabelCompleteCount": trough_complete,
        "troughLabelPartialCount": len(rows) - trough_complete,
        "givebackLabelCompleteCount": giveback_complete,
        "givebackLabelPartialCount": len(rows) - giveback_complete,
        "inputFeatureArtifactSha256": sha256_file(feature_path),
        "inputDerivedArtifactSha256": sha256_file(derived_path),
        "futureLabelArtifactSha256": sha256_file(label_path),
        "apiRequestCount": 0,
    }


def validate_post_entry_future_label_summary(
    summary: Mapping, *, feature_path: str | Path, derived_path: str | Path, label_path: str | Path,
    config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
) -> None:
    expected_keys = {
        "schemaVersion", "engineVersion", "configHash", "lifecycleCount", "labelRowCount",
        "fixedHorizonAvailability", "remainingPathCompleteCount", "remainingPathPartialCount",
        "peakLabelCompleteCount", "peakLabelPartialCount", "troughLabelCompleteCount", "troughLabelPartialCount",
        "givebackLabelCompleteCount", "givebackLabelPartialCount", "inputFeatureArtifactSha256",
        "inputDerivedArtifactSha256", "futureLabelArtifactSha256", "apiRequestCount",
    }
    if not isinstance(summary, Mapping) or set(summary) != expected_keys:
        raise ValueError("Future-label summary key contract bozuk.")
    if (summary["schemaVersion"], summary["engineVersion"]) not in {
        (
            POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
            POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
        ),
        ("1.0", "1.0-research"),  # frozen pre-storage fixture projection only
    }:
        raise ValueError("Future-label summary version uyuşmuyor.")
    if summary["configHash"] != post_entry_future_label_config_hash(config):
        raise ValueError("Future-label summary configHash uyuşmuyor.")
    for key in (
        "lifecycleCount", "labelRowCount", "remainingPathCompleteCount", "remainingPathPartialCount",
        "peakLabelCompleteCount", "peakLabelPartialCount", "troughLabelCompleteCount", "troughLabelPartialCount",
        "givebackLabelCompleteCount", "givebackLabelPartialCount", "apiRequestCount",
    ):
        _non_negative_int(summary[key], f"summary.{key}")
    if summary["apiRequestCount"] != 0:
        raise ValueError("Stage6 apiRequestCount sıfır olmalıdır.")
    availability = summary["fixedHorizonAvailability"]
    if not isinstance(availability, Mapping) or set(availability) != {_horizon_key(h) for h in config.horizons_minutes}:
        raise ValueError("Future-label summary fixed horizon keys bozuk.")
    for key, value in availability.items():
        _non_negative_int(value, f"summary.fixedHorizonAvailability.{key}")
    expected_hashes = {
        "inputFeatureArtifactSha256": sha256_file(feature_path),
        "inputDerivedArtifactSha256": sha256_file(derived_path),
        "futureLabelArtifactSha256": sha256_file(label_path),
    }
    for key, expected in expected_hashes.items():
        if summary[key] != expected:
            raise ValueError(f"Future-label summary SHA binding uyuşmuyor: {key}")


def run_post_entry_future_label_pass(
    *, run_dir: str | Path,
    config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
    rebuild: bool = True,
) -> dict[str, object]:
    validate_future_label_source_schedule(config)
    run_dir = Path(run_dir)
    feature_path = run_dir / FEATURE_PATH_FILENAME
    derived_path = run_dir / DERIVED_PATH_FILENAME
    raw_path = run_dir / MARKET_STRUCTURE_RAW_FILENAME
    derived_summary_path = run_dir / DERIVED_SUMMARY_FILENAME
    source_hashes_before = {
        "feature": sha256_file(feature_path), "raw": sha256_file(raw_path),
        "derived": sha256_file(derived_path), "derivedSummary": sha256_file(derived_summary_path),
    }
    feature_rows, derived_rows, _ = load_and_validate_stage6_sources(run_dir=run_dir)
    generated = build_post_entry_future_label_rows(
        feature_rows, derived_rows, config=config, _sources_validated=True
    )
    label_path = run_dir / FUTURE_LABEL_PATH_FILENAME
    validator = lambda row: validate_post_entry_future_label_record(row, config=config)
    if rebuild:
        tmp_path = label_path.with_suffix(label_path.suffix + ".rebuild")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
            store = PostEntryFutureLabelArtifactStore(tmp_path, validator=validator)
            store.append_many(generated)
            os.replace(tmp_path, label_path)
            fsync_parent_directory(label_path)
        finally:
            try:
                if tmp_path.exists(): tmp_path.unlink()
            except OSError:
                pass
    else:
        store = PostEntryFutureLabelArtifactStore(label_path, validator=validator)
        expected_ids = {row["pathSnapshotId"] for row in generated}
        extra = set(store.keys()) - expected_ids
        if extra:
            raise PostEntryFutureLabelIntegrityError(f"Future-label artifact stale extra IDs: {sorted(extra)}")
        for row in generated:
            store.append_if_absent(row)

    durable = _load_jsonl(label_path)
    if [row["pathSnapshotId"] for row in durable] != [row["pathSnapshotId"] for row in generated]:
        raise PostEntryFutureLabelIntegrityError("Future-label artifact source order'ını korumuyor.")
    if [_canonical_json(row) for row in durable] != [_canonical_json(row) for row in generated]:
        raise PostEntryFutureLabelIntegrityError("Persisted future-label generated payload ile exact uyuşmuyor.")
    source_hashes_after = {
        "feature": sha256_file(feature_path), "raw": sha256_file(raw_path),
        "derived": sha256_file(derived_path), "derivedSummary": sha256_file(derived_summary_path),
    }
    if source_hashes_before != source_hashes_after:
        raise PostEntryFutureLabelIntegrityError("Stage6 source Stage4/5 artifacts'ini mutate etti.")
    summary = _future_label_summary(rows=durable, feature_path=feature_path, derived_path=derived_path, label_path=label_path, config=config)
    write_json_atomic(run_dir / FUTURE_LABEL_SUMMARY_FILENAME, summary)
    return summary


def load_and_validate_stage6_outputs(
    *, run_dir: str | Path, config: PostEntryFutureLabelConfig = DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
) -> tuple[list[dict], dict]:
    validate_future_label_source_schedule(config)
    run_dir = Path(run_dir)
    feature_rows, derived_rows, _ = load_and_validate_stage6_sources(run_dir=run_dir)
    label_path = run_dir / FUTURE_LABEL_PATH_FILENAME
    store = PostEntryFutureLabelArtifactStore(label_path, validator=lambda row: validate_post_entry_future_label_record(row, config=config))
    rows = _load_jsonl(label_path)
    if len(store) != len(rows):
        raise PostEntryFutureLabelIntegrityError("Future-label store/row count uyuşmuyor.")
    fgroups: dict[str, list[Mapping]] = {}; dgroups: dict[str, list[Mapping]] = {}; lgroups: dict[str, list[Mapping]] = {}
    for row in feature_rows: fgroups.setdefault(row["lifecycleId"], []).append(row)
    for row in derived_rows: dgroups.setdefault(row["lifecycleId"], []).append(row)
    for row in rows:
        lgroups.setdefault(row["lifecycleId"], []).append(row)
        validate_future_label_against_sources(row, lifecycle_feature_rows=fgroups[row["lifecycleId"]], lifecycle_derived_rows=dgroups[row["lifecycleId"]], config=config)
    for group in lgroups.values(): validate_lifecycle_future_label_sequence(group, config=config)
    summary_path = run_dir / FUTURE_LABEL_SUMMARY_FILENAME
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PostEntryFutureLabelIntegrityError(f"Future-label summary okunamadı: {error}") from error
    feature_path = run_dir / FEATURE_PATH_FILENAME
    derived_path = run_dir / DERIVED_PATH_FILENAME
    validate_post_entry_future_label_summary(
        summary, feature_path=feature_path,
        derived_path=derived_path, label_path=label_path, config=config,
    )
    expected_summary = _future_label_summary(
        rows=rows, feature_path=feature_path, derived_path=derived_path,
        label_path=label_path, config=config,
    )
    if (summary.get("schemaVersion"), summary.get("engineVersion")) == (
        "1.0", "1.0-research"
    ):
        expected_summary["schemaVersion"] = "1.0"
        expected_summary["engineVersion"] = "1.0-research"
    if _canonical_json(summary) != _canonical_json(expected_summary):
        raise PostEntryFutureLabelIntegrityError(
            "Future-label summary durable label rows'dan yeniden türetilen canonical summary ile uyuşmuyor."
        )
    return rows, summary

# ---------------------------------------------------------------------------
# PHASE 3 — Canonical lifecycle outcome / first-touch research-Y layer
# ---------------------------------------------------------------------------
CANONICAL_OUTCOME_RESOLUTIONS = ("15m", "5m", "1m")
CANONICAL_OUTCOME_QUALITY_VALUES = frozenset({
    OUTCOME_QUALITY_COMPLETE, OUTCOME_QUALITY_PARTIAL, OUTCOME_QUALITY_UNAVAILABLE,
})
CANONICAL_OUTCOME_PRICE_TOLERANCE_REL = 1e-9
CANONICAL_OUTCOME_PRICE_TOLERANCE_ABS = 1e-12


class CanonicalOutcomeIntegrityError(RuntimeError):
    pass


def _canonical_outcome_record_id(dataset_id: str, lifecycle_id: str, horizon_minutes: int) -> str:
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 datasetId non-empty olmalıdır.")
    if not isinstance(lifecycle_id, str) or not lifecycle_id.strip():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 lifecycleId non-empty olmalıdır.")
    if horizon_minutes not in CANONICAL_OUTCOME_HORIZONS_MINUTES:
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 horizon desteklenmiyor.")
    payload = f"{dataset_id}\n{lifecycle_id}\n{horizon_minutes}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _expected_outcome_boundaries(entry_time_ms: int, horizon_minutes: int, interval_minutes: int) -> tuple[int, ...]:
    step = interval_minutes * MINUTE_MS
    end = entry_time_ms + horizon_minutes * MINUTE_MS
    return tuple(range(entry_time_ms + step, end + 1, step))


def _finite_or_none(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def _bar_has_full_ohlc(bar: Mapping | None) -> bool:
    if not isinstance(bar, Mapping):
        return False
    values = [_finite_or_none(bar.get(key)) for key in ("open", "high", "low", "close")]
    if any(value is None or value <= 0 for value in values):
        return False
    return values[1] >= values[2]


def _normalize_stage4_outcome_bar(row: Mapping) -> dict[str, object] | None:
    bar = row.get("latestClosed15mBar")
    if not isinstance(bar, Mapping):
        return None
    boundary = row.get("analysisTimeMs")
    if isinstance(boundary, bool) or not isinstance(boundary, int):
        raise CanonicalOutcomeIntegrityError("Stage4 analysisTimeMs invalid.")
    return {
        "openTimeMs": bar.get("openTimeMs"),
        "closeBoundaryMs": boundary,
        "open": bar.get("open"),
        "high": bar.get("high"),
        "low": bar.get("low"),
        "close": bar.get("close"),
    }


def _normalize_universal_outcome_bar(row: Mapping) -> dict[str, object] | None:
    bar = row.get("closed5mBar")
    if not isinstance(bar, Mapping):
        return None
    return {
        "openTimeMs": bar.get("openTimeMs"),
        "closeBoundaryMs": bar.get("closeBoundaryMs"),
        "open": bar.get("open"),
        "high": bar.get("high"),
        "low": bar.get("low"),
        "close": bar.get("close"),
    }


def _group_source_rows(rows: Sequence[Mapping], *, source_name: str) -> dict[str, list[Mapping]]:
    grouped: dict[str, list[Mapping]] = {}
    seen: set[tuple[str, int]] = set()
    for row in rows:
        lifecycle_id = row.get("lifecycleId")
        analysis = row.get("analysisTimeMs")
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            raise CanonicalOutcomeIntegrityError(f"{source_name} lifecycleId invalid.")
        if isinstance(analysis, bool) or not isinstance(analysis, int):
            raise CanonicalOutcomeIntegrityError(f"{source_name} analysisTimeMs invalid.")
        key = (lifecycle_id, analysis)
        if key in seen:
            raise CanonicalOutcomeIntegrityError(f"{source_name} duplicate lifecycle/timestamp: {key}")
        seen.add(key)
        grouped.setdefault(lifecycle_id, []).append(row)
    for lifecycle_rows in grouped.values():
        lifecycle_rows.sort(key=lambda item: int(item["analysisTimeMs"]))
    return grouped


def _anchor_from_stage4(rows: Sequence[Mapping]) -> dict[str, object]:
    anchors = [row for row in rows if row.get("minutesSinceEntry") == 0]
    if len(anchors) != 1:
        raise CanonicalOutcomeIntegrityError("Stage4 exact one T0 anchor gerektirir.")
    row = anchors[0]
    if row.get("analysisTimeMs") != row.get("entryTimeMs") or row.get("isEntrySnapshot") is not True:
        raise CanonicalOutcomeIntegrityError("Stage4 T0 anchor contract bozuk.")
    return {
        "lifecycleId": row.get("lifecycleId"), "symbol": row.get("symbol"),
        "sourceDirection": row.get("sourceDirection"), "entryTimeMs": row.get("entryTimeMs"),
        "entryPrice": row.get("entryPrice"),
    }


def _anchor_from_universal(rows: Sequence[Mapping]) -> dict[str, object]:
    anchors = [row for row in rows if row.get("isEntrySnapshot") is True]
    if len(anchors) != 1:
        raise CanonicalOutcomeIntegrityError("Universal5m exact one T0 anchor gerektirir.")
    row = anchors[0]
    if row.get("analysisTimeMs") != row.get("entryTimeMs") or row.get("minutesSinceEntry") != 0:
        raise CanonicalOutcomeIntegrityError("Universal5m T0 anchor contract bozuk.")
    return {
        "lifecycleId": row.get("lifecycleId"), "symbol": row.get("symbol"),
        "sourceDirection": row.get("sourceDirection"), "entryTimeMs": row.get("entryTimeMs"),
        "entryPrice": row.get("entryPrice"),
    }


def _anchor_from_tracker(tracker) -> dict[str, object]:
    return {
        "lifecycleId": tracker.lifecycle_id, "symbol": tracker.symbol,
        "sourceDirection": tracker.source_direction, "entryTimeMs": tracker.entry_time_ms,
        "entryPrice": tracker.entry_price,
    }


def _assert_anchor_equality(tracker_anchor: Mapping, stage4_anchor: Mapping, universal_anchor: Mapping) -> None:
    for field in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
        left = tracker_anchor.get(field)
        middle = stage4_anchor.get(field)
        right = universal_anchor.get(field)
        if field == "entryPrice":
            try:
                equal = float(left) == float(middle) == float(right)
            except (TypeError, ValueError):
                equal = False
        else:
            equal = left == middle == right
        if not equal:
            raise CanonicalOutcomeIntegrityError(
                f"PHASE3_LIFECYCLE_ANCHOR_MISMATCH {field}: tracker={left!r} stage4={middle!r} universal={right!r}"
            )
    if tracker_anchor.get("sourceDirection") != "LONG":
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 V1 lifecycle LONG olmalıdır.")


def _prices_match(left: float, right: float) -> bool:
    return math.isclose(
        float(left), float(right), rel_tol=CANONICAL_OUTCOME_PRICE_TOLERANCE_REL,
        abs_tol=CANONICAL_OUTCOME_PRICE_TOLERANCE_ABS,
    )


def _validate_cross_resolution_ohlc(
    *, entry_time_ms: int, stage4_bars: Mapping[int, Mapping | None],
    universal_bars: Mapping[int, Mapping | None],
) -> None:
    for boundary in _expected_outcome_boundaries(entry_time_ms, 240, 15):
        bar15 = stage4_bars.get(boundary)
        five_boundaries = (boundary - 10 * MINUTE_MS, boundary - 5 * MINUTE_MS, boundary)
        bars5 = [universal_bars.get(value) for value in five_boundaries]
        if not _bar_has_full_ohlc(bar15) or not all(_bar_has_full_ohlc(item) for item in bars5):
            continue
        assert isinstance(bar15, Mapping)
        b1, b2, b3 = bars5
        assert isinstance(b1, Mapping) and isinstance(b2, Mapping) and isinstance(b3, Mapping)
        comparisons = {
            "open": (bar15["open"], b1["open"]),
            "close": (bar15["close"], b3["close"]),
            "high": (bar15["high"], max(float(b1["high"]), float(b2["high"]), float(b3["high"]))),
            "low": (bar15["low"], min(float(b1["low"]), float(b2["low"]), float(b3["low"]))),
        }
        mismatched = [name for name, (left, right) in comparisons.items() if not _prices_match(float(left), float(right))]
        if mismatched:
            raise CanonicalOutcomeIntegrityError(
                "CROSS_RESOLUTION_OHLC_MISMATCH "
                f"boundary={boundary} fields={mismatched}"
            )


def _unavailable_resolution(*, resolution: str, expected_bar_count: int) -> dict[str, object]:
    thresholds = {
        **{f"timeToMFE{int(value)}": OUTCOME_QUALITY_UNAVAILABLE for value in CANONICAL_OUTCOME_MFE_THRESHOLDS_PCT},
        **{f"timeToMAE{int(value)}": OUTCOME_QUALITY_UNAVAILABLE for value in CANONICAL_OUTCOME_MAE_THRESHOLDS_PCT},
    }
    barrier_quality = {family[0]: OUTCOME_QUALITY_UNAVAILABLE for family in CANONICAL_OUTCOME_BARRIER_FAMILIES}
    barriers = {}
    for family_name, tp_pct, sl_pct, _, _ in CANONICAL_OUTCOME_BARRIER_FAMILIES:
        barriers[family_name] = {
            "label": None, "resolution": resolution, "coverageQuality": OUTCOME_QUALITY_UNAVAILABLE,
            "tpPrice": None, "slPrice": None,
            "firstTpTouchTimeMs": None, "firstSlTouchTimeMs": None,
            "firstTouchBarOpenTimeMs": None, "firstTouchBarCloseBoundaryMs": None,
        }
    result = {
        "resolution": resolution, "coverageQuality": OUTCOME_QUALITY_UNAVAILABLE,
        "missingReason": "CANONICAL_1M_PATH_UNAVAILABLE",
        "expectedBarCount": expected_bar_count, "observedBarCount": 0,
        "missingBarBoundariesMs": [],
        "endpointQuality": OUTCOME_QUALITY_UNAVAILABLE,
        "excursionQuality": OUTCOME_QUALITY_UNAVAILABLE,
        "thresholdQuality": thresholds, "barrierQuality": barrier_quality,
        "closeReturnPct": None, "mfePct": None, "maePct": None,
        "barriers": barriers,
    }
    for name in thresholds:
        result[name] = None
    return result


def _build_resolution_outcome(
    *, resolution: str, interval_minutes: int, entry_time_ms: int, entry_price: float,
    horizon_minutes: int, bars_by_boundary: Mapping[int, Mapping | None],
) -> dict[str, object]:
    expected = _expected_outcome_boundaries(entry_time_ms, horizon_minutes, interval_minutes)
    missing = [boundary for boundary in expected if not _bar_has_full_ohlc(bars_by_boundary.get(boundary))]
    coverage_quality = OUTCOME_QUALITY_COMPLETE if not missing else OUTCOME_QUALITY_PARTIAL
    endpoint = endpoint_return_on_schedule(
        reference_price=entry_price, bars_by_boundary=bars_by_boundary,
        horizon_end_ms=entry_time_ms + horizon_minutes * MINUTE_MS,
    )
    excursion = excursion_on_schedule(
        reference_price=entry_price, bars_by_boundary=bars_by_boundary,
        expected_boundaries_ms=expected,
    )
    threshold_quality: dict[str, str] = {}
    threshold_times: dict[str, object] = {}
    for threshold in CANONICAL_OUTCOME_MFE_THRESHOLDS_PCT:
        name = f"timeToMFE{int(threshold)}"
        result = first_threshold_touch_on_schedule(
            reference_price=entry_price, bars_by_boundary=bars_by_boundary,
            expected_boundaries_ms=expected, threshold_pct=threshold, metric="MFE",
            entry_time_ms=entry_time_ms,
        )
        threshold_quality[name] = str(result["quality"])
        threshold_times[name] = result["minutesToFirstTouch"] if result["quality"] == OUTCOME_QUALITY_COMPLETE else None
    for threshold in CANONICAL_OUTCOME_MAE_THRESHOLDS_PCT:
        name = f"timeToMAE{int(threshold)}"
        result = first_threshold_touch_on_schedule(
            reference_price=entry_price, bars_by_boundary=bars_by_boundary,
            expected_boundaries_ms=expected, threshold_pct=threshold, metric="MAE",
            entry_time_ms=entry_time_ms,
        )
        threshold_quality[name] = str(result["quality"])
        threshold_times[name] = result["minutesToFirstTouch"] if result["quality"] == OUTCOME_QUALITY_COMPLETE else None

    barrier_quality: dict[str, str] = {}
    barriers: dict[str, dict[str, object]] = {}
    for family_name, tp_pct, sl_pct, tp_label, sl_label in CANONICAL_OUTCOME_BARRIER_FAMILIES:
        item = barrier_first_touch_on_schedule(
            reference_price=entry_price, bars_by_boundary=bars_by_boundary,
            expected_boundaries_ms=expected, entry_time_ms=entry_time_ms,
            tp_pct=tp_pct, sl_pct=sl_pct, tp_label=tp_label, sl_label=sl_label,
        )
        first_boundary = item["firstTouchBarCloseBoundaryMs"]
        if first_boundary is not None:
            item["firstTouchBarOpenTimeMs"] = int(first_boundary) - interval_minutes * MINUTE_MS
        item["resolution"] = resolution
        item["coverageQuality"] = item.pop("quality")
        barrier_quality[family_name] = str(item["coverageQuality"])
        barriers[family_name] = dict(item)

    result = {
        "resolution": resolution,
        "coverageQuality": coverage_quality,
        "missingReason": None if coverage_quality == OUTCOME_QUALITY_COMPLETE else "MISSING_REQUIRED_BARS",
        "expectedBarCount": len(expected),
        "observedBarCount": len(expected) - len(missing),
        "missingBarBoundariesMs": missing,
        "endpointQuality": endpoint["quality"],
        "excursionQuality": excursion["quality"],
        "thresholdQuality": threshold_quality,
        "barrierQuality": barrier_quality,
        "closeReturnPct": endpoint["closeReturnPct"],
        "mfePct": excursion["mfePct"],
        "maePct": excursion["maePct"],
        "barriers": barriers,
        **threshold_times,
    }
    return result


def _validate_barrier_payload(payload: Mapping, *, resolution: str) -> None:
    expected_keys = {
        "label", "resolution", "coverageQuality", "tpPrice", "slPrice",
        "firstTpTouchTimeMs", "firstSlTouchTimeMs", "firstTouchBarOpenTimeMs",
        "firstTouchBarCloseBoundaryMs",
    }
    if not isinstance(payload, Mapping) or set(payload) != expected_keys:
        raise ValueError("Canonical barrier payload contract bozuk.")
    if payload["resolution"] != resolution or payload["coverageQuality"] not in CANONICAL_OUTCOME_QUALITY_VALUES:
        raise ValueError("Canonical barrier resolution/quality bozuk.")
    label = payload["label"]
    if payload["coverageQuality"] == OUTCOME_QUALITY_COMPLETE:
        if label not in {
            "TP2_FIRST", "SL2_FIRST", "TP3_FIRST", "SL3_FIRST",
            "AMBIGUOUS_SAME_BAR", "NEITHER_WITHIN_HORIZON",
        }:
            raise ValueError("COMPLETE canonical barrier label geçersiz.")
    elif label is not None:
        raise ValueError("Incomplete canonical barrier label null olmalıdır.")


def _validate_resolution_payload(payload: Mapping, *, resolution: str, horizon_minutes: int) -> None:
    threshold_names = {
        *[f"timeToMFE{int(v)}" for v in CANONICAL_OUTCOME_MFE_THRESHOLDS_PCT],
        *[f"timeToMAE{int(v)}" for v in CANONICAL_OUTCOME_MAE_THRESHOLDS_PCT],
    }
    expected_keys = {
        "resolution", "coverageQuality", "missingReason", "expectedBarCount", "observedBarCount",
        "missingBarBoundariesMs", "endpointQuality", "excursionQuality", "thresholdQuality",
        "barrierQuality", "closeReturnPct", "mfePct", "maePct", "barriers",
    } | threshold_names
    if not isinstance(payload, Mapping) or set(payload) != expected_keys:
        raise ValueError(f"Canonical {resolution} outcome key contract bozuk.")
    if payload["resolution"] != resolution or payload["coverageQuality"] not in CANONICAL_OUTCOME_QUALITY_VALUES:
        raise ValueError("Canonical resolution quality contract bozuk.")
    if payload["endpointQuality"] not in CANONICAL_OUTCOME_QUALITY_VALUES or payload["excursionQuality"] not in CANONICAL_OUTCOME_QUALITY_VALUES:
        raise ValueError("Canonical metric quality contract bozuk.")
    thresholds = payload["thresholdQuality"]
    if not isinstance(thresholds, Mapping) or set(thresholds) != threshold_names or any(v not in CANONICAL_OUTCOME_QUALITY_VALUES for v in thresholds.values()):
        raise ValueError("Canonical thresholdQuality contract bozuk.")
    barrier_quality = payload["barrierQuality"]
    expected_families = {family[0] for family in CANONICAL_OUTCOME_BARRIER_FAMILIES}
    if not isinstance(barrier_quality, Mapping) or set(barrier_quality) != expected_families or any(v not in CANONICAL_OUTCOME_QUALITY_VALUES for v in barrier_quality.values()):
        raise ValueError("Canonical barrierQuality contract bozuk.")
    barriers = payload["barriers"]
    if not isinstance(barriers, Mapping) or set(barriers) != expected_families:
        raise ValueError("Canonical barriers contract bozuk.")
    for family in expected_families:
        _validate_barrier_payload(barriers[family], resolution=resolution)
        if barriers[family]["coverageQuality"] != barrier_quality[family]:
            raise ValueError("Canonical barrier quality duplicate fields uyuşmuyor.")
    if resolution == "1m":
        if payload["coverageQuality"] != OUTCOME_QUALITY_UNAVAILABLE or payload["missingReason"] != "CANONICAL_1M_PATH_UNAVAILABLE":
            raise ValueError("Canonical V1 1m UNAVAILABLE olmalıdır.")
        if any(payload[key] is not None for key in ("closeReturnPct", "mfePct", "maePct", *threshold_names)):
            raise ValueError("UNAVAILABLE 1m numeric ground truth taşıyamaz.")
        return
    interval = 15 if resolution == "15m" else 5
    if payload["expectedBarCount"] != horizon_minutes // interval:
        raise ValueError("Canonical expectedBarCount horizon contract bozuk.")
    if not isinstance(payload["observedBarCount"], int) or not 0 <= payload["observedBarCount"] <= payload["expectedBarCount"]:
        raise ValueError("Canonical observedBarCount contract bozuk.")
    if not isinstance(payload["missingBarBoundariesMs"], list):
        raise ValueError("Canonical missingBarBoundariesMs list olmalıdır.")
    if payload["endpointQuality"] == OUTCOME_QUALITY_COMPLETE:
        _finite(payload["closeReturnPct"], "closeReturnPct")
    elif payload["closeReturnPct"] is not None:
        raise ValueError("Non-complete endpoint closeReturnPct null olmalıdır.")
    if payload["excursionQuality"] == OUTCOME_QUALITY_COMPLETE:
        mfe = _finite(payload["mfePct"], "mfePct")
        mae = _finite(payload["maePct"], "maePct")
        if mfe < -_EPS or mae > _EPS:
            raise ValueError("Canonical MFE/MAE sign contract bozuk.")
    elif payload["mfePct"] is not None or payload["maePct"] is not None:
        raise ValueError("Partial excursion MFE/MAE null olmalıdır.")
    for name in threshold_names:
        quality = thresholds[name]
        value = payload[name]
        if quality == OUTCOME_QUALITY_COMPLETE:
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value <= 0 or value > horizon_minutes):
                raise ValueError("Canonical threshold time contract bozuk.")
        elif value is not None:
            raise ValueError("Partial threshold time null olmalıdır.")


def validate_canonical_lifecycle_outcome_record(record: Mapping) -> None:
    top_keys = {
        "schemaVersion", "engineVersion", "labelDefinitionVersion", "outcomeRecordId", "datasetId",
        "lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice",
        "outcomeHorizonMinutes", "outcomeHorizonEndMs", "source15mArtifactSha256",
        "source5mArtifactSha256", "source1mArtifactSha256", "outcome15m", "outcome5m", "outcome1m",
    }
    if not isinstance(record, Mapping) or set(record) != top_keys:
        raise ValueError("Canonical outcome top-level contract bozuk.")
    if record["schemaVersion"] != CANONICAL_OUTCOME_SCHEMA_VERSION or record["engineVersion"] != CANONICAL_OUTCOME_ENGINE_VERSION or record["labelDefinitionVersion"] != CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION:
        raise ValueError("Canonical outcome version contract bozuk.")
    dataset_id = record["datasetId"]
    lifecycle_id = record["lifecycleId"]
    for name, value in (("datasetId", dataset_id), ("lifecycleId", lifecycle_id), ("symbol", record["symbol"]), ("sourceDirection", record["sourceDirection"])):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Canonical {name} non-empty str olmalıdır.")
    if record["sourceDirection"] != "LONG":
        raise ValueError("Canonical Phase3 V1 LONG olmalıdır.")
    entry_time = _non_negative_int(record["entryTimeMs"], "entryTimeMs")
    _finite(record["entryPrice"], "entryPrice", positive=True)
    horizon = record["outcomeHorizonMinutes"]
    if horizon not in CANONICAL_OUTCOME_HORIZONS_MINUTES:
        raise ValueError("Canonical horizon desteklenmiyor.")
    if record["outcomeHorizonEndMs"] != entry_time + horizon * MINUTE_MS:
        raise ValueError("Canonical horizon end contract bozuk.")
    expected_id = _canonical_outcome_record_id(dataset_id, lifecycle_id, horizon)
    if record["outcomeRecordId"] != expected_id:
        raise ValueError("Canonical outcomeRecordId deterministic identity ile uyuşmuyor.")
    for name in ("source15mArtifactSha256", "source5mArtifactSha256"):
        value = record[name]
        if not isinstance(value, str) or len(value) != 64:
            raise ValueError(f"Canonical {name} SHA256 olmalıdır.")
    if record["source1mArtifactSha256"] is not None:
        value = record["source1mArtifactSha256"]
        if not isinstance(value, str) or len(value) != 64:
            raise ValueError("Canonical source1mArtifactSha256 SHA256/None olmalıdır.")
    _validate_resolution_payload(record["outcome15m"], resolution="15m", horizon_minutes=horizon)
    _validate_resolution_payload(record["outcome5m"], resolution="5m", horizon_minutes=horizon)
    _validate_resolution_payload(record["outcome1m"], resolution="1m", horizon_minutes=horizon)
    json.dumps(dict(record), ensure_ascii=False, sort_keys=True, allow_nan=False)


def validate_canonical_outcome_horizon_consistency(records: Sequence[Mapping]) -> None:
    grouped: dict[tuple[str, str], list[Mapping]] = {}
    for record in records:
        validate_canonical_lifecycle_outcome_record(record)
        grouped.setdefault((record["datasetId"], record["lifecycleId"]), []).append(record)
    for lifecycle_records in grouped.values():
        ordered = sorted(lifecycle_records, key=lambda item: item["outcomeHorizonMinutes"])
        if [item["outcomeHorizonMinutes"] for item in ordered] != list(CANONICAL_OUTCOME_HORIZONS_MINUTES):
            raise CanonicalOutcomeIntegrityError("Canonical lifecycle exact six horizons gerektirir.")
        for resolution in ("outcome15m", "outcome5m"):
            previous = None
            for record in ordered:
                current = record[resolution]
                if previous is not None:
                    if previous["excursionQuality"] == current["excursionQuality"] == OUTCOME_QUALITY_COMPLETE:
                        if current["mfePct"] + _EPS < previous["mfePct"]:
                            raise CanonicalOutcomeIntegrityError("HORIZON_MFE_MONOTONICITY_VIOLATION")
                        if current["maePct"] - _EPS > previous["maePct"]:
                            raise CanonicalOutcomeIntegrityError("HORIZON_MAE_MONOTONICITY_VIOLATION")
                    for name in previous["thresholdQuality"]:
                        if previous["thresholdQuality"][name] == OUTCOME_QUALITY_COMPLETE and previous[name] is not None:
                            if current["thresholdQuality"][name] != OUTCOME_QUALITY_COMPLETE or current[name] != previous[name]:
                                raise CanonicalOutcomeIntegrityError("HORIZON_THRESHOLD_FIRST_TOUCH_CHANGED")
                    for family in previous["barriers"]:
                        prev_barrier = previous["barriers"][family]
                        cur_barrier = current["barriers"][family]
                        prev_label = prev_barrier["label"]
                        if prev_barrier["coverageQuality"] == OUTCOME_QUALITY_COMPLETE and prev_label in {
                            "TP2_FIRST", "SL2_FIRST", "TP3_FIRST", "SL3_FIRST", "AMBIGUOUS_SAME_BAR",
                        }:
                            if cur_barrier["coverageQuality"] != OUTCOME_QUALITY_COMPLETE or cur_barrier["label"] != prev_label:
                                raise CanonicalOutcomeIntegrityError("HORIZON_BARRIER_LABEL_CHANGED")
                            if cur_barrier["firstTouchBarCloseBoundaryMs"] != prev_barrier["firstTouchBarCloseBoundaryMs"]:
                                raise CanonicalOutcomeIntegrityError("HORIZON_BARRIER_FIRST_TOUCH_CHANGED")
                previous = current


def build_canonical_lifecycle_outcome_rows(
    *, repository: PostEntryTrackerRepository, dataset_id: str,
    stage4_rows: Sequence[Mapping], universal_rows: Sequence[Mapping],
    source15m_artifact_sha256: str, source5m_artifact_sha256: str,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    if not isinstance(repository, PostEntryTrackerRepository):
        raise TypeError("repository PostEntryTrackerRepository olmalıdır.")
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 datasetId non-empty olmalıdır.")
    stage4_groups = _group_source_rows(stage4_rows, source_name="Stage4")
    universal_groups = _group_source_rows(universal_rows, source_name="Universal5m")
    tracker_ids = {tracker.lifecycle_id for tracker in repository.all()}
    stage4_ids = set(stage4_groups)
    universal_ids = set(universal_groups)
    if not (tracker_ids == stage4_ids == universal_ids):
        raise CanonicalOutcomeIntegrityError(
            "PHASE3_LIFECYCLE_UNIVERSE_MISMATCH "
            f"tracker={sorted(tracker_ids)} stage4={sorted(stage4_ids)} universal={sorted(universal_ids)}"
        )

    rows: list[dict[str, object]] = []
    for tracker in repository.all():
        lifecycle_id = tracker.lifecycle_id
        stage_rows = stage4_groups[lifecycle_id]
        five_rows = universal_groups[lifecycle_id]
        tracker_anchor = _anchor_from_tracker(tracker)
        stage_anchor = _anchor_from_stage4(stage_rows)
        universal_anchor = _anchor_from_universal(five_rows)
        _assert_anchor_equality(tracker_anchor, stage_anchor, universal_anchor)
        entry_time = tracker.entry_time_ms
        entry_price = float(tracker.entry_price)
        stage4_bars = {
            int(row["analysisTimeMs"]): _normalize_stage4_outcome_bar(row)
            for row in stage_rows if int(row["analysisTimeMs"]) > entry_time
        }
        universal_bars = {
            int(row["analysisTimeMs"]): _normalize_universal_outcome_bar(row)
            for row in five_rows if int(row["analysisTimeMs"]) > entry_time
        }
        _validate_cross_resolution_ohlc(
            entry_time_ms=entry_time, stage4_bars=stage4_bars, universal_bars=universal_bars,
        )
        for horizon in CANONICAL_OUTCOME_HORIZONS_MINUTES:
            record = {
                "schemaVersion": CANONICAL_OUTCOME_SCHEMA_VERSION,
                "engineVersion": CANONICAL_OUTCOME_ENGINE_VERSION,
                "labelDefinitionVersion": CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION,
                "outcomeRecordId": _canonical_outcome_record_id(dataset_id, lifecycle_id, horizon),
                "datasetId": dataset_id,
                "lifecycleId": lifecycle_id,
                "symbol": tracker.symbol,
                "sourceDirection": tracker.source_direction,
                "entryTimeMs": entry_time,
                "entryPrice": entry_price,
                "outcomeHorizonMinutes": horizon,
                "outcomeHorizonEndMs": entry_time + horizon * MINUTE_MS,
                "source15mArtifactSha256": source15m_artifact_sha256,
                "source5mArtifactSha256": source5m_artifact_sha256,
                "source1mArtifactSha256": None,
                "outcome15m": _build_resolution_outcome(
                    resolution="15m", interval_minutes=15, entry_time_ms=entry_time,
                    entry_price=entry_price, horizon_minutes=horizon, bars_by_boundary=stage4_bars,
                ),
                "outcome5m": _build_resolution_outcome(
                    resolution="5m", interval_minutes=5, entry_time_ms=entry_time,
                    entry_price=entry_price, horizon_minutes=horizon, bars_by_boundary=universal_bars,
                ),
                "outcome1m": _unavailable_resolution(resolution="1m", expected_bar_count=horizon),
            }
            validate_canonical_lifecycle_outcome_record(record)
            rows.append(record)
    validate_canonical_outcome_horizon_consistency(rows)
    return rows, {
        "trackerLifecycleIds": sorted(tracker_ids),
        "stage4LifecycleIds": sorted(stage4_ids),
        "universal5mLifecycleIds": sorted(universal_ids),
        "phase3LifecycleIds": sorted({row["lifecycleId"] for row in rows}),
    }


def _canonical_outcome_summary(
    *, rows: Sequence[Mapping], universe_metadata: Mapping, dataset_id: str,
    source15m_sha: str, source5m_sha: str, source1m_sha: str | None,
    outcome_path: Path,
) -> dict[str, object]:
    phase3_ids = set(universe_metadata["phase3LifecycleIds"])
    coverage = {
        resolution: {quality: 0 for quality in CANONICAL_OUTCOME_QUALITY_VALUES}
        for resolution in CANONICAL_OUTCOME_RESOLUTIONS
    }
    barrier_counts: dict[str, dict[str, int]] = {
        resolution: {} for resolution in CANONICAL_OUTCOME_RESOLUTIONS
    }
    for row in rows:
        for resolution_key, short in (("outcome15m", "15m"), ("outcome5m", "5m"), ("outcome1m", "1m")):
            outcome = row[resolution_key]
            coverage[short][outcome["coverageQuality"]] += 1
            for family, barrier in outcome["barriers"].items():
                label = barrier["label"] or "NULL"
                key = f"{row['outcomeHorizonMinutes']}m:{family}:{label}"
                barrier_counts[short][key] = barrier_counts[short].get(key, 0) + 1
    summary = {
        "schemaVersion": CANONICAL_OUTCOME_SCHEMA_VERSION,
        "engineVersion": CANONICAL_OUTCOME_ENGINE_VERSION,
        "labelDefinitionVersion": CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION,
        "datasetId": dataset_id,
        "trackerLifecycleCount": len(universe_metadata["trackerLifecycleIds"]),
        "stage4LifecycleCount": len(universe_metadata["stage4LifecycleIds"]),
        "universal5mLifecycleCount": len(universe_metadata["universal5mLifecycleIds"]),
        "phase3LifecycleCount": len(phase3_ids),
        "expectedRecordCount": len(phase3_ids) * len(CANONICAL_OUTCOME_HORIZONS_MINUTES),
        "persistedRecordCount": len(rows),
        "lifecycleUniverseHash": hashlib.sha256("\n".join(sorted(phase3_ids)).encode("utf-8")).hexdigest(),
        "source15mArtifactSha256": source15m_sha,
        "source5mArtifactSha256": source5m_sha,
        "source1mArtifactSha256": source1m_sha,
        "canonicalOutcomeArtifactSha256": sha256_file(outcome_path),
        "coverageQualityCounts": coverage,
        "barrierLabelCounts": barrier_counts,
        "apiRequestCount": 0,
        "resolutionContract": "15m/5m/1m results remain separate; no cross-resolution overwrite",
        "sameBarContract": "TP and SL in same source bar => AMBIGUOUS_SAME_BAR; no intrabar order inference",
        "horizonContract": "[entryTimeMs, outcomeHorizonEndMs); no post-horizon candle allowed",
        "metricObservabilityContract": (
            "endpoint close may remain exact with intermediate gaps; excursion requires full high/low horizon; "
            "threshold/barrier first-touch remains exact when prefix through proving bar is complete"
        ),
    }
    if summary["persistedRecordCount"] != summary["expectedRecordCount"]:
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 record coverage incomplete.")
    return summary


def run_canonical_lifecycle_outcome_pass(*, run_dir: str | Path, rebuild: bool = True) -> dict[str, object]:
    root = Path(run_dir)
    metadata_path = root / "run_metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CanonicalOutcomeIntegrityError(f"Canonical Phase3 run_metadata okunamadı: {error}") from error
    if not isinstance(metadata, Mapping):
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 run_metadata dict olmalıdır.")
    dataset_id = metadata.get("datasetId")
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 datasetId non-empty olmalıdır.")

    state_store = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
    repository = state_store.load()
    if not repository.all():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 tracker universe boş olamaz.")

    feature_path = root / FEATURE_PATH_FILENAME
    raw_path = root / MARKET_STRUCTURE_RAW_FILENAME
    stage4_rows, _ = load_and_validate_stage4_inputs(feature_path, raw_path)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    source15m_sha = sha256_file(feature_path)
    source5m_path = root / UNIVERSAL_5M_PATH_RELATIVE
    source5m_sha = sha256_file(source5m_path)
    source_hashes_before = {"15m": source15m_sha, "5m": source5m_sha}

    generated, universe = build_canonical_lifecycle_outcome_rows(
        repository=repository, dataset_id=dataset_id, stage4_rows=stage4_rows,
        universal_rows=universal_rows, source15m_artifact_sha256=source15m_sha,
        source5m_artifact_sha256=source5m_sha,
    )
    outcome_path = root / CANONICAL_LIFECYCLE_OUTCOMES_FILENAME
    validator = validate_canonical_lifecycle_outcome_record
    if rebuild:
        tmp_path = outcome_path.with_suffix(outcome_path.suffix + ".rebuild")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
            store = CanonicalLifecycleOutcomeArtifactStore(tmp_path, validator=validator)
            store.append_many(generated)
            os.replace(tmp_path, outcome_path)
            fsync_parent_directory(outcome_path)
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
    else:
        store = CanonicalLifecycleOutcomeArtifactStore(outcome_path, validator=validator)
        expected_ids = {row["outcomeRecordId"] for row in generated}
        extra = set(store.keys()) - expected_ids
        if extra:
            raise CanonicalOutcomeIntegrityError(f"Canonical outcome stale extra IDs: {sorted(extra)}")
        store.append_many(generated)

    durable_store = CanonicalLifecycleOutcomeArtifactStore(outcome_path, validator=validator)
    durable = durable_store.payloads_in_file_order()
    if [_canonical_json(row) for row in durable] != [_canonical_json(row) for row in generated]:
        raise CanonicalOutcomeIntegrityError("Canonical outcome durable rows generated rows ile exact uyuşmuyor.")
    validate_canonical_outcome_horizon_consistency(durable)
    source_hashes_after = {"15m": sha256_file(feature_path), "5m": sha256_file(source5m_path)}
    if source_hashes_before != source_hashes_after:
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 source causal artifacts mutate edildi.")
    summary = _canonical_outcome_summary(
        rows=durable, universe_metadata=universe, dataset_id=dataset_id,
        source15m_sha=source15m_sha, source5m_sha=source5m_sha, source1m_sha=None,
        outcome_path=outcome_path,
    )
    summary_path = root / CANONICAL_LIFECYCLE_OUTCOMES_SUMMARY_FILENAME
    write_json_atomic(summary_path, summary)
    validate_canonical_lifecycle_outcome_summary(summary, rows=durable, outcome_path=outcome_path)
    return summary


def validate_canonical_lifecycle_outcome_summary(
    summary: Mapping, *, rows: Sequence[Mapping], outcome_path: str | Path,
) -> None:
    required = {
        "schemaVersion", "engineVersion", "labelDefinitionVersion", "datasetId",
        "trackerLifecycleCount", "stage4LifecycleCount", "universal5mLifecycleCount",
        "phase3LifecycleCount", "expectedRecordCount", "persistedRecordCount",
        "lifecycleUniverseHash", "source15mArtifactSha256", "source5mArtifactSha256",
        "source1mArtifactSha256", "canonicalOutcomeArtifactSha256",
        "coverageQualityCounts", "barrierLabelCounts", "apiRequestCount",
        "resolutionContract", "sameBarContract", "horizonContract",
        "metricObservabilityContract",
    }
    if not isinstance(summary, Mapping) or set(summary) != required:
        raise ValueError("Canonical outcome summary contract bozuk.")
    if summary["schemaVersion"] != CANONICAL_OUTCOME_SCHEMA_VERSION or summary["engineVersion"] != CANONICAL_OUTCOME_ENGINE_VERSION or summary["labelDefinitionVersion"] != CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION:
        raise ValueError("Canonical outcome summary version contract bozuk.")
    dataset_id = summary["datasetId"]
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise ValueError("Canonical outcome summary datasetId non-empty olmalıdır.")
    validate_canonical_outcome_horizon_consistency(rows)
    row_datasets = {row["datasetId"] for row in rows}
    if row_datasets != {dataset_id}:
        raise ValueError("Canonical outcome summary datasetId durable rows ile uyuşmuyor.")
    lifecycle_ids = {row["lifecycleId"] for row in rows}
    expected_records = len(lifecycle_ids) * len(CANONICAL_OUTCOME_HORIZONS_MINUTES)
    if summary["phase3LifecycleCount"] != len(lifecycle_ids) or summary["expectedRecordCount"] != expected_records or summary["persistedRecordCount"] != len(rows):
        raise ValueError("Canonical outcome summary count contract bozuk.")
    if not (
        summary["trackerLifecycleCount"] == summary["stage4LifecycleCount"] ==
        summary["universal5mLifecycleCount"] == summary["phase3LifecycleCount"]
    ):
        raise ValueError("Canonical outcome summary lifecycle universe equality bozuk.")
    expected_universe_hash = hashlib.sha256("\n".join(sorted(lifecycle_ids)).encode("utf-8")).hexdigest()
    if summary["lifecycleUniverseHash"] != expected_universe_hash:
        raise ValueError("Canonical outcome summary lifecycleUniverseHash uyuşmuyor.")
    if summary["canonicalOutcomeArtifactSha256"] != sha256_file(outcome_path):
        raise ValueError("Canonical outcome summary artifact SHA uyuşmuyor.")
    if summary["apiRequestCount"] != 0:
        raise ValueError("Canonical Phase3 apiRequestCount sıfır olmalıdır.")
    for row in rows:
        if row["source15mArtifactSha256"] != summary["source15mArtifactSha256"] or row["source5mArtifactSha256"] != summary["source5mArtifactSha256"] or row["source1mArtifactSha256"] != summary["source1mArtifactSha256"]:
            raise ValueError("Canonical outcome summary source SHA rows ile uyuşmuyor.")


def _persisted_phase3_anchor_from_records(records: Sequence[Mapping]) -> dict[str, object]:
    if len(records) != len(CANONICAL_OUTCOME_HORIZONS_MINUTES):
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 lifecycle exact 6 persisted horizon record gerektirir.")
    horizons = {record.get("outcomeHorizonMinutes") for record in records}
    if horizons != set(CANONICAL_OUTCOME_HORIZONS_MINUTES):
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 persisted horizon set contract bozuk.")
    first = records[0]
    anchor = {
        "lifecycleId": first.get("lifecycleId"), "symbol": first.get("symbol"),
        "sourceDirection": first.get("sourceDirection"), "entryTimeMs": first.get("entryTimeMs"),
        "entryPrice": first.get("entryPrice"),
    }
    for record in records[1:]:
        for field in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
            left = anchor.get(field)
            right = record.get(field)
            if field == "entryPrice":
                try:
                    equal = float(left) == float(right)
                except (TypeError, ValueError):
                    equal = False
            else:
                equal = left == right
            if not equal:
                raise CanonicalOutcomeIntegrityError(
                    f"PHASE3_PERSISTED_ANCHOR_INCONSISTENT {field}: first={left!r} current={right!r}"
                )
    return anchor


def _validate_persisted_canonical_outcome_authority(
    *, root: Path, rows: Sequence[Mapping],
) -> dict[str, object]:
    # Durable Phase3 rows are never self-authoritative.  Rebind them to the
    # canonical lifecycle state and causal source artifacts on every official load.
    metadata_path = root / "run_metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CanonicalOutcomeIntegrityError(f"Canonical Phase3 run_metadata okunamadı: {error}") from error
    if not isinstance(metadata, Mapping):
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 run_metadata dict olmalıdır.")
    dataset_id = metadata.get("datasetId")
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 datasetId non-empty olmalıdır.")
    row_dataset_ids = {row.get("datasetId") for row in rows}
    if row_dataset_ids != {dataset_id}:
        raise CanonicalOutcomeIntegrityError(
            f"PHASE3_PERSISTED_DATASET_MISMATCH metadata={dataset_id!r} rows={sorted(map(str, row_dataset_ids))}"
        )

    state_store = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
    repository = state_store.load()
    if not repository.all():
        raise CanonicalOutcomeIntegrityError("Canonical Phase3 tracker universe boş olamaz.")

    feature_path = root / FEATURE_PATH_FILENAME
    raw_path = root / MARKET_STRUCTURE_RAW_FILENAME
    stage4_rows, _ = load_and_validate_stage4_inputs(feature_path, raw_path)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    stage4_groups = _group_source_rows(stage4_rows, source_name="Stage4")
    universal_groups = _group_source_rows(universal_rows, source_name="Universal5m")

    persisted_groups: dict[str, list[Mapping]] = {}
    for row in rows:
        lifecycle_id = row.get("lifecycleId")
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            raise CanonicalOutcomeIntegrityError("Canonical Phase3 persisted lifecycleId invalid.")
        persisted_groups.setdefault(lifecycle_id, []).append(row)
    for lifecycle_rows in persisted_groups.values():
        lifecycle_rows.sort(key=lambda item: int(item["outcomeHorizonMinutes"]))

    tracker_ids = {tracker.lifecycle_id for tracker in repository.all()}
    stage4_ids = set(stage4_groups)
    universal_ids = set(universal_groups)
    phase3_ids = set(persisted_groups)
    if not (tracker_ids == stage4_ids == universal_ids == phase3_ids):
        raise CanonicalOutcomeIntegrityError(
            "PHASE3_PERSISTED_LIFECYCLE_UNIVERSE_MISMATCH "
            f"tracker={sorted(tracker_ids)} stage4={sorted(stage4_ids)} "
            f"universal={sorted(universal_ids)} phase3={sorted(phase3_ids)}"
        )

    actual_source15m_sha = sha256_file(feature_path)
    actual_source5m_sha = sha256_file(root / UNIVERSAL_5M_PATH_RELATIVE)
    for tracker in repository.all():
        lifecycle_id = tracker.lifecycle_id
        persisted_anchor = _persisted_phase3_anchor_from_records(persisted_groups[lifecycle_id])
        tracker_anchor = _anchor_from_tracker(tracker)
        stage4_anchor = _anchor_from_stage4(stage4_groups[lifecycle_id])
        universal_anchor = _anchor_from_universal(universal_groups[lifecycle_id])
        _assert_anchor_equality(tracker_anchor, stage4_anchor, universal_anchor)
        for field in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
            left = persisted_anchor.get(field)
            right = tracker_anchor.get(field)
            if field == "entryPrice":
                try:
                    equal = float(left) == float(right)
                except (TypeError, ValueError):
                    equal = False
            else:
                equal = left == right
            if not equal:
                raise CanonicalOutcomeIntegrityError(
                    f"PHASE3_PERSISTED_ANCHOR_MISMATCH {field}: phase3={left!r} tracker={right!r}"
                )
        for record in persisted_groups[lifecycle_id]:
            if record.get("source15mArtifactSha256") != actual_source15m_sha:
                raise CanonicalOutcomeIntegrityError(
                    "PHASE3_SOURCE15M_SHA_MISMATCH persisted source15mArtifactSha256 canonical Stage4 logical SHA ile uyuşmuyor."
                )
            if record.get("source5mArtifactSha256") != actual_source5m_sha:
                raise CanonicalOutcomeIntegrityError(
                    "PHASE3_SOURCE5M_SHA_MISMATCH persisted source5mArtifactSha256 canonical Universal5m logical SHA ile uyuşmuyor."
                )

    validate_canonical_outcome_horizon_consistency(rows)
    return {
        "datasetId": dataset_id,
        "trackerLifecycleIds": sorted(tracker_ids),
        "stage4LifecycleIds": sorted(stage4_ids),
        "universal5mLifecycleIds": sorted(universal_ids),
        "phase3LifecycleIds": sorted(phase3_ids),
        "source15mArtifactSha256": actual_source15m_sha,
        "source5mArtifactSha256": actual_source5m_sha,
    }


def load_and_validate_canonical_lifecycle_outcome_outputs(
    *, run_dir: str | Path,
) -> tuple[list[dict], dict]:
    root = Path(run_dir)
    outcome_path = root / CANONICAL_LIFECYCLE_OUTCOMES_FILENAME
    store = CanonicalLifecycleOutcomeArtifactStore(
        outcome_path, validator=validate_canonical_lifecycle_outcome_record,
    )
    rows = store.payloads_in_file_order()

    # Authoritative revalidation deliberately happens before summary parsing.
    # A tampered summary can never legitimize stale/tampered durable Phase3 rows.
    authority = _validate_persisted_canonical_outcome_authority(root=root, rows=rows)

    summary_path = root / CANONICAL_LIFECYCLE_OUTCOMES_SUMMARY_FILENAME
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CanonicalOutcomeIntegrityError(f"Canonical outcome summary okunamadı: {error}") from error
    validate_canonical_lifecycle_outcome_summary(summary, rows=rows, outcome_path=outcome_path)
    if summary.get("datasetId") != authority["datasetId"]:
        raise CanonicalOutcomeIntegrityError("Canonical outcome summary datasetId authoritative run_metadata ile uyuşmuyor.")
    if summary.get("source15mArtifactSha256") != authority["source15mArtifactSha256"]:
        raise CanonicalOutcomeIntegrityError("Canonical outcome summary Stage4 logical source SHA ile uyuşmuyor.")
    if summary.get("source5mArtifactSha256") != authority["source5mArtifactSha256"]:
        raise CanonicalOutcomeIntegrityError("Canonical outcome summary Universal5m logical source SHA ile uyuşmuyor.")
    return rows, summary
