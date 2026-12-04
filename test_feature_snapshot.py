import ast
import copy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import feature_snapshot as snapshot_module

from feature_snapshot import (
    FEATURE_SNAPSHOT_CORE_VERSION,
    build_15m_base_feature_context,
    build_breakout_rvol_feature_context,
    build_candle_shape_feature_context,
    build_feature_snapshot_core,
    build_hourly_feature_context,
    build_oi_feature_context,
    feature_snapshot_canonical_hash,
    feature_snapshot_json_contract,
    find_forbidden_feature_paths,
    validate_feature_snapshot_core,
)

BASE_DIR = Path(__file__).resolve().parent


def candle(index, *, close=100.0, volume=10.0, taker=6.0):
    open_time = index * 900_000
    return [
        open_time, "100", "103", "99", str(close), "0",
        str(open_time + 899_999), str(volume), "0", "0", str(taker), "0",
    ]


def valid_core(**overrides):
    breakout_attempt = {
        "attemptId": "A1", "level": 101.0, "status": "HOLDING",
        "breakoutCandleOpenTime": 1_000, "breakoutCandleCloseTime": 1_999,
        "barsSinceBreakout": 0, "firstFailureTime": None, "retestCount": 0,
    }
    groups = {
        "identity": {
            "symbol": "TESTUSDT", "analysisTimeMs": 2_000_000,
            "analysisPrice": 102.0, "currentPrice": 102.5,
            "signalCandleOpenTime": 1_000_000, "signalCandleCloseTime": 1_899_999,
        },
        "price": {
            "quoteVolume24h": 20_000_000.0, "priceChange24hPct": 2.0,
            "priceChange1hPct": 0.4,
        },
        "hourly": {
            "normalizedMove1h": 0.4, "atr14_1h": 1.0, "atrPct1h": 1.0,
            "smaAtr14_1h": 1.0, "smaAtrPct1h": 1.0, "ema20_1h": 100.0,
            "ema50_1h": 99.0, "emaDistanceAtr": 2.0, "trend1h": "BULLISH",
        },
        "volume_order_flow": {
            "relativeVolume15m": 0.7, "rvolBasis": "LATEST_CANDLE",
            "rvolCandleOpenTime": 1_000_000, "breakoutCandleRvol15m": 1.2,
            "breakoutCandleOpenTime": 1_000_000, "takerBuyShare15mPct": 60.0,
            "takerBuyShare1hPct": 55.0, "cvdProxy1hQuote": 1000.0,
            "cvdDeltaRatio1hPct": 10.0, "cvdDirection": "POSITIVE",
            "takerDeltaDirection": "POSITIVE",
        },
        "oi": {
            "openInterestChange1hPct": 1.0, "openInterestOldest": 100.0,
            "openInterestLatest": 101.0, "openInterestValueOldest": 1000.0,
            "openInterestValueLatest": 1020.0, "openInterestLatestTimestamp": 1_900_000,
            "openInterestCutoffTime": 2_000_000, "openInterestWindowMinutes": 60.0,
            "oiDataAvailable": True, "oiChangeAvailable": True, "oiSampleCount": 5,
        },
        "funding": {"fundingRatePct": 0.01, "fundingDataAvailable": True},
        "spot": {
            "spotSymbol": "TESTUSDT", "spotRvol15m": 1.5,
            "spotConfirmation": "MODERATE", "spotDataQuality": "AVAILABLE",
            "spotDataAvailable": True, "timeAlignmentAvailable": True,
        },
        "breakout": {
            "breakout": True, "breakoutLevel": 101.0, "breakoutHolding": True,
            "barsSinceBreakout": 0, "breakoutFreshness": "FRESH_BREAKOUT",
            "breakoutObservationWindow": {"bars": 8},
            "breakoutAttempts": [breakout_attempt],
            "initialVisibleBreakoutAttempt": breakout_attempt,
            "latestBreakoutAttempt": breakout_attempt,
            "initialBreakoutLevel": 101.0, "latestBreakoutLevel": 101.0,
            "initialSetupHolding": True, "latestBreakoutAttemptHolding": True,
            "breakoutAttemptCount": 1, "retestCount": 0, "breakoutExtensionAtr": 1.0,
        },
        "candle_shape": {
            "latestOpen": 100.0, "latestHigh": 103.0, "latestLow": 99.0,
            "latestClose": 102.0, "candleRange": 4.0, "upperWickRatio": 0.25,
            "lowerWickRatio": 0.25, "closeLocation": 0.75,
        },
        "positioning": {
            "positioningScenario": "MIXED_POSITIONING", "positioningScore": 0,
            "fundingModifier": 0, "riskModifier": 0, "excessVolatilityRisk": False,
            "buyerAbsorptionRisk": False, "leverageOnlyMove": False,
        },
        "quality": {"dataQuality": "COMPLETE", "missingFeatures": []},
    }
    for group, values in overrides.items():
        groups[group].update(values)
    return build_feature_snapshot_core(**groups)


