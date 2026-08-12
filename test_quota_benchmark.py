import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from quota_benchmark import (
    POST_ENTRY_PARITY_FILES,
    ProfileComparisonError,
    build_parallel_benchmark,
    classify_bottleneck,
    compare_profile_runs,
    main as benchmark_main,
)


def quota_summary(peak=20, queue=0, latency=100, http429=0, http418=0):
    return {
        "requestCount": 10,
        "estimatedWeight": 10,
        "generalWeight": {"peakUtilizationPct": peak},
        "parallelism": {"averageQueueWaitMs": queue},
        "network": {"p95LatencyMs": latency},
        "errors": {"http429": http429, "http418": http418},
    }


def row(profile="P0", status="COMPLETED", duration=10, *, fallback=False, weight=5):
    return {
        "parallelProfile": profile,
        "status": status,
        "pointDurationSeconds": duration,
        "summary": {
            "matchedSymbols": 2,
            "tickerStageDurationSeconds": 2,
            "phase1StageDurationSeconds": 2,
            "fundingStageDurationSeconds": 1,
            "analysisStageDurationSeconds": 2,
        },
        "apiQuota": {
            "requestCount": 5,
            "estimatedWeight": weight,
            "http429Count": 0,
            "http418Count": 0,
            "peakUtilizationPct": 20,
        },
        "profileDecision": {
            "action": "FALLBACK" if fallback else "HOLD"
        },
    }


class QuotaBenchmarkTest(unittest.TestCase):
    def test_unstable_when_rate_limit_error_occurs(self):
        self.assertEqual(
            classify_bottleneck(
                telemetry_summary=quota_summary(http429=1), timeline=[]
            ),
            "UNSTABLE",
        )

    def test_quota_limited_when_usage_high_and_queue_exists(self):
        self.assertEqual(
            classify_bottleneck(
                telemetry_summary=quota_summary(peak=85, queue=20),
                timeline=[row()],
            ),
            "QUOTA_LIMITED",
        )

    def test_network_limited_when_latency_high_and_quota_low(self):
        self.assertEqual(
            classify_bottleneck(
                telemetry_summary=quota_summary(peak=20, latency=1500),
                timeline=[row()],
            ),
            "NETWORK_LIMITED",
        )

    def test_failed_point_cost_is_separated(self):
        benchmark = build_parallel_benchmark(
            scope="FULL_RUN",
            timeline=[row(status="COMPLETED", weight=5), row(status="FAILED", weight=7)],
            telemetry_summary=quota_summary(),
            profile_controller={"currentProfile": "P0"},
            configured_profiles={}, run_status="PARTIAL",
            total_duration_seconds=20,
        )
        self.assertEqual(
            benchmark["requestCostByPointStatus"]["completed"]["estimatedWeight"], 5
        )
        self.assertEqual(
            benchmark["requestCostByPointStatus"]["failed"]["estimatedWeight"], 7
        )

    def test_post_entry_stage4_duration_is_persisted_separately(self):
        benchmark = build_parallel_benchmark(
            scope="FULL_RUN", timeline=[row()],
            telemetry_summary=quota_summary(),
            profile_controller={"currentProfile": "P0"},
            configured_profiles={}, run_status="COMPLETED",
            total_duration_seconds=20,
            post_entry_duration_seconds=7.25,
        )
        self.assertEqual(
            benchmark["postEntryCollectionDurationSeconds"], 7.25
        )

    def test_single_run_reports_observation_but_not_trusted_recommendation(self):
        timeline = [row("P0"), row("P0"), row("P1"), row("P1")]
        benchmark = build_parallel_benchmark(
            scope="FULL_RUN", timeline=timeline,
            telemetry_summary=quota_summary(),
            profile_controller={"currentProfile": "P2"},
            configured_profiles={}, run_status="COMPLETED",
            total_duration_seconds=40,
        )
        self.assertIsNone(benchmark["recommendedProfile"])
        self.assertEqual(benchmark["highestCleanObservedProfile"], "P1")
        self.assertEqual(
            benchmark["recommendationQuality"],
            "SINGLE_RUN_NOT_CROSS_PROFILE_VALIDATED",
        )

    def test_single_run_fallback_only_changes_highest_clean_observation(self):
        timeline = [row("P0"), row("P0"), row("P1"), row("P1", fallback=True)]
        benchmark = build_parallel_benchmark(
            scope="FULL_RUN", timeline=timeline,
            telemetry_summary=quota_summary(),
            profile_controller={"currentProfile": "P0"},
            configured_profiles={}, run_status="COMPLETED",
            total_duration_seconds=40,
        )
        self.assertIsNone(benchmark["recommendedProfile"])
        self.assertEqual(benchmark["highestCleanObservedProfile"], "P0")

    def test_report_is_deterministic_for_same_inputs(self):
        kwargs = dict(
            scope="FULL_RUN", timeline=[row(), row()],
            telemetry_summary=quota_summary(),
            profile_controller={"currentProfile": "P1"},
            configured_profiles={"P0": {}}, run_status="COMPLETED",
            total_duration_seconds=20,
        )
        self.assertEqual(
            build_parallel_benchmark(**copy.deepcopy(kwargs)),
            build_parallel_benchmark(**copy.deepcopy(kwargs)),
        )


    def test_retried_failed_attempt_cost_remains_separate(self):
        completed = row(status="COMPLETED", weight=5)
        completed["retryAttemptHistory"] = [{
            "parallelProfile": "P1",
            "status": "FAILED",
            "pointDurationSeconds": 3,
            "apiQuota": {
                "requestCount": 4,
                "estimatedWeight": 7,
                "http429Count": 0,
                "http418Count": 0,
                "peakUtilizationPct": 30,
            },
            "profileDecision": {"action": "FALLBACK"},
        }]
        benchmark = build_parallel_benchmark(
            scope="FULL_RUN", timeline=[completed],
            telemetry_summary=quota_summary(),
            profile_controller={"currentProfile": "P0"},
            configured_profiles={}, run_status="COMPLETED",
            total_duration_seconds=10,
        )
        self.assertEqual(
            benchmark["requestCostByPointStatus"]["completed"]["estimatedWeight"], 5
        )
        self.assertEqual(
            benchmark["requestCostByPointStatus"]["failed"]["estimatedWeight"], 7
        )
        self.assertEqual(benchmark["profileStats"]["P1"]["failedPointCount"], 1)



