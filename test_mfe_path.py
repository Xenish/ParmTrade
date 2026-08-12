import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import candidate_variants as cv
import main
import mfe_path as mp


def candle(open_time, high, low, close=None):
    close = (high + low) / 2 if close is None else close
    return [
        int(open_time), "100", str(high), str(low), str(close), "1",
        int(open_time) + mp.FIFTEEN_MINUTES_MS - 1,
        "1", "0", "0", "0", "0",
    ]


def path_candles(entry=100.0, highs=None, lows=None, closes=None, start=0):
    highs = list(highs or [101 + i * 0.1 for i in range(16)])
    lows = list(lows or [99 - i * 0.05 for i in range(16)])
    closes = list(closes or [entry for _ in range(16)])
    return [
        candle(start + index * mp.FIFTEEN_MINUTES_MS, highs[index], lows[index], closes[index])
        for index in range(16)
    ]


def complete_path(**overrides):
    record = {
        "variantId": cv.BASELINE_VARIANT_ID,
        "pathStatus": mp.PATH_EVALUATED,
        "pathDataQuality": mp.PATH_COMPLETE,
        "symbol": "TESTUSDT",
        "mfePct": 3.0,
        "maePct": -1.0,
        "timeToMfeMinutes": 45,
        "timeTo1PctMinutes": 15,
        "preMfeMaePct": -0.8,
        "givebackAvailable": True,
        "maxGivebackFromMfePctPoints": 1.0,
        "maxGivebackFromMfeRelativePct": 0.9,
        "endReturnPct": 2.0,
        "mfeRetainedAtEndPct": 66.666,
        "retentionClass": "PARTIAL_GIVEBACK",
        "openInterestChange1hPct": 1.5,
        "movementMilestones": {
            "1pct": {"hit": True, "firstHitMinutes": 15},
            "2pct": {"hit": True, "firstHitMinutes": 30},
            "3pct": {"hit": True, "firstHitMinutes": 45},
            "5pct": {"hit": False, "firstHitMinutes": None},
        },
        "legacyExcursionMatch": True,
    }
    record.update(overrides)
    return record


def candidate_record(signal_id="BASE", signal_price=100.0, signal_time=0, variant_id=cv.BASELINE_VARIANT_ID):
    contract = main.create_outcome_contract(signal_time - 1)
    return {
        "signalId": signal_id,
        "symbol": "TESTUSDT",
        "signalPrice": signal_price,
        "signalTimeMs": signal_time,
        "signalTimeUtc": mp._iso_ms(signal_time),
        "signalDirection": "LONG",
        "parentBaselineVariantLifecycleId": signal_id if variant_id == cv.BASELINE_VARIANT_ID else "BASE",
        "entryDelayFromBaselineMinutes": 0,
        "baselineLineageStatus": "RETAINED_SAME_TIME",
        "initialSnapshot": {"openInterestChange1hPct": 1.5},
        **contract,
    }


