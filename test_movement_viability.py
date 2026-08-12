import copy
import csv
import hashlib
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import candidate_variants as cv
import main
import movement_viability as mv


def make_record(signal_id, symbol, signal_minute, mfe, mae, *,
                ret4h=0.0, parent=None, delay=0, oi=0.5,
                ema=1.2, rvol=2.2, taker=53.0, spot="MODERATE",
                setup="BREAKOUT_NOW", score=50, shadow_scores=None,
                completed=True):
    base = datetime(2026, 8, 1, 20, 50, tzinfo=timezone.utc)
    signal_ms = int(base.timestamp() * 1000) + signal_minute * 60_000
    status = "EVALUATED" if completed else "PENDING"
    record = {
        "signalId": signal_id,
        "symbol": symbol,
        "signalTimeMs": signal_ms,
        "signalTimeUtc": datetime.fromtimestamp(signal_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
        "signalPrice": 100.0 + signal_minute,
        "signalDirection": "LONG",
        "parentBaselineVariantLifecycleId": parent,
        "entryDelayFromBaselineMinutes": delay,
        "baselineLineageStatus": "BASELINE" if parent == signal_id else (
            "RETAINED_SAME_TIME" if delay == 0 else "RETAINED_DELAYED"
        ) if parent else "UNRESOLVED",
        "initialSnapshot": {
            "priceChange1hPct": 2.0,
            "normalizedMove1h": 1.4,
            "relativeVolume15m": rvol,
            "emaDistanceAtr": ema,
            "openInterestChange1hPct": oi,
            "takerBuyShare1hPct": taker,
            "spotConfirmation": spot,
            "setupType": setup,
            "opportunityType": "QUALITY_BREAKOUT",
            "score": score,
            "scores": shadow_scores or {
                "opportunity": 60, "setupQuality": 55,
                "risk": 30, "confidence": 90,
            },
            "dataQuality": "COMPLETE",
        },
        "excursions": {
            "1h": {"status": status, "mfePct": mfe if completed else None, "maePct": mae if completed else None},
            "4h": {"status": status, "mfePct": mfe if completed else None, "maePct": mae if completed else None},
        },
        "outcomes": {
            "15m": {"status": status, "returnPct": 0.0 if completed else None},
            "30m": {"status": status, "returnPct": 0.0 if completed else None},
            "1h": {"status": status, "returnPct": 0.0 if completed else None},
            "2h": {"status": status, "returnPct": 0.0 if completed else None},
            "4h": {"status": status, "returnPct": ret4h if completed else None},
        },
        "outcomeTrackingStatus": "COMPLETED" if completed else "PENDING",
    }
    return record


def fixture_histories():
    # B1 failure, child same-time. B2 success, child delayed. B3 failure excluded.
    b1 = make_record("B1", "AAAUSDT", 0, 0.5, -1.0, ret4h=-0.2, parent="B1")
    b2 = make_record("B2", "BBBUSDT", 20, 4.0, -2.0, ret4h=1.0, parent="B2", oi=2.0)
    b3 = make_record("B3", "AAAUSDT", 80, 0.3, -6.0, ret4h=-3.0, parent="B3", oi=6.0)
    b4 = make_record("B4", "CCCUSDT", 100, 3.0, -0.5, completed=False, parent="B4")

    c15_1 = make_record("C15_1", "AAAUSDT", 0, 1.5, -0.5, ret4h=0.5, parent="B1", delay=0)
    c15_2 = make_record("C15_2", "BBBUSDT", 35, 2.5, -1.0, ret4h=0.7, parent="B2", delay=15, oi=2.0)

    return {
        cv.BASELINE_VARIANT_ID: {"signals": [b1, b2, b3, b4]},
        "PRICE_1H_MIN_2_0": {"signals": [c15_1, c15_2]},
    }


def write_candidate_bundle(root, histories):
    candidate_root = Path(root) / "candidate_variants"
    candidate_root.mkdir(parents=True, exist_ok=True)
    manifest = cv.build_candidate_variant_manifest("fixture")
    (candidate_root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    summary = {}
    for variant_id, config in cv.CANDIDATE_VARIANTS.items():
        variant_root = candidate_root / variant_id
        variant_root.mkdir(parents=True, exist_ok=True)
        history = {
            "candidateVariantEngineVersion": cv.CANDIDATE_VARIANT_ENGINE_VERSION,
            "variantId": variant_id,
            "variantRole": config["role"],
            "minPriceChange1hPct": config["minPriceChange1hPct"],
            "signals": copy.deepcopy(histories.get(variant_id, {}).get("signals", [])),
        }
        (variant_root / "lifecycle_history.json").write_text(json.dumps(history), encoding="utf-8")
        summary[variant_id] = {"uniqueLifecycleCount": len(history["signals"])}
    (candidate_root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (Path(root) / "run_metadata.json").write_text(json.dumps({"timezone": "Europe/Istanbul"}), encoding="utf-8")


class MfeClassificationTest(unittest.TestCase):
    def test_099_is_failure(self):
        self.assertFalse(mv.classify_mfe_success(0.99))

    def test_100_is_success(self):
        self.assertTrue(mv.classify_mfe_success(1.00))

    def test_299_is_not_mfe3(self):
        self.assertFalse(mv.classify_mfe_success(2.99, 3.0))

    def test_300_is_mfe3(self):
        self.assertTrue(mv.classify_mfe_success(3.0, 3.0))

    def test_pending_does_not_enter_denominator(self):
        records = [
            make_record("A", "AAA", 0, 2.0, -1.0),
            make_record("B", "BBB", 15, 5.0, -1.0, completed=False),
        ]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["totalLifecycle"], 2)
        self.assertEqual(summary["completed4hLifecycle"], 1)
        self.assertEqual(summary["pending4hLifecycle"], 1)
        self.assertEqual(summary["mfe1HitRatePct"], 100.0)


class LineageAndCaptureTest(unittest.TestCase):
    def setUp(self):
        self.histories = fixture_histories()
        self.rows = mv.build_baseline_lineage(self.histories)

    def row(self, baseline, variant):
        return next(row for row in self.rows if row["baselineLifecycleId"] == baseline and row["variantId"] == variant)

    def test_same_time_child(self):
        self.assertEqual(self.row("B1", "PRICE_1H_MIN_2_0")["status"], mv.LINEAGE_RETAINED_SAME_TIME)

    def test_15m_delayed_child(self):
        row = self.row("B2", "PRICE_1H_MIN_2_0")
        self.assertEqual(row["status"], mv.LINEAGE_RETAINED_DELAYED)
        self.assertEqual(row["entryDelayMinutes"], 15)

    def test_no_child_is_fully_excluded(self):
        self.assertEqual(self.row("B3", "PRICE_1H_MIN_2_0")["status"], mv.LINEAGE_FULLY_EXCLUDED)

    def test_delayed_failure_is_not_captured(self):
        histories = fixture_histories()
        histories[cv.BASELINE_VARIANT_ID]["signals"][1]["excursions"]["4h"]["mfePct"] = 0.7
        histories[cv.BASELINE_VARIANT_ID]["signals"][1]["excursions"]["4h"]["maePct"] = -2.0
        rows = mv.build_baseline_lineage(histories)
        row = next(r for r in rows if r["baselineLifecycleId"] == "B2" and r["variantId"] == "PRICE_1H_MIN_2_0")
        self.assertFalse(row["capturedFailure"])
        self.assertTrue(row["delayedFailure"])

    def test_delayed_success_is_not_sacrificed(self):
        row = self.row("B2", "PRICE_1H_MIN_2_0")
        self.assertFalse(row["sacrificedSuccess"])
        self.assertTrue(row["delayedSuccess"])

    def test_failure_capture_formula(self):
        _, failure, _ = mv.build_lineage_reports(self.rows)
        report = failure["PRICE_1H_MIN_2_0"]
        self.assertEqual(report["totalBaselineFailures"], 2)
        self.assertEqual(report["fullyExcludedBaselineFailures"], 1)
        self.assertEqual(report["failureCapturePct"], 50.0)

    def test_success_sacrifice_formula(self):
        _, _, sacrifice = mv.build_lineage_reports(self.rows)
        report = sacrifice["PRICE_1H_MIN_2_0"]
        self.assertEqual(report["totalBaselineSuccesses"], 1)
        self.assertEqual(report["fullyExcludedBaselineSuccesses"], 0)
        self.assertEqual(report["successSacrificePct"], 0.0)

    def test_candidate_efficiency_formula(self):
        analysis = mv.build_movement_viability_analysis_from_histories(self.histories)
        summary = analysis["variantSummary"]["PRICE_1H_MIN_2_0"]
        self.assertEqual(summary["candidateEfficiencyPctPoints"], 50.0)

    def test_frozen_v1_artifact_resolves_its_declared_legacy_baseline(self):
        baseline = make_record("LEGACY_BASE", "AAAUSDT", 0, 0.5, -1.0, parent="LEGACY_BASE")
        child = make_record(
            "LEGACY_CHILD", "AAAUSDT", 15, 1.5, -0.5,
            parent="LEGACY_BASE", delay=15,
        )
        histories = {
            "PRICE_1H_MIN_1_0": {
                "variantRole": "BASELINE", "minPriceChange1hPct": 1.0,
                "signals": [baseline],
            },
            "PRICE_1H_MIN_1_5": {
                "variantRole": "SHADOW", "minPriceChange1hPct": 1.5,
                "signals": [child],
            },
            "PRICE_1H_MIN_2_0": {
                "variantRole": "SHADOW", "minPriceChange1hPct": 2.0,
                "signals": [],
            },
        }
        analysis = mv.build_movement_viability_analysis_from_histories(histories)
        self.assertEqual(
            set(analysis["variantSummary"]),
            {"PRICE_1H_MIN_1_0", "PRICE_1H_MIN_1_5", "PRICE_1H_MIN_2_0"},
        )
        self.assertEqual(
            analysis["baselineLineageRows"][0]["baselineLifecycleId"],
            "LEGACY_BASE",
        )
        comparison = {
            row["variantId"]: row for row in analysis["variantComparisonRows"]
        }
        self.assertEqual(comparison["PRICE_1H_MIN_1_0"]["role"], "BASELINE")
        self.assertEqual(comparison["PRICE_1H_MIN_1_5"]["role"], "SHADOW")


class VariantMetricTest(unittest.TestCase):
    def test_variant_uses_own_mfe(self):
        histories = fixture_histories()
        analysis = mv.build_movement_viability_analysis_from_histories(histories)
        child = analysis["variantSummary"]["PRICE_1H_MIN_2_0"]
        self.assertAlmostEqual(child["meanMfePct"], 2.0)
        self.assertNotEqual(child["meanMfePct"], analysis["variantSummary"][cv.BASELINE_VARIANT_ID]["meanMfePct"])

    def test_mae_rates(self):
        records = [
            make_record("A", "AAA", 0, 2, -2),
            make_record("B", "BBB", 15, 2, -5),
            make_record("C", "CCC", 30, 2, -11),
        ]
        summary = mv.summarize_variant_records(records)
        self.assertAlmostEqual(summary["mae3RatePct"], 200/3)
        self.assertAlmostEqual(summary["mae5RatePct"], 200/3)
        self.assertAlmostEqual(summary["mae10RatePct"], 100/3)

    def test_mfe_mae_ratio_zero_mae(self):
        records = [make_record("A", "AAA", 0, 2, 0)]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["medianTradeMfeMaeRatio"], 200.0)

    def test_close_return_is_secondary_but_present(self):
        summary = mv.summarize_variant_records([make_record("A", "AAA", 0, 2, -1, ret4h=3.5)])
        self.assertEqual(summary["mean4hCloseReturnPct"], 3.5)


class DaySymbolAndArtifactTest(unittest.TestCase):
    def test_europe_istanbul_local_day(self):
        # Fixture signal starts at 20:50 UTC => 23:50 Istanbul; +20m becomes next local day.
        records = [make_record("A", "AAA", 0, 2, -1), make_record("B", "BBB", 20, 2, -1)]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["uniqueLocalTradingDayCount"], 2)

    def test_unique_symbol_count(self):
        records = [make_record("A", "AAA", 0, 2, -1), make_record("B", "AAA", 20, 2, -1), make_record("C", "BBB", 30, 2, -1)]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["uniqueSymbolCount"], 2)

    def test_symbol_concentration(self):
        records = [make_record("A", "AAA", 0, 2, -1), make_record("B", "AAA", 20, 4, -1), make_record("C", "BBB", 30, 1, -1)]
        report = mv._symbol_concentration(records)
        self.assertAlmostEqual(report["topSymbolLifecycleSharePct"], 200/3)
        self.assertTrue(report["concentrationWarning"])

    def test_same_day_is_counted_once(self):
        records = [make_record("A", "AAA", 0, 2, -1), make_record("B", "BBB", 5, 2, -1)]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["uniqueLocalTradingDayCount"], 1)

    def test_analysis_does_not_mutate_candidate_artifacts(self):
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, fixture_histories())
            before = mv.candidate_input_hashes(directory)
            root = mv.run_movement_viability(directory)
            after = mv.candidate_input_hashes(directory)
            self.assertEqual(before, after)
            self.assertTrue((root / "variant_summary.json").exists())
            self.assertTrue((root / "baseline_lineage.csv").exists())

    def test_required_artifact_layout(self):
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, fixture_histories())
            root = mv.run_movement_viability(directory)
            expected = [
                "manifest.json", "variant_summary.json", "variant_comparison.csv",
                "baseline_lineage.csv", "entry_delay_report.json",
                "failure_capture_report.json", "success_sacrifice_report.json",
                "tail_risk_report.json", "daily_robustness.csv",
                "symbol_concentration.csv", "oi_subgroups.csv",
                "diagnostic_buckets/ema.csv", "diagnostic_buckets/rvol.csv",
                "diagnostic_buckets/taker.csv", "diagnostic_buckets/spot.csv",
                "diagnostic_buckets/setup.csv", "diagnostic_buckets/scores.csv",
            ]
            for relative in expected:
                self.assertTrue((root / relative).exists(), relative)

    def test_no_best_variant_is_emitted(self):
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, fixture_histories())
            root = mv.run_movement_viability(directory)
            manifest = json.loads((root / "manifest.json").read_text())
            self.assertEqual(manifest["thresholdSelectionPolicy"], "NO_AUTOMATIC_SELECTION")
            all_text = "\n".join(path.read_text(errors="ignore") for path in root.rglob("*") if path.is_file())
            self.assertNotIn("BEST_VARIANT", all_text)

    def test_opportunity_type_is_diagnostic_only(self):
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, fixture_histories())
            root = mv.run_movement_viability(directory)
            with (root / "diagnostic_buckets" / "setup.csv").open(encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertTrue(any(row["dimension"] == "opportunityType" for row in rows))

    def test_oi_is_only_a_subgroup_report(self):
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, fixture_histories())
            root = mv.run_movement_viability(directory)
            with (root / "oi_subgroups.csv").open(encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertTrue(any(row["oiBucket"] == "OI_1_TO_3" for row in rows))
            manifest = json.loads((root / "manifest.json").read_text())
            self.assertEqual(manifest["decisionImpact"], "ANALYSIS_ONLY")


class DailyRobustnessCompletenessTest(unittest.TestCase):
    def two_day_histories(self):
        baseline_day1 = make_record("B_DAY1", "AAAUSDT", 0, 2.0, -1.0)
        baseline_day2 = make_record("B_DAY2", "BBBUSDT", 20, 2.5, -1.2)
        shadow20_day1 = make_record(
            "S20_DAY1", "AAAUSDT", 0, 2.4, -0.9,
            parent="B_DAY1", delay=0,
        )
        return {
            cv.BASELINE_VARIANT_ID: {"signals": [baseline_day1, baseline_day2]},
            "PRICE_1H_MIN_2_0": {"signals": [shadow20_day1]},
        }

    def test_shadow_missing_second_day_still_has_zero_n_row(self):
        analysis = mv.build_movement_viability_analysis_from_histories(
            self.two_day_histories()
        )
        rows = analysis["dailyRobustnessRows"]
        day2 = sorted({row["tradingDayLocal"] for row in rows})[1]
        row = next(
            row for row in rows
            if row["tradingDayLocal"] == day2
            and row["variantId"] == "PRICE_1H_MIN_2_0"
        )
        self.assertEqual(row["N"], 0)
        self.assertFalse(row["hasCandidates"])
        self.assertIsNone(row["mfe1HitRatePct"])
        self.assertIsNone(row["mfe3HitRatePct"])
        self.assertIsNone(row["meanMfePct"])
        self.assertIsNone(row["medianMfePct"])
        self.assertIsNone(row["meanMaePct"])

    def test_two_days_by_two_active_variants_produces_four_daily_rows(self):
        analysis = mv.build_movement_viability_analysis_from_histories(
            self.two_day_histories()
        )
        rows = analysis["dailyRobustnessRows"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(
            {(row["tradingDayLocal"], row["variantId"]) for row in rows},
            {
                (day, variant_id)
                for day in {row["tradingDayLocal"] for row in rows}
                for variant_id in cv.CANDIDATE_VARIANTS
            },
        )

    def test_zero_n_daily_row_has_no_division_by_zero_or_comparison_flags(self):
        analysis = mv.build_movement_viability_analysis_from_histories(
            self.two_day_histories()
        )
        zero_rows = [
            row for row in analysis["dailyRobustnessRows"] if row["N"] == 0
        ]
        self.assertTrue(zero_rows)
        for row in zero_rows:
            self.assertFalse(row["hasCandidates"])
            self.assertIsNone(row["mfe1HitRatePct"])
            self.assertIsNone(row["meanMfePct"])
            self.assertIsNone(row["variantBeatsBaselineMfe1Rate"])
            self.assertIsNone(row["variantBeatsBaselineMeanMfe"])
            self.assertIsNone(row["variantHasWorseMae"])

    def test_missing_completed_baseline_makes_comparison_flags_null(self):
        baseline_pending = make_record(
            "B_PENDING", "AAAUSDT", 0, 2.0, -1.0, completed=False
        )
        shadow_completed = make_record(
            "S15", "AAAUSDT", 0, 3.0, -1.0,
            parent="B_PENDING", delay=0,
        )
        histories = {
            cv.BASELINE_VARIANT_ID: {"signals": [baseline_pending]},
            "PRICE_1H_MIN_2_0": {"signals": [shadow_completed]},
        }
        rows = mv.build_movement_viability_analysis_from_histories(histories)[
            "dailyRobustnessRows"
        ]
        row = next(
            row for row in rows if row["variantId"] == "PRICE_1H_MIN_2_0"
        )
        self.assertEqual(row["N"], 1)
        self.assertTrue(row["hasCandidates"])
        self.assertIsNone(row["variantBeatsBaselineMfe1Rate"])
        self.assertIsNone(row["variantBeatsBaselineMeanMfe"])
        self.assertIsNone(row["variantHasWorseMae"])

    def test_completed_unique_symbol_count_excludes_pending_records(self):
        records = [
            make_record("DONE", "AAAUSDT", 0, 2.0, -1.0),
            make_record("PENDING", "BBBUSDT", 5, 2.0, -1.0, completed=False),
        ]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["uniqueSymbolCount"], 2)
        self.assertEqual(summary["completedUniqueSymbolCount"], 1)

    def test_completed_unique_local_day_count_excludes_pending_only_day(self):
        records = [
            make_record("DONE", "AAAUSDT", 0, 2.0, -1.0),
            make_record("PENDING", "BBBUSDT", 20, 2.0, -1.0, completed=False),
        ]
        summary = mv.summarize_variant_records(records)
        self.assertEqual(summary["uniqueLocalTradingDayCount"], 2)
        self.assertEqual(summary["completedUniqueLocalTradingDayCount"], 1)


    def test_daily_robustness_csv_serializes_complete_day_variant_grid(self):
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, self.two_day_histories())
            root = mv.run_movement_viability(directory)
            with (root / "daily_robustness.csv").open(encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 4)
        zero_row = next(
            row for row in rows
            if row["variantId"] == "PRICE_1H_MIN_2_0" and row["N"] == "0"
        )
        self.assertEqual(zero_row["hasCandidates"], "False")
        self.assertEqual(zero_row["mfe1HitRatePct"], "")
        self.assertEqual(zero_row["meanMfePct"], "")
        self.assertEqual(zero_row["variantBeatsBaselineMfe1Rate"], "")

    def test_variant_summary_serializes_completed_only_unique_counts(self):
        histories = self.two_day_histories()
        histories["PRICE_1H_MIN_2_0"]["signals"].append(
            make_record(
                "S15_PENDING_DAY2", "PENDINGUSDT", 20, 2.0, -1.0,
                parent="B_DAY2", delay=0, completed=False,
            )
        )
        with TemporaryDirectory() as directory:
            write_candidate_bundle(directory, histories)
            root = mv.run_movement_viability(directory)
            payload = json.loads((root / "variant_summary.json").read_text())
        summary = payload["PRICE_1H_MIN_2_0"]
        self.assertEqual(summary["uniqueSymbolCount"], 2)
        self.assertEqual(summary["uniqueLocalTradingDayCount"], 2)
        self.assertEqual(summary["completedUniqueSymbolCount"], 1)
        self.assertEqual(summary["completedUniqueLocalTradingDayCount"], 1)