class FeatureSnapshotPurityTest(unittest.TestCase):
    def test_module_has_no_protected_or_network_imports(self):
        tree = ast.parse((BASE_DIR / "feature_snapshot.py").read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        forbidden = {
            "main", "requests", "api_quota", "backtest_lab", "mfe_path", "tp_sl",
            "candidate_variants", "market_structure", "post_entry_research",
        }
        self.assertFalse(imports & forbidden, imports & forbidden)

    def test_import_has_no_filesystem_side_effect(self):
        with TemporaryDirectory() as directory:
            env = os.environ.copy(); env["PYTHONPATH"] = str(BASE_DIR)
            before = sorted(Path(directory).iterdir())
            subprocess.run(
                [sys.executable, "-c", "import feature_snapshot; print(feature_snapshot.FEATURE_SNAPSHOT_CORE_VERSION)"],
                cwd=directory, env=env, check=True, capture_output=True, text=True,
            )
            self.assertEqual(before, sorted(Path(directory).iterdir()))


class ContractKeyMemoizationTest(unittest.TestCase):
    def setUp(self):
        self.caches = (
            snapshot_module._normalized_contract_key_text,
            snapshot_module._contract_key_tokens_text,
        )
        for cache in self.caches:
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)

    def test_original_text_preserves_camel_case_and_separator_semantics(self):
        cases = (
            ("timeToMfeMinutes", "timetomfeminutes", ("time", "to", "mfe", "minutes"), True),
            ("timetomfeminutes", "timetomfeminutes", ("timetomfeminutes",), False),
            ("Take-Profit_Hit", "takeprofithit", ("take", "profit", "hit"), True),
            ("breakoutLevel", "breakoutlevel", ("breakout", "level"), False),
            ("未来_2", "未来2", ("2",), False),
            ("", "", (), False),
        )
        for _ in range(2):
            for key, normalized, tokens, forbidden in cases:
                with self.subTest(key=key):
                    self.assertEqual(snapshot_module._normalized_contract_key(key), normalized)
                    self.assertEqual(snapshot_module._contract_key_tokens(key), tokens)
                    self.assertEqual(snapshot_module._is_forbidden_future_key(key), forbidden)
        self.assertTrue(all(cache.cache_info().hits > 0 for cache in self.caches))

    def test_each_cache_remains_bounded_and_eviction_preserves_results(self):
        for index in range(8300):
            key = f"safeField_{index}"
            self.assertEqual(snapshot_module._normalized_contract_key(key), f"safefield{index}")
            self.assertEqual(snapshot_module._contract_key_tokens(key), ("safe", "field", str(index)))
        for cache in self.caches:
            self.assertEqual(cache.cache_info().maxsize, 8192)
            self.assertLessEqual(cache.cache_info().currsize, 8192)
        self.assertEqual(snapshot_module._normalized_contract_key("safeField_0"), "safefield0")
        self.assertEqual(snapshot_module._contract_key_tokens("safeField_0"), ("safe", "field", "0"))

    def test_non_string_and_string_subclass_conversion_is_not_cached(self):
        class ChangingKey:
            __hash__ = None

            def __init__(self):
                self.text, self.calls = "futureThing", 0

            def __str__(self):
                self.calls += 1
                return self.text

        class ChangingString(str):
            __hash__ = None

            def __str__(self):
                self.calls += 1
                return self.text

        first, second = ChangingKey(), ChangingString("original")
        second.text, second.calls = "futureThing", 0
        for key in (first, second):
            self.assertEqual(snapshot_module._normalized_contract_key(key), "futurething")
            self.assertEqual(snapshot_module._contract_key_tokens(key), ("future", "thing"))
            key.text = "priceNow"
            self.assertEqual(snapshot_module._normalized_contract_key(key), "pricenow")
            self.assertEqual(snapshot_module._contract_key_tokens(key), ("price", "now"))
            self.assertEqual(key.calls, 4)
        self.assertEqual(snapshot_module._normalized_contract_key([1, 2]), "12")
        self.assertEqual(snapshot_module._contract_key_tokens([1, 2]), ("1", "2"))
        self.assertTrue(all(cache.cache_info().currsize == 0 for cache in self.caches))

    def test_warm_transforms_do_not_cache_rule_decisions(self):
        self.assertFalse(snapshot_module._is_forbidden_future_key("freshSignalKey"))
        with patch.object(snapshot_module, "_FORBIDDEN_NORMALIZED_EXACT", frozenset({"freshsignalkey"})):
            self.assertTrue(snapshot_module._is_forbidden_future_key("freshSignalKey"))
        self.assertFalse(snapshot_module._is_forbidden_future_key("freshSignalKey"))

    def test_nested_mutation_is_still_rejected_after_cache_warmup(self):
        core = valid_core()
        validate_feature_snapshot_core(core)
        for key in ("futureLongMfe4h", "futureLongMae1h", "tpSlOutcome", "remainingLongMfePct"):
            expected_path = f"$.breakoutObservationWindow.nested[0].{key}"
            self.assertEqual(snapshot_module.find_forbidden_future_paths({key: 1}), (f"$.{key}",))
            mutated = copy.deepcopy(core)
            mutated["breakoutObservationWindow"] = {"nested": [{key: 1}]}
            self.assertIn(expected_path, find_forbidden_feature_paths(mutated))
            with self.assertRaises(ValueError) as raised:
                validate_feature_snapshot_core(mutated)
            self.assertIn(expected_path, str(raised.exception))

    def test_causal_path_exception_is_not_shared_with_other_paths(self):
        from post_entry_research.collector import _find_forbidden_feature_record_paths

        allowed = {"features": {"targetAwareStructure": {"targets": {
            "one": {"bearishFvg": {"levels": [{"remainingLower": 1}]}}
        }}}}
        self.assertEqual(_find_forbidden_feature_record_paths(allowed), ())
        forbidden = {"other": [{"remainingLower": 1}]}
        self.assertEqual(_find_forbidden_feature_record_paths(forbidden), ("$.other[0].remainingLower",))
        self.assertEqual(_find_forbidden_feature_record_paths(allowed), ())