class ExcursionPathCalculationTest(unittest.TestCase):
    def test_earliest_maximum_mfe_is_selected(self):
        highs = [101, 105, 105] + [102] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs))
        self.assertEqual(result["mfePrice"], 105)
        self.assertEqual(result["timeToMfeMinutes"], 30)

    def test_earliest_mae_is_selected(self):
        lows = [99, 95, 95] + [98] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(lows=lows))
        self.assertEqual(result["maePrice"], 95)
        self.assertEqual(result["timeToMaeMinutes"], 30)

    def test_long_uses_high_for_mfe_and_low_for_mae(self):
        highs = [110] + [101] * 15
        lows = [90] + [99] * 15
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertAlmostEqual(result["mfePct"], 10)
        self.assertAlmostEqual(result["maePct"], -10)

    def test_short_uses_low_for_mfe_and_high_for_mae(self):
        highs = [110] + [101] * 15
        lows = [90] + [99] * 15
        result = mp.calculate_excursion_path(100, 0, "SHORT", path_candles(highs=highs, lows=lows))
        self.assertAlmostEqual(result["mfePct"], 10)
        self.assertAlmostEqual(result["maePct"], -10)

    def test_time_to_mfe_uses_candle_boundary_minutes(self):
        highs = [101, 102, 103] + [102] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs))
        self.assertEqual(result["timeToMfeMinutes"], 45)

    def test_time_to_mae_uses_candle_boundary_minutes(self):
        lows = [99, 98, 97] + [98] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(lows=lows))
        self.assertEqual(result["timeToMaeMinutes"], 45)

    def test_exact_one_percent_hits(self):
        highs = [101] + [100.5] * 15
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs))
        self.assertTrue(result["movementMilestones"]["1pct"]["hit"])
        self.assertEqual(result["timeTo1PctMinutes"], 15)

    def test_0999_percent_does_not_hit_one_percent(self):
        highs = [100.999] * 16
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs))
        self.assertFalse(result["movementMilestones"]["1pct"]["hit"])
        self.assertIsNone(result["timeTo1PctMinutes"])

    def test_same_candle_can_hit_multiple_milestones(self):
        highs = [103.4] + [100.5] * 15
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs))
        for key in ("1pct", "2pct", "3pct"):
            self.assertTrue(result["movementMilestones"][key]["hit"])

    def test_same_candle_milestone_times_can_be_equal(self):
        highs = [103.4] + [100.5] * 15
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs))
        self.assertEqual(
            {result["movementMilestones"][key]["firstHitMinutes"] for key in ("1pct", "2pct", "3pct")},
            {15},
        )

    def test_unhit_milestone_is_null(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[102] * 16))
        self.assertFalse(result["movementMilestones"]["3pct"]["hit"])
        self.assertIsNone(result["movementMilestones"]["3pct"]["firstHitMinutes"])

    def test_short_milestone_is_direction_aware(self):
        lows = [98.5, 96.5] + [99] * 14
        result = mp.calculate_excursion_path(100, 0, "SHORT", path_candles(lows=lows))
        self.assertTrue(result["movementMilestones"]["3pct"]["hit"])
        self.assertEqual(result["timeTo3PctMinutes"], 30)

    def test_same_candle_mfe_mae_order_is_unknown(self):
        highs = [110] + [101] * 15
        lows = [90] + [99] * 15
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertTrue(result["sameCandleMfeMaeExtreme"])
        self.assertIsNone(result["mfeBeforeMae"])
        self.assertIsNone(result["maeBeforeMfe"])

    def test_different_candle_extreme_order_is_known(self):
        highs = [110, 101] + [101] * 14
        lows = [99, 90] + [99] * 14
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertTrue(result["mfeBeforeMae"])
        self.assertFalse(result["maeBeforeMfe"])

    def test_intrabar_order_is_never_invented(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles())
        self.assertFalse(result["intrabarOrderKnown"])
        self.assertTrue(result["intrabarOrderUnknown"])
        self.assertEqual(result["pathGranularity"], "15m")

    def test_post_mfe_worst_price_is_used_for_giveback(self):
        highs = [101, 110] + [105] * 14
        lows = [99, 106, 104] + [105] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertEqual(result["postMfeWorstPrice"], 104)

    def test_giveback_percentage_points_are_correct(self):
        highs = [101, 110] + [105] * 14
        lows = [99, 106, 104] + [105] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertAlmostEqual(result["maxGivebackFromMfePctPoints"], 6.0)

    def test_relative_giveback_is_correct(self):
        highs = [101, 110] + [105] * 14
        lows = [99, 106, 104] + [105] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertAlmostEqual(result["maxGivebackFromMfeRelativePct"], (110 - 104) / 110 * 100)

    def test_mfe_on_last_candle_uses_last_candle_for_giveback_with_unknown_order(self):
        highs = [101] * 15 + [110]
        lows = [99] * 15 + [105]
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertEqual(result["postMfeWorstPrice"], 105)
        self.assertTrue(result["postMfeIncludesMfeCandleIntrabarUnknown"])

    def test_end_retention_is_correct(self):
        highs = [110] + [105] * 15
        lows = [99] * 16
        closes = [100] * 15 + [105]
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows, closes=closes))
        self.assertAlmostEqual(result["mfeRetainedAtEndPct"], 50.0)
        self.assertEqual(result["retentionClass"], "PARTIAL_GIVEBACK")

    def test_negative_end_return_has_negative_retention(self):
        highs = [110] + [101] * 15
        lows = [99] * 16
        closes = [100] * 15 + [99]
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows, closes=closes))
        self.assertLess(result["mfeRetainedAtEndPct"], 0)
        self.assertEqual(result["retentionClass"], "FULL_REVERSAL")

    def test_pre_mfe_mae_only_uses_candles_through_mfe(self):
        highs = [101, 110] + [105] * 14
        lows = [98, 99, 80] + [99] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertAlmostEqual(result["preMfeMaePct"], -2.0)
        self.assertAlmostEqual(result["maePct"], -20.0)

    def test_pre_mfe_mae_when_mfe_first_candle(self):
        highs = [110] + [101] * 15
        lows = [97] + [90] + [99] * 14
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertAlmostEqual(result["preMfeMaePct"], -3.0)

    def test_missing_candle_marks_path_partial(self):
        candles = path_candles()[:-1]
        result = mp.calculate_excursion_path(100, 0, "LONG", candles)
        self.assertEqual(result["pathStatus"], mp.PATH_PARTIAL)
        self.assertEqual(result["pathDataQuality"], mp.PATH_PARTIAL)
        self.assertEqual(len(result["missingCandleOpenTimes"]), 1)


