"""Exact historical statistics with fresh live quota state."""
import ast
import copy
import inspect
import json
import subprocess
import sys
import textwrap
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import api_quota as current


BASELINE = "f3cb45f"


def baseline_module():
    name = "_quota_statistics_reference"
    module = types.ModuleType(name)
    module.__file__ = "baseline:api_quota.py"
    sys.modules[name] = module
    code = subprocess.check_output(["git", "show", BASELINE + ":api_quota.py"])
    exec(compile(code, module.__file__, "exec"), module.__dict__)
    return module


def events(count=12):
    return [{
        "latencyMs": float(i % 5) + .1, "queueWaitMs": i / 7,
        "quotaScope": "SPOT" if i % 3 == 0 else "FUTURES",
        "weightUtilizationPct": 80. + i / 10, "usedWeight1m": 1900 + i,
        "fundingRequestsLast5m": i, "oiRequestsLast5m": i // 2,
        "estimatedWeight": None if i % 3 == 0 else 1,
        "httpStatus": (200, 429, 418, 503)[i % 4],
        "concurrencyAtRequest": i % 4, "errorType": "TIMEOUT" if i % 2 else None,
        "httpAttempt": i % 3 + 1, "responseBytes": i * 3,
        "stage": "A" if i % 2 else "B",
        "endpointFamily": "SPOT_KLINE" if i % 3 == 0 else "FUTURES_KLINE",
        "completedAtUtc": f"2026-12-04T00:00:{i % 60:02d}+00:00",
    } for i in range(count)]


class StatisticsCacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = baseline_module()

    def setUp(self):
        self.now = 1796342400.
        self.patch_current = patch.object(current, "utc_now_iso", return_value="2026-12-04T00:00:00+00:00")
        self.patch_current.start()
        self.addCleanup(self.patch_current.stop)
        self.old.utc_now_iso = lambda: "2026-12-04T00:00:00+00:00"
        self.pair = [module.RateLimitTelemetry(now_fn=lambda: self.now) for module in (self.old, current)]

    def compare(self):
        old, new = self.pair
        self.assertEqual(old.summary(), new.summary())
        for width in (5, 10):
            for utilization in (False, True):
                self.assertEqual(old._build_windows(width, utilization_only=utilization), new._build_windows(width, utilization_only=utilization))

    def test_empty_single_even_odd_and_missing_values(self):
        for rows in ([], events(1), events(2), events(9), [{}], [{"latencyMs": -0.0}], [{"latencyMs": "1.25", "httpStatus": "200"}]):
            with self.subTest(rows=rows):
                for telemetry in self.pair:
                    telemetry._events = copy.deepcopy(rows)
                self.compare()

    def test_warm_history_avoids_aggregation_and_return_values_are_isolated(self):
        for telemetry in self.pair:
            telemetry._events = events()
        self.compare()
        new = self.pair[1]
        with patch.object(new, "_aggregate_events", wraps=new._aggregate_events) as calculate:
            result = new.summary()
            new._build_windows()
            self.assertEqual(calculate.call_count, 0)
        result["byStage"]["A"]["requestCount"] = 999
        result["network"]["medianLatencyMs"] = 999
        windows = new._build_windows()
        windows[0]["requestCount"] = 999
        self.compare()

    def test_mutation_replacement_reordering_and_shrink_are_detected(self):
        for telemetry in self.pair:
            telemetry._events = events()
        self.compare()
        for field, value in (("latencyMs", 200.), ("stage", "CHANGED"), ("endpointFamily", "UNKNOWN"), ("weightUtilizationPct", 12.), ("completedAtUtc", "2026-12-04T00:00:01+00:00")):
            for telemetry in self.pair:
                telemetry._events[2][field] = value
            self.compare()
        for telemetry in self.pair:
            telemetry._events = list(reversed(telemetry._events))[:-1]
        self.compare()

    def test_every_aggregate_input_is_in_the_projection(self):
        tree = ast.parse(textwrap.dedent(inspect.getsource(current.RateLimitTelemetry._aggregate_events)))
        fields = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant):
                fields.add(node.args[0].value)
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                fields.add(node.slice.value)
        self.assertTrue(fields <= set(current._STAT_FIELDS), fields - set(current._STAT_FIELDS))
        self.assertTrue({"stage", "endpointFamily", "completedAtUtc"} <= set(current._STAT_FIELDS))

    def test_clock_retry_reservations_and_limit_change_without_new_events(self):
        for telemetry in self.pair:
            telemetry._events = events()
            telemetry.set_general_weight_limit_1m(2400)
            telemetry._reported_usage["X-MBX-USED-WEIGHT-1M"] = (100, self.now)
            telemetry._special_windows["FUNDING_HISTORY_5M"].append(self.now)
        self.compare()
        for step in (61, 241):
            self.now += step
            for telemetry in self.pair:
                telemetry.record_retry()
                telemetry._pause_count += 1
                telemetry._pause_seconds += 1.25
                telemetry._trace_dropped_count += 1
                telemetry._inflight_estimated_futures_weight = 7
                telemetry._pending_special_reservations["OPEN_INTEREST_HISTORY_5M"] = 2
                telemetry.set_general_weight_limit_1m(2300)
            self.compare()

    def test_restore_overlap_late_event_and_bounded_window_cache(self):
        for telemetry in self.pair:
            telemetry._events = events()
        self.compare()
        previous = self.pair[0]._build_windows()
        for telemetry in self.pair:
            telemetry._previous_windows = copy.deepcopy(previous)
            telemetry.restore_summary({"requestCount": 10, "generalWeight": {"secondsInTargetBand": 7}})
            telemetry._events.append({**events(1)[0], "completedAtUtc": "2026-12-03T00:00:00+00:00"})
        self.compare()
        new = self.pair[1]
        for width in range(1, 9):
            new._build_windows(width)
        self.assertLessEqual(len(new._window_cache), 4)

    def test_unsupported_values_take_uncached_path(self):
        class Text(str):
            pass
        for telemetry in self.pair:
            telemetry._events = [{**events(1)[0], "stage": Text("A")}]
        self.compare()
        self.assertIsNone(self.pair[1]._historical_cache)

    def test_signed_zero_and_type_changes_have_distinct_signatures(self):
        signatures = [current._stat_signature(current._stat_projection([{"latencyMs": value}])) for value in (-0.0, 0.0, 0, False)]
        self.assertEqual(len(set(signatures)), 4)
        self.assertIsNone(current._stat_projection([{"latencyMs": float("nan")}]))

    def test_nonfinite_values_keep_reference_outputs_and_errors(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                outputs = []
                for telemetry in self.pair:
                    telemetry._events = [{**events(1)[0], "latencyMs": value}]
                    try:
                        outputs.append(("result", json.dumps(telemetry.summary(), sort_keys=True)))
                    except Exception as error:
                        outputs.append((type(error).__name__, str(error)))
                self.assertEqual(outputs[0], outputs[1])

    def test_only_changed_endpoint_is_recomputed(self):
        telemetry = self.pair[1]
        telemetry._events = events()
        telemetry.summary()
        telemetry._events.append({**events(1)[0], "latencyMs": 99.})
        with patch.object(telemetry, "_aggregate_events", wraps=telemetry._aggregate_events) as calculate:
            telemetry.summary()
        # Total, changed stage B, changed SPOT endpoint; no full window stats
        # are needed by summary's utilization-only view.
        self.assertEqual(calculate.call_count, 3)

    def test_parallel_append_and_summary_keep_consistent_group_counts(self):
        telemetry = self.pair[1]
        def writer():
            for row in events(100):
                with telemetry._lock:
                    telemetry._events.append(row)
        def reader():
            for _ in range(20):
                result = telemetry.summary()
                self.assertEqual(result["requestCount"], sum(v["requestCount"] for v in result["byStage"].values()))
                self.assertEqual(result["requestCount"], sum(v["requestCount"] for v in result["byEndpointFamily"].values()))
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(writer), pool.submit(reader), pool.submit(reader)]
            for future in futures:
                future.result()
        self.assertEqual(telemetry.summary()["requestCount"], 100)


if __name__ == "__main__":
    unittest.main()
