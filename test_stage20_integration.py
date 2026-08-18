import copy
import hashlib
import json
import threading
import time
import unittest
from contextlib import redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import PropertyMock, patch

import requests

import main
from api_quota import (
    QUOTA_ADAPTIVE_PROBE,
    QUOTA_FIXED_PROFILE,
    QUOTA_OBSERVE_ONLY,
    TELEMETRY_FULL_TRACE,
    TELEMETRY_SUMMARY,
    QuotaEmergencyError,
    RateLimitTelemetry,
)


class FakeResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.content = json.dumps(payload or {}).encode()

    def json(self):
        return copy.deepcopy(self._payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return self.responses.pop(0)


class Stage20HttpIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.previous_telemetry = main.ACTIVE_RATE_LIMIT_TELEMETRY
        self.previous_limiters = main.ACTIVE_ENDPOINT_LIMITERS
        self.previous_profile = main.ACTIVE_PARALLEL_PROFILE_NAME
        main.ACTIVE_ENDPOINT_LIMITERS = None
        main.ACTIVE_PARALLEL_PROFILE_NAME = "P0"

    def tearDown(self):
        main.ACTIVE_RATE_LIMIT_TELEMETRY = self.previous_telemetry
        main.ACTIVE_ENDPOINT_LIMITERS = self.previous_limiters
        main.ACTIVE_PARALLEL_PROFILE_NAME = self.previous_profile

    def test_http_429_applies_retry_after_and_is_visible(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        main.ACTIVE_RATE_LIMIT_TELEMETRY = telemetry
        session = FakeSession([
            FakeResponse(429, {}, {"Retry-After": "2", "X-MBX-USED-WEIGHT-1M": "10"}),
            FakeResponse(200, {"ok": True}, {"X-MBX-USED-WEIGHT-1M": "11"}),
        ])
        sleeps = []
        with patch.object(main, "get_session", return_value=session), \
             patch.object(main.time, "sleep", side_effect=lambda value: sleeps.append(value)):
            result = main.get_json(main.FUTURES_BASE_URL, "/fapi/v1/time")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(sleeps, [2.0])
        summary = telemetry.summary()
        self.assertEqual(summary["errors"]["http429"], 1)
        self.assertEqual(summary["errors"]["retryCount"], 1)
        self.assertEqual(summary["requestCount"], 2)
        self.assertEqual(summary["quotaAdmission"]["activeReservationCount"], 0)
        self.assertEqual(summary["quotaAdmission"]["inflightEstimatedFuturesWeight"], 0)

    def test_http_418_stops_probe_immediately(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        main.ACTIVE_RATE_LIMIT_TELEMETRY = telemetry
        session = FakeSession([
            FakeResponse(418, {}, {"X-MBX-USED-WEIGHT-1M": "12"}),
        ])
        with patch.object(main, "get_session", return_value=session):
            with self.assertRaises(QuotaEmergencyError):
                main.get_json(main.FUTURES_BASE_URL, "/fapi/v1/time")
        self.assertEqual(len(session.calls), 1)
        summary = telemetry.summary()
        self.assertEqual(summary["errors"]["http418"], 1)
        self.assertEqual(summary["quotaAdmission"]["activeReservationCount"], 0)
        self.assertEqual(summary["quotaAdmission"]["inflightEstimatedFuturesWeight"], 0)

    def test_request_stage_scope_keeps_active_point_telemetry(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.discover_exchange_info({"rateLimits": [{
            "rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE",
            "intervalNum": 1, "limit": 2400,
        }]})
        telemetry.set_runtime_context(
            profile_name="P1", point_index=9, stage="POINT_START"
        )
        main.ACTIVE_RATE_LIMIT_TELEMETRY = telemetry
        session = FakeSession([
            FakeResponse(
                200, {"ok": True}, {"X-MBX-USED-WEIGHT-1M": "100"}
            ),
        ])

        with patch.object(main, "get_session", return_value=session):
            with main.request_stage_scope("PHASE_1"):
                result = main.get_json(
                    main.FUTURES_BASE_URL, "/fapi/v1/time"
                )

        self.assertEqual(result, {"ok": True})
        point_summary = telemetry.point_summary(9)
        self.assertEqual(point_summary["requestCount"], 1)
        self.assertEqual(point_summary["peakUsedWeight1m"], 100)

    def test_network_error_retries_without_reservation_leak(self):
        class FailingSession:
            def __init__(self):
                self.calls = 0

            def get(self, *args, **kwargs):
                self.calls += 1
                raise requests.ConnectionError("network down")

        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.discover_exchange_info({"rateLimits": [{
            "rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE",
            "intervalNum": 1, "limit": 2400,
        }]})
        main.ACTIVE_RATE_LIMIT_TELEMETRY = telemetry
        session = FailingSession()
        with patch.object(main, "get_session", return_value=session), \
             patch.object(main.time, "sleep", return_value=None):
            with self.assertRaises(RuntimeError):
                main.get_json(main.FUTURES_BASE_URL, "/fapi/v1/time")
        summary = telemetry.summary()
        self.assertEqual(session.calls, main.MAX_RETRIES)
        self.assertEqual(summary["errors"]["connectionErrorCount"] if "connectionErrorCount" in summary["errors"] else summary["network"]["connectionErrorCount"], main.MAX_RETRIES)
        self.assertEqual(summary["quotaAdmission"]["activeReservationCount"], 0)
        self.assertEqual(summary["quotaAdmission"]["inflightEstimatedFuturesWeight"], 0)


class Stage20ParallelEvaluationTest(unittest.TestCase):
    def test_outcome_symbol_groups_run_with_controlled_parallelism(self):
        records = {
            "lifecycle": [
                {"symbol": f"S{i}", "value": i}
                for i in range(6)
            ]
        }
        active = 0
        maximum = 0
        lock = threading.Lock()

        def fake(symbol, tagged, server_time, evaluated_at):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
            try:
                time.sleep(0.02)
                return symbol, set(), None, tagged
            finally:
                with lock:
                    active -= 1

        with patch.object(main, "_evaluate_outcome_symbol", side_effect=fake):
            main.evaluate_outcome_record_sets(records, 1, max_workers=3)
        self.assertGreater(maximum, 1)
        self.assertLessEqual(maximum, 3)
        self.assertEqual([r["symbol"] for r in records["lifecycle"]], [f"S{i}" for i in range(6)])

    def test_parallel_and_sequential_outcome_results_are_equivalent(self):
        def record(symbol, signal_time):
            contract = main.create_outcome_contract(signal_time - 1)
            return {
                "signalId": f"{symbol}-{signal_time}",
                "symbol": symbol,
                "signalPrice": 100.0,
                "outcomeTrackingStatus": main.OUTCOME_PENDING,
                **contract,
            }

        source = {"lifecycle": [record(f"S{i}", 1_000_000) for i in range(4)]}
        sequential = copy.deepcopy(source)
        parallel = copy.deepcopy(source)

        def candles(symbol, start, end, server):
            due_open = 1_000_000
            return [[
                due_open, "100", "102", "99", "101", "0",
                str(due_open + 900_000 - 1), "1", "0", "0", "0",
            ]]

        with patch.object(main, "get_evaluation_candles", side_effect=candles):
            main.evaluate_outcome_record_sets(sequential, 1_900_000, max_workers=1)
            main.evaluate_outcome_record_sets(parallel, 1_900_000, max_workers=4)
        self.assertEqual(sequential, parallel)

    def test_parallel_and_sequential_tp_sl_results_are_equivalent(self):
        signal_time = 1_800_000

        def lifecycle_source(symbol):
            return {
                "signalId": f"{symbol}-L",
                "symbol": symbol,
                "signalDirection": main.LONG,
                "signalPrice": 100.0,
                "signalTimeMs": signal_time,
                "signalTimeUtc": "1970-01-01T00:30:00+00:00",
                "initialSnapshot": {
                    "atr14_1h": 2.0,
                    "modelMetadataRef": main.build_model_metadata_ref(),
                },
            }

        def snapshot_source(symbol):
            return {
                "snapshotId": f"{symbol}-S",
                "lifecycleId": f"{symbol}-L",
                "symbol": symbol,
                "signalDirection": main.LONG,
                "signalTimeMs": signal_time,
                "signalTimeUtc": "1970-01-01T00:30:00+00:00",
                "referencePrice": 100.0,
                "referencePriceBasis": main.SNAPSHOT_REFERENCE_PRICE_BASIS,
                "features": {"atr14_1h": 2.0},
                "modelMetadataRef": main.build_model_metadata_ref(),
            }

        lifecycle = main.rebuild_tp_sl_simulations(
            [lifecycle_source(f"S{i}") for i in range(4)],
            main.TP_SL_UNIVERSE_LIFECYCLE,
        )
        snapshot = main.rebuild_tp_sl_simulations(
            [snapshot_source(f"S{i}") for i in range(4)],
            main.TP_SL_UNIVERSE_SNAPSHOT,
        )
        sequential = {
            main.TP_SL_UNIVERSE_LIFECYCLE: copy.deepcopy(lifecycle),
            main.TP_SL_UNIVERSE_SNAPSHOT: copy.deepcopy(snapshot),
        }
        parallel = copy.deepcopy(sequential)
        candles = []
        for index in range(16):
            open_time = signal_time + index * main.FIFTEEN_MINUTES_MS
            candles.append([
                open_time, "100", "101.2", "99.4", "100.5", "0",
                str(open_time + main.FIFTEEN_MINUTES_MS - 1), "1",
            ])
        server_time = signal_time + 4 * 60 * 60_000
        with patch.object(
            main, "get_evaluation_candles",
            side_effect=lambda *args, **kwargs: copy.deepcopy(candles),
        ):
            main.evaluate_tp_sl_simulation_sets(
                sequential, server_time, max_workers=1
            )
            main.evaluate_tp_sl_simulation_sets(
                parallel, server_time, max_workers=4
            )
        fields = (
            "simulationId", "entryPrice", "entryTimeMs", "takeProfitPrice",
            "stopLossPrice", "rawExitType", "resolvedExitType", "returnPct",
            "holdingMinutes", "dataUnavailableReason",
        )
        for universe in sequential:
            self.assertEqual(
                [
                    {field: row.get(field) for field in fields}
                    for row in sequential[universe]
                ],
                [
                    {field: row.get(field) for field in fields}
                    for row in parallel[universe]
                ],
            )

    def test_same_symbol_evaluation_fetch_is_shared_across_threads(self):
        cache = main.ThreadSafeEvaluationCandleCache()
        calls = 0
        lock = threading.Lock()
        candle = [0, "1", "2", "0.5", "1.5", "0", str(900_000 - 1), "1", "0", "0", "0"]

        def fetch(symbol, start, end):
            nonlocal calls
            with lock:
                calls += 1
            time.sleep(0.02)
            return [candle]

        def work(_):
            return main.get_evaluation_candles("TESTUSDT", 0, 900_000, 900_000)

        with patch.object(main, "get_outcome_klines_paginated", side_effect=fetch), \
             main.evaluation_candle_cache_scope(cache):
            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(work, range(8)))
        self.assertEqual(calls, 1)
        self.assertTrue(all(result == [candle] for result in results))


class Stage20BatchIntegrationTest(unittest.TestCase):
    def _context(self, points=4):
        start = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
        times = tuple(start + timedelta(minutes=15 * index) for index in range(points))
        return main.BatchAnalysisContext(
            "UTC", times[0], times[-1], times, 15,
            int((times[-1] + timedelta(hours=5)).timestamp() * 1000),
        )

    @staticmethod
    def _snapshot(*, matched=0):
        return {
            "analysisContext": {},
            "summary": {
                "activeSymbols": 1,
                "volumeCandidateSymbols": 1,
                "phase1PassedSymbols": 1,
                "preOiEligibleSymbols": 1,
                "matchedSymbols": matched,
                "watchSymbols": matched,
                "confirmedSymbols": 0,
                "tickerStageDurationSeconds": 0.01,
                "phase1StageDurationSeconds": 0.01,
                "fundingStageDurationSeconds": 0.01,
                "analysisStageDurationSeconds": 0.01,
            },
            "rejectionSummary": {},
            "results": [],
            "uncertainSymbols": set(),
            "failedSymbols": 0,
        }

    @staticmethod
    def _point_quota(index):
        return {
            "requestCount": 1,
            "estimatedWeight": 1,
            "peakUsedWeight1m": 100 + index,
            "peakUtilizationPct": 20.0,
            "p95UtilizationPct": 20.0,
            "averageLatencyMs": 10.0,
            "medianLatencyMs": 10.0,
            "p95LatencyMs": 10.0,
            "p99LatencyMs": 10.0,
            "averageQueueWaitMs": 0.0,
            "p95QueueWaitMs": 0.0,
            "maxActiveRequests": 1,
            "http429Count": 0,
            "http418Count": 0,
            "http5xxCount": 0,
            "timeoutCount": 0,
            "connectionErrorCount": 0,
            "retryCount": 0,
            "fundingRequestsRolling5m": 0,
            "oiRequestsRolling5m": 0,
            "responseBytes": 0,
        }

    def _run_adaptive(self, directory, points=4, snapshot_side_effect=None, point_summary=None):
        root = Path(directory) / "runs"
        context = self._context(points)
        snapshots = snapshot_side_effect or [self._snapshot() for _ in range(points)]
        point_summary = point_summary or self._point_quota
        with patch.object(main, "BACKTEST_RUNS_PATH", root), \
             patch.object(main, "get_exchange_symbols", return_value=[]), \
             patch.object(main, "get_spot_symbols", return_value=set()), \
             patch.object(main, "run_historical_snapshot", side_effect=snapshots), \
             patch.object(main.RateLimitTelemetry, "point_summary", side_effect=point_summary), \
             patch.object(
                 main.RateLimitTelemetry, "general_weight_limit_1m",
                 new_callable=PropertyMock, return_value=2400,
             ):
            code = main.run_batch_historical(
                context, enable_tp_sl=False,
                quota_mode=QUOTA_ADAPTIVE_PROBE,
                telemetry_mode=TELEMETRY_SUMMARY,
                parallel_profile="P0",
                profile_transition_points=2,
            enable_post_entry_collection=False,)
        run_dir = next(root.iterdir())
        return code, run_dir

    def test_catalog_quota_issue_falls_back_before_first_point(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            catalog_quota = self._point_quota(0)
            catalog_quota["http429Count"] = 1
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(main, "run_historical_snapshot", return_value=self._snapshot()), \
                 patch.object(
                     main.RateLimitTelemetry, "stage_summary",
                     return_value=catalog_quota,
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "point_summary",
                     side_effect=self._point_quota,
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "general_weight_limit_1m",
                     new_callable=PropertyMock, return_value=2400,
                 ):
                code = main.run_batch_historical(
                    self._context(1), enable_tp_sl=False,
                    quota_mode=QUOTA_ADAPTIVE_PROBE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                    parallel_profile="P2",
                enable_post_entry_collection=False,)
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            self.assertEqual(timeline[0]["parallelProfile"], "P1")
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            first_transition = metadata["profileController"]["profileTransitions"][0]
            self.assertEqual(first_transition["previousProfile"], "P2")
            self.assertEqual(first_transition["nextProfile"], "P1")

    def test_adaptive_profile_promotes_only_after_each_two_points(self):
        with TemporaryDirectory() as directory:
            code, run_dir = self._run_adaptive(directory, points=4)
            self.assertEqual(code, 0)
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            self.assertEqual(
                [row["parallelProfile"] for row in timeline],
                ["P0", "P0", "P1", "P1"],
            )
            self.assertEqual(
                [row["profileDecision"]["action"] for row in timeline],
                ["HOLD", "PROMOTE", "HOLD", "PROMOTE"],
            )
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["profileController"]["currentProfile"], "P2")

    def test_issue_falls_back_one_profile_after_promotions(self):
        summaries = [self._point_quota(i) for i in range(1, 6)]
        summaries[-1]["http429Count"] = 1
        with TemporaryDirectory() as directory:
            code, run_dir = self._run_adaptive(
                directory, points=5,
                point_summary=lambda index: copy.deepcopy(summaries[index - 1]),
            )
            self.assertEqual(code, 0)
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            last = timeline[-1]
            self.assertEqual(last["parallelProfile"], "P2")
            self.assertEqual(last["profileDecision"]["action"], "FALLBACK")
            self.assertEqual(last["profileDecision"]["nextProfile"], "P1")

    def test_batch_points_remain_sequential(self):
        active = 0
        maximum = 0
        order = []
        lock = threading.Lock()

        def snapshot(context, **kwargs):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
                order.append(("start", context.effective_time_ms))
            time.sleep(0.01)
            with lock:
                order.append(("end", context.effective_time_ms))
                active -= 1
            return self._snapshot()

        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(main, "run_historical_snapshot", side_effect=snapshot):
                code = main.run_batch_historical(
                    self._context(3), enable_tp_sl=False,
                    quota_mode=QUOTA_FIXED_PROFILE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                    parallel_profile="P1",
                enable_post_entry_collection=False,)
            self.assertEqual(code, 0)
        self.assertEqual(maximum, 1)
        self.assertEqual([kind for kind, _ in order], ["start", "end"] * 3)

    def test_interrupted_run_preserves_profile_window_and_resume_promotes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            context = self._context(2)
            first_snapshot = self._snapshot()
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(
                     main, "run_historical_snapshot",
                     side_effect=[first_snapshot, KeyboardInterrupt()],
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "point_summary",
                     side_effect=self._point_quota,
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "general_weight_limit_1m",
                     new_callable=PropertyMock, return_value=2400,
                 ):
                code = main.run_batch_historical(
                    context, enable_tp_sl=False,
                    quota_mode=QUOTA_ADAPTIVE_PROBE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                    parallel_profile="P0",
                enable_post_entry_collection=False,)
            self.assertEqual(code, 130)
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["status"], "INTERRUPTED")
            self.assertEqual(
                metadata["profileController"]["completedPointsSinceTransition"], 1
            )

            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(main, "run_historical_snapshot", return_value=self._snapshot()), \
                 patch.object(
                     main.RateLimitTelemetry, "point_summary",
                     side_effect=self._point_quota,
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "general_weight_limit_1m",
                     new_callable=PropertyMock, return_value=2400,
                 ):
                resumed = main.run_batch_historical(
                    context, resume_directory=run_dir, enable_tp_sl=False,
                    quota_mode=QUOTA_ADAPTIVE_PROBE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                    parallel_profile="P0",
                enable_post_entry_collection=False,)
            self.assertEqual(resumed, 0)
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            self.assertEqual(len(timeline), 2)
            self.assertEqual(timeline[-1]["profileDecision"]["action"], "PROMOTE")
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["profileController"]["currentProfile"], "P1")

    def test_stage20_artifacts_and_live_file_isolation(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            root = directory / "runs"
            state = directory / "state.json"
            history = directory / "history.json"
            results = directory / "results.json"
            for path, content in ((state, "STATE"), (history, "HISTORY"), (results, "RESULTS")):
                path.write_text(content)
            before = {path: path.read_bytes() for path in (state, history, results)}
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "STATE_PATH", state), \
                 patch.object(main, "HISTORY_PATH", history), \
                 patch.object(main, "RESULTS_PATH", results), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(main, "run_historical_snapshot", return_value=self._snapshot()):
                code = main.run_batch_historical(
                    self._context(1), enable_tp_sl=False,
                    quota_mode=QUOTA_FIXED_PROFILE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                    parallel_profile="P1",
                enable_post_entry_collection=False,)
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            self.assertTrue((run_dir / "api_quota_summary.json").exists())
            self.assertTrue((run_dir / "api_quota_windows.jsonl").exists())
            self.assertTrue((run_dir / "parallel_benchmark.json").exists())
            self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_point_wall_time_includes_post_processing_and_drives_eta(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            real_lifecycle = main.rebuild_batch_lifecycle
            real_snapshot = main.rebuild_snapshot_outcomes

            def slow_scan(*args, **kwargs):
                time.sleep(0.01)
                return self._snapshot()

            def slow_lifecycle(timeline):
                time.sleep(0.01)
                return real_lifecycle(timeline)

            def slow_snapshot(*args, **kwargs):
                time.sleep(0.01)
                return real_snapshot(*args, **kwargs)

            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(main, "run_historical_snapshot", side_effect=slow_scan), \
                 patch.object(main, "rebuild_batch_lifecycle", side_effect=slow_lifecycle), \
                 patch.object(main, "rebuild_snapshot_outcomes", side_effect=slow_snapshot), \
                 redirect_stdout(StringIO()):
                code = main.run_batch_historical(
                    self._context(1), enable_tp_sl=False,
                    quota_mode=QUOTA_FIXED_PROFILE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                    parallel_profile="P0",
                enable_post_entry_collection=False,)
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            row = main.read_timeline(run_dir / "timeline.jsonl")[0]
            progress = json.loads((run_dir / "progress.json").read_text())
            benchmark = json.loads(
                (run_dir / "parallel_benchmark.json").read_text()
            )
        self.assertGreaterEqual(
            row["pointDurationSeconds"], row["scanDurationSeconds"]
        )
        self.assertGreater(row["lifecycleRebuildDurationSeconds"], 0)
        self.assertGreater(row["snapshotRebuildDurationSeconds"], 0)
        self.assertGreaterEqual(row["checkpointDurationSeconds"], 0)
        self.assertGreater(
            row["postPointProcessingDurationSeconds"],
            row["lifecycleRebuildDurationSeconds"],
        )
        self.assertGreater(row["pointWallDurationSeconds"], row["scanDurationSeconds"])
        self.assertAlmostEqual(
            row["postPointProcessingDurationSeconds"],
            row["pointWallDurationSeconds"] - row["scanDurationSeconds"],
            places=4,
        )
        self.assertAlmostEqual(
            progress["averagePointDurationSeconds"],
            row["pointWallDurationSeconds"], places=2,
        )
        self.assertAlmostEqual(
            benchmark["averagePointWallDurationSeconds"],
            row["pointWallDurationSeconds"], places=5,
        )
        self.assertEqual(benchmark["pointDurationSource"], "pointWallDurationSeconds")

    def test_cli_rejects_transition_interval_other_than_two(self):
        stderr = StringIO()
        with patch("sys.stderr", stderr):
            code = main.main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:45:00+00:00",
                "--step", "15m",
                "--profile-transition-points", "3",
            ])
        self.assertEqual(code, 1)
        self.assertIn("tam olarak 2", stderr.getvalue())

    def test_adaptive_mode_requires_telemetry(self):
        with self.assertRaises(ValueError):
            main.run_batch_historical(
                self._context(1), enable_tp_sl=False,
                quota_mode=QUOTA_ADAPTIVE_PROBE,
                telemetry_mode="OFF",
            enable_post_entry_collection=False,)


    def test_resume_explicit_observe_mode_overrides_previous_adaptive_mode(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            context = self._context(2)
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(
                     main, "run_historical_snapshot",
                     side_effect=[self._snapshot(), KeyboardInterrupt()],
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "point_summary",
                     side_effect=self._point_quota,
                 ), \
                 patch.object(
                     main.RateLimitTelemetry, "general_weight_limit_1m",
                     new_callable=PropertyMock, return_value=2400,
                 ):
                self.assertEqual(
                    main.run_batch_historical(
                        context, enable_tp_sl=False,
                        quota_mode=QUOTA_ADAPTIVE_PROBE,
                        telemetry_mode=TELEMETRY_SUMMARY,
                        parallel_profile="P0",
                    enable_post_entry_collection=False,),
                    130,
                )
            run_dir = next(root.iterdir())
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(
                     main, "run_historical_snapshot", return_value=self._snapshot()
                 ):
                self.assertEqual(
                    main.run_batch_historical(
                        context, resume_directory=run_dir,
                        enable_tp_sl=False,
                        quota_mode=QUOTA_OBSERVE_ONLY,
                        telemetry_mode=TELEMETRY_SUMMARY,
                    enable_post_entry_collection=False,),
                    0,
                )
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            self.assertEqual(metadata["quotaMode"], QUOTA_OBSERVE_ONLY)
            self.assertEqual(timeline[-1]["profileDecision"]["action"], "OBSERVE_ONLY")

    def test_resume_preserves_custom_legacy_worker_profile(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            context = self._context(2)
            custom_workers = main.HistoricalWorkerConfig(
                ticker_workers=3, funding_workers=2, analysis_workers=4
            )
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(
                     main, "run_historical_snapshot",
                     side_effect=[self._snapshot(), KeyboardInterrupt()],
                 ):
                self.assertEqual(
                    main.run_batch_historical(
                        context, worker_config=custom_workers,
                        enable_tp_sl=False,
                        quota_mode=QUOTA_FIXED_PROFILE,
                        telemetry_mode=TELEMETRY_SUMMARY,
                        parallel_profile="P0",
                    enable_post_entry_collection=False,),
                    130,
                )
            run_dir = next(root.iterdir())
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch.object(main, "get_exchange_symbols", return_value=[]), \
                 patch.object(main, "get_spot_symbols", return_value=set()), \
                 patch.object(
                     main, "run_historical_snapshot", return_value=self._snapshot()
                 ):
                self.assertEqual(
                    main.run_batch_historical(
                        context, resume_directory=run_dir, enable_tp_sl=False
                    , enable_post_entry_collection=False),
                    0,
                )
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            for row in timeline:
                self.assertEqual(row["parallelExecution"]["profileName"], "CUSTOM")
                self.assertEqual(row["parallelExecution"]["tickerWorkers"], 3)
                self.assertEqual(row["parallelExecution"]["fundingWorkers"], 2)
                self.assertEqual(row["parallelExecution"]["phase2Workers"], 4)



class EvaluationOnlyImmutabilityTest(unittest.TestCase):
    def test_evaluation_only_does_not_modify_source_run(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            model_metadata = main.build_model_metadata()
            metadata = {
                "mode": main.BATCH_HISTORICAL_MODE,
                "status": "COMPLETED",
                "failedPointCount": 0,
                "modelMetadata": model_metadata,
                "artifactStorage": main.artifact_storage_contract(),
                "runStorage": {
                    "schemaVersion": main.RUN_STORAGE_SCHEMA_VERSION,
                    "timelineJournal": main.TIMELINE_JOURNAL_FILENAME,
                    "checkpointMetricsJournal": main.TIMELINE_METRICS_FILENAME,
                    "timelineMaterializedView": "timeline.jsonl",
                    "lifecycleStorageSchemaVersion": (
                        main.LIFECYCLE_STORAGE_SCHEMA_VERSION
                    ),
                    "legacyRunResumeSupported": False,
                    "legacyRunEvaluationSourceSupported": False,
                    "authoritativePointSource": main.TIMELINE_JOURNAL_FILENAME,
                },
            }
            payload_store = main.ResearchPayloadStore(source, create=True)
            main.TimelineJournal(source, create=True)
            (source / "run_metadata.json").write_text(json.dumps(metadata))
            (source / "lifecycle_history.json").write_text(json.dumps({"signals": []}))
            (source / "snapshot_outcomes.jsonl").write_text("")
            (source / main.TP_SL_LIFECYCLE_ARTIFACT).write_text("")
            (source / main.TP_SL_SNAPSHOT_ARTIFACT).write_text("")
            payload_store.checkpoint_manifest(observed_point_count=0)
            before = main._source_artifact_hashes(source)
            output_root = root / "runs"
            with patch.object(main, "BACKTEST_RUNS_PATH", output_root):
                code = main.run_evaluation_only_benchmark(
                    source, 1_800_000_000_000,
                    parallel_profile="P1",
                    quota_mode=QUOTA_FIXED_PROFILE,
                    telemetry_mode=TELEMETRY_SUMMARY,
                )
            self.assertEqual(code, 0)
            after = main._source_artifact_hashes(source)
            self.assertEqual(before, after)
            benchmark_dirs = list((output_root / "evaluation_benchmarks").iterdir())
            self.assertEqual(len(benchmark_dirs), 1)
            self.assertTrue((benchmark_dirs[0] / "parallel_benchmark.json").exists())


if __name__ == "__main__":
    unittest.main()