class EntryAnchorZeroExcursionSemanticsTest(unittest.TestCase):
    def test_long_all_future_highs_below_entry_uses_mfe_entry_anchor(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[99] * 16, lows=[95] * 16))
        self.assertEqual((result["mfePct"], result["mfePrice"], result["mfeSource"]), (0.0, 100.0, "ENTRY_ANCHOR"))
        self.assertIsNone(result["mfeCandleOpenTime"])
        self.assertIsNone(result["mfeCandleCloseTime"])

    def test_short_all_future_lows_above_entry_uses_mfe_entry_anchor(self):
        result = mp.calculate_excursion_path(100, 0, "SHORT", path_candles(highs=[105] * 16, lows=[101] * 16))
        self.assertEqual((result["mfePct"], result["mfePrice"], result["mfeSource"]), (0.0, 100.0, "ENTRY_ANCHOR"))

    def test_long_all_future_lows_above_entry_uses_mae_entry_anchor(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[105] * 16, lows=[101] * 16))
        self.assertEqual((result["maePct"], result["maePrice"], result["maeSource"]), (0.0, 100.0, "ENTRY_ANCHOR"))
        self.assertIsNone(result["maeCandleOpenTime"])
        self.assertIsNone(result["maeCandleCloseTime"])

    def test_short_all_future_highs_below_entry_uses_mae_entry_anchor(self):
        result = mp.calculate_excursion_path(100, 0, "SHORT", path_candles(highs=[99] * 16, lows=[95] * 16))
        self.assertEqual((result["maePct"], result["maePrice"], result["maeSource"]), (0.0, 100.0, "ENTRY_ANCHOR"))

    def test_equal_future_touch_does_not_replace_zero_mfe_entry_anchor(self):
        highs = [100] + [99] * 15
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=[95] * 16))
        self.assertEqual(result["mfeSource"], "ENTRY_ANCHOR")
        self.assertEqual(result["mfePrice"], 100.0)
        self.assertEqual(result["mfeReachedAt"], mp._iso_ms(0))

    def test_mfe_entry_anchor_has_zero_time(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[99] * 16, lows=[95] * 16))
        self.assertEqual(result["timeToMfeMinutes"], 0.0)

    def test_mae_entry_anchor_has_zero_time(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[105] * 16, lows=[101] * 16))
        self.assertEqual(result["timeToMaeMinutes"], 0.0)

    def test_mfe_anchor_then_later_mae_has_known_order(self):
        lows = [99, 95] + [98] * 14
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[99] * 16, lows=lows))
        self.assertTrue(result["mfeBeforeMae"])
        self.assertFalse(result["maeBeforeMfe"])
        self.assertFalse(result["sameCandleMfeMaeExtreme"])

    def test_mae_anchor_then_later_mfe_has_known_order(self):
        highs = [101, 105] + [102] * 14
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=[101] * 16))
        self.assertFalse(result["mfeBeforeMae"])
        self.assertTrue(result["maeBeforeMfe"])
        self.assertFalse(result["sameCandleMfeMaeExtreme"])

    def test_both_entry_anchor_have_null_before_fields(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[100] * 16, lows=[100] * 16))
        self.assertIsNone(result["mfeBeforeMae"])
        self.assertIsNone(result["maeBeforeMfe"])
        self.assertTrue(result["sameEntryAnchorMfeMaeExtreme"])
        self.assertFalse(result["sameCandleMfeMaeExtreme"])

    def test_zero_mfe_pre_mfe_mae_is_zero(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[99] * 16, lows=[90] * 16))
        self.assertEqual(result["preMfeMaePct"], 0.0)
        self.assertEqual(result["preMfeWorstPrice"], 100.0)
        self.assertFalse(result["preMfeIncludesMfeCandleIntrabarUnknown"])

    def test_zero_mfe_giveback_is_unavailable(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[99] * 16, lows=[90] * 16))
        self.assertFalse(result["givebackAvailable"])

    def test_zero_mfe_giveback_values_are_null(self):
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=[99] * 16, lows=[90] * 16))
        self.assertIsNone(result["maxGivebackFromMfePctPoints"])
        self.assertIsNone(result["maxGivebackFromMfeRelativePct"])
        self.assertIsNotNone(result["postMfeWorstDirectionalReturnPct"])

    def test_zero_mfe_uses_no_favorable_excursion_bucket(self):
        path = complete_path(mfePct=0.0, timeToMfeMinutes=0.0, givebackAvailable=False,
                             maxGivebackFromMfePctPoints=None, maxGivebackFromMfeRelativePct=None)
        rows = mp.build_time_to_mfe_bucket_rows([path])
        lookup = {(row["variantId"], row["bucket"]): row for row in rows}
        self.assertEqual(lookup[(cv.BASELINE_VARIANT_ID, "NO_FAVORABLE_EXCURSION")]["N"], 1)
        self.assertEqual(lookup[(cv.BASELINE_VARIANT_ID, "0-15m")]["N"], 0)

    def test_giveback_aggregate_excludes_zero_mfe_record(self):
        records = [
            complete_path(mfePct=0.0, givebackAvailable=False, maxGivebackFromMfePctPoints=None,
                          maxGivebackFromMfeRelativePct=None),
            complete_path(mfePct=5.0, givebackAvailable=True, maxGivebackFromMfePctPoints=2.0,
                          maxGivebackFromMfeRelativePct=1.5),
        ]
        summary = mp.build_giveback_summary(records)[cv.BASELINE_VARIANT_ID]
        self.assertEqual((summary["N"], summary["givebackAvailableN"], summary["givebackUnavailableN"]), (2, 1, 1))
        self.assertEqual(summary["meanGivebackPctPoints"], 2.0)
        self.assertEqual(summary["medianGivebackPctPoints"], 2.0)

    def test_positive_mfe_giveback_result_is_unchanged(self):
        highs = [101, 110] + [105] * 14
        lows = [99, 106, 104] + [105] * 13
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertTrue(result["givebackAvailable"])
        self.assertAlmostEqual(result["maxGivebackFromMfePctPoints"], 6.0)
        self.assertAlmostEqual(result["maxGivebackFromMfeRelativePct"], (110 - 104) / 110 * 100)
        self.assertTrue(result["preMfeIncludesMfeCandleIntrabarUnknown"])

    def test_zero_excursion_numeric_values_still_match_legacy_regression(self):
        candles = path_candles(highs=[99] * 16, lows=[90] * 16)
        legacy_mfe, legacy_mae = main.directional_excursion_pct(100, candles, "LONG")
        result = mp.calculate_excursion_path(100, 0, "LONG", candles)
        self.assertEqual(result["mfePct"], legacy_mfe)
        self.assertEqual(result["maePct"], legacy_mae)

    def test_stage3_positive_candle_extreme_semantics_remain_candle_based(self):
        highs = [105] + [101] * 15
        lows = [99, 95] + [98] * 14
        result = mp.calculate_excursion_path(100, 0, "LONG", path_candles(highs=highs, lows=lows))
        self.assertEqual(result["mfeSource"], "CANDLE")
        self.assertEqual(result["maeSource"], "CANDLE")
        self.assertEqual(result["timeToMfeMinutes"], 15.0)
        self.assertEqual(result["timeToMaeMinutes"], 30.0)



