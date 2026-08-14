import copy
import hashlib
import json
import math
import os
import unittest
from unittest.mock import patch

import main

from long_entry_policy.prod4 import (
    PROD_4_FILTER_MANIFEST,
    PROD_4_FILTER_MANIFEST_HASH,
    build_prod4_candidate_contract,
    compute_recovery_from_recent_low_atr,
    derive_prod4_feature_context,
    derive_path_features_from_closed_15m,
    evaluate_prod4,
    get_prod4_filter_manifest,
)


def _base_features():
    return {
        "relativeVolume15m": 1.5,
        "setupType": "OTHER",
        "recoveryFromRecentLowAtr": 0.5,
        "openInterestChange1hPct": 0.5,
        "spotConfirmation": "STRONG",
        "normalizedMove1h": 0.5,
        "priceChange1hPct": 2.0,
        "priceChange45mPct": 2.0,
        "rolling1hMomentumDelta30mPctPoints": 0.0,
        "takerBuyShare1hPct": 60.0,
        "spotToFuturesRvolRatio": 1.5,
    }


def _filter(result, filter_id):
    return next(item for item in result["filters"] if item["filterId"] == filter_id)


class Prod4ManifestTests(unittest.TestCase):
    def test_manifest_is_frozen_machine_readable_and_hash_exact(self):
        manifest = get_prod4_filter_manifest()
        canonical = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        self.assertEqual(hashlib.sha256(canonical).hexdigest(), PROD_4_FILTER_MANIFEST_HASH)
        self.assertEqual(manifest["consumerScope"], "LONG_ENTRY_ONLY")
        self.assertEqual(
            [item["filterId"] for item in manifest["filters"]],
            ["Conservative", "M2", "PathExtreme", "FastRelMismatch"],
        )
        with self.assertRaises(TypeError):
            PROD_4_FILTER_MANIFEST["consumerScope"] = "GLOBAL"
        manifest["consumerScope"] = "MUTATED_COPY"
        self.assertEqual(PROD_4_FILTER_MANIFEST["consumerScope"], "LONG_ENTRY_ONLY")

    def test_fast_manifest_has_no_oi_alternative(self):
        manifest = get_prod4_filter_manifest()
        fast = next(item for item in manifest["filters"] if item["filterId"] == "FastRelMismatch")
        fields = [item["field"] for item in fast["predicates"]]
        self.assertEqual(
            fields,
            [
                "priceChange1hPct",
                "priceChange45mPct",
                "takerBuyShare1hPct",
                "spotToFuturesRvolRatio",
            ],
        )
        self.assertNotIn("openInterestChange1hPct", fields)

    def test_recovery_manifest_freezes_exact_sources_and_causal_window(self):
        semantics = get_prod4_filter_manifest()["featureSemantics"]
        self.assertEqual(semantics["recoverySignalPriceField"], "signalPrice")
        self.assertEqual(semantics["recoveryAtrField"], "atr14_1h")
        self.assertEqual(semantics["recoveryRequiredCandleCount"], 3)
        self.assertIn("ending at the signal candle", semantics["recentLow45m"])
        self.assertIn(
            "fully closed", semantics["recoveryCausalAvailability"]
        )

    def test_manifest_separates_frozen_momentum_from_nonoverlapping_acceleration(self):
        manifest = get_prod4_filter_manifest()
        semantics = manifest["featureSemantics"]
        self.assertEqual(
            semantics["nonOverlapping30mAccelerationPctPoints"],
            "last30mPct - prior30mPct",
        )
        self.assertEqual(
            semantics["rolling1hMomentumDelta30mPctPoints"],
            "momentum1hNowPct - momentum1h30mAgoPct",
        )
        self.assertEqual(semantics["pathExtremeRequiredCandleCount"], 7)
        self.assertIn(
            "fully closed", semantics["pathExtremeCausalAvailability"]
        )
        path_extreme = next(
            item for item in manifest["filters"]
            if item["filterId"] == "PathExtreme"
        )
        self.assertEqual(
            path_extreme["definitions"]["rolling1hMomentumDelta30mPctPoints"],
            "momentum1hNowPct - momentum1h30mAgoPct",
        )
        self.assertNotIn("momentumDelta30m", json.dumps(manifest, sort_keys=True))

    def test_manifest_freezes_fail_open_enforcement_switch(self):
        switch = get_prod4_filter_manifest()["enforcementSwitch"]
        self.assertFalse(switch["defaultEnabled"])
        self.assertTrue(switch["desiredEvaluationAlwaysComputed"])
        self.assertEqual(
            switch["disabledEffectiveBehavior"],
            "PASS_THROUGH_LONG_ELIGIBILITY",
        )
        self.assertEqual(switch["canonicalCandidateEffect"], "NONE")
        self.assertEqual(switch["postEntryEffect"], "NONE")
        self.assertEqual(switch["reverseShortSourceEffect"], "NONE")


