import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from parallel_profiles import (
    PROFILE_TRANSITION_POINTS,
    AdaptiveProfileController,
    EndpointConcurrencyRegistry,
    ParallelExecutionConfig,
    PARALLEL_PROFILES,
    profile_config,
    validate_parallel_config,
)


def healthy(**overrides):
    data = {
        "status": "COMPLETED",
        "peakUtilizationPct": 20.0,
        "quotaTelemetryAvailable": True,
        "demandPresent": True,
        "p95LatencyMs": 100.0,
        "pointDurationSeconds": 10.0,
        "http429Count": 0,
        "http418Count": 0,
        "fundingRequestsRolling5m": 0,
        "oiRequestsRolling5m": 0,
    }
    data.update(overrides)
    return data


class AdaptiveProfileControllerTest(unittest.TestCase):
    def test_profile_values_are_frozen(self):
        self.assertEqual(profile_config("P0").ticker_workers, 8)
        self.assertEqual(profile_config("P0").post_entry_workers, 4)
        self.assertEqual(profile_config("P1").outcome_workers, 4)
        self.assertEqual(profile_config("P1").post_entry_workers, 5)
        self.assertEqual(profile_config("P2").phase2_workers, 12)
        self.assertEqual(profile_config("P2").post_entry_workers, 6)
        self.assertEqual(profile_config("P3").kline_concurrency, 16)
        self.assertEqual(profile_config("P3").post_entry_workers, 8)

    def test_post_entry_worker_limit_is_eight(self):
        config = profile_config("P0")
        self.assertEqual(config.to_dict()["postEntryWorkers"], 4)
        with self.assertRaises(ValueError):
            validate_parallel_config(replace(config, post_entry_workers=9))

    def test_promotion_occurs_only_after_two_completed_points(self):
        controller = AdaptiveProfileController("P0")
        first = controller.record_point(healthy())
        self.assertEqual(first.action, "HOLD")
        self.assertEqual(controller.current_profile, "P0")
        second = controller.record_point(healthy())
        self.assertEqual(second.action, "PROMOTE")
        self.assertEqual(controller.current_profile, "P1")

    def test_promotion_uses_worst_peak_in_two_point_window(self):
        controller = AdaptiveProfileController("P1")
        controller.record_point(healthy(peakUtilizationPct=80.0))
        decision = controller.record_point(healthy(peakUtilizationPct=10.0))
        self.assertEqual(decision.action, "HOLD")
        self.assertEqual(controller.current_profile, "P1")
        self.assertIn("PROMOTION_CRITERIA_NOT_MET", decision.reasons)

    def test_missing_quota_telemetry_blocks_promotion(self):
        controller = AdaptiveProfileController("P0")
        controller.record_point(healthy(
            peakUtilizationPct=None, quotaTelemetryAvailable=False
        ))
        decision = controller.record_point(healthy(
            peakUtilizationPct=None, quotaTelemetryAvailable=False
        ))
        self.assertEqual(controller.current_profile, "P0")
        self.assertIn(
            "PROMOTION_BLOCKED_QUOTA_TELEMETRY_UNAVAILABLE", decision.reasons
        )

    def test_no_demand_blocks_promotion(self):
        controller = AdaptiveProfileController("P0")
        controller.record_point(healthy(demandPresent=False))
        decision = controller.record_point(healthy(demandPresent=False))
        self.assertEqual(controller.current_profile, "P0")
        self.assertIn("PROMOTION_BLOCKED_NO_DEMAND", decision.reasons)

    def test_http_429_falls_back_exactly_one_profile(self):
        controller = AdaptiveProfileController("P2")
        decision = controller.record_point(healthy(http429Count=1))
        self.assertEqual(decision.action, "FALLBACK")
        self.assertEqual(decision.previous_profile, "P2")
        self.assertEqual(decision.next_profile, "P1")

    def test_point_failure_falls_back_exactly_one_profile(self):
        controller = AdaptiveProfileController("P3")
        decision = controller.record_point(healthy(status="FAILED"))
        self.assertEqual(decision.next_profile, "P2")
        self.assertIn("POINT_FAILED", decision.reasons)

    def test_timeout_is_an_issue_and_falls_back(self):
        controller = AdaptiveProfileController("P1")
        decision = controller.record_point(healthy(timeoutCount=1))
        self.assertEqual(decision.next_profile, "P0")
        self.assertIn("TIMEOUT", decision.reasons)

    def test_p0_is_fallback_floor(self):
        controller = AdaptiveProfileController("P0")
        decision = controller.record_point(healthy(http429Count=1))
        self.assertEqual(decision.action, "HOLD_AT_MINIMUM")
        self.assertEqual(controller.current_profile, "P0")

    def test_http_418_marks_emergency_stop(self):
        controller = AdaptiveProfileController("P2")
        decision = controller.record_point(healthy(http418Count=1))
        self.assertTrue(decision.emergency_stop)
        self.assertEqual(decision.next_profile, "P1")

    def test_resume_preserves_one_point_evaluation_window(self):
        first = AdaptiveProfileController("P0")
        first.record_point(healthy(peakUtilizationPct=30.0))
        metadata = first.to_dict()
        resumed = AdaptiveProfileController("P0")
        resumed.restore(metadata)
        decision = resumed.record_point(healthy(peakUtilizationPct=40.0))
        self.assertEqual(decision.action, "PROMOTE")
        self.assertEqual(resumed.current_profile, "P1")

    def test_resume_preserves_high_peak_and_blocks_promotion(self):
        first = AdaptiveProfileController("P1")
        first.record_point(healthy(peakUtilizationPct=80.0))
        resumed = AdaptiveProfileController("P0")
        resumed.restore(first.to_dict())
        decision = resumed.record_point(healthy(peakUtilizationPct=10.0))
        self.assertEqual(decision.action, "HOLD")
        self.assertEqual(resumed.current_profile, "P1")

    def test_profile_transition_interval_is_fixed_at_two(self):
        with self.assertRaises(ValueError):
            AdaptiveProfileController("P0", transition_points=3)
        self.assertEqual(PROFILE_TRANSITION_POINTS, 2)

    def test_p3_remains_at_maximum_after_two_points(self):
        controller = AdaptiveProfileController("P3")
        controller.record_point(healthy())
        decision = controller.record_point(healthy())
        self.assertEqual(controller.current_profile, "P3")
        self.assertIn("MAXIMUM_PROFILE_REACHED", decision.reasons)