class PathAggregateTest(unittest.TestCase):
    def test_continuation_denominator_is_source_milestone_hits(self):
        paths = [
            complete_path(movementMilestones={
                "1pct": {"hit": True, "firstHitMinutes": 15},
                "2pct": {"hit": True, "firstHitMinutes": 30},
                "3pct": {"hit": True, "firstHitMinutes": 45},
                "5pct": {"hit": False, "firstHitMinutes": None},
            }),
            complete_path(movementMilestones={
                "1pct": {"hit": True, "firstHitMinutes": 15},
                "2pct": {"hit": False, "firstHitMinutes": None},
                "3pct": {"hit": False, "firstHitMinutes": None},
                "5pct": {"hit": False, "firstHitMinutes": None},
            }),
            complete_path(movementMilestones={
                "1pct": {"hit": False, "firstHitMinutes": None},
                "2pct": {"hit": False, "firstHitMinutes": None},
                "3pct": {"hit": False, "firstHitMinutes": None},
                "5pct": {"hit": False, "firstHitMinutes": None},
            }),
        ]
        result = mp.build_milestone_continuation(paths)[cv.BASELINE_VARIANT_ID]["from1To2"]
        self.assertEqual((result["eligibleN"], result["continuedN"], result["ratePct"]), (2, 1, 50.0))

    def test_transition_time_only_uses_records_hitting_both(self):
        paths = [complete_path(), complete_path(movementMilestones={
            "1pct": {"hit": True, "firstHitMinutes": 15},
            "2pct": {"hit": False, "firstHitMinutes": None},
            "3pct": {"hit": False, "firstHitMinutes": None},
            "5pct": {"hit": False, "firstHitMinutes": None},
        })]
        result = mp.build_milestone_transition_times(paths)[cv.BASELINE_VARIANT_ID]["from1To2"]
        self.assertEqual(result["N"], 1)
        self.assertEqual(result["medianAdditionalMinutes"], 15)

    def test_time_bucket_boundaries_are_deterministic(self):
        self.assertEqual(mp._time_to_mfe_bucket(15), "0-15m")
        self.assertEqual(mp._time_to_mfe_bucket(30), "16-30m")
        self.assertEqual(mp._time_to_mfe_bucket(60), "31-60m")
        self.assertEqual(mp._time_to_mfe_bucket(120), "61-120m")
        self.assertEqual(mp._time_to_mfe_bucket(180), "121-180m")
        self.assertEqual(mp._time_to_mfe_bucket(240), "181-240m")

    def test_variants_are_not_mixed(self):
        paths = [
            complete_path(variantId=cv.BASELINE_VARIANT_ID, mfePct=1.0),
            complete_path(variantId="PRICE_1H_MIN_2_0", mfePct=5.0),
        ]
        result = mp.build_mfe_path_analysis_from_paths(paths) if hasattr(mp, "build_mfe_path_analysis_from_paths") else None
        summaries = {
            vid: mp.summarize_variant_path([p for p in paths if p["variantId"] == vid])
            for vid in cv.CANDIDATE_VARIANTS
        }
        self.assertEqual(summaries[cv.BASELINE_VARIANT_ID]["meanMfePct"], 1.0)
        self.assertEqual(summaries["PRICE_1H_MIN_2_0"]["meanMfePct"], 5.0)

    def test_oi_subgroup_is_correct(self):
        paths = [
            complete_path(openInterestChange1hPct=-1),
            complete_path(openInterestChange1hPct=2),
        ]
        rows = mp.build_oi_path_subgroup_rows(paths)
        lookup = {(row["variantId"], row["oiBucket"]): row for row in rows}
        self.assertEqual(lookup[(cv.BASELINE_VARIANT_ID, "OI_LT_0")]["N"], 1)
        self.assertEqual(lookup[(cv.BASELINE_VARIANT_ID, "OI_1_3")]["N"], 1)

    def test_partial_records_are_excluded_from_main_aggregates(self):
        records = [complete_path(), {
            "variantId": cv.BASELINE_VARIANT_ID, "pathStatus": mp.PATH_PARTIAL,
            "pathDataQuality": mp.PATH_PARTIAL, "symbol": "X", "mfePct": 100,
        }]
        summary = mp.summarize_variant_path(records)
        self.assertEqual(summary["completedPathCount"], 1)
        self.assertEqual(summary["partialPathCount"], 1)
        self.assertEqual(summary["meanMfePct"], 3.0)


