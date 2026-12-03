import json
import queue
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from api_quota import (
    ENDPOINT_QUOTA_REGISTRY,
    QUOTA_FIXED_PROFILE,
    QUOTA_OBSERVE_ONLY,
    TELEMETRY_FULL_TRACE,
    TELEMETRY_SUMMARY,
    RateLimitTelemetry,
    discover_futures_weight_limit,
    estimate_request_weight,
    parse_retry_after,
    parse_weight_headers,
)


class FakeClock:
    def __init__(self, value=1_700_000_000.0):
        self.value = float(value)
        self.sleeps = []

    def now(self):
        return self.value

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(float(seconds))
        self.value += float(seconds)

    def iso(self):
        return datetime.fromtimestamp(self.value, timezone.utc).isoformat(timespec="milliseconds")


class ApiQuotaContractTest(unittest.TestCase):
    def test_weight_headers_are_case_insensitive_and_generic(self):
        parsed = parse_weight_headers({
            "x-mbx-used-weight-1m": "12",
            "X-MBX-USED-WEIGHT-5M": "33.5",
            "Other": "9",
        })
        self.assertEqual(parsed, {
            "X-MBX-USED-WEIGHT-1M": 12.0,
            "X-MBX-USED-WEIGHT-5M": 33.5,
        })

    def test_retry_after_is_case_insensitive(self):
        self.assertEqual(parse_retry_after({"retry-after": "2.5"}), 2.5)
        self.assertIsNone(parse_retry_after({"Retry-After": "bad"}))

    def test_exchange_info_discovers_one_minute_limit(self):
        info = {"rateLimits": [
            {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 5, "limit": 12000},
            {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 2400},
        ]}
        self.assertEqual(discover_futures_weight_limit(info), 2400)

    def test_exchange_info_can_normalize_multi_minute_limit(self):
        info = {"rateLimits": [
            {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 5, "limit": 12000},
        ]}
        self.assertEqual(discover_futures_weight_limit(info), 2400)

    def test_kline_weight_boundaries(self):
        expected = {1: 1, 99: 1, 100: 2, 499: 2, 500: 5, 1000: 5, 1001: 10}
        for limit, weight in expected.items():
            with self.subTest(limit=limit):
                result = estimate_request_weight(
                    "https://fapi.binance.com", "/fapi/v1/klines", {"limit": limit}
                )
                self.assertEqual(result["estimatedWeight"], weight)
                self.assertEqual(result["weightEstimationQuality"], "REGISTRY")

    def test_unknown_endpoint_does_not_silently_use_zero(self):
        result = estimate_request_weight(
            "https://fapi.binance.com", "/unknown", {}
        )
        self.assertIsNone(result["estimatedWeight"])
        self.assertEqual(result["weightEstimationQuality"], "UNKNOWN")

    def _complete_attempt(self, telemetry, path, *, status=200, headers=None, stage="TEST"):
        trace = telemetry.begin_request(
            "https://fapi.binance.com", path, {}, stage=stage
        )
        telemetry.begin_attempt(trace, admission_wait=False)
        telemetry.record_attempt_result(
            trace, http_status=status, headers=headers or {}, latency_ms=5,
            response_bytes=10,
        )
        telemetry.finish_request(trace)

    def test_funding_and_oi_rolling_windows_expire(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            telemetry_mode=TELEMETRY_SUMMARY,
            quota_mode=QUOTA_OBSERVE_ONLY,
            now_fn=clock.now,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        with patch("api_quota.utc_now_iso", side_effect=clock.iso):
            self._complete_attempt(telemetry, "/fapi/v1/fundingRate")
            self._complete_attempt(telemetry, "/futures/data/openInterestHist")
        self.assertEqual(telemetry.rolling_count("FUNDING_HISTORY_5M"), 1)
        self.assertEqual(telemetry.rolling_count("OPEN_INTEREST_HISTORY_5M"), 1)
        clock.value += 301
        self.assertEqual(telemetry.rolling_count("FUNDING_HISTORY_5M"), 0)
        self.assertEqual(telemetry.rolling_count("OPEN_INTEREST_HISTORY_5M"), 0)

    def test_failed_attempt_still_counts_against_special_quota(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            now_fn=clock.now, monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        with patch("api_quota.utc_now_iso", side_effect=clock.iso):
            self._complete_attempt(
                telemetry, "/fapi/v1/fundingRate", status=500
            )
        self.assertEqual(telemetry.rolling_count("FUNDING_HISTORY_5M"), 1)

    def test_thread_safe_attempt_recording_has_unique_ids(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)

        def work(index):
            trace = telemetry.begin_request(
                "https://fapi.binance.com", "/fapi/v1/klines",
                {"limit": 99, "symbol": f"S{index}"}, stage="THREAD",
            )
            telemetry.begin_attempt(trace, admission_wait=False)
            event = telemetry.record_attempt_result(
                trace, http_status=200, headers={}, latency_ms=1
            )
            telemetry.finish_request(trace)
            return event["requestId"]

        with ThreadPoolExecutor(max_workers=12) as executor:
            ids = list(executor.map(work, range(100)))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(telemetry.summary()["requestCount"], 100)

    def test_full_trace_queue_backpressure_never_blocks_http_worker(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_FULL_TRACE)
        telemetry._writer_queue = queue.Queue(maxsize=1)
        started = __import__("time").monotonic()
        for _ in range(5):
            self._complete_attempt(telemetry, "/fapi/v1/time")
        elapsed = __import__("time").monotonic() - started
        self.assertLess(elapsed, 0.5)
        self.assertGreaterEqual(
            telemetry.summary()["errors"]["traceDroppedCount"], 4
        )

    def test_full_trace_flushes_requests_recorded_before_run_directory(self):
        with TemporaryDirectory() as directory:
            telemetry = RateLimitTelemetry(
                telemetry_mode=TELEMETRY_FULL_TRACE,
                quota_mode=QUOTA_OBSERVE_ONLY,
                run_id="pre",
            )
            self._complete_attempt(telemetry, "/fapi/v1/time")
            telemetry.attach_run_directory(directory)
            telemetry.finalize()
            lines = (Path(directory) / "api_quota_telemetry.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
            self.assertEqual(len(lines), 1)

    def test_resume_merges_stage_counts_without_double_counting(self):
        first = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        self._complete_attempt(first, "/fapi/v1/time", stage="CATALOG")
        first_summary = first.summary()
        second = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        second.restore_summary(first_summary)
        self._complete_attempt(second, "/fapi/v1/time", stage="CATALOG")
        summary = second.summary()
        self.assertEqual(summary["requestCount"], 2)
        self.assertEqual(summary["byStage"]["CATALOG"]["requestCount"], 2)
        self.assertEqual(
            summary["resumeAggregateQuality"],
            "APPROXIMATE_PERCENTILES_EXACT_COUNTS",
        )

    def test_safety_only_restore_keeps_live_windows_without_importing_counts(self):
        clock = FakeClock()
        first = RateLimitTelemetry(
            telemetry_mode=TELEMETRY_SUMMARY,
            now_fn=clock.now,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        first.set_general_weight_limit_1m(2400)
        with patch("api_quota.utc_now_iso", side_effect=clock.iso):
            self._complete_attempt(
                first, "/fapi/v1/fundingRate",
                headers={"X-MBX-USED-WEIGHT-1M": "100"},
            )
            seed = first.summary()
        second = RateLimitTelemetry(
            telemetry_mode=TELEMETRY_SUMMARY,
            now_fn=clock.now,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        second.restore_safety_state(seed)
        summary = second.summary()
        self.assertEqual(summary["requestCount"], 0)
        self.assertEqual(second.general_weight_limit_1m, 2400)
        self.assertEqual(second.rolling_count("FUNDING_HISTORY_5M"), 1)
        self.assertEqual(
            second.current_safety_snapshot()["futuresUsedWeight1m"], 100
        )

    def test_resume_preserves_top_level_special_peaks_and_pause_totals(self):
        first = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        self._complete_attempt(first, "/fapi/v1/fundingRate")
        restored = first.summary()
        restored["quotaPauses"] = {"count": 2, "seconds": 1.25}
        second = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        second.restore_summary(restored)
        summary = second.summary()
        self.assertEqual(summary["funding5m"]["peakOwnRequests"], 1)
        self.assertEqual(summary["quotaPauses"], {"count": 2, "seconds": 1.25})

    def test_resume_preserves_top_level_network_parallelism_and_classification(self):
        first = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        first.set_general_weight_limit_1m(2400)
        trace = first.begin_request(
            "https://fapi.binance.com", "/fapi/v1/time", {}, stage="POST_ENTRY"
        )
        first.begin_attempt(trace, admission_wait=False)
        first.record_attempt_result(
            trace, http_status=429,
            headers={"X-MBX-USED-WEIGHT-1M": "100"},
            latency_ms=123, queue_wait_ms=45, response_bytes=99,
        )
        first.finish_request(trace)
        restored = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        restored.restore_summary(first.summary())
        summary = restored.summary()
        self.assertEqual(summary["classification"], "UNSTABLE")
        self.assertEqual(summary["errors"]["http429"], 1)
        self.assertAlmostEqual(summary["network"]["averageLatencyMs"], 123, places=1)
        self.assertEqual(summary["network"]["responseBytes"], 99)
        self.assertEqual(summary["parallelism"]["maxActiveRequests"], 1)
        self.assertEqual(summary["parallelism"]["averageQueueWaitMs"], 45)
        self.assertAlmostEqual(
            summary["generalWeight"]["p95UtilizationPct"],
            100 / 2400 * 100,
        )

    def test_resume_restores_unique_ids_and_does_not_double_count(self):
        with TemporaryDirectory() as directory:
            first = RateLimitTelemetry(
                telemetry_mode=TELEMETRY_FULL_TRACE, run_id="resume"
            )
            first.attach_run_directory(directory)
            self._complete_attempt(first, "/fapi/v1/time")
            first_summary = first.finalize()
            self.assertEqual(first_summary["requestCount"], 1)

            second = RateLimitTelemetry(
                telemetry_mode=TELEMETRY_FULL_TRACE, run_id="resume"
            )
            second.restore_summary(first_summary)
            second.attach_run_directory(directory, resume=True)
            self._complete_attempt(second, "/fapi/v1/time")
            second_summary = second.finalize()
            self.assertEqual(second_summary["requestCount"], 2)
            events = [
                json.loads(line)
                for line in (Path(directory) / "api_quota_telemetry.jsonl").read_text().splitlines()
            ]
            self.assertEqual(len(events), 2)
            self.assertEqual(len({event["requestId"] for event in events}), 2)

    def test_summary_mode_resume_conservatively_restores_recent_special_cost(self):
        clock = FakeClock()
        summary = {
            "generatedAtUtc": clock.iso(),
            "generalWeight": {"limit": 2400},
            "funding5m": {"peakOwnRequests": 4},
            "openInterest5m": {"peakOwnRequests": 3},
        }
        with TemporaryDirectory() as directory:
            telemetry = RateLimitTelemetry(
                telemetry_mode=TELEMETRY_SUMMARY,
                now_fn=clock.now, monotonic_fn=clock.monotonic,
                sleep_fn=clock.sleep,
            )
            telemetry.restore_summary(summary)
            telemetry.attach_run_directory(directory, resume=True)
            self.assertEqual(telemetry.rolling_count("FUNDING_HISTORY_5M"), 4)
            self.assertEqual(telemetry.rolling_count("OPEN_INTEREST_HISTORY_5M"), 3)

    def test_resume_restores_live_special_quota_window_from_trace(self):
        clock = FakeClock()
        with TemporaryDirectory() as directory:
            trace_path = Path(directory) / "api_quota_telemetry.jsonl"
            event = {
                "requestId": "r-R000000001",
                "logicalRequestId": "r-L00000001",
                "path": "/fapi/v1/fundingRate",
                "completedAtUtc": clock.iso(),
            }
            trace_path.write_text(json.dumps(event) + "\n", encoding="utf-8")
            telemetry = RateLimitTelemetry(
                telemetry_mode=TELEMETRY_FULL_TRACE,
                now_fn=clock.now, monotonic_fn=clock.monotonic,
                sleep_fn=clock.sleep,
                run_id="r",
            )
            telemetry.attach_run_directory(directory, resume=True)
            self.assertEqual(telemetry.rolling_count("FUNDING_HISTORY_5M"), 1)
            telemetry.finalize()

    def test_retry_count_is_not_double_counted(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        trace = telemetry.begin_request(
            "https://fapi.binance.com", "/fapi/v1/klines", {"limit": 99}
        )
        telemetry.begin_attempt(trace, admission_wait=False)
        telemetry.record_attempt_result(trace, http_status=500, headers={}, latency_ms=1)
        telemetry.record_retry(trace, 1)
        telemetry.begin_attempt(trace, admission_wait=False)
        telemetry.record_attempt_result(trace, http_status=200, headers={}, latency_ms=1)
        telemetry.finish_request(trace)
        self.assertEqual(telemetry.summary()["errors"]["retryCount"], 1)

    def test_summary_contains_stage_and_endpoint_aggregates(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        self._complete_attempt(
            telemetry, "/fapi/v1/klines", stage="PHASE_1"
        )
        summary = telemetry.summary()
        self.assertEqual(summary["byStage"]["PHASE_1"]["requestCount"], 1)
        self.assertEqual(summary["byEndpointFamily"]["FUTURES_KLINE"]["requestCount"], 1)

    def test_utilization_projection_matches_full_windows_with_late_events(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(now_fn=clock.now, monotonic_fn=clock.monotonic)
        telemetry.set_general_weight_limit_1m(2400)
        with patch("api_quota.utc_now_iso", side_effect=clock.iso):
            self._complete_attempt(telemetry, "/fapi/v1/klines", headers={"X-MBX-USED-WEIGHT-1M": "1950"})
            clock.value += 10
            self._complete_attempt(telemetry, "/fapi/v1/klines", headers={"X-MBX-USED-WEIGHT-1M": "2100"})
            clock.value -= 9
            self._complete_attempt(telemetry, "/fapi/v1/klines", headers={"X-MBX-USED-WEIGHT-1M": "2200"})
        for edited in (False, True):
            with self.subTest(edited=edited):
                if edited:
                    telemetry._events[0]["weightUtilizationPct"] = 83.5
                full = telemetry._build_windows()
                projected = telemetry._build_windows(utilization_only=True)
                self.assertEqual(projected, [
                    {key: window[key] for key in ("windowStartedAtUtc", "windowSeconds", "peakUtilizationPct")}
                    for window in full
                ])
                expected_seconds = sum(
                    window["windowSeconds"] for window in full
                    if window["peakUtilizationPct"] is not None
                    and 80 <= window["peakUtilizationPct"] <= 90
                )
                self.assertEqual(telemetry.summary()["generalWeight"]["secondsInTargetBand"], expected_seconds)

    def test_utilization_projection_retains_restored_window_merge_semantics(self):
        telemetry = RateLimitTelemetry()
        self._complete_attempt(telemetry, "/fapi/v1/klines")
        current = telemetry._build_windows()[0]
        telemetry._previous_windows = [
            {**current, "peakUtilizationPct": 83.0},
            {"windowStartedAtUtc": "2000-01-01T00:00:00+00:00", "windowSeconds": 5, "peakUtilizationPct": 82.0},
        ]
        telemetry.restore_summary({"generalWeight": {"secondsInTargetBand": 7}})
        self.assertEqual(telemetry.summary()["generalWeight"]["secondsInTargetBand"], 12)
        self.assertEqual(len(telemetry._build_windows()), 2)

    def test_flat_stage_aggregates_keep_retry_packet_counts_separate(self):
        telemetry = RateLimitTelemetry()
        self._complete_attempt(telemetry, "/fapi/v1/klines", stage="ONLY_STAGE")
        telemetry.record_retry()
        summary = telemetry.summary()
        self.assertEqual(summary["errors"]["retryCount"], 1)
        self.assertEqual(summary["byStage"]["ONLY_STAGE"]["retryCount"], 0)
        self.assertEqual(summary["byEndpointFamily"]["FUTURES_KLINE"]["retryCount"], 0)

    def test_utilization_summary_still_expires_live_quota_windows(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(now_fn=clock.now, monotonic_fn=clock.monotonic)
        with patch("api_quota.utc_now_iso", side_effect=clock.iso):
            self._complete_attempt(telemetry, "/fapi/v1/fundingRate")
            self.assertEqual(telemetry.summary()["generalWeight"]["current"]["fundingRequestsLast5m"], 1)
            clock.value += 301
            self.assertEqual(telemetry.summary()["generalWeight"]["current"]["fundingRequestsLast5m"], 0)
        self.assertEqual(telemetry.summary()["funding5m"]["peakOwnRequests"], 1)

    def test_stage_only_runtime_context_update_preserves_point_attribution(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.set_runtime_context(
            profile_name="P1", point_index=7, stage="POINT_START"
        )

        telemetry.set_runtime_context(stage="PHASE_1")
        self._complete_attempt(
            telemetry, "/fapi/v1/klines", stage="PHASE_1"
        )

        point_summary = telemetry.point_summary(7)
        self.assertEqual(point_summary["requestCount"], 1)
        self.assertEqual(point_summary["http429Count"], 0)

        telemetry.set_runtime_context(point_index=None, stage="EVALUATION")
        self._complete_attempt(
            telemetry, "/fapi/v1/klines", stage="EVALUATION"
        )
        self.assertEqual(telemetry.point_summary(7)["requestCount"], 1)

    def test_spot_weight_header_does_not_override_futures_quota_state(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.discover_exchange_info({"rateLimits": [{
            "rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE",
            "intervalNum": 1, "limit": 2400,
        }]})
        self._complete_attempt(
            telemetry, "/fapi/v1/time",
            headers={"X-MBX-USED-WEIGHT-1M": "100"},
        )
        trace = telemetry.begin_request(
            "https://api.binance.com", "/api/v3/klines", {"limit": 30}
        )
        telemetry.begin_attempt(trace, admission_wait=False)
        event = telemetry.record_attempt_result(
            trace, http_status=200,
            headers={"X-MBX-USED-WEIGHT-1M": "3"}, latency_ms=1,
        )
        self.assertEqual(event["quotaScope"], "SPOT")
        self.assertEqual(
            telemetry.current_safety_snapshot()["futuresUsedWeight1m"], 100
        )

    def test_reported_and_unexplained_weight_delta_are_recorded(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.discover_exchange_info({"rateLimits": [{
            "rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE",
            "intervalNum": 1, "limit": 2400,
        }]})
        self._complete_attempt(
            telemetry, "/fapi/v1/klines",
            headers={"X-MBX-USED-WEIGHT-1M": "10"},
        )
        trace = telemetry.begin_request(
            "https://fapi.binance.com", "/fapi/v1/klines", {"limit": 99}
        )
        telemetry.begin_attempt(trace, admission_wait=False)
        event = telemetry.record_attempt_result(
            trace, http_status=200,
            headers={"X-MBX-USED-WEIGHT-1M": "11"}, latency_ms=1,
        )
        self.assertEqual(event["reportedWeightDelta"], 1)
        self.assertEqual(event["unexplainedWeightDelta"], 0)

    def test_observe_only_never_pauses_submission(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            quota_mode=QUOTA_OBSERVE_ONLY,
            now_fn=clock.now, monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        telemetry._general_limit_1m = 100
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (99, clock.now())
        self.assertEqual(telemetry.wait_for_capacity(10), 0)
        self.assertEqual(clock.sleeps, [])

    def test_fixed_mode_pauses_before_projected_hard_ceiling(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            quota_mode=QUOTA_FIXED_PROFILE,
            now_fn=clock.now, monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        telemetry._general_limit_1m = 100
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (89, clock.now())
        waited = telemetry.wait_for_capacity(2)
        self.assertGreaterEqual(waited, 60_000)
        self.assertTrue(clock.sleeps)
        self.assertEqual(clock.sleeps[0], 0.5)

    def test_fixed_mode_emergency_pressure_uses_longer_pause(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            quota_mode=QUOTA_FIXED_PROFILE,
            now_fn=clock.now, monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        telemetry._general_limit_1m = 100
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (91, clock.now())
        telemetry.wait_for_capacity(2)
        self.assertTrue(clock.sleeps)
        self.assertEqual(clock.sleeps[0], 1.0)


    def test_summary_resume_restores_special_quota_and_reported_usage(self):
        clock = FakeClock()
        first = RateLimitTelemetry(
            telemetry_mode=TELEMETRY_SUMMARY,
            now_fn=clock.now, monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        first.discover_exchange_info({"rateLimits": [{
            "rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE",
            "intervalNum": 1, "limit": 2400,
        }]})
        with patch("api_quota.utc_now_iso", side_effect=clock.iso):
            self._complete_attempt(
                first, "/fapi/v1/fundingRate",
                headers={"X-MBX-USED-WEIGHT-1M": "100"},
            )
        summary = first.summary()
        second = RateLimitTelemetry(
            telemetry_mode=TELEMETRY_SUMMARY,
            now_fn=clock.now, monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        second.restore_summary(summary)
        self.assertEqual(second.rolling_count("FUNDING_HISTORY_5M"), 1)
        self.assertEqual(
            second.current_safety_snapshot()["futuresUsedWeight1m"], 100
        )
        clock.value += 301
        self.assertEqual(second.rolling_count("FUNDING_HISTORY_5M"), 0)
        self.assertEqual(
            second.current_safety_snapshot()["futuresUsedWeight1m"], 0
        )



    def test_concurrent_general_admission_reserves_projected_weight_atomically(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            quota_mode=QUOTA_FIXED_PROFILE,
            now_fn=clock.now,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
            hard_ceiling_pct=90,
        )
        telemetry._general_limit_1m = 2400
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (
            2150, clock.now()
        )
        traces = [
            telemetry.begin_request(
                "https://fapi.binance.com", "/fapi/v1/klines",
                {"limit": 500, "symbol": f"S{index}"}, stage="CONCURRENT",
            )
            for index in range(8)
        ]
        with ThreadPoolExecutor(max_workers=8) as executor:
            reservations = list(
                executor.map(telemetry.try_acquire_capacity_reservation, traces)
            )
        accepted = [item for item in reservations if item is not None]
        self.assertEqual(len(accepted), 1)
        safety = telemetry.current_safety_snapshot()
        self.assertEqual(safety["inflightEstimatedFuturesWeight"], 5)
        self.assertEqual(safety["projectedFuturesUsedWeight1m"], 2155)
        self.assertLess(safety["projectedFuturesWeight1mPct"], 90)
        for reservation in accepted:
            telemetry.cancel_capacity_reservation(reservation)
        self.assertEqual(
            telemetry.current_safety_snapshot()["inflightEstimatedFuturesWeight"],
            0,
        )

    def test_capacity_wait_honors_cooperative_cancellation_check(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            quota_mode=QUOTA_FIXED_PROFILE,
            now_fn=clock.now,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        telemetry._general_limit_1m = 2400
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (
            2399, clock.now()
        )
        trace = telemetry.begin_request(
            "https://fapi.binance.com", "/fapi/v1/klines", {"limit": 500}
        )
        checks = {"count": 0}

        def cancellation_check():
            checks["count"] += 1
            if checks["count"] >= 2:
                raise RuntimeError("cancelled")

        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            telemetry.acquire_capacity_reservation(
                trace, cancellation_check=cancellation_check
            )
        self.assertEqual(clock.sleeps, [1.0])
        self.assertEqual(
            telemetry.current_safety_snapshot()["inflightEstimatedFuturesWeight"],
            0,
        )

    def test_concurrent_funding_admission_counts_pending_reservations(self):
        clock = FakeClock()
        telemetry = RateLimitTelemetry(
            quota_mode=QUOTA_FIXED_PROFILE,
            now_fn=clock.now,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
            hard_ceiling_pct=90,
        )
        with telemetry._lock:
            telemetry._special_windows["FUNDING_HISTORY_5M"].extend(
                [clock.now()] * 448
            )
        traces = [
            telemetry.begin_request(
                "https://fapi.binance.com", "/fapi/v1/fundingRate",
                {"symbol": f"S{index}"}, stage="FUNDING",
            )
            for index in range(8)
        ]
        with ThreadPoolExecutor(max_workers=8) as executor:
            reservations = list(
                executor.map(telemetry.try_acquire_capacity_reservation, traces)
            )
        accepted = [item for item in reservations if item is not None]
        self.assertEqual(len(accepted), 1)
        safety = telemetry.current_safety_snapshot()
        self.assertEqual(safety["fundingRequestsLast5m"], 448)
        self.assertEqual(safety["pendingFundingReservations"], 1)
        self.assertEqual(safety["fundingProjectedRequestsLast5m"], 449)
        self.assertLess(safety["fundingProjectedUtilizationPct"], 90)
        telemetry.mark_reservation_sent(accepted[0])
        sent = telemetry.current_safety_snapshot()
        self.assertEqual(sent["pendingFundingReservations"], 0)
        self.assertEqual(sent["fundingRequestsLast5m"], 449)
        telemetry.cancel_capacity_reservation(accepted[0])
        self.assertEqual(
            telemetry.current_safety_snapshot()["inflightEstimatedFuturesWeight"],
            0,
        )

    def test_cancelled_unsent_reservation_releases_all_ledgers(self):
        telemetry = RateLimitTelemetry(quota_mode=QUOTA_FIXED_PROFILE)
        telemetry._general_limit_1m = 2400
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (100, telemetry._now())
        trace = telemetry.begin_request(
            "https://fapi.binance.com", "/fapi/v1/fundingRate", {"symbol": "TEST"}
        )
        reservation = telemetry.acquire_capacity_reservation(trace)
        before = telemetry.current_safety_snapshot()
        self.assertEqual(before["pendingFundingReservations"], 1)
        self.assertGreater(before["inflightEstimatedFuturesWeight"], 0)
        telemetry.finish_request(trace)
        after = telemetry.current_safety_snapshot()
        self.assertEqual(after["pendingFundingReservations"], 0)
        self.assertEqual(after["inflightEstimatedFuturesWeight"], 0)
        self.assertEqual(after["fundingRequestsLast5m"], 0)
        telemetry.cancel_capacity_reservation(reservation)

    def test_sent_error_releases_general_reservation_without_losing_special_cost(self):
        telemetry = RateLimitTelemetry(quota_mode=QUOTA_FIXED_PROFILE)
        telemetry._general_limit_1m = 2400
        telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (100, telemetry._now())
        trace = telemetry.begin_request(
            "https://fapi.binance.com", "/fapi/v1/fundingRate", {"symbol": "TEST"}
        )
        reservation = telemetry.acquire_capacity_reservation(trace)
        telemetry.begin_attempt(
            trace, admission_wait=False, reservation=reservation, mark_sent=False
        )
        telemetry.mark_attempt_sent(trace)
        telemetry.record_attempt_result(
            trace, http_status=429, headers={"Retry-After": "1"}, latency_ms=1
        )
        telemetry.finish_request(trace)
        safety = telemetry.current_safety_snapshot()
        self.assertEqual(safety["inflightEstimatedFuturesWeight"], 0)
        self.assertEqual(safety["pendingFundingReservations"], 0)
        self.assertEqual(safety["fundingRequestsLast5m"], 1)
        self.assertEqual(telemetry.summary()["quotaAdmission"]["activeReservationCount"], 0)

    def test_restored_spot_aggregate_drops_legacy_futures_quota_values(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.restore_summary({
            "requestCount": 1,
            "estimatedWeight": 1,
            "unknownWeightRequestCount": 0,
            "byEndpointFamily": {
                "SPOT_KLINE": {
                    "requestCount": 1,
                    "estimatedWeight": 1,
                    "unknownWeightRequestCount": 0,
                    "peakUsedWeight1m": 1900,
                    "peakUtilizationPct": 79.2,
                    "p95UtilizationPct": 79.2,
                    "fundingRequestsRolling5m": 40,
                    "oiRequestsRolling5m": 30,
                }
            },
        })
        aggregate = telemetry.summary()["byEndpointFamily"]["SPOT_KLINE"]
        self.assertEqual(aggregate["quotaScope"], "SPOT")
        self.assertIsNone(aggregate["peakUsedWeight1m"])
        self.assertIsNone(aggregate["peakUtilizationPct"])
        self.assertIsNone(aggregate["p95UtilizationPct"])
        self.assertIsNone(aggregate["fundingRequestsRolling5m"])
        self.assertIsNone(aggregate["oiRequestsRolling5m"])

    def test_spot_endpoint_aggregate_has_no_futures_quota_utilization(self):
        telemetry = RateLimitTelemetry(telemetry_mode=TELEMETRY_SUMMARY)
        telemetry.discover_exchange_info({"rateLimits": [{
            "rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE",
            "intervalNum": 1, "limit": 2400,
        }]})
        self._complete_attempt(
            telemetry, "/fapi/v1/time",
            headers={"X-MBX-USED-WEIGHT-1M": "100"},
        )
        trace = telemetry.begin_request(
            "https://api.binance.com", "/api/v3/klines", {"limit": 30}
        )
        telemetry.begin_attempt(trace, admission_wait=False)
        event = telemetry.record_attempt_result(
            trace, http_status=200,
            headers={"X-MBX-USED-WEIGHT-1M": "3"}, latency_ms=1,
        )
        telemetry.finish_request(trace)
        self.assertIsNone(event["usedWeight1m"])
        self.assertIsNone(event["weightUtilizationPct"])
        self.assertIsNone(event["futuresUsedWeight1m"])
        self.assertEqual(
            event["spotUsedWeightHeaders"], {"X-MBX-USED-WEIGHT-1M": 3.0}
        )
        aggregate = telemetry.summary()["byEndpointFamily"]["SPOT_KLINE"]
        self.assertIsNone(aggregate["peakUsedWeight1m"])
        self.assertIsNone(aggregate["peakUtilizationPct"])
        self.assertIsNone(aggregate["p95UtilizationPct"])


if __name__ == "__main__":
    unittest.main()