class FilterNeutralCalculationTest(unittest.TestCase):
    def test_15m_base_calculation_is_threshold_neutral(self):
        candles = [candle(i) for i in range(30)]
        candles[-5][4] = "100"
        candles[-1][4] = "100.4"
        context = build_15m_base_feature_context(candles, price_change_window_candles=4)
        self.assertAlmostEqual(context["priceChange"], 0.4)
        self.assertIn("takerBuyShare1hPct", context)
        self.assertNotIn("rejected", context)
        self.assertNotIn("signalStatus", context)

    def test_rvol_context_does_not_apply_minimum_gate(self):
        candles = [candle(i, volume=10) for i in range(30)]
        context = build_breakout_rvol_feature_context(
            candles, breakout_level=101, breakout_holding=False,
            bars_since_breakout=None, breakout_freshness="NO_BREAKOUT",
            breakout_attempts=[], breakout_observation_window={"bars": 8},
            breakout_snapshot={
                "initialVisibleBreakoutAttempt": {}, "latestBreakoutAttempt": {},
                "initialBreakoutLevel": None, "latestBreakoutLevel": None,
                "initialSetupHolding": False, "latestBreakoutAttemptHolding": False,
                "breakoutAttemptCount": 0, "retestCount": 0,
            },
        )
        self.assertEqual(context["relativeVolume15m"], 1.0)
        self.assertNotIn("rejected", context)

    def test_candle_shape_is_a_separate_pure_calculation(self):
        latest = candle(1, close=102)
        shape = build_candle_shape_feature_context(latest)
        self.assertEqual(shape["latestOpen"], 100.0)
        self.assertEqual(shape["latestClose"], 102.0)
        self.assertAlmostEqual(shape["closeLocation"], 0.75)

    def test_hourly_formula_matches_existing_order(self):
        result = build_hourly_feature_context(
            latest_close=102, close_4_candles_ago=100,
            hourly={"atr14_1h": 2, "atrPct1h": 2, "smaAtr14_1h": 2,
                    "smaAtrPct1h": 2, "ema20_1h": 100, "ema50_1h": 99,
                    "trend1h": "BULLISH"},
        )
        self.assertEqual(result["normalizedMove1h"], 1.0)
        self.assertEqual(result["emaDistanceAtr"], 1.0)

    def test_oi_context_can_represent_missing_or_misaligned_data(self):
        cutoff = 4_000_000
        one = [{"timestamp": cutoff, "sumOpenInterest": "100", "sumOpenInterestValue": "1000"}]
        result = build_oi_feature_context(one, cutoff)
        self.assertEqual(result["sampleCount"], 1)
        self.assertIsNone(result["openInterestWindowMinutes"])
        self.assertTrue(result["oiDataAvailable"])
        self.assertFalse(result["oiChangeAvailable"])
        self.assertEqual(result["oiSampleCount"], 1)
        self.assertIsNone(result["openInterestChange1hPct"])
        self.assertNotIn("uncertain", result)

    def test_oi_context_emits_exact_non_overlapping_15m_activity(self):
        cutoff = 4_500_000
        values = (100.0, 102.0, 99.0, 101.0, 103.0)
        records = [
            {
                "timestamp": cutoff - (4 - index) * 900_000,
                "sumOpenInterest": str(value),
                "sumOpenInterestValue": str(value * 10),
            }
            for index, value in enumerate(values)
        ]
        result = build_oi_feature_context(records, cutoff)
        self.assertEqual(result["oiNow"], 103.0)
        self.assertEqual(result["oi15mAgo"], 101.0)
        self.assertEqual(result["oi30mAgo"], 99.0)
        self.assertAlmostEqual(result["oiReturn15m"], (103 / 101 - 1) * 100)
        self.assertAlmostEqual(result["absOiReturn15m"], (103 / 101 - 1) * 100)
        self.assertEqual(result["oiDirection"], "EXPANSION")
        self.assertAlmostEqual(
            result["oiAcceleration15"],
            (103 / 101 - 1) * 100 - (101 / 99 - 1) * 100,
        )