class PathLifecycleAndArtifactTest(unittest.TestCase):
    def test_frozen_v1_histories_remain_visible_to_path_analysis(self):
        legacy = candidate_record(
            "LEGACY", 100, 0, "PRICE_1H_MIN_1_0"
        )
        histories = {
            "PRICE_1H_MIN_1_0": {
                "variantRole": "BASELINE", "minPriceChange1hPct": 1.0,
                "signals": [legacy],
            },
            "PRICE_1H_MIN_1_5": {
                "variantRole": "SHADOW", "minPriceChange1hPct": 1.5,
                "signals": [],
            },
            "PRICE_1H_MIN_2_0": {
                "variantRole": "SHADOW", "minPriceChange1hPct": 2.0,
                "signals": [],
            },
        }
        analysis = mp.build_mfe_path_analysis(
            histories, 240 * 60_000, lambda *_: path_candles()
        )
        self.assertEqual(
            set(analysis["variantPathSummary"]),
            {"PRICE_1H_MIN_1_0", "PRICE_1H_MIN_1_5", "PRICE_1H_MIN_2_0"},
        )
        self.assertEqual(
            analysis["lifecyclePaths"][0]["variantId"],
            "PRICE_1H_MIN_1_0",
        )
        comparison = {
            row["variantId"]: row for row in analysis["variantPathComparisonRows"]
        }
        self.assertEqual(comparison["PRICE_1H_MIN_1_0"]["role"], "BASELINE")
        self.assertEqual(comparison["PRICE_1H_MIN_1_5"]["role"], "SHADOW")

    def test_path_builder_does_not_mutate_candidate_lifecycle(self):
        record = candidate_record()
        before = copy.deepcopy(record)
        mp.build_lifecycle_path_record(
            cv.BASELINE_VARIANT_ID, record, 240 * 60_000,
            lambda *_: path_candles(),
        )
        self.assertEqual(record, before)

    def test_existing_mfe_mae_match_new_path_engine(self):
        record = candidate_record()
        candles = path_candles(highs=[110] + [101] * 15, lows=[90] + [99] * 15)
        mfe, mae = main.directional_excursion_pct(100, candles, "LONG")
        record["excursions"]["4h"].update({"status": "EVALUATED", "mfePct": mfe, "maePct": mae})
        result = mp.build_lifecycle_path_record(
            cv.BASELINE_VARIANT_ID, record, 240 * 60_000,
            lambda *_: candles,
        )
        self.assertTrue(result["legacyExcursionMatch"])
        self.assertAlmostEqual(result["mfePct"], mfe)
        self.assertAlmostEqual(result["maePct"], mae)

    def test_path_uses_variant_specific_signal_price(self):
        base = candidate_record("BASE", 100, 0, cv.BASELINE_VARIANT_ID)
        child = candidate_record("CHILD", 110, 0, "PRICE_1H_MIN_2_0")
        child["parentBaselineVariantLifecycleId"] = "BASE"
        candles = path_candles(highs=[121] + [111] * 15, lows=[109] * 16, entry=110)
        result = mp.build_lifecycle_path_record(
            "PRICE_1H_MIN_2_0", child, 240 * 60_000,
            lambda *_: candles,
        )
        self.assertAlmostEqual(result["mfePct"], 10.0)
        self.assertEqual(base["signalPrice"], 100)

    def test_outcome_only_manifest_and_source_candidate_hashes_are_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            root = run / "candidate_variants" / cv.BASELINE_VARIANT_ID
            root.mkdir(parents=True)
            (run / "candidate_variants" / "manifest.json").write_text("{}")
            (root / "lifecycle_history.json").write_text(json.dumps({"signals": []}))
            before = {p.relative_to(run).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in (run / "candidate_variants").rglob("*") if p.is_file()}
            analysis = {
                "lifecyclePaths": [],
                "variantPathSummary": {v: mp.summarize_variant_path([]) for v in cv.CANDIDATE_VARIANTS},
                "milestoneHitRates": mp.build_milestone_hit_rates([]),
                "milestoneContinuation": mp.build_milestone_continuation([]),
                "milestoneTransitionTimes": mp.build_milestone_transition_times([]),
                "timeToMfeBucketRows": mp.build_time_to_mfe_bucket_rows([]),
                "timeTo1PctBucketRows": mp.build_time_to_1pct_bucket_rows([]),
                "givebackSummary": mp.build_giveback_summary([]),
                "retentionSummary": mp.build_retention_summary([]),
                "oiPathSubgroupRows": mp.build_oi_path_subgroup_rows([]),
                "variantPathComparisonRows": [],
            }
            out = mp.write_mfe_path_artifacts(run, analysis)
            after = {p.relative_to(run).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in (run / "candidate_variants").rglob("*") if p.is_file()}
            self.assertEqual(before, after)
            manifest = json.loads((out / "manifest.json").read_text())
            self.assertEqual(manifest["decisionImpact"], "OUTCOME_ONLY")
            self.assertFalse(manifest["intrabarOrderKnown"])

    def test_all_required_artifacts_are_written(self):
        analysis = {
            "lifecyclePaths": [],
            "variantPathSummary": {v: mp.summarize_variant_path([]) for v in cv.CANDIDATE_VARIANTS},
            "milestoneHitRates": mp.build_milestone_hit_rates([]),
            "milestoneContinuation": mp.build_milestone_continuation([]),
            "milestoneTransitionTimes": mp.build_milestone_transition_times([]),
            "timeToMfeBucketRows": mp.build_time_to_mfe_bucket_rows([]),
            "timeTo1PctBucketRows": mp.build_time_to_1pct_bucket_rows([]),
            "givebackSummary": mp.build_giveback_summary([]),
            "retentionSummary": mp.build_retention_summary([]),
            "oiPathSubgroupRows": mp.build_oi_path_subgroup_rows([]),
            "variantPathComparisonRows": [],
        }
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "candidate_variants").mkdir()
            out = mp.write_mfe_path_artifacts(run, analysis)
            expected = {
                "manifest.json", "lifecycle_paths.jsonl", "variant_path_summary.json",
                "milestone_hit_rates.json", "milestone_continuation.json",
                "milestone_transition_times.json", "time_to_mfe_buckets.csv",
                "time_to_1pct_buckets.csv", "giveback_summary.json",
                "retention_summary.json", "oi_path_subgroups.csv",
                "variant_path_comparison.csv",
            }
            self.assertEqual({p.name for p in out.iterdir()}, expected)

    def test_shared_evaluation_cache_prevents_extra_path_http_fetch(self):
        record = candidate_record()
        records = {"candidate:test": [record]}
        candles = path_candles(highs=[110] + [101] * 15, lows=[90] + [99] * 15)
        def fake_fetch(symbol, start, end):
            return [c for c in candles if int(c[0]) >= start and int(c[6]) + 1 <= end]
        cutoff = 240 * 60_000
        histories = {v: {"signals": ([record] if v == cv.BASELINE_VARIANT_ID else [])} for v in cv.CANDIDATE_VARIANTS}
        with patch("main.get_outcome_klines_paginated", side_effect=fake_fetch) as fetch, main.evaluation_candle_cache_scope():
            main.evaluate_outcome_record_sets(records, cutoff)
            calls_after_outcome = fetch.call_count
            analysis = mp.build_mfe_path_analysis(histories, cutoff, main.get_evaluation_candles)
            self.assertEqual(fetch.call_count, calls_after_outcome)
        self.assertEqual(analysis["variantPathSummary"][cv.BASELINE_VARIANT_ID]["completedPathCount"], 1)