class AutomaticIntegrationTest(unittest.TestCase):
    def test_full_batch_generates_movement_viability(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = main.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", server,
        )
        item = {
            "symbol": "TESTUSDT", "signalStatus": "WATCH", "score": 50,
            "legacyScore": 50, "setupType": "BREAKOUT_NOW",
            "positioningScenario": "MIXED_POSITIONING", "analysisPrice": 100.0,
            "signalPrice": 100.0, "currentPrice": 100.0, "dataQuality": "COMPLETE",
            "priceChange1hPct": 2.2, "normalizedMove1h": 1.4,
            "relativeVolume15m": 2.0, "emaDistanceAtr": 1.0,
            "openInterestChange1hPct": 1.0, "takerBuyShare1hPct": 53,
            "spotConfirmation": "MODERATE", "scores": {"opportunity": 50, "setupQuality": 50, "risk": 30, "confidence": 90},
        }
        signal_time = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
        item["signalCandleOpenTime"] = int(signal_time.timestamp() * 1000) - 900_000
        item["signalCandleCloseTime"] = int(signal_time.timestamp() * 1000) - 1
        item.update(main.create_outcome_contract(item["signalCandleCloseTime"]))
        snapshot = {
            "analysisContext": {}, "summary": {"matchedSymbols": 1, "volumeCandidateSymbols": 1},
            "rejectionSummary": {}, "results": [item], "uncertainSymbols": set(), "failedSymbols": 0,
        }
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=snapshot):
                code = main.run_batch_historical(
                    context, enable_tp_sl=False,
                    benchmark_scope=main.BENCHMARK_SCAN_ONLY,
                enable_post_entry_collection=False,)
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            self.assertTrue((run_dir / "movement_viability" / "variant_summary.json").exists())


if __name__ == "__main__":
    unittest.main()