class FeatureCoreContractTest(unittest.TestCase):
    def test_version_and_default_contract_are_json_safe(self):
        core = valid_core()
        self.assertEqual(core["featureCoreVersion"], FEATURE_SNAPSHOT_CORE_VERSION)
        json.dumps(core, allow_nan=False)

    def test_threshold_below_observations_are_valid(self):
        core = valid_core(price={"priceChange1hPct": 0.4}, volume_order_flow={"relativeVolume15m": 0.7})
        self.assertEqual(core["priceChange1hPct"], 0.4)
        self.assertEqual(core["relativeVolume15m"], 0.7)
        self.assertNotIn("signalStatus", core)

    def test_missing_external_data_is_none_not_fabricated_zero(self):
        core = valid_core(
            funding={"fundingRatePct": None, "fundingDataAvailable": False},
            spot={"spotRvol15m": None, "spotConfirmation": "UNAVAILABLE",
                  "spotDataQuality": "UNAVAILABLE", "spotDataAvailable": False,
                  "timeAlignmentAvailable": True},
            quality={"dataQuality": "PARTIAL", "missingFeatures": ["fundingRatePct", "spotRvol15m"]},
        )
        self.assertIsNone(core["fundingRatePct"])
        self.assertIsNone(core["spotRvol15m"])

    def test_complete_quality_rejects_structurally_missing_observations(self):
        with self.assertRaisesRegex(ValueError, "COMPLETE core zorunlu observation eksik"):
            build_feature_snapshot_core(
                identity={
                    "symbol": "X", "analysisTimeMs": 2_000_000,
                    "analysisPrice": 1.0, "currentPrice": 1.0,
                    "signalCandleOpenTime": 1_000_000,
                    "signalCandleCloseTime": 1_899_999,
                },
                quality={"dataQuality": "COMPLETE", "missingFeatures": []},
            )

    def test_partial_quality_requires_explicit_missing_reason(self):
        with self.assertRaisesRegex(ValueError, "PARTIAL core en az bir missingFeatures"):
            valid_core(
                funding={"fundingRatePct": None, "fundingDataAvailable": False},
                quality={"dataQuality": "PARTIAL", "missingFeatures": []},
            )

    def test_temporal_invariants_reject_future_candle_and_oi(self):
        with self.assertRaisesRegex(ValueError, "analysisTimeMs öncesinde"):
            valid_core(identity={"analysisTimeMs": 1_500_000, "signalCandleCloseTime": 1_899_999})
        with self.assertRaisesRegex(ValueError, "cutoff'tan ileri"):
            valid_core(oi={"openInterestLatestTimestamp": 2_000_001})
        with self.assertRaisesRegex(ValueError, "analysisTimeMs'den ileri"):
            valid_core(oi={"openInterestCutoffTime": 2_000_001})

    def test_all_declared_contract_fields_are_present(self):
        core = valid_core()
        from feature_snapshot import FEATURE_SNAPSHOT_FIELDS
        self.assertEqual(set(core), set(FEATURE_SNAPSHOT_FIELDS))

    def test_unknown_feature_is_rejected(self):
        with self.assertRaises(KeyError):
            build_feature_snapshot_core(
                identity={"symbol": "X", "analysisTimeMs": 1, "analysisPrice": 1,
                          "currentPrice": 1, "signalCandleOpenTime": 0,
                          "signalCandleCloseTime": 0, "surprise": 1},
                quality={"dataQuality": "COMPLETE", "missingFeatures": []},
            )

    def test_nan_inf_and_bool_numeric_are_rejected(self):
        for value in (math.nan, math.inf, -math.inf, True):
            with self.subTest(value=value):
                with self.assertRaises((TypeError, ValueError)):
                    valid_core(price={"priceChange1hPct": value})

    def test_negative_timestamp_is_rejected(self):
        with self.assertRaises(ValueError):
            valid_core(identity={"analysisTimeMs": -1})

    def test_future_and_decision_fields_are_rejected_recursively(self):
        core = valid_core()
        for forbidden_key in (
            "futureLabels", "futureLongMfe4h", "futureLongMfe1h",
            "futureLongMae1h", "futureShortMfe4h", "futureReturnPct",
            "remainingLongMfePct", "tpSlOutcome", "takeProfitHit",
            "stopLossHit", "mfePct", "maePct", "outcomes", "excursions",
        ):
            payload = {"nested": [{forbidden_key: {"LEAK": True}}]}
            mutated = copy.deepcopy(core)
            mutated["breakoutObservationWindow"] = payload
            paths = find_forbidden_feature_paths(mutated)
            self.assertTrue(paths)
            with self.assertRaises(ValueError):
                validate_feature_snapshot_core(mutated)

    def test_detached_nested_input_and_serialized_output(self):
        attempts = valid_core()["breakoutAttempts"]
        source_attempts = copy.deepcopy(attempts)
        core = valid_core(breakout={"breakoutAttempts": source_attempts})
        source_attempts[0]["level"] = 999
        self.assertNotEqual(core["breakoutAttempts"][0]["level"], 999)
        external = feature_snapshot_json_contract(core)
        external["breakoutAttempts"][0]["level"] = 777
        self.assertNotEqual(core["breakoutAttempts"][0]["level"], 777)

    def test_hash_is_deterministic_100_times(self):
        core = valid_core()
        hashes = {feature_snapshot_canonical_hash(core) for _ in range(100)}
        self.assertEqual(len(hashes), 1)
        value = hashes.pop()
        self.assertRegex(value, r"^[0-9a-f]{64}$")

    def test_core_mutation_changes_hash(self):
        a = valid_core()
        b = copy.deepcopy(a); b["priceChange1hPct"] = 0.41
        self.assertNotEqual(feature_snapshot_canonical_hash(a), feature_snapshot_canonical_hash(b))


if __name__ == "__main__":
    unittest.main()