class Prod4PredicateTests(unittest.TestCase):
    def test_conservative_p0_exact_boundary(self):
        features = _base_features()
        features.update(
            relativeVolume15m=3.0,
            setupType="MOMENTUM_BELOW_RESISTANCE",
            recoveryFromRecentLowAtr=1.0,
        )
        result = evaluate_prod4(features)
        conservative = _filter(result, "Conservative")
        self.assertTrue(conservative["matched"])
        self.assertTrue(conservative["patterns"][0]["matched"])
        features["relativeVolume15m"] = math.nextafter(3.0, 0.0)
        self.assertFalse(_filter(evaluate_prod4(features), "Conservative")["matched"])

    def test_conservative_p1_abs_oi_and_exact_boundaries(self):
        for oi in (-2.0, 2.0):
            with self.subTest(oi=oi):
                features = _base_features()
                features.update(
                    openInterestChange1hPct=oi,
                    spotConfirmation="NO_SPOT_PAIR",
                    normalizedMove1h=1.2,
                )
                self.assertTrue(_filter(evaluate_prod4(features), "Conservative")["matched"])
        features["normalizedMove1h"] = math.nextafter(1.2, 0.0)
        self.assertFalse(_filter(evaluate_prod4(features), "Conservative")["matched"])

    def test_m2_inclusive_boundaries_and_spot_set(self):
        for spot in ("NO_SPOT_PAIR", "WEAK", "ABSENT"):
            with self.subTest(spot=spot):
                features = _base_features()
                features.update(
                    priceChange1hPct=5.0,
                    takerBuyShare1hPct=51.0,
                    spotConfirmation=spot,
                )
                self.assertTrue(_filter(evaluate_prod4(features), "M2")["matched"])
        features["takerBuyShare1hPct"] = math.nextafter(51.0, math.inf)
        self.assertFalse(_filter(evaluate_prod4(features), "M2")["matched"])

    def test_path_extreme_uses_negative_one_percentage_point_inclusively(self):
        features = _base_features()
        features.update(priceChange45mPct=4.0, rolling1hMomentumDelta30mPctPoints=-1.0)
        self.assertTrue(_filter(evaluate_prod4(features), "PathExtreme")["matched"])
        features["rolling1hMomentumDelta30mPctPoints"] = math.nextafter(-1.0, math.inf)
        self.assertFalse(_filter(evaluate_prod4(features), "PathExtreme")["matched"])

    def test_fast_rel_mismatch_exact_mixed_boundaries(self):
        features = _base_features()
        features.update(
            priceChange1hPct=6.5,
            priceChange45mPct=4.5,
            takerBuyShare1hPct=math.nextafter(51.0, 0.0),
            spotToFuturesRvolRatio=math.nextafter(1.10, 0.0),
        )
        self.assertTrue(_filter(evaluate_prod4(features), "FastRelMismatch")["matched"])
        features["takerBuyShare1hPct"] = 51.0
        self.assertFalse(_filter(evaluate_prod4(features), "FastRelMismatch")["matched"])
        features["takerBuyShare1hPct"] = 50.0
        features["spotToFuturesRvolRatio"] = 1.10
        self.assertFalse(_filter(evaluate_prod4(features), "FastRelMismatch")["matched"])

    def test_fast_rel_mismatch_derives_ratio_with_futures_and_fallback(self):
        for futures_field in ("futuresRvol15m", "relativeVolume15m"):
            with self.subTest(futures_field=futures_field):
                features = _base_features()
                features.pop("spotToFuturesRvolRatio")
                features.update(
                    priceChange1hPct=6.5,
                    priceChange45mPct=4.5,
                    takerBuyShare1hPct=50.0,
                    spotRvol15m=2.0,
                )
                features[futures_field] = 2.0
                fast = _filter(evaluate_prod4(features), "FastRelMismatch")
                self.assertTrue(fast["matched"])
                self.assertEqual(fast["values"]["spotToFuturesRvolRatio"], 1.0)

    def test_fast_rel_mismatch_has_no_oi_branch(self):
        features = _base_features()
        features.update(
            openInterestChange1hPct=100.0,
            priceChange1hPct=6.5,
            priceChange45mPct=4.5,
            takerBuyShare1hPct=50.0,
            spotToFuturesRvolRatio=1.2,
        )
        self.assertFalse(_filter(evaluate_prod4(features), "FastRelMismatch")["matched"])

    def test_missing_input_only_disables_its_pattern_and_is_audited(self):
        features = _base_features()
        features.pop("relativeVolume15m")
        features.update(
            setupType="MOMENTUM_BELOW_RESISTANCE",
            recoveryFromRecentLowAtr=1.0,
            openInterestChange1hPct=2.0,
            spotConfirmation="WEAK",
            normalizedMove1h=1.2,
        )
        conservative = _filter(evaluate_prod4(features), "Conservative")
        self.assertFalse(conservative["patterns"][0]["matched"])
        self.assertEqual(conservative["patterns"][0]["evaluationStatus"], "INPUT_UNAVAILABLE")
        self.assertIn("relativeVolume15m", conservative["patterns"][0]["missingInputs"])
        self.assertTrue(conservative["patterns"][1]["matched"])
        self.assertTrue(conservative["matched"])

    def test_each_filter_reports_unavailable_required_data(self):
        result = evaluate_prod4({})
        for filter_id in ("Conservative", "M2", "PathExtreme", "FastRelMismatch"):
            with self.subTest(filter_id=filter_id):
                item = _filter(result, filter_id)
                self.assertFalse(item["matched"])
                self.assertEqual(item["evaluationStatus"], "INPUT_UNAVAILABLE")
                self.assertTrue(item["missingInputs"])

    def test_invalid_or_nonpositive_ratio_is_unavailable(self):
        for value in (None, 0.0, -0.1, float("nan"), float("inf")):
            with self.subTest(value=value):
                features = _base_features()
                features.update(
                    priceChange1hPct=6.5,
                    priceChange45mPct=4.5,
                    takerBuyShare1hPct=50.0,
                    spotToFuturesRvolRatio=value,
                )
                fast = _filter(evaluate_prod4(features), "FastRelMismatch")
                self.assertFalse(fast["matched"])
                self.assertEqual(fast["evaluationStatus"], "INPUT_UNAVAILABLE")
                self.assertIn("spotToFuturesRvolRatio", fast["missingInputs"])

    def test_union_is_exact_or_of_four_filters(self):
        cases = {
            "Conservative": dict(
                relativeVolume15m=3.0,
                setupType="MOMENTUM_BELOW_RESISTANCE",
                recoveryFromRecentLowAtr=1.0,
            ),
            "M2": dict(
                priceChange1hPct=5.0,
                takerBuyShare1hPct=51.0,
                spotConfirmation="ABSENT",
            ),
            "PathExtreme": dict(priceChange45mPct=4.0, rolling1hMomentumDelta30mPctPoints=-1.0),
            "FastRelMismatch": dict(
                priceChange1hPct=6.5,
                priceChange45mPct=4.5,
                takerBuyShare1hPct=50.0,
                spotToFuturesRvolRatio=1.0,
            ),
        }
        for expected, changes in cases.items():
            with self.subTest(expected=expected):
                features = _base_features()
                features.update(changes)
                result = evaluate_prod4(features)
                self.assertTrue(result["fourFilterFlag"])
                self.assertIn(expected, result["filtersTriggered"])