class CrossRunProfileComparisonTest(unittest.TestCase):
    @staticmethod
    def _write_run(root, profile, *, total_duration, point_count=6,
                   peak=40.0, p95_quota=35.0, latency=100.0,
                   retries=0, http429=0, http418=0,
                   config_hash="cfg", scope="FULL_RUN",
                   result_marker="same", workload_marker=10,
                   pareto_version="1.1", pareto_config_hash="pareto-cfg"):
        run_dir = Path(root) / f"{profile}-{total_duration}-{point_count}"
        run_dir.mkdir(parents=True)
        start = "2026-08-05T16:30:00+00:00"
        end = "2026-08-05T17:45:00+00:00" if point_count == 6 else "2026-08-06T16:30:00+00:00"
        metadata = {
            "runId": run_dir.name,
            "mode": "BATCH_HISTORICAL",
            "status": "COMPLETED",
            "processedPointCount": point_count,
            "failedPointCount": 0,
            "effectiveFromUtc": start,
            "effectiveToUtc": end,
            "stepMinutes": 15,
            "pointCount": point_count,
            "benchmarkScope": scope,
            "quotaMode": "FIXED_PROFILE",
            "parallelExecution": {"profileName": profile},
            "paretoSelectionEngineVersion": pareto_version,
            "paretoSelectionConfigHash": pareto_config_hash,
            "modelMetadata": {
                "configHash": config_hash,
                "decisionMode": "LEGACY",
            },
        }
        (run_dir / "run_metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        duration = float(total_duration) / point_count
        timeline = []
        for index in range(point_count):
            timeline.append({
                "effectiveTimeUtc": f"point-{index}",
                "status": "COMPLETED",
                "pointWallDurationSeconds": duration,
                "scanDurationSeconds": duration * 0.75,
                "summary": {
                    "activeSymbols": 530,
                    "volumeCandidateSymbols": workload_marker,
                    "phase1PassedSymbols": 4,
                    "preOiEligibleSymbols": 4,
                    "matchedSymbols": 1,
                },
                "rejectionSummary": {"priceChangeTooLow": 1},
                "matchedResults": [{"symbol": "TESTUSDT", "score": 55, "marker": result_marker}],
                "uncertainSymbols": [],
                "lifecycleEvents": [{"event": "UNCHANGED"}],
            })
        (run_dir / "timeline.jsonl").write_text(
            "".join(json.dumps(item, sort_keys=True) + "\n" for item in timeline),
            encoding="utf-8",
        )
        (run_dir / "lifecycle_history.json").write_text(
            json.dumps({"signals": [{"signalId": "id", "symbol": "TESTUSDT", "marker": result_marker}]}),
            encoding="utf-8",
        )
        for name in (
            "snapshot_outcomes.jsonl",
            "lifecycle_tp_sl_simulations.jsonl",
            "snapshot_tp_sl_simulations.jsonl",
        ):
            (run_dir / name).write_text("", encoding="utf-8")
        telemetry = {
            "requestCount": 100,
            "estimatedWeight": 100,
            "generalWeight": {
                "peakUtilizationPct": peak,
                "p95UtilizationPct": p95_quota,
            },
            "network": {"p95LatencyMs": latency},
            "errors": {
                "retryCount": retries,
                "http429": http429,
                "http418": http418,
            },
        }
        (run_dir / "api_quota_summary.json").write_text(
            json.dumps(telemetry), encoding="utf-8"
        )
        (run_dir / "parallel_benchmark.json").write_text(
            json.dumps({"totalDurationSeconds": total_duration}),
            encoding="utf-8",
        )
        return run_dir

    @staticmethod
    def _write_worker_run(
        root, workers, *, post_entry_duration, parity_marker="same",
        request_count=60, http429=0, peak=40.0,
    ):
        run_dir = CrossRunProfileComparisonTest._write_run(
            root, "P0", total_duration=100 + workers,
        )
        metadata_path = run_dir / "run_metadata.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["parallelExecution"]["postEntryWorkers"] = workers
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        benchmark_path = run_dir / "parallel_benchmark.json"
        benchmark = json.loads(benchmark_path.read_text(encoding="utf-8"))
        benchmark["postEntryCollectionDurationSeconds"] = post_entry_duration
        benchmark_path.write_text(json.dumps(benchmark), encoding="utf-8")
        parity_payload = f"post-entry-{parity_marker}\n"
        for name in POST_ENTRY_PARITY_FILES:
            (run_dir / name).write_text(parity_payload, encoding="utf-8")
        post_entry_summary = {
            "checkpointKind": "FINAL",
            "requestCounts": {"postEntryRequestCount": request_count},
            "telemetrySummary": {
                "requestCount": request_count,
                "estimatedWeight": request_count,
                "generalWeight": {
                    "peakUtilizationPct": peak,
                    "p95UtilizationPct": max(0.0, peak - 5),
                },
                "network": {"p95LatencyMs": 100},
                "errors": {
                    "retryCount": 0, "http429": http429, "http418": 0,
                },
            },
        }
        (run_dir / "post_entry_api_quota_summary.json").write_text(
            json.dumps(post_entry_summary), encoding="utf-8"
        )
        return run_dir

    def test_same_profile_post_entry_worker_comparison_uses_stage4_duration(self):
        with TemporaryDirectory() as directory:
            worker1 = self._write_worker_run(
                directory, 1, post_entry_duration=100
            )
            worker3 = self._write_worker_run(
                directory, 3, post_entry_duration=55
            )
            worker4 = self._write_worker_run(
                directory, 4, post_entry_duration=53
            )
            report = compare_profile_runs([worker1, worker3, worker4])
        self.assertEqual(report["comparisonKind"], "POST_ENTRY_WORKERS")
        self.assertEqual(
            report["recommendationQuality"],
            "CROSS_POST_ENTRY_WORKER_VALIDATED",
        )
        self.assertEqual(report["recommendedPostEntryWorkers"], 3)
        self.assertAlmostEqual(
            report["comparisons"][1]["speedupVsWorker1Pct"], 45.0
        )

    def test_worker4_requires_meaningful_incremental_gain_over_worker3(self):
        with TemporaryDirectory() as directory:
            worker1 = self._write_worker_run(
                directory, 1, post_entry_duration=100
            )
            worker3 = self._write_worker_run(
                directory, 3, post_entry_duration=55
            )
            worker4 = self._write_worker_run(
                directory, 4, post_entry_duration=50
            )
            report = compare_profile_runs([worker1, worker3, worker4])
        self.assertEqual(report["recommendedPostEntryWorkers"], 4)

    def test_worker_comparison_rejects_post_entry_parity_or_request_drift(self):
        with TemporaryDirectory() as directory:
            worker1 = self._write_worker_run(
                directory, 1, post_entry_duration=100
            )
            worker3 = self._write_worker_run(
                directory, 3, post_entry_duration=55, parity_marker="different"
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([worker1, worker3])
        with TemporaryDirectory() as directory:
            worker1 = self._write_worker_run(
                directory, 1, post_entry_duration=100
            )
            worker3 = self._write_worker_run(
                directory, 3, post_entry_duration=55, request_count=61
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([worker1, worker3])

    def test_unsafe_worker_is_not_recommended(self):
        with TemporaryDirectory() as directory:
            worker1 = self._write_worker_run(
                directory, 1, post_entry_duration=100
            )
            worker3 = self._write_worker_run(
                directory, 3, post_entry_duration=50, http429=1
            )
            report = compare_profile_runs([worker1, worker3])
        self.assertEqual(report["recommendedPostEntryWorkers"], 1)

    def test_slower_higher_profile_is_not_recommended(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=10)
            p1 = self._write_run(directory, "P1", total_duration=20)
            report = compare_profile_runs([p0, p1])
        self.assertEqual(report["recommendedProfile"], "P0")
        self.assertEqual(report["recommendationQuality"], "CROSS_PROFILE_VALIDATED")

    def test_incremental_speedup_below_five_percent_keeps_lower_profile(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100, point_count=10)
            p1 = self._write_run(directory, "P1", total_duration=96, point_count=10)
            report = compare_profile_runs([p0, p1], comparison_kind="CUSTOM")
        self.assertEqual(report["recommendedProfile"], "P0")
        p1_comparison = next(item for item in report["comparisons"] if item["profile"] == "P1")
        self.assertFalse(p1_comparison["incrementalSpeedupGatePassed"])

    def test_six_point_meaningful_gate_is_fifteen_percent(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100, point_count=6)
            p1 = self._write_run(directory, "P1", total_duration=88, point_count=6)
            report = compare_profile_runs([p0, p1])
            self.assertEqual(report["comparisonKind"], "CALIBRATION")
            self.assertEqual(report["recommendedProfile"], "P0")
            p2 = self._write_run(directory, "P2", total_duration=84, point_count=6)
            report = compare_profile_runs([p0, p2])
        self.assertEqual(report["recommendedProfile"], "P2")
        self.assertEqual(report["performanceGates"]["meaningfulSpeedupTargetPct"], 15.0)

    def test_ninety_seven_point_meaningful_gate_is_ten_percent(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100, point_count=97)
            p1 = self._write_run(directory, "P1", total_duration=91, point_count=97)
            report = compare_profile_runs([p0, p1])
            self.assertEqual(report["comparisonKind"], "FINAL")
            self.assertEqual(report["recommendedProfile"], "P0")
            p2 = self._write_run(directory, "P2", total_duration=89, point_count=97)
            report = compare_profile_runs([p0, p2])
        self.assertEqual(report["recommendedProfile"], "P2")
        self.assertEqual(report["performanceGates"]["meaningfulSpeedupTargetPct"], 10.0)

    def test_higher_profile_cannot_skip_an_unsafe_previous_profile(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100)
            p1 = self._write_run(
                directory, "P1", total_duration=85, http429=1
            )
            p2 = self._write_run(directory, "P2", total_duration=70)
            report = compare_profile_runs([p0, p1, p2])
        self.assertEqual(report["recommendedProfile"], "P0")
        p2_comparison = next(
            item for item in report["comparisons"]
            if item["profile"] == "P2"
        )
        self.assertFalse(p2_comparison["previousProfileSafe"])
        self.assertFalse(p2_comparison["eligibleForRecommendation"])

    def test_invariant_workload_and_result_mismatch_are_rejected(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100)
            different_config = self._write_run(
                directory, "P1", total_duration=80, config_hash="other"
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([p0, different_config])
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100)
            different_workload = self._write_run(
                directory, "P1", total_duration=80, workload_marker=11
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([p0, different_workload])
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100)
            different_result = self._write_run(
                directory, "P1", total_duration=80, result_marker="different"
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([p0, different_result])

    def test_pareto_engine_and_config_are_required_comparison_invariants(self):
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100)
            different_engine = self._write_run(
                directory, "P1", total_duration=80, pareto_version="1.0"
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([p0, different_engine])
        with TemporaryDirectory() as directory:
            p0 = self._write_run(directory, "P0", total_duration=100)
            different_config = self._write_run(
                directory, "P1", total_duration=80,
                pareto_config_hash="different-pareto-config",
            )
            with self.assertRaises(ProfileComparisonError):
                compare_profile_runs([p0, different_config])

    def test_comparison_cli_writes_report(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            p0 = self._write_run(root, "P0", total_duration=100)
            p1 = self._write_run(root, "P1", total_duration=80)
            output = root / "comparison.json"
            code = benchmark_main([
                "--compare-runs", str(p0), str(p1),
                "--output", str(output),
            ])
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(report["recommendedProfile"], "P1")


if __name__ == "__main__":
    unittest.main()