class EndpointConcurrencyRegistryTest(unittest.TestCase):
    def test_dynamic_kline_limit_is_respected(self):
        config = ParallelExecutionConfig(
            "T", 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2
        )
        registry = EndpointConcurrencyRegistry(config)
        active = 0
        maximum = 0
        lock = threading.Lock()
        gate = threading.Barrier(2)

        def work():
            nonlocal active, maximum
            with registry.slot(
                base_url="https://fapi.binance.com",
                path="/fapi/v1/klines",
                request_stage="PHASE_1",
            ):
                with lock:
                    active += 1
                    maximum = max(maximum, active)
                try:
                    if maximum <= 2:
                        try:
                            gate.wait(timeout=0.2)
                        except threading.BrokenBarrierError:
                            pass
                    time.sleep(0.01)
                finally:
                    with lock:
                        active -= 1

        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(lambda _: work(), range(6)))
        self.assertLessEqual(maximum, 2)
        self.assertGreaterEqual(maximum, 2)

    def test_apply_config_replaces_limits_and_increments_generation(self):
        registry = EndpointConcurrencyRegistry(PARALLEL_PROFILES["P0"])
        generation = registry.generation
        registry.apply_config(PARALLEL_PROFILES["P1"])
        self.assertGreater(registry.generation, generation)
        self.assertEqual(registry.config.profile_name, "P1")


if __name__ == "__main__":
    unittest.main()