class Prod4CausalFeatureTests(unittest.TestCase):
    def test_exact_45m_and_nonoverlapping_30m_acceleration(self):
        closes = [98.0, 99.0, 100.0, 102.0, 104.0, 105.0, 106.0]
        rows = [
            [index * 900_000, 0, close + 1, close - 1, close, 0,
             (index + 1) * 900_000 - 1]
            for index, close in enumerate(closes)
        ]
        result = derive_path_features_from_closed_15m(rows)
        expected_45 = (106.0 / 102.0 - 1.0) * 100.0
        expected_last = (106.0 / 104.0 - 1.0) * 100.0
        expected_prior = (104.0 / 100.0 - 1.0) * 100.0
        self.assertAlmostEqual(result["priceChange45mPct"], expected_45)
        self.assertAlmostEqual(result["last30mPct"], expected_last)
        self.assertAlmostEqual(result["prior30mPct"], expected_prior)
        self.assertAlmostEqual(
            result["nonOverlapping30mAccelerationPctPoints"],
            expected_last - expected_prior,
        )

    def test_path_extreme_momentum_uses_rolling_1h_change(self):
        closes = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0]
        rows = [
            [index * 900_000, 0, close + 1, close - 1, close, 0,
             (index + 1) * 900_000 - 1]
            for index, close in enumerate(closes)
        ]
        result = derive_path_features_from_closed_15m(rows)
        self.assertNotIn("momentumDelta30m", result)
        momentum_now = ((106.0 / 102.0) - 1.0) * 100.0
        momentum_30m_ago = ((104.0 / 100.0) - 1.0) * 100.0
        expected = momentum_now - momentum_30m_ago
        self.assertAlmostEqual(result["momentum1hNowPct"], momentum_now)
        self.assertAlmostEqual(
            result["momentum1h30mAgoPct"], momentum_30m_ago
        )
        self.assertAlmostEqual(result["rolling1hMomentumDelta30mPctPoints"], expected)
        self.assertEqual(result["pathDataQualityStatus"], "COMPLETE")

    def test_nonoverlapping_acceleration_never_populates_frozen_momentum(self):
        closes = [100.0, 101.0, 102.0, 103.0, 104.0]
        rows = [
            [index * 900_000, 0, close + 1, close - 1, close, 0,
             (index + 1) * 900_000 - 1]
            for index, close in enumerate(closes)
        ]
        result = derive_path_features_from_closed_15m(rows)
        self.assertIsNotNone(
            result["nonOverlapping30mAccelerationPctPoints"]
        )
        self.assertIsNone(result["rolling1hMomentumDelta30mPctPoints"])
        self.assertEqual(result["pathDataQualityStatus"], "PARTIAL")

    def test_path_extreme_decision_uses_rolling_metric_not_nonoverlapping_metric(self):
        closes = [100.0, 100.0, 100.0, 100.0, 110.0, 112.0, 115.0]
        rows = [
            [index * 900_000, 0, close + 1, close - 1, close, 0,
             (index + 1) * 900_000 - 1]
            for index, close in enumerate(closes)
        ]
        path = derive_path_features_from_closed_15m(rows)
        self.assertLessEqual(
            path["nonOverlapping30mAccelerationPctPoints"], -1.0
        )
        self.assertGreater(path["rolling1hMomentumDelta30mPctPoints"], -1.0)
        evaluation = evaluate_prod4({**_base_features(), **path})
        self.assertFalse(_filter(evaluation, "PathExtreme")["matched"])

    def test_future_closed_rows_are_excluded_at_analysis_time(self):
        rows = [
            {
                "openTimeMs": index * 900_000,
                "closeTimeMs": (index + 1) * 900_000 - 1,
                "close": close,
                "low": close - 1,
            }
            for index, close in enumerate((100, 101, 102, 103, 104, 1000))
        ]
        result = derive_path_features_from_closed_15m(
            rows, analysis_time_ms=5 * 900_000
        )
        self.assertEqual(result["causalClosedCandleCount"], 5)
        self.assertAlmostEqual(result["priceChange45mPct"], (104 / 101 - 1) * 100)

    def test_insufficient_or_invalid_path_is_none_not_zero(self):
        result = derive_path_features_from_closed_15m(
            [[0, 0, 0, 0, 100], [1, 0, 0, 0, 101], [2, 0, 0, 0, 102]]
        )
        self.assertIsNone(result["priceChange45mPct"])
        self.assertIsNone(result["rolling1hMomentumDelta30mPctPoints"])

    def test_old_invalid_row_does_not_poison_a_complete_required_tail(self):
        interval = 15 * 60_000
        rows = [[0, 0, 0, 0, 0, 0, interval - 1]]
        rows.extend([
            [index * interval, 100, 101, 99, close, 1,
             (index + 1) * interval - 1]
            for index, close in enumerate(
                (100, 101, 102, 103, 104, 105, 106), start=1
            )
        ])
        result = derive_path_features_from_closed_15m(rows)
        self.assertEqual(result["invalidCandleCount"], 1)
        self.assertEqual(result["pathDataQualityStatus"], "COMPLETE")
        self.assertIsNotNone(result["priceChange45mPct"])
        self.assertIsNotNone(result["rolling1hMomentumDelta30mPctPoints"])

    def test_invalid_candle_inside_required_tail_fails_closed(self):
        interval = 15 * 60_000
        rows = [
            [index * interval, 100, 101, (0 if index == 3 else 99), 100 + index, 1,
             (index + 1) * interval - 1]
            for index in range(7)
        ]
        result = derive_path_features_from_closed_15m(rows)
        self.assertEqual(result["pathDataQualityStatus"], "UNAVAILABLE")
        self.assertEqual(result["pathDataQualityReason"], "INVALID_CANDLE_IN_REQUIRED_TAIL")
        self.assertIsNone(result["priceChange45mPct"])

    def test_recovery_helper_is_exact_and_rejects_invalid_atr(self):
        self.assertEqual(compute_recovery_from_recent_low_atr(110, 100, 5), 2.0)
        self.assertIsNone(compute_recovery_from_recent_low_atr(110, 100, 0))
        self.assertIsNone(compute_recovery_from_recent_low_atr(110, 100, float("nan")))

    def test_recovery_uses_latest_three_contiguous_signal_candles_only(self):
        interval = 15 * 60_000
        rows = [
            [index * interval, 100, 120, low, close, 1,
             (index + 1) * interval - 1]
            for index, (low, close) in enumerate(
                ((50, 100), (90, 101), (96, 102), (97, 103), (98, 104))
            )
        ]
        signal_close = rows[-1][6]
        context = derive_prod4_feature_context(
            {
                "signalPrice": 105.0,
                "analysisPrice": 999.0,
                "atr14_1h": 5.0,
                "signalCandleCloseTime": signal_close,
            },
            rows,
            analysis_time_ms=signal_close + 1,
        )
        self.assertEqual(context["recentLow45m"], 96.0)
        self.assertEqual(context["recoveryFromRecentLowAtr"], 1.8)
        self.assertEqual(
            context["recentLow45mDataQualityStatus"], "AVAILABLE"
        )
        self.assertTrue(context["tailEndsAtSignalCandle"])

    def test_recovery_is_available_with_exact_three_candles(self):
        interval = 15 * 60_000
        rows = [
            [index * interval, 100, 110, 99 + index, 101 + index, 1,
             (index + 1) * interval - 1]
            for index in range(3)
        ]
        context = derive_prod4_feature_context({
            "signalPrice": 105.0,
            "atr14_1h": 2.0,
            "signalCandleCloseTime": rows[-1][6],
        }, rows, analysis_time_ms=rows[-1][6] + 1)
        self.assertEqual(context["recentLow45m"], 99.0)
        self.assertEqual(context["recoveryFromRecentLowAtr"], 3.0)
        self.assertIsNone(context["priceChange45mPct"])

    def test_recovery_fails_when_tail_does_not_end_at_signal_candle(self):
        interval = 15 * 60_000
        rows = [
            [index * interval, 100, 110, 99, 101, 1,
             (index + 1) * interval - 1]
            for index in range(3)
        ]
        missing_signal_close = 4 * interval - 1
        context = derive_prod4_feature_context({
            "signalPrice": 105.0,
            "atr14_1h": 2.0,
            "signalCandleCloseTime": missing_signal_close,
        }, rows, analysis_time_ms=missing_signal_close + 1)
        self.assertIsNone(context["recentLow45m"])
        self.assertIsNone(context["recoveryFromRecentLowAtr"])
        self.assertEqual(
            context["recentLow45mDataQualityReason"],
            "SIGNAL_CANDLE_UNAVAILABLE",
        )

    def test_recovery_requires_signal_price_not_analysis_price(self):
        interval = 15 * 60_000
        rows = [
            [index * interval, 100, 110, 99, 101, 1,
             (index + 1) * interval - 1]
            for index in range(3)
        ]
        context = derive_prod4_feature_context({
            "analysisPrice": 105.0,
            "atr14_1h": 2.0,
            "signalCandleCloseTime": rows[-1][6],
        }, rows, analysis_time_ms=rows[-1][6] + 1)
        self.assertEqual(context["recentLow45m"], 99.0)
        self.assertIsNone(context["recoveryFromRecentLowAtr"])


