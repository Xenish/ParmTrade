"""Stage-6 offline future research label generation.

This module intentionally consumes future Stage-4/Stage-5 rows.  Its output is
research ground truth only and must never be imported by Stage 0-5 runtime code.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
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
)
from .label_math import close_returns, first_threshold_hit, future_excursion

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
        with path.open("r", encoding="utf-8") as handle:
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
    if record["schemaVersion"] != POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION or record["engineVersion"] != POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION:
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
    if summary["schemaVersion"] != POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION or summary["engineVersion"] != POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION:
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
    if _canonical_json(summary) != _canonical_json(expected_summary):
        raise PostEntryFutureLabelIntegrityError(
            "Future-label summary durable label rows'dan yeniden türetilen canonical summary ile uyuşmuyor."
        )
    return rows, summary
