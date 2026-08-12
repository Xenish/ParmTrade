"""Stage 20 benchmark aggregation and cross-run profile comparison helpers.

Single adaptive/fixed runs describe only the profile(s) observed in that run. A
trusted recommendation is produced exclusively by comparing clean fixed-profile
runs with identical workload and zero result regression.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from pathlib import Path
from typing import Any, Mapping, Sequence

QUOTA_BENCHMARK_VERSION = "1.3"
PROFILE_COMPARISON_VERSION = "1.2"

SCAN_ONLY = "SCAN_ONLY"
EVALUATION_ONLY = "EVALUATION_ONLY"
FULL_RUN = "FULL_RUN"
BENCHMARK_SCOPES = frozenset({SCAN_ONLY, EVALUATION_ONLY, FULL_RUN})
BENCHMARK_SCAN_ONLY = SCAN_ONLY
BENCHMARK_EVALUATION_ONLY = EVALUATION_ONLY
BENCHMARK_FULL_RUN = FULL_RUN

PROFILE_ORDER = ("P0", "P1", "P2", "P3")
MIN_INCREMENTAL_SPEEDUP_PCT = 5.0
CALIBRATION_POINT_COUNT = 6
FINAL_POINT_COUNT = 97
CALIBRATION_MEANINGFUL_SPEEDUP_PCT = 15.0
FINAL_MEANINGFUL_SPEEDUP_PCT = 10.0
CUSTOM_MEANINGFUL_SPEEDUP_PCT = 10.0
POST_ENTRY_WORKER3_MIN_SPEEDUP_PCT = 40.0
POST_ENTRY_WORKER4_MIN_INCREMENTAL_SPEEDUP_PCT = 5.0
POST_ENTRY_PARITY_FILES = (
    "post_entry_feature_path.jsonl",
    "post_entry_market_structure_raw.jsonl",
    "post_entry_tracker_state.json",
    "post_entry_collection_summary.json",
    "post_entry_collection_progress.json",
)


class ProfileComparisonError(ValueError):
    """Raised when fixed-profile runs cannot be compared scientifically."""


def normalize_scope(value: str | None) -> str:
    value = (value or FULL_RUN).strip().upper().replace("-", "_")
    if value not in BENCHMARK_SCOPES:
        raise ValueError(f"Geçersiz benchmark scope: {value}")
    return value


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * pct
    lower = int(pos)
    upper = min(len(ordered) - 1, lower + 1)
    fraction = pos - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _point_wall_duration(row: Mapping[str, Any]) -> float | None:
    for field in ("pointWallDurationSeconds", "pointDurationSeconds"):
        value = row.get(field)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def classify_bottleneck(
    *, telemetry_summary: Mapping[str, Any], timeline: list[Mapping[str, Any]]
) -> str:
    errors = telemetry_summary.get("errors", {})
    if int(errors.get("http429") or 0) or int(errors.get("http418") or 0):
        return "UNSTABLE"
    general = telemetry_summary.get("generalWeight", {})
    peak = general.get("peakUtilizationPct")
    queue_wait = telemetry_summary.get("parallelism", {}).get(
        "averageQueueWaitMs"
    )
    network = telemetry_summary.get("network", {})
    if isinstance(peak, (int, float)) and peak >= 80 and (queue_wait or 0) > 0:
        return "QUOTA_LIMITED"
    durations = [
        duration
        for row in timeline
        if row.get("status") == "COMPLETED"
        and (duration := _point_wall_duration(row)) is not None
    ]
    stage_totals = {
        "ticker": sum(
            float(row.get("summary", {}).get("tickerStageDurationSeconds") or 0)
            for row in timeline
        ),
        "phase1": sum(
            float(row.get("summary", {}).get("phase1StageDurationSeconds") or 0)
            for row in timeline
        ),
        "funding": sum(
            float(row.get("summary", {}).get("fundingStageDurationSeconds") or 0)
            for row in timeline
        ),
        "phase2": sum(
            float(row.get("summary", {}).get("analysisStageDurationSeconds") or 0)
            for row in timeline
        ),
    }
    serial_total = sum(
        float(row.get(field) or 0)
        for row in timeline
        for field in (
            "lifecycleRebuildDurationSeconds",
            "candidateVariantRebuildDurationSeconds",
            "paretoSelectionRebuildDurationSeconds",
            "snapshotRebuildDurationSeconds",
            "tpSlRebuildDurationSeconds",
            "checkpointDurationSeconds",
        )
    )
    if durations and (
        sum(stage_totals.values()) + serial_total < sum(durations) * 0.5
        or serial_total > sum(durations) * 0.5
    ):
        return "SERIAL_SECTION_LIMITED"
    if (peak or 0) < 50 and (network.get("p95LatencyMs") or 0) > 1000:
        return "NETWORK_LIMITED"
    if (peak or 0) < 50 and (queue_wait or 0) <= 1:
        return "DEMAND_LIMITED"
    return "CPU_LIMITED"


def _point_attempt_rows(
    timeline: list[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    attempts: list[Mapping[str, Any]] = []
    for row in timeline:
        for prior in row.get("retryAttemptHistory", []) or []:
            if isinstance(prior, Mapping):
                attempts.append(prior)
        attempts.append(row)
    return attempts


def _profile_benchmark_stats(timeline: list[Mapping[str, Any]]) -> dict[str, Any]:
    stats: dict[str, dict[str, Any]] = {}
    for row in _point_attempt_rows(timeline):
        profile = str(row.get("parallelProfile") or "UNKNOWN")
        item = stats.setdefault(
            profile,
            {
                "pointCount": 0,
                "completedPointCount": 0,
                "failedPointCount": 0,
                "healthyCompletedPointCount": 0,
                "pointWallDurationsSeconds": [],
                "scanDurationsSeconds": [],
                "requestCount": 0,
                "estimatedWeight": 0,
                "maxPeakUtilizationPct": None,
                "http429Count": 0,
                "http418Count": 0,
                "fallbackCount": 0,
            },
        )
        item["pointCount"] += 1
        status = row.get("status")
        if status == "COMPLETED":
            item["completedPointCount"] += 1
        elif status == "FAILED":
            item["failedPointCount"] += 1
        wall_duration = _point_wall_duration(row)
        if wall_duration is not None:
            item["pointWallDurationsSeconds"].append(wall_duration)
        scan_duration = row.get("scanDurationSeconds")
        if not isinstance(scan_duration, (int, float)):
            scan_duration = row.get("pointDurationSeconds")
        if isinstance(scan_duration, (int, float)):
            item["scanDurationsSeconds"].append(float(scan_duration))
        quota = row.get("apiQuota", {})
        item["requestCount"] += int(quota.get("requestCount") or 0)
        item["estimatedWeight"] += int(quota.get("estimatedWeight") or 0)
        item["http429Count"] += int(quota.get("http429Count") or 0)
        item["http418Count"] += int(quota.get("http418Count") or 0)
        peak = quota.get("peakUtilizationPct")
        if isinstance(peak, (int, float)):
            item["maxPeakUtilizationPct"] = max(
                float(peak), float(item["maxPeakUtilizationPct"] or 0.0)
            )
        decision = row.get("profileDecision", {})
        if decision.get("action") in {"FALLBACK", "HOLD_AT_MINIMUM"}:
            item["fallbackCount"] += 1
        unhealthy = (
            status != "COMPLETED"
            or int(quota.get("http429Count") or 0) > 0
            or int(quota.get("http418Count") or 0) > 0
            or decision.get("action") in {"FALLBACK", "HOLD_AT_MINIMUM"}
        )
        if not unhealthy:
            item["healthyCompletedPointCount"] += 1
    for item in stats.values():
        wall = item.pop("pointWallDurationsSeconds")
        scan = item.pop("scanDurationsSeconds")
        item["totalPointWallDurationSeconds"] = round(sum(wall), 6)
        item["averagePointWallDurationSeconds"] = (
            statistics.mean(wall) if wall else None
        )
        item["medianPointWallDurationSeconds"] = (
            statistics.median(wall) if wall else None
        )
        item["p95PointWallDurationSeconds"] = _percentile(wall, 0.95)
        item["averageScanDurationSeconds"] = (
            statistics.mean(scan) if scan else None
        )
        # Backward-compatible alias now explicitly uses wall duration.
        item["averagePointDurationSeconds"] = item[
            "averagePointWallDurationSeconds"
        ]
    return stats


def _highest_clean_observed_profile(
    timeline: list[Mapping[str, Any]], profile_controller: Mapping[str, Any]
) -> str:
    stats = _profile_benchmark_stats(timeline)
    tested = [
        profile
        for profile in PROFILE_ORDER
        if stats.get(profile, {}).get("healthyCompletedPointCount", 0) >= 2
        and stats.get(profile, {}).get("failedPointCount", 0) == 0
        and stats.get(profile, {}).get("http429Count", 0) == 0
        and stats.get(profile, {}).get("http418Count", 0) == 0
        and stats.get(profile, {}).get("fallbackCount", 0) == 0
    ]
    if tested:
        return tested[-1]
    seen = [profile for profile in PROFILE_ORDER if profile in stats]
    if seen:
        return seen[0]
    return str(profile_controller.get("currentProfile") or "P0")


def build_parallel_benchmark(
    *,
    scope: str,
    timeline: list[Mapping[str, Any]],
    telemetry_summary: Mapping[str, Any],
    profile_controller: Mapping[str, Any],
    configured_profiles: Mapping[str, Any],
    run_status: str,
    total_duration_seconds: float,
    outcome_duration_seconds: float | None = None,
    tp_sl_duration_seconds: float | None = None,
    post_entry_duration_seconds: float | None = None,
) -> dict[str, Any]:
    scope = normalize_scope(scope)
    point_wall_durations = [
        duration
        for row in timeline
        if row.get("status") == "COMPLETED"
        and (duration := _point_wall_duration(row)) is not None
    ]
    scan_durations = [
        float(row.get("scanDurationSeconds", row.get("pointDurationSeconds")))
        for row in timeline
        if row.get("status") == "COMPLETED"
        and isinstance(
            row.get("scanDurationSeconds", row.get("pointDurationSeconds")),
            (int, float),
        )
    ]
    request_count = int(telemetry_summary.get("requestCount") or 0)
    estimated_weight = int(telemetry_summary.get("estimatedWeight") or 0)
    completed_points = sum(row.get("status") == "COMPLETED" for row in timeline)
    signals = sum(
        int(row.get("summary", {}).get("matchedSymbols") or 0)
        for row in timeline
    )
    classification = classify_bottleneck(
        telemetry_summary=telemetry_summary, timeline=timeline
    )
    profile_stats = _profile_benchmark_stats(timeline)
    point_attempts = _point_attempt_rows(timeline)
    completed_cost = {
        "requestCount": sum(
            int(row.get("apiQuota", {}).get("requestCount") or 0)
            for row in point_attempts
            if row.get("status") == "COMPLETED"
        ),
        "estimatedWeight": sum(
            int(row.get("apiQuota", {}).get("estimatedWeight") or 0)
            for row in point_attempts
            if row.get("status") == "COMPLETED"
        ),
    }
    failed_cost = {
        "requestCount": sum(
            int(row.get("apiQuota", {}).get("requestCount") or 0)
            for row in point_attempts
            if row.get("status") == "FAILED"
        ),
        "estimatedWeight": sum(
            int(row.get("apiQuota", {}).get("estimatedWeight") or 0)
            for row in point_attempts
            if row.get("status") == "FAILED"
        ),
    }
    observed_candidate = _highest_clean_observed_profile(
        timeline, profile_controller
    )
    return {
        "benchmarkVersion": QUOTA_BENCHMARK_VERSION,
        "scope": scope,
        "runStatus": run_status,
        "classification": classification,
        "totalDurationSeconds": round(float(total_duration_seconds), 3),
        "averagePointDurationSeconds": (
            statistics.mean(point_wall_durations)
            if point_wall_durations
            else None
        ),
        "medianPointDurationSeconds": (
            statistics.median(point_wall_durations)
            if point_wall_durations
            else None
        ),
        "p95PointDurationSeconds": _percentile(point_wall_durations, 0.95),
        "averagePointWallDurationSeconds": (
            statistics.mean(point_wall_durations)
            if point_wall_durations
            else None
        ),
        "medianPointWallDurationSeconds": (
            statistics.median(point_wall_durations)
            if point_wall_durations
            else None
        ),
        "p95PointWallDurationSeconds": _percentile(
            point_wall_durations, 0.95
        ),
        "averageScanDurationSeconds": (
            statistics.mean(scan_durations) if scan_durations else None
        ),
        "pointDurationSource": (
            "pointWallDurationSeconds"
            if any(
                isinstance(row.get("pointWallDurationSeconds"), (int, float))
                for row in timeline
            )
            else "pointDurationSeconds_LEGACY_FALLBACK"
        ),
        "outcomeEvaluationDurationSeconds": outcome_duration_seconds,
        "tpSlEvaluationDurationSeconds": tp_sl_duration_seconds,
        "postEntryCollectionDurationSeconds": post_entry_duration_seconds,
        "completedPointsPerMinute": (
            completed_points / total_duration_seconds * 60
            if total_duration_seconds > 0
            else None
        ),
        "completedPointsPer1000Weight": (
            completed_points / estimated_weight * 1000
            if estimated_weight > 0
            else None
        ),
        "secondsPerPoint": (
            total_duration_seconds / completed_points
            if completed_points
            else None
        ),
        "signalsPer1000Weight": (
            signals / estimated_weight * 1000
            if estimated_weight > 0
            else None
        ),
        "requestCount": request_count,
        "estimatedWeight": estimated_weight,
        "configuredProfiles": configured_profiles,
        "profileController": profile_controller,
        "telemetrySummary": telemetry_summary,
        "profileStats": profile_stats,
        "requestCostByPointStatus": {
            "completed": completed_cost,
            "failed": failed_cost,
        },
        "resultRegressionExpected": 0,
        "recommendedProfile": None,
        "recommendedMode": None,
        "highestCleanObservedProfile": observed_candidate,
        "recommendationQuality": (
            "SINGLE_RUN_NOT_CROSS_PROFILE_VALIDATED"
        ),
        "crossProfileValidationRequired": True,
        "performanceGates": {
            "minimumIncrementalSpeedupPct": MIN_INCREMENTAL_SPEEDUP_PCT,
            "calibration6PointMeaningfulSpeedupPct": (
                CALIBRATION_MEANINGFUL_SPEEDUP_PCT
            ),
            "final97PointMeaningfulSpeedupPct": (
                FINAL_MEANINGFUL_SPEEDUP_PCT
            ),
        },
        "adaptiveModeReady": False,
        "reasons": [
            f"Highest clean profile observed inside this run: {observed_candidate}",
            "A single/adaptive run is not a cross-profile runtime benchmark.",
            "Use quota_benchmark.py --compare-runs with identical fixed-profile runs.",
        ],
    }


_VOLATILE_RESULT_KEYS = frozenset(
    {
        "scannedAt",
        "evaluatedAt",
        "lastEvaluationAttemptAt",
        "lastEvaluationError",
        "parallelProfile",
        "parallelExecution",
        "apiQuota",
        "profileDecision",
        "retryAttemptHistory",
        "pointDurationSeconds",
        "scanDurationSeconds",
        "pointWallDurationSeconds",
        "lifecycleRebuildDurationSeconds",
        "snapshotRebuildDurationSeconds",
        "tpSlRebuildDurationSeconds",
        "checkpointDurationSeconds",
        "postPointProcessingDurationSeconds",
        "requestCounts",
        "tickerStageDurationSeconds",
        "phase1StageDurationSeconds",
        "fundingStageDurationSeconds",
        "analysisStageDurationSeconds",
    }
)


def _canonical_result_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_result_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key) not in _VOLATILE_RESULT_KEYS
            and str(key) != "codeCommitSha"
        }
    if isinstance(value, list):
        return [_canonical_result_value(item) for item in value]
    return value


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _load_jsonl(path: Path) -> list[Any]:
    if not path.exists():
        return []
    result = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            result.append(json.loads(line))
    return result


def _sha256_json(value: Any) -> str:
    payload = json.dumps(
        _canonical_result_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _post_entry_parity_hashes(run_dir: Path) -> dict[str, str | None]:
    return {
        name: _file_sha256(run_dir / name)
        for name in POST_ENTRY_PARITY_FILES
    }


def _run_result_fingerprint(run_dir: Path) -> str:
    timeline = _load_jsonl(run_dir / "timeline.jsonl")
    semantic_timeline = [
        {
            "effectiveTimeUtc": row.get("effectiveTimeUtc"),
            "status": row.get("status"),
            "summary": row.get("summary"),
            "rejectionSummary": row.get("rejectionSummary"),
            "matchedResults": row.get("matchedResults"),
            "uncertainSymbols": row.get("uncertainSymbols"),
            "lifecycleEvents": row.get("lifecycleEvents"),
        }
        for row in timeline
    ]
    semantic = {
        "timeline": semantic_timeline,
        "lifecycleHistory": _load_json(
            run_dir / "lifecycle_history.json", {"signals": []}
        ),
        "snapshotOutcomes": _load_jsonl(
            run_dir / "snapshot_outcomes.jsonl"
        ),
        "lifecycleTpSl": _load_jsonl(
            run_dir / "lifecycle_tp_sl_simulations.jsonl"
        ),
        "snapshotTpSl": _load_jsonl(
            run_dir / "snapshot_tp_sl_simulations.jsonl"
        ),
        "postEntryArtifactHashes": _post_entry_parity_hashes(run_dir),
    }
    return _sha256_json(semantic)


def _source_workload_fingerprint(run_dir: Path) -> str:
    timeline = _load_jsonl(run_dir / "timeline.jsonl")
    workload = [
        {
            "effectiveTimeUtc": row.get("effectiveTimeUtc"),
            "status": row.get("status"),
            "activeSymbols": (row.get("summary") or {}).get("activeSymbols"),
            "volumeCandidateSymbols": (row.get("summary") or {}).get(
                "volumeCandidateSymbols"
            ),
            "phase1PassedSymbols": (row.get("summary") or {}).get(
                "phase1PassedSymbols"
            ),
            "preOiEligibleSymbols": (row.get("summary") or {}).get(
                "preOiEligibleSymbols"
            ),
        }
        for row in timeline
    ]
    return _sha256_json(workload)


def _required_invariants(metadata: Mapping[str, Any]) -> dict[str, Any]:
    model = metadata.get("modelMetadata") or {}
    return {
        "effectiveFromUtc": metadata.get("effectiveFromUtc"),
        "effectiveToUtc": metadata.get("effectiveToUtc"),
        "stepMinutes": metadata.get("stepMinutes"),
        "pointCount": metadata.get("pointCount"),
        "benchmarkScope": metadata.get("benchmarkScope"),
        "configHash": model.get("configHash"),
        "decisionMode": model.get("decisionMode"),
        "paretoSelectionEngineVersion": metadata.get(
            "paretoSelectionEngineVersion"
        ),
        "paretoSelectionConfigHash": metadata.get(
            "paretoSelectionConfigHash"
        ),
    }


def _profile_from_metadata(metadata: Mapping[str, Any]) -> str:
    parallel = metadata.get("parallelExecution") or {}
    profile = parallel.get("profileName") or metadata.get("parallelProfile")
    if profile not in PROFILE_ORDER:
        raise ProfileComparisonError(
            f"Fixed-profile run geçerli P0/P1/P2/P3 profile taşımıyor: {profile}"
        )
    return str(profile)


def _load_profile_run(run_dir: Path | str) -> dict[str, Any]:
    run_dir = Path(run_dir).resolve()
    metadata = _load_json(run_dir / "run_metadata.json")
    benchmark = _load_json(run_dir / "parallel_benchmark.json")
    telemetry = _load_json(run_dir / "api_quota_summary.json", {})
    post_entry_telemetry = _load_json(
        run_dir / "post_entry_api_quota_summary.json", {}
    )
    timeline = _load_jsonl(run_dir / "timeline.jsonl")
    if not isinstance(metadata, Mapping) or not isinstance(benchmark, Mapping):
        raise ProfileComparisonError(
            f"Run metadata/parallel benchmark bulunamadı: {run_dir}"
        )
    if metadata.get("status") != "COMPLETED":
        raise ProfileComparisonError(f"Run COMPLETED değil: {run_dir}")
    if int(metadata.get("failedPointCount") or 0) != 0:
        raise ProfileComparisonError(f"Run failed point içeriyor: {run_dir}")
    if metadata.get("quotaMode") != "FIXED_PROFILE":
        raise ProfileComparisonError(
            f"Cross-run karşılaştırma yalnız FIXED_PROFILE kabul eder: {run_dir}"
        )
    profile = _profile_from_metadata(metadata)
    parallel = metadata.get("parallelExecution") or {}
    post_entry_workers = parallel.get("postEntryWorkers")
    if (
        isinstance(post_entry_workers, bool)
        or not isinstance(post_entry_workers, int)
        or not 1 <= post_entry_workers <= 4
    ):
        post_entry_workers = None
    durations = [
        duration
        for row in timeline
        if row.get("status") == "COMPLETED"
        and (duration := _point_wall_duration(row)) is not None
    ]
    errors = telemetry.get("errors") or {}
    general = telemetry.get("generalWeight") or {}
    network = telemetry.get("network") or {}
    total_duration = benchmark.get("totalDurationSeconds")
    if not isinstance(total_duration, (int, float)):
        total_duration = sum(durations)
    post_entry_duration = benchmark.get("postEntryCollectionDurationSeconds")
    if not isinstance(post_entry_duration, (int, float)):
        post_entry_duration = (
            (((metadata.get("finalization") or {}).get("stages") or {}).get(
                "POST_ENTRY_STAGE_4", {}
            )).get("durationSeconds")
        )
    post_entry_summary = post_entry_telemetry.get("telemetrySummary") or {}
    post_entry_errors = post_entry_summary.get("errors") or {}
    post_entry_general = post_entry_summary.get("generalWeight") or {}
    post_entry_network = post_entry_summary.get("network") or {}
    post_entry_parity_hashes = _post_entry_parity_hashes(run_dir)
    return {
        "runDirectory": str(run_dir),
        "runId": metadata.get("runId") or run_dir.name,
        "profile": profile,
        "postEntryWorkers": post_entry_workers,
        "metadata": metadata,
        "invariants": _required_invariants(metadata),
        "sourceWorkloadFingerprint": _source_workload_fingerprint(run_dir),
        "resultFingerprint": _run_result_fingerprint(run_dir),
        "postEntryParityHashes": post_entry_parity_hashes,
        "postEntryQuotaAvailable": bool(
            isinstance(post_entry_telemetry, Mapping)
            and post_entry_telemetry.get("checkpointKind") == "FINAL"
            and isinstance(post_entry_telemetry.get("telemetrySummary"), Mapping)
            and isinstance(post_entry_telemetry.get("requestCounts"), Mapping)
        ),
        "postEntryRequestCounts": dict(
            post_entry_telemetry.get("requestCounts") or {}
        ),
        "metrics": {
            "totalDurationSeconds": float(total_duration),
            "averagePointWallDurationSeconds": (
                statistics.mean(durations) if durations else None
            ),
            "medianPointWallDurationSeconds": (
                statistics.median(durations) if durations else None
            ),
            "p95PointWallDurationSeconds": _percentile(durations, 0.95),
            "peakQuotaUtilizationPct": general.get("peakUtilizationPct"),
            "p95QuotaUtilizationPct": general.get("p95UtilizationPct"),
            "p95LatencyMs": network.get("p95LatencyMs"),
            "retryCount": int(errors.get("retryCount") or 0),
            "http429Count": int(errors.get("http429") or 0),
            "http418Count": int(errors.get("http418") or 0),
            "estimatedWeight": int(telemetry.get("estimatedWeight") or 0),
            "requestCount": int(telemetry.get("requestCount") or 0),
        },
        "postEntryMetrics": {
            "totalDurationSeconds": (
                float(post_entry_duration)
                if isinstance(post_entry_duration, (int, float)) else None
            ),
            "averagePointWallDurationSeconds": None,
            "medianPointWallDurationSeconds": None,
            "p95PointWallDurationSeconds": None,
            "peakQuotaUtilizationPct": post_entry_general.get(
                "peakUtilizationPct"
            ),
            "p95QuotaUtilizationPct": post_entry_general.get(
                "p95UtilizationPct"
            ),
            "p95LatencyMs": post_entry_network.get("p95LatencyMs"),
            "retryCount": int(post_entry_errors.get("retryCount") or 0),
            "http429Count": int(post_entry_errors.get("http429") or 0),
            "http418Count": int(post_entry_errors.get("http418") or 0),
            "estimatedWeight": int(post_entry_summary.get("estimatedWeight") or 0),
            "requestCount": int(post_entry_summary.get("requestCount") or 0),
        },
    }


def _comparison_target(point_count: int, comparison_kind: str) -> tuple[str, float]:
    kind = str(comparison_kind or "AUTO").upper()
    if kind not in {"AUTO", "CALIBRATION", "FINAL", "CUSTOM"}:
        raise ProfileComparisonError(f"Geçersiz comparison kind: {kind}")
    if kind == "AUTO":
        if point_count == CALIBRATION_POINT_COUNT:
            kind = "CALIBRATION"
        elif point_count >= FINAL_POINT_COUNT:
            kind = "FINAL"
        else:
            kind = "CUSTOM"
    target = {
        "CALIBRATION": CALIBRATION_MEANINGFUL_SPEEDUP_PCT,
        "FINAL": FINAL_MEANINGFUL_SPEEDUP_PCT,
        "CUSTOM": CUSTOM_MEANINGFUL_SPEEDUP_PCT,
    }[kind]
    return kind, target


def _aggregate_profile_runs(
    runs: Sequence[Mapping[str, Any]], *, metric_key: str = "metrics"
) -> dict[str, Any]:
    metrics = [run[metric_key] for run in runs]

    def med(field: str) -> float | None:
        values = [
            float(item[field])
            for item in metrics
            if isinstance(item.get(field), (int, float))
        ]
        return statistics.median(values) if values else None

    http429 = sum(int(item.get("http429Count") or 0) for item in metrics)
    http418 = sum(int(item.get("http418Count") or 0) for item in metrics)
    peak = max(
        (
            float(item["peakQuotaUtilizationPct"])
            for item in metrics
            if isinstance(item.get("peakQuotaUtilizationPct"), (int, float))
        ),
        default=None,
    )
    p95_quota = max(
        (
            float(item["p95QuotaUtilizationPct"])
            for item in metrics
            if isinstance(item.get("p95QuotaUtilizationPct"), (int, float))
        ),
        default=None,
    )
    safe = (
        http429 == 0
        and http418 == 0
        and (peak is None or peak <= 90.0)
        and (p95_quota is None or p95_quota <= 85.0)
    )
    return {
        "runCount": len(runs),
        "runIds": [run["runId"] for run in runs],
        "medianTotalDurationSeconds": med("totalDurationSeconds"),
        "averagePointWallDurationSeconds": med(
            "averagePointWallDurationSeconds"
        ),
        "medianPointWallDurationSeconds": med(
            "medianPointWallDurationSeconds"
        ),
        "p95PointWallDurationSeconds": med("p95PointWallDurationSeconds"),
        "peakQuotaUtilizationPct": peak,
        "p95QuotaUtilizationPct": p95_quota,
        "p95LatencyMs": med("p95LatencyMs"),
        "retryCount": sum(int(item.get("retryCount") or 0) for item in metrics),
        "http429Count": http429,
        "http418Count": http418,
        "estimatedWeight": sum(
            int(item.get("estimatedWeight") or 0) for item in metrics
        ),
        "requestCount": sum(
            int(item.get("requestCount") or 0) for item in metrics
        ),
        "safe": safe,
    }


def _compare_post_entry_worker_runs(
    loaded: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    profile = loaded[0]["profile"]
    baseline_invariants = loaded[0]["invariants"]
    baseline_workload = loaded[0]["sourceWorkloadFingerprint"]
    baseline_result = loaded[0]["resultFingerprint"]
    baseline_hashes = loaded[0]["postEntryParityHashes"]
    baseline_request_counts = loaded[0]["postEntryRequestCounts"]
    if any(value is None for value in baseline_hashes.values()):
        raise ProfileComparisonError(
            "Post-entry worker karşılaştırması bütün parity artifact'larını gerektirir."
        )
    for run in loaded:
        if int((run.get("metadata") or {}).get("resumeCount") or 0) != 0:
            raise ProfileComparisonError(
                "Post-entry worker benchmark resume edilmemiş temiz run gerektirir."
            )
        if run["profile"] != profile:
            raise ProfileComparisonError(
                "Post-entry worker karşılaştırmasında scanner profili aynı olmalıdır."
            )
        if run["invariants"] != baseline_invariants:
            raise ProfileComparisonError(
                "Karşılaştırılan worker run invariant'ları eşleşmiyor."
            )
        if run["sourceWorkloadFingerprint"] != baseline_workload:
            raise ProfileComparisonError(
                "Karşılaştırılan worker run source workload fingerprint'i eşleşmiyor."
            )
        if run["resultFingerprint"] != baseline_result:
            raise ProfileComparisonError(
                "Post-entry artifact byte parity sağlanmadı."
            )
        if run["postEntryParityHashes"] != baseline_hashes:
            raise ProfileComparisonError(
                "Post-entry parity artifact hash'leri eşleşmiyor."
            )
        if run["postEntryRequestCounts"] != baseline_request_counts:
            raise ProfileComparisonError(
                "Post-entry request sayaçları worker run'ları arasında eşleşmiyor."
            )
        if not run.get("postEntryQuotaAvailable"):
            raise ProfileComparisonError(
                "Post-entry worker run FINAL research quota artifact'ı taşımıyor."
            )
        duration = run["postEntryMetrics"].get("totalDurationSeconds")
        if not isinstance(duration, (int, float)) or duration <= 0:
            raise ProfileComparisonError(
                "Post-entry worker run Stage-4 duration taşımıyor."
            )

    grouped: dict[int, list[Mapping[str, Any]]] = {}
    for run in loaded:
        workers = run.get("postEntryWorkers")
        if workers is None:
            raise ProfileComparisonError(
                "Post-entry worker run geçerli postEntryWorkers metadata'sı taşımıyor."
            )
        grouped.setdefault(int(workers), []).append(run)
    available = sorted(grouped)
    if len(available) < 2 or 1 not in grouped:
        raise ProfileComparisonError(
            "Worker karşılaştırması workers=1 baseline ve en az bir paralel run gerektirir."
        )
    worker_metrics = {
        worker: _aggregate_profile_runs(
            grouped[worker], metric_key="postEntryMetrics"
        )
        for worker in available
    }
    baseline_duration = worker_metrics[1]["medianTotalDurationSeconds"]
    recommended = 1 if worker_metrics[1]["safe"] else None
    worker3_eligible = False
    comparisons: list[dict[str, Any]] = []
    for worker in available:
        current = worker_metrics[worker]
        current_duration = current["medianTotalDurationSeconds"]
        previous_workers = [value for value in available if value < worker]
        previous = previous_workers[-1] if previous_workers else None
        previous_duration = (
            worker_metrics[previous]["medianTotalDurationSeconds"]
            if previous is not None else None
        )
        speedup_vs_baseline = (
            (baseline_duration - current_duration) / baseline_duration * 100.0
            if baseline_duration and current_duration is not None
            else 0.0 if worker == 1 else None
        )
        speedup_vs_previous = (
            (previous_duration - current_duration) / previous_duration * 100.0
            if previous_duration and current_duration is not None else None
        )
        if worker == 1:
            gate_passed = bool(current["safe"])
        elif worker == 3:
            gate_passed = bool(
                current["safe"]
                and isinstance(speedup_vs_baseline, (int, float))
                and speedup_vs_baseline >= POST_ENTRY_WORKER3_MIN_SPEEDUP_PCT
            )
            worker3_eligible = gate_passed
        elif worker == 4:
            worker3_duration = (
                worker_metrics.get(3, {}).get("medianTotalDurationSeconds")
            )
            speedup_vs_worker3 = (
                (worker3_duration - current_duration) / worker3_duration * 100.0
                if worker3_duration and current_duration is not None else None
            )
            gate_passed = bool(
                current["safe"]
                and worker3_eligible
                and isinstance(speedup_vs_worker3, (int, float))
                and speedup_vs_worker3
                >= POST_ENTRY_WORKER4_MIN_INCREMENTAL_SPEEDUP_PCT
            )
            speedup_vs_previous = speedup_vs_worker3
        else:
            gate_passed = False
        if gate_passed and worker in {3, 4}:
            recommended = worker
        comparisons.append({
            "postEntryWorkers": worker,
            "previousPostEntryWorkers": previous,
            "safe": current["safe"],
            "speedupVsWorker1Pct": speedup_vs_baseline,
            "speedupVsPreviousPct": speedup_vs_previous,
            "performanceGatePassed": gate_passed,
            "eligibleForRecommendation": gate_passed,
        })

    reasons = []
    if recommended is None:
        reasons.append("No safe post-entry worker run satisfied quota/error gates.")
    elif recommended == 1:
        reasons.append(
            "Parallel post-entry workers did not satisfy the rollout speedup gates."
        )
    else:
        reasons.append(
            f"postEntryWorkers={recommended} selected from Stage-4-only comparison."
        )
    return {
        "profileComparisonVersion": PROFILE_COMPARISON_VERSION,
        "recommendationQuality": "CROSS_POST_ENTRY_WORKER_VALIDATED",
        "comparisonKind": "POST_ENTRY_WORKERS",
        "pointCount": int(baseline_invariants.get("pointCount") or 0),
        "invariants": baseline_invariants,
        "scannerProfile": profile,
        "sourceWorkloadFingerprint": baseline_workload,
        "resultFingerprint": baseline_result,
        "postEntryArtifactHashes": baseline_hashes,
        "postEntryRequestCounts": baseline_request_counts,
        "resultRegressionCount": 0,
        "performanceGates": {
            "worker3MinimumSpeedupVsWorker1Pct": (
                POST_ENTRY_WORKER3_MIN_SPEEDUP_PCT
            ),
            "worker4MinimumIncrementalSpeedupVsWorker3Pct": (
                POST_ENTRY_WORKER4_MIN_INCREMENTAL_SPEEDUP_PCT
            ),
        },
        "workers": {str(key): worker_metrics[key] for key in available},
        "comparisons": comparisons,
        "recommendedProfile": profile if recommended is not None else None,
        "recommendedPostEntryWorkers": recommended,
        "recommendedMode": "FIXED_PROFILE" if recommended is not None else None,
        "adaptiveModeReady": False,
        "reasons": reasons,
        "sourceRuns": [
            {
                "runId": run["runId"],
                "runDirectory": run["runDirectory"],
                "profile": run["profile"],
                "postEntryWorkers": run["postEntryWorkers"],
            }
            for run in loaded
        ],
    }


def compare_profile_runs(
    run_directories: Sequence[Path | str], *, comparison_kind: str = "AUTO"
) -> dict[str, Any]:
    """Compare identical clean fixed-profile runs and recommend by wall time."""
    loaded = [_load_profile_run(path) for path in run_directories]
    profiles = {run["profile"] for run in loaded}
    worker_counts = {run.get("postEntryWorkers") for run in loaded}
    if len(profiles) == 1 and len(worker_counts) >= 2 and None not in worker_counts:
        return _compare_post_entry_worker_runs(loaded)
    if len(profiles) < 2:
        raise ProfileComparisonError(
            "Cross-run profile tavsiyesi için en az iki farklı fixed profile gerekir."
        )
    baseline_invariants = loaded[0]["invariants"]
    baseline_workload = loaded[0]["sourceWorkloadFingerprint"]
    baseline_result = loaded[0]["resultFingerprint"]
    for run in loaded[1:]:
        if run["invariants"] != baseline_invariants:
            raise ProfileComparisonError(
                "Karşılaştırılan run invariant'ları eşleşmiyor."
            )
        if run["sourceWorkloadFingerprint"] != baseline_workload:
            raise ProfileComparisonError(
                "Karşılaştırılan run source workload fingerprint'i eşleşmiyor."
            )
        if run["resultFingerprint"] != baseline_result:
            raise ProfileComparisonError(
                "Result regression sıfır değil; profile karşılaştırması geçersiz."
            )

    point_count = int(baseline_invariants.get("pointCount") or 0)
    resolved_kind, meaningful_target = _comparison_target(
        point_count, comparison_kind
    )
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for run in loaded:
        grouped.setdefault(run["profile"], []).append(run)
    profile_metrics = {
        profile: _aggregate_profile_runs(grouped[profile])
        for profile in PROFILE_ORDER
        if profile in grouped
    }
    available = [profile for profile in PROFILE_ORDER if profile in profile_metrics]
    safe_profiles = [
        profile for profile in available if profile_metrics[profile]["safe"]
    ]
    recommended = safe_profiles[0] if safe_profiles else None
    baseline_profile = safe_profiles[0] if safe_profiles else None
    comparisons: list[dict[str, Any]] = []
    for profile in available:
        current = profile_metrics[profile]
        previous_profiles = [
            candidate
            for candidate in available
            if PROFILE_ORDER.index(candidate) < PROFILE_ORDER.index(profile)
        ]
        previous = previous_profiles[-1] if previous_profiles else None
        baseline_duration = (
            profile_metrics[baseline_profile]["medianTotalDurationSeconds"]
            if baseline_profile else None
        )
        previous_duration = (
            profile_metrics[previous]["medianTotalDurationSeconds"]
            if previous else None
        )
        current_duration = current["medianTotalDurationSeconds"]
        speedup_vs_previous = (
            (previous_duration - current_duration) / previous_duration * 100.0
            if previous_duration and current_duration is not None
            else None
        )
        speedup_vs_baseline = (
            (baseline_duration - current_duration) / baseline_duration * 100.0
            if baseline_duration and current_duration is not None
            else 0.0 if profile == baseline_profile else None
        )
        previous_safe = (
            profile == baseline_profile
            or previous is None
            or bool(profile_metrics[previous]["safe"])
        )
        incremental_ok = (
            profile == baseline_profile
            or (
                previous_safe
                and isinstance(speedup_vs_previous, (int, float))
                and speedup_vs_previous >= MIN_INCREMENTAL_SPEEDUP_PCT
            )
        )
        meaningful_ok = (
            profile == baseline_profile
            or (
                isinstance(speedup_vs_baseline, (int, float))
                and speedup_vs_baseline >= meaningful_target
            )
        )
        eligible = bool(current["safe"] and incremental_ok and meaningful_ok)
        if eligible and profile != baseline_profile:
            recommended = profile
        comparisons.append(
            {
                "profile": profile,
                "previousProfile": previous,
                "safe": current["safe"],
                "previousProfileSafe": previous_safe,
                "speedupVsPreviousPct": speedup_vs_previous,
                "speedupVsBaselinePct": speedup_vs_baseline,
                "incrementalSpeedupGatePassed": incremental_ok,
                "meaningfulSpeedupGatePassed": meaningful_ok,
                "eligibleForRecommendation": eligible,
            }
        )

    reasons = []
    if recommended is None:
        reasons.append("No safe fixed profile satisfied quota/error gates.")
    else:
        reasons.append(
            f"{recommended} selected from cross-run fixed-profile wall-time comparison."
        )
    for item in comparisons:
        if item["profile"] == baseline_profile:
            continue
        if item["safe"] and not item.get("previousProfileSafe", True):
            reasons.append(
                f"{item['profile']} kept below recommendation because its previous "
                "available profile failed safety gates."
            )
        elif item["safe"] and not item["incrementalSpeedupGatePassed"]:
            reasons.append(
                f"{item['profile']} kept below recommendation because incremental "
                f"speedup was under {MIN_INCREMENTAL_SPEEDUP_PCT:.0f}%."
            )
        elif item["safe"] and not item["meaningfulSpeedupGatePassed"]:
            reasons.append(
                f"{item['profile']} did not meet the {meaningful_target:.0f}% "
                f"{resolved_kind.lower()} meaningful-speedup target."
            )
        elif not item["safe"]:
            reasons.append(f"{item['profile']} failed safety gates.")

    return {
        "profileComparisonVersion": PROFILE_COMPARISON_VERSION,
        "recommendationQuality": "CROSS_PROFILE_VALIDATED",
        "comparisonKind": resolved_kind,
        "pointCount": point_count,
        "invariants": baseline_invariants,
        "sourceWorkloadFingerprint": baseline_workload,
        "resultFingerprint": baseline_result,
        "resultRegressionCount": 0,
        "performanceGates": {
            "minimumIncrementalSpeedupPct": MIN_INCREMENTAL_SPEEDUP_PCT,
            "meaningfulSpeedupTargetPct": meaningful_target,
            "calibration6PointMeaningfulSpeedupPct": (
                CALIBRATION_MEANINGFUL_SPEEDUP_PCT
            ),
            "final97PointMeaningfulSpeedupPct": (
                FINAL_MEANINGFUL_SPEEDUP_PCT
            ),
        },
        "profiles": profile_metrics,
        "comparisons": comparisons,
        "recommendedProfile": recommended,
        "recommendedMode": "FIXED_PROFILE" if recommended else None,
        "adaptiveModeReady": False,
        "reasons": reasons,
        "sourceRuns": [
            {
                "runId": run["runId"],
                "runDirectory": run["runDirectory"],
                "profile": run["profile"],
            }
            for run in loaded
        ],
    }


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ParmTrade fixed-profile cross-run benchmark comparator"
    )
    parser.add_argument(
        "--compare-runs",
        nargs="+",
        metavar="RUN_DIR",
        help="Aynı workload/config ile üretilmiş fixed-profile run klasörleri",
    )
    parser.add_argument(
        "--comparison-kind",
        default="AUTO",
        choices=("AUTO", "CALIBRATION", "FINAL", "CUSTOM"),
    )
    parser.add_argument("--output", help="Karşılaştırma JSON çıktı yolu")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_cli_parser().parse_args(argv)
    if not args.compare_runs:
        raise SystemExit("--compare-runs zorunludur.")
    try:
        report = compare_profile_runs(
            args.compare_runs, comparison_kind=args.comparison_kind
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(str(error), file=__import__("sys").stderr)
        return 1
    output = (
        Path(args.output).resolve()
        if args.output
        else Path("profile_comparison.json").resolve()
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Profile comparison: {output}")
    if report.get("comparisonKind") == "POST_ENTRY_WORKERS":
        print(
            "Recommended post-entry workers: "
            f"{report.get('recommendedPostEntryWorkers')}"
        )
    else:
        print(f"Recommended profile: {report['recommendedProfile']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