class Prod4IsolationContractTests(unittest.TestCase):
    def test_runtime_switch_defaults_disabled_and_invalid_value_fails_open(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(main._prod4_enforcement_flag())
        for value in ("0", "false", "off", "invalid"):
            with self.subTest(value=value), patch.dict(
                os.environ, {"PROD4_LONG_ENTRY_ENABLED": value}, clear=True
            ):
                self.assertFalse(main._prod4_enforcement_flag())
        for value in ("1", "true", "yes", "on"):
            with self.subTest(value=value), patch.dict(
                os.environ, {"PROD4_LONG_ENTRY_ENABLED": value}, clear=True
            ):
                self.assertTrue(main._prod4_enforcement_flag())

    def test_core_contract_also_defaults_to_disabled_fail_open(self):
        features = _base_features()
        features.update(priceChange45mPct=4.0, rolling1hMomentumDelta30mPctPoints=-1.0)
        contract = build_prod4_candidate_contract(features)
        self.assertEqual(contract["longEligibility"]["desiredDecision"], "REJECT")
        self.assertEqual(contract["longEligibility"]["decision"], "PASS_THROUGH")
        self.assertTrue(contract["longEligibility"]["eligible"])

    def test_long_reject_never_deletes_raw_post_entry_or_reverse_short(self):
        features = _base_features()
        features.update(priceChange45mPct=4.0, rolling1hMomentumDelta30mPctPoints=-1.0)
        before = copy.deepcopy(features)
        contract = build_prod4_candidate_contract(
            features, enforcement_enabled=True
        )
        self.assertEqual(features, before)
        self.assertFalse(contract["longEligibility"]["eligible"])
        self.assertEqual(contract["longEligibility"]["decision"], "REJECT")
        self.assertTrue(contract["candidateVisibility"]["rawCandidate"])
        self.assertFalse(contract["candidateVisibility"]["longSignalVisible"])
        self.assertTrue(contract["candidateVisibility"]["researchVisible"])
        self.assertTrue(contract["candidateVisibility"]["reverseShortVisible"])
        self.assertTrue(contract["reverseShortEligibility"]["sourceUniverseEligible"])
        self.assertEqual(
            contract["reverseShortEligibility"]["decision"],
            "UNAFFECTED_BY_LONG_ENTRY_POLICIES",
        )
        self.assertTrue(contract["isolationInvariants"]["canonicalCandidateRetained"])
        self.assertTrue(contract["isolationInvariants"]["postEntryTrackingContinues"])
        self.assertTrue(contract["isolationInvariants"]["reverseShortInputRetained"])

    def test_no_hit_passes_long_and_keeps_all_streams(self):
        contract = build_prod4_candidate_contract(_base_features())
        self.assertTrue(contract["longEligibility"]["eligible"])
        self.assertEqual(contract["longEligibility"]["decision"], "PASS")
        self.assertFalse(contract["longSuppressionContext"]["wasLongFiltered"])
        self.assertTrue(all(contract["candidateVisibility"].values()))

    def test_disabled_switch_keeps_desired_reject_audit_but_passes_through(self):
        features = _base_features()
        features.update(priceChange45mPct=4.0, rolling1hMomentumDelta30mPctPoints=-1.0)
        enabled = build_prod4_candidate_contract(
            features, enforcement_enabled=True
        )
        disabled = build_prod4_candidate_contract(
            features, enforcement_enabled=False
        )
        for field in (
            "manifestVersion", "manifestHash", "fourFilterFlag",
            "filtersTriggered", "filtersWithUnavailableInput", "filters",
            "desiredDecision",
        ):
            self.assertEqual(
                enabled["prod4Evaluation"][field],
                disabled["prod4Evaluation"][field],
            )
        self.assertEqual(enabled["longEligibility"]["decision"], "REJECT")
        self.assertFalse(enabled["longEligibility"]["eligible"])
        self.assertEqual(
            disabled["longEligibility"]["desiredDecision"], "REJECT"
        )
        self.assertEqual(
            disabled["longEligibility"]["decision"], "PASS_THROUGH"
        )
        self.assertTrue(disabled["longEligibility"]["eligible"])
        self.assertEqual(disabled["longEligibility"]["rejectedBy"], [])
        self.assertTrue(
            disabled["longSuppressionContext"]["desiredLongFiltered"]
        )
        self.assertFalse(
            disabled["longSuppressionContext"]["wasLongFiltered"]
        )
        self.assertEqual(
            enabled["reverseShortEligibility"],
            disabled["reverseShortEligibility"],
        )


if __name__ == "__main__":
    unittest.main()