class PathAutomaticIntegrationTest(unittest.TestCase):
    @staticmethod
    def _snapshot_item():
        item = {
            "symbol": "TESTUSDT", "signalStatus": "WATCH", "score": 50,
            "legacyScore": 50, "setupType": "BREAKOUT_NOW",
            "positioningScenario": "MIXED_POSITIONING", "analysisPrice": 100.0,
            "signalPrice": 100.0, "currentPrice": 100.0, "dataQuality": "COMPLETE",
            "priceChange1hPct": 2.2, "normalizedMove1h": 1.4,
            "relativeVolume15m": 2.0, "emaDistanceAtr": 1.0,
            "openInterestChange1hPct": 1.0, "takerBuyShare1hPct": 53,
            "spotConfirmation": "MODERATE",
            "scores": {"opportunity": 50, "setupQuality": 50, "risk": 30, "confidence": 90},
            "scoreDetails": {}, "scoreVersion": "test", "decisionScoreVersion": "test",
            "opportunityType": "QUALITY_BREAKOUT", "marketPhase": "IGNITION",
            "breakoutAttempts": [], "breakoutAttemptCount": 0, "retestCount": 0,
            "labels": [], "warnings": [],
        }
        signal_time = 1_800_000_000_000
        item["signalCandleOpenTime"] = signal_time - main.FIFTEEN_MINUTES_MS
        item["signalCandleCloseTime"] = signal_time - 1
        item.update(main.create_outcome_contract(item["signalCandleCloseTime"]))
        return item

    @staticmethod
    def _snapshot(item):
        return {
            "analysisContext": {},
            "summary": {"matchedSymbols": 1, "volumeCandidateSymbols": 1},
            "rejectionSummary": {}, "results": [copy.deepcopy(item)],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }

    @staticmethod
    def _fake_fetch(symbol, start, end):
        candles = []
        open_time = int(start)
        while open_time < int(end):
            candles.append(candle(open_time, 110, 95, 105))
            open_time += main.FIFTEEN_MINUTES_MS
        return [c for c in candles if int(c[6]) + 1 <= int(end)]

    def test_full_run_writes_completed_mfe_path_artifacts(self):
        signal_time = 1_800_000_000_000
        server = signal_time + 6 * 60 * 60_000
        point_dt = mp._iso_ms(signal_time)
        context = main.build_batch_analysis_context(
            point_dt, point_dt, "15m", "UTC", server
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=self._snapshot(self._snapshot_item())), \
                 patch("main.get_outcome_klines_paginated", side_effect=self._fake_fetch):
                code = main.run_batch_historical(context, enable_tp_sl=False, enable_post_entry_collection=False)
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            path_root = run_dir / "mfe_path"
            self.assertTrue((path_root / "manifest.json").exists())
            rows = [json.loads(line) for line in (path_root / "lifecycle_paths.jsonl").read_text().splitlines() if line.strip()]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row["pathStatus"] == "EVALUATED" for row in rows))
            self.assertTrue(all(row["legacyExcursionMatch"] is True for row in rows))
            manifest = json.loads((path_root / "manifest.json").read_text())
            self.assertEqual(manifest["decisionImpact"], "OUTCOME_ONLY")



if __name__ == "__main__":
    unittest.main()
