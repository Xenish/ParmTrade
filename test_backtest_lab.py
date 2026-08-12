import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import backtest_lab as lab


MODEL_REF = {
    "schemaVersion": "2.0",
    "modelVersion": "1.3.0",
    "shadowScoreVersion": "2.0-shadow",
    "configHash": "config-a",
    "snapshotOutcomeVersion": "1.1",
    "tpSlSimulationVersion": "1.0",
    "decisionMode": "LEGACY",
}


def outcome(value):
    return {
        "status": "EVALUATED", "returnPct": value, "isPositive": value > 0,
    }


def excursions(mfe, mae):
    return {"status": "EVALUATED", "mfePct": mfe, "maePct": mae}


def lifecycle_record(signal_id, symbol, day, value, scores=None):
    scores = scores or {"opportunity": 70, "setupQuality": 60, "risk": 30, "confidence": 90}
    return {
        "signalId": signal_id,
        "symbol": symbol,
        "firstSeenAt": f"{day}T10:00:00+00:00",
        "initialSignalStatus": "WATCH",
        "initialSetupType": "BREAKOUT_NOW",
        "initialOpportunityType": "QUALITY_BREAKOUT",
        "initialMarketPhase": "IGNITION",
        "initialScores": scores,
        "initialBreakoutAttempt": {"status": "HOLDING"},
        "latestBreakoutAttempt": {"status": "HOLDING"},
        "modelMetadataRef": copy.deepcopy(MODEL_REF),
        "outcomes": {name: outcome(value) for name in lab.OUTCOME_HORIZONS},
        "excursions": {"1h": excursions(value + 2, min(-1, value - 4)),
                       "4h": excursions(value + 3, min(-2, value - 5))},
        "outcomeTrackingStatus": "COMPLETED",
        "initialSnapshot": {
            "scores": scores,
            "opportunityType": "QUALITY_BREAKOUT",
            "opportunityTags": ["EARLY_STAGE"],
            "marketPhase": "IGNITION",
            "setupType": "BREAKOUT_NOW",
            "modelMetadataRef": copy.deepcopy(MODEL_REF),
        },
    }


def snapshot_record(snapshot_id, lifecycle_id, symbol, day, sequence, count, value):
    return {
        "snapshotId": snapshot_id,
        "snapshotOutcomeVersion": "1.1",
        "modelMetadataRef": copy.deepcopy(MODEL_REF),
        "lifecycleId": lifecycle_id,
        "symbol": symbol,
        "effectiveTimeUtc": f"{day}T1{sequence}:00:00+00:00",
        "effectiveTimeMs": int(__import__("datetime").datetime.fromisoformat(
            f"{day}T1{sequence}:00:00+00:00"
        ).timestamp() * 1000),
        "tradingDay": day,
        "snapshotSequenceInLifecycle": sequence,
        "lifecycleSnapshotCount": count,
        "prediction": {
            "legacyScore": 55,
            "scores": {"opportunity": 65, "setupQuality": 55, "risk": 40, "confidence": 85},
            "opportunityType": "QUALITY_BREAKOUT",
            "opportunityTags": ["SPOT_LED"],
            "opportunityReasonCodes": [],
            "classificationQuality": "COMPLETE",
            "marketPhaseCandidate": "EXPANSION",
            "dataQuality": "COMPLETE",
        },
        "lifecycleContext": {
            "signalEvent": "NEW" if sequence == 1 else "UNCHANGED",
            "effectiveOpportunityType": "QUALITY_BREAKOUT",
            "effectiveMarketPhase": "EXPANSION",
            "phaseConfirmationCount": 0,
        },
        "features": {
            "setupType": "BREAKOUT_NOW",
            "initialBreakoutAttempt": {"status": "HOLDING"},
            "latestBreakoutAttempt": {"status": "HOLDING"},
        },
        "outcomes": {name: outcome(value) for name in lab.OUTCOME_HORIZONS},
        "excursions": {"1h": excursions(value + 2, min(-1, value - 4)),
                       "4h": excursions(value + 3, min(-2, value - 5))},
        "outcomeTrackingStatus": "COMPLETED",
    }


def tp_record(sim_id, universe, source_id, lifecycle_id, symbol, day, value,
              *, entry="SIGNAL_CLOSE", scenario="PCT_1_0_5", policy="CONSERVATIVE"):
    reference = copy.deepcopy(MODEL_REF)
    reference["tpSlSimulationVersion"] = "1.0"
    return {
        "simulationId": sim_id,
        "tpSlSimulationVersion": "1.0",
        "entryModelVersion": "1.0",
        "costModelVersion": "NONE",
        "modelMetadataRef": reference,
        "universe": universe,
        "sourceId": source_id,
        "lifecycleId": lifecycle_id,
        "symbol": symbol,
        "signalTimeMs": 1_700_000_000_000,
        "signalTimeUtc": f"{day}T10:00:00+00:00",
        "entryModel": entry,
        "scenarioId": scenario,
        "scenario": {"scenarioId": scenario},
        "ambiguousPolicy": policy,
        "simulationStatus": "EVALUATED",
        "returnPct": value,
        "isPositive": value > 0,
        "ambiguousBothHit": False,
        "excludedFromStatistics": False,
    }


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


class BacktestLabUnitTest(unittest.TestCase):
    def test_trimmed_mean_removes_outer_ten_percent(self):
        values = list(range(10)) + [100]
        self.assertAlmostEqual(lab.trimmed_mean(values), sum(range(1, 10)) / 9)

    def test_profit_factor(self):
        self.assertEqual(lab.profit_factor([4, 2, -3]), 2.0)

    def test_zero_loss_profit_factor_policy(self):
        self.assertEqual(lab.profit_factor([4, 2, 0]), "INFINITY")
        self.assertIsNone(lab.profit_factor([0, 0]))

    def test_symbol_concentration_and_top_three(self):
        rows = [
            {"returnPct": 5, "symbol": "A", "lifecycleId": "1"},
            {"returnPct": 3, "symbol": "B", "lifecycleId": "2"},
            {"returnPct": 2, "symbol": "C", "lifecycleId": "3"},
            {"returnPct": 1, "symbol": "D", "lifecycleId": "4"},
        ]
        result = lab.concentration_metrics(rows)
        self.assertAlmostEqual(result["bestSymbolContributionPct"], 5 / 11 * 100)
        self.assertAlmostEqual(result["top3SymbolContributionPct"], 10 / 11 * 100)

    def test_sample_warning_levels(self):
        self.assertEqual(lab.sample_size_level(9), "VERY_LOW")
        self.assertEqual(lab.sample_size_level(10), "LOW")
        self.assertEqual(lab.sample_size_level(30), "MEDIUM")
        self.assertEqual(lab.sample_size_level(100), "MORE_MEANINGFUL")

    def test_day_split_has_no_overlap(self):
        days = [f"2026-08-{day:02d}" for day in range(1, 11)]
        assignment = lab.split_trading_days(days, lab.DEFAULT_SPLIT_RATIOS)
        self.assertEqual(set(assignment), set(days))
        self.assertEqual(len([day for day, split in assignment.items() if split == "DEVELOPMENT"]), 6)
        self.assertEqual(len([day for day, split in assignment.items() if split == "VALIDATION"]), 2)
        self.assertEqual(len([day for day, split in assignment.items() if split == "HOLDOUT"]), 2)

    def test_holdout_optimization_is_disabled(self):
        rows = [{"tradingDay": f"2026-08-{day:02d}", "returnPct": 1,
                 "symbol": str(day), "lifecycleId": str(day), "weight": 1}
                for day in range(1, 6)]
        result = lab.split_metrics(rows, lab.DEFAULT_SPLIT_RATIOS)
        self.assertFalse(result["thresholdOptimizationAllowed"]["HOLDOUT"])
        self.assertFalse(result["thresholdOptimizationAllowed"]["VALIDATION"])
        self.assertTrue(result["thresholdOptimizationAllowed"]["DEVELOPMENT"])

    def test_missing_or_extra_score_contract_is_not_relevant_to_lab_grouping(self):
        row = {"opportunityTags": ["A", "B"]}
        self.assertEqual(lab.group_values(row, "opportunityTags"), ["A", "B"])


    def test_weighted_statistics_use_lifecycle_weights_for_all_core_metrics(self):
        rows = [
            {
                "returnPct": 100, "mfePct": 20, "maePct": -10,
                "weight": 0.01, "lifecycleId": "A", "symbol": "A",
                "tradingDay": "2026-08-01",
            }
            for _ in range(100)
        ]
        rows.append({
            "returnPct": -100, "mfePct": 0, "maePct": -20,
            "weight": 1.0, "lifecycleId": "B", "symbol": "B",
            "tradingDay": "2026-08-02",
        })
        result = lab.metric_summary(rows, weighted=True)
        self.assertAlmostEqual(result["weightedN"], 2.0)
        self.assertEqual(result["uniqueLifecycleCount"], 2)
        self.assertAlmostEqual(result["weightedPositiveRatePct"], 50.0)
        self.assertAlmostEqual(result["averageReturnPct"], 0.0)
        self.assertAlmostEqual(result["weightedAverageReturnPct"], 0.0)
        self.assertAlmostEqual(result["medianReturnPct"], 0.0)
        self.assertAlmostEqual(result["trimmedMeanReturnPct"], 0.0)
        self.assertAlmostEqual(result["profitFactor"], 1.0)
        self.assertAlmostEqual(result["weightedAverageMfePct"], 10.0)
        self.assertAlmostEqual(result["weightedAverageMaePct"], -15.0)
        self.assertEqual(result["sampleSizeLevel"], "VERY_LOW")
        self.assertEqual(result["sampleSizeBasis"], 2.0)

    def test_weighted_helpers_handle_equal_boundary_and_profit_factor(self):
        values = [(-100, 1), (100, 1)]
        self.assertEqual(lab.weighted_median(values), 0)
        self.assertEqual(lab.weighted_trimmed_mean(values), 0)
        self.assertEqual(lab.weighted_profit_factor(values), 1)

    def test_record_and_evaluated_populations_are_separate(self):
        rows = []
        for index in range(100):
            rows.append({
                "returnPct": 1 if index == 0 else None,
                "dataUnavailable": index != 0,
                "lifecycleId": f"L{index}",
                "symbol": f"S{index}",
                "tradingDay": f"2026-08-{(index % 28) + 1:02d}",
                "weight": 1.0,
            })
        result = lab.metric_summary(rows)
        self.assertEqual(result["recordCount"], 100)
        self.assertEqual(result["recordUniqueLifecycleCount"], 100)
        self.assertEqual(result["n"], 1)
        self.assertEqual(result["uniqueLifecycleCount"], 1)
        self.assertEqual(result["sampleSizeLevel"], "VERY_LOW")
        self.assertIn("UNIQUE_LIFECYCLE_LOW", result["sampleWarnings"])
        self.assertIn("UNIQUE_TRADING_DAY_LOW", result["sampleWarnings"])

    def test_mfe_and_mae_population_counts_are_explicit(self):
        rows = [
            {"returnPct": 1, "mfePct": 2, "maePct": -1,
             "lifecycleId": "L1", "symbol": "A", "tradingDay": "2026-08-01"},
            {"returnPct": None, "mfePct": 3,
             "lifecycleId": "L2", "symbol": "B", "tradingDay": "2026-08-02"},
        ]
        result = lab.metric_summary(rows)
        self.assertEqual(result["n"], 1)
        self.assertEqual(result["mfeEvaluatedCount"], 2)
        self.assertEqual(result["maeEvaluatedCount"], 1)

    def test_concentration_uses_net_symbol_contribution(self):
        rows = [
            {"returnPct": 100, "symbol": "A", "lifecycleId": "LA"},
            {"returnPct": -100, "symbol": "A", "lifecycleId": "LA"},
            {"returnPct": 1, "symbol": "B", "lifecycleId": "LB"},
        ]
        result = lab.concentration_metrics(rows)
        self.assertEqual(result["symbolNetContributions"]["A"], 0)
        self.assertEqual(result["symbolNetContributions"]["B"], 1)
        self.assertEqual(result["bestSymbolContributionPct"], 100)
        self.assertEqual(result["top3SymbolContributionPct"], 100)
        self.assertGreater(result["grossPositiveBestSymbolContributionPct"], 90)

    def test_largest_remainder_split_respects_zero_ratios(self):
        days = [f"2026-08-{day:02d}" for day in range(1, 11)]
        for ratios, expected in (
            ({"DEVELOPMENT": 0, "VALIDATION": 0, "HOLDOUT": 100}, (0, 0, 10)),
            ({"DEVELOPMENT": 100, "VALIDATION": 0, "HOLDOUT": 0}, (10, 0, 0)),
            ({"DEVELOPMENT": 60, "VALIDATION": 20, "HOLDOUT": 20}, (6, 2, 2)),
        ):
            assignment = lab.split_trading_days(days, ratios)
            counts = tuple(
                sum(value == split for value in assignment.values())
                for split in lab.SPLIT_ORDER
            )
            self.assertEqual(counts, expected)

    def test_split_warns_when_days_are_fewer_than_nonzero_splits(self):
        rows = [{
            "tradingDay": "2026-08-01", "returnPct": 1,
            "lifecycleId": "L1", "symbol": "A", "weight": 1,
        }]
        result = lab.split_metrics(rows, lab.DEFAULT_SPLIT_RATIOS)
        self.assertIn(
            "TRADING_DAYS_BELOW_NON_ZERO_SPLIT_COUNT", result["splitWarnings"]
        )
        self.assertEqual(sum(result["actualDayCounts"].values()), 1)

    def test_tp_sl_exact_strategy_matrix_is_not_mixed(self):
        source = lifecycle_record("L1", "AAAUSDT", "2026-08-01", 1)
        records = []
        index = 0
        for entry in ("SIGNAL_CLOSE", "NEXT_CANDLE_OPEN"):
            for scenario in ("PCT_1_0_5", "PCT_2_1"):
                for policy in ("CONSERVATIVE", "EXCLUDE"):
                    index += 1
                    records.append(tp_record(
                        f"T{index}", "LIFECYCLE", "L1", "L1", "AAAUSDT",
                        "2026-08-01", 1, entry=entry, scenario=scenario,
                        policy=policy,
                    ))
        result = lab.summarize_tp_sl_universe(
            records, {"L1": source}, snapshot_source=False,
            ratios=lab.DEFAULT_SPLIT_RATIOS,
        )
        self.assertEqual(result["overallAggregatePolicy"], lab.MIXED_TP_SL_AGGREGATE_POLICY)
        self.assertEqual(len(result["strategies"]), 8)
        for key, strategy in result["strategies"].items():
            self.assertEqual(strategy["overall"]["n"], 1, key)
            self.assertEqual(
                key,
                lab.tp_sl_strategy_key(
                    strategy["entryModel"], strategy["scenarioId"],
                    strategy["ambiguityPolicy"],
                ),
            )


class BacktestLabIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.run_dir = Path(self.temp.name) / "run"
        self.run_dir.mkdir()
        self.metadata = {
            "runId": "test-run",
            "mode": "BATCH_HISTORICAL",
            "status": "COMPLETED",
            "pointCount": 3,
            "processedPointCount": 3,
            "failedPointCount": 0,
            "modelMetadata": copy.deepcopy(MODEL_REF),
        }
        (self.run_dir / "run_metadata.json").write_text(json.dumps(self.metadata), encoding="utf-8")
        self.lifecycle = [
            lifecycle_record("L1", "AAAUSDT", "2026-08-01", 10),
            lifecycle_record("L2", "BBBUSDT", "2026-08-02", -5),
            lifecycle_record("L3", "CCCUSDT", "2026-08-03", 2),
        ]
        (self.run_dir / "lifecycle_history.json").write_text(
            json.dumps({"signals": self.lifecycle}), encoding="utf-8"
        )
        self.snapshots = [
            snapshot_record("S1", "L1", "AAAUSDT", "2026-08-01", 1, 2, 10),
            snapshot_record("S2", "L1", "AAAUSDT", "2026-08-01", 2, 2, 4),
            snapshot_record("S3", "L2", "BBBUSDT", "2026-08-02", 1, 1, -5),
            snapshot_record("S4", "L3", "CCCUSDT", "2026-08-03", 1, 1, 2),
        ]
        write_jsonl(self.run_dir / "snapshot_outcomes.jsonl", self.snapshots)
        self.lifecycle_tp = [
            tp_record("T1", "LIFECYCLE", "L1", "L1", "AAAUSDT", "2026-08-01", 1),
            tp_record("T2", "LIFECYCLE", "L2", "L2", "BBBUSDT", "2026-08-02", -1),
        ]
        self.snapshot_tp = [
            tp_record("T3", "SNAPSHOT", "S1", "L1", "AAAUSDT", "2026-08-01", 1),
            tp_record("T4", "SNAPSHOT", "S3", "L2", "BBBUSDT", "2026-08-02", -1),
        ]
        write_jsonl(self.run_dir / "lifecycle_tp_sl_simulations.jsonl", self.lifecycle_tp)
        write_jsonl(self.run_dir / "snapshot_tp_sl_simulations.jsonl", self.snapshot_tp)

    def tearDown(self):
        self.temp.cleanup()

    def test_lifecycle_is_counted_once(self):
        result = lab.run_lab(self.run_dir)
        overall = result["reports"]["lifecycle_summary.json"]["horizons"]["4h"]["overall"]
        self.assertEqual(overall["n"], 3)
        self.assertEqual(overall["uniqueLifecycleCount"], 3)

    def test_snapshot_raw_count_is_separate(self):
        result = lab.run_lab(self.run_dir)
        overall = result["reports"]["snapshot_summary.json"]["horizons"]["4h"]["overall"]
        self.assertEqual(overall["n"], 4)
        self.assertEqual(overall["uniqueLifecycleCount"], 3)

    def test_snapshot_weighted_n_equals_lifecycle_count(self):
        result = lab.run_lab(self.run_dir)
        overall = result["reports"]["snapshot_weighted_summary.json"]["horizons"]["4h"]["overall"]
        self.assertAlmostEqual(overall["weightedN"], 3.0)

    def test_unique_symbol_and_day_counts(self):
        result = lab.run_lab(self.run_dir)
        overall = result["reports"]["snapshot_summary.json"]["horizons"]["4h"]["overall"]
        self.assertEqual(overall["uniqueSymbolCount"], 3)
        self.assertEqual(overall["uniqueTradingDayCount"], 3)

    def test_lifecycle_snapshot_and_tp_sl_reports_are_separate(self):
        result = lab.run_lab(self.run_dir)
        reports = result["reports"]
        self.assertEqual(reports["lifecycle_summary.json"]["recordCount"], 3)
        self.assertEqual(reports["snapshot_summary.json"]["recordCount"], 4)
        self.assertEqual(reports["tp_sl_summary.json"]["lifecycle"]["recordCount"], 2)
        self.assertEqual(reports["tp_sl_summary.json"]["snapshot"]["recordCount"], 2)

    def test_different_config_hash_is_rejected(self):
        records = copy.deepcopy(self.snapshots)
        records[1]["modelMetadataRef"]["configHash"] = "other"
        write_jsonl(self.run_dir / "snapshot_outcomes.jsonl", records)
        with self.assertRaises(lab.VersionIsolationError):
            lab.run_lab(self.run_dir)

    def test_nested_lifecycle_config_hash_mismatch_is_rejected(self):
        lifecycle = copy.deepcopy(self.lifecycle)
        lifecycle[1]["modelMetadataRef"] = None
        lifecycle[1]["initialSnapshot"]["modelMetadataRef"]["configHash"] = "other"
        (self.run_dir / "lifecycle_history.json").write_text(
            json.dumps({"signals": lifecycle}), encoding="utf-8"
        )
        with self.assertRaises(lab.VersionIsolationError):
            lab.run_lab(self.run_dir)

    def test_scanner_artifacts_are_not_modified(self):
        before = lab.input_file_digests(self.run_dir)
        lab.run_lab(self.run_dir)
        after = lab.input_file_digests(self.run_dir)
        self.assertEqual(before, after)

    def test_expected_artifacts_are_written(self):
        result = lab.run_lab(self.run_dir)
        output = Path(result["outputDirectory"])
        expected = {
            "manifest.json", "lifecycle_summary.json", "snapshot_summary.json",
            "snapshot_weighted_summary.json", "tp_sl_summary.json",
            "concentration_report.json", "sample_quality_report.json",
        }
        self.assertEqual({path.name for path in output.iterdir()}, expected)

    def test_reports_are_reproducible_across_repeated_runs(self):
        first = lab.run_lab(self.run_dir)["reports"]
        first = {key: copy.deepcopy(value) for key, value in first.items() if key != "manifest.json"}
        second = lab.run_lab(self.run_dir)["reports"]
        second = {key: value for key, value in second.items() if key != "manifest.json"}
        self.assertEqual(first, second)

    def test_cli_completes(self):
        output = self.run_dir / "custom_lab"
        result = subprocess.run(
            [sys.executable, str(Path(lab.__file__)), "--run", str(self.run_dir),
             "--output", str(output)], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((output / "manifest.json").exists())

    def test_output_cannot_overwrite_run_root(self):
        with self.assertRaises(lab.LabError):
            lab.run_lab(self.run_dir, self.run_dir)

    def test_v1_snapshot_fallback_fields_are_grouped(self):
        record = copy.deepcopy(self.snapshots[0])
        record.pop("prediction")
        record.pop("lifecycleContext")
        record["snapshotOutcomeVersion"] = "1.0"
        record["modelMetadataRef"]["snapshotOutcomeVersion"] = "1.0"
        self.metadata["modelMetadata"]["snapshotOutcomeVersion"] = "1.0"
        (self.run_dir / "run_metadata.json").write_text(
            json.dumps(self.metadata), encoding="utf-8"
        )
        lifecycle = copy.deepcopy(self.lifecycle)
        for item in lifecycle:
            item["modelMetadataRef"]["snapshotOutcomeVersion"] = "1.0"
            item["initialSnapshot"]["modelMetadataRef"]["snapshotOutcomeVersion"] = "1.0"
        (self.run_dir / "lifecycle_history.json").write_text(
            json.dumps({"signals": lifecycle}), encoding="utf-8"
        )
        for path in (
            self.run_dir / "lifecycle_tp_sl_simulations.jsonl",
            self.run_dir / "snapshot_tp_sl_simulations.jsonl",
        ):
            rows = lab.read_jsonl(path)
            for item in rows:
                item["modelMetadataRef"]["snapshotOutcomeVersion"] = "1.0"
            write_jsonl(path, rows)
        record["opportunityType"] = "BREAKOUT_RETEST"
        record["marketPhase"] = "ACCEPTANCE"
        record["features"]["setupType"] = "BREAKOUT_HOLD"
        record["features"]["opportunityTags"] = ["EARLY_STAGE"]
        write_jsonl(self.run_dir / "snapshot_outcomes.jsonl", [record])
        result = lab.run_lab(self.run_dir)
        groups = result["reports"]["snapshot_summary.json"]["horizons"]["4h"]["groups"]
        self.assertIn("BREAKOUT_HOLD", groups["setupType"])
        self.assertIn("BREAKOUT_RETEST", groups["opportunityType"])
        self.assertIn("ACCEPTANCE", groups["marketPhase"])
        self.assertIn("EARLY_STAGE", groups["opportunityTags"])

    def test_grouping_contains_score_and_state_dimensions(self):
        result = lab.run_lab(self.run_dir)
        groups = result["reports"]["snapshot_summary.json"]["horizons"]["4h"]["groups"]
        self.assertIn("opportunityScoreBucket", groups)
        self.assertIn("opportunityType", groups)
        self.assertIn("marketPhase", groups)
        self.assertIn("snapshotPosition", groups)

    def test_snapshot_prediction_and_effective_state_dimensions_are_separate(self):
        records = copy.deepcopy(self.snapshots)
        records[0]["prediction"]["opportunityType"] = "SPECULATIVE_ACCELERATION"
        records[0]["prediction"]["marketPhaseCandidate"] = "DECAY"
        records[0]["lifecycleContext"]["effectiveOpportunityType"] = "QUALITY_BREAKOUT"
        records[0]["lifecycleContext"]["effectiveMarketPhase"] = "EXPANSION"
        write_jsonl(self.run_dir / "snapshot_outcomes.jsonl", records)
        result = lab.run_lab(self.run_dir)
        groups = result["reports"]["snapshot_summary.json"]["horizons"]["4h"]["groups"]
        self.assertIn("SPECULATIVE_ACCELERATION", groups["predictionOpportunityType"])
        self.assertIn("QUALITY_BREAKOUT", groups["effectiveOpportunityType"])
        self.assertIn("DECAY", groups["marketPhaseCandidate"])
        self.assertIn("EXPANSION", groups["effectiveMarketPhase"])
        self.assertIn("SPECULATIVE_ACCELERATION", groups["opportunityType"])
        self.assertIn("EXPANSION", groups["marketPhase"])

    def test_all_snapshot_records_must_match_run_metadata_config_hash(self):
        records = copy.deepcopy(self.snapshots)
        for record in records:
            record["modelMetadataRef"]["configHash"] = "config-b"
        write_jsonl(self.run_dir / "snapshot_outcomes.jsonl", records)
        with self.assertRaises(lab.VersionIsolationError):
            lab.run_lab(self.run_dir)

    def test_missing_required_run_version_field_is_rejected(self):
        metadata = copy.deepcopy(self.metadata)
        metadata["modelMetadata"].pop("configHash")
        (self.run_dir / "run_metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        with self.assertRaises(lab.VersionIsolationError):
            lab.run_lab(self.run_dir)

    def test_version_report_uses_explicit_stage16_entry_cost_fallback(self):
        result = lab.run_lab(self.run_dir)
        contract = result["manifest"]["versionIsolation"]["runContract"]
        self.assertEqual(contract["entryModelVersion"], "1.0")
        self.assertEqual(contract["costModelVersion"], "NONE")
        self.assertEqual(
            contract["metadataFallbackPolicy"]["entryModelVersion"],
            "INFERRED_FROM_EXPLICIT_TP_SL_SIMULATION_VERSION_POLICY",
        )

    def test_tp_sl_report_contains_exact_strategy_sections(self):
        records = []
        index = 0
        for entry in ("SIGNAL_CLOSE", "NEXT_CANDLE_OPEN"):
            for scenario in ("PCT_1_0_5", "PCT_2_1"):
                for policy in ("CONSERVATIVE", "EXCLUDE"):
                    index += 1
                    records.append(tp_record(
                        f"X{index}", "LIFECYCLE", "L1", "L1", "AAAUSDT",
                        "2026-08-01", 1, entry=entry, scenario=scenario,
                        policy=policy,
                    ))
        write_jsonl(self.run_dir / "lifecycle_tp_sl_simulations.jsonl", records)
        result = lab.run_lab(self.run_dir)
        report = result["reports"]["tp_sl_summary.json"]["lifecycle"]
        self.assertEqual(report["overallAggregatePolicy"], "MIXED_STRATEGIES_DESCRIPTIVE_ONLY")
        self.assertEqual(len(report["strategies"]), 8)
        self.assertTrue(all(item["overall"]["n"] == 1 for item in report["strategies"].values()))

    def test_incomplete_run_requires_explicit_flag_and_emits_warning(self):
        metadata = copy.deepcopy(self.metadata)
        metadata.update({
            "status": "PARTIAL", "pointCount": 3,
            "processedPointCount": 2, "failedPointCount": 1,
        })
        (self.run_dir / "run_metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        with self.assertRaises(lab.LabError):
            lab.run_lab(self.run_dir)
        result = lab.run_lab(self.run_dir, allow_incomplete=True)
        manifest = result["manifest"]
        self.assertEqual(manifest["sourceRunStatus"], "PARTIAL")
        self.assertEqual(manifest["completionRatioPct"], 2 / 3 * 100)
        self.assertIn("INCOMPLETE_SOURCE_RUN", manifest["sourceWarnings"])
        quality = result["reports"]["sample_quality_report.json"]
        self.assertIn("INCOMPLETE_SOURCE_RUN", quality["sourceWarnings"])

    def test_cli_incomplete_run_requires_allow_flag(self):
        metadata = copy.deepcopy(self.metadata)
        metadata.update({
            "status": "INTERRUPTED", "pointCount": 3,
            "processedPointCount": 2, "failedPointCount": 0,
        })
        (self.run_dir / "run_metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        denied = subprocess.run(
            [sys.executable, str(Path(lab.__file__)), "--run", str(self.run_dir)],
            capture_output=True, text=True,
        )
        self.assertNotEqual(denied.returncode, 0)
        allowed = subprocess.run(
            [sys.executable, str(Path(lab.__file__)), "--run", str(self.run_dir),
             "--allow-incomplete", "--output", str(self.run_dir / "incomplete_lab")],
            capture_output=True, text=True,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_manifest_marks_latest_breakout_as_lookahead_sensitive(self):
        result = lab.run_lab(self.run_dir)
        self.assertIn("latestBreakoutStatus", result["manifest"]["lookaheadSensitiveDimensions"])
        self.assertEqual(
            result["manifest"]["lookaheadSensitiveDimensionPolicy"],
            "DESCRIPTIVE_ONLY_NOT_FOR_ENTRY_THRESHOLD_OPTIMIZATION",
        )

    def test_custom_split_realized_day_counts_are_reported(self):
        result = lab.run_lab(
            self.run_dir,
            split_ratios={"DEVELOPMENT": 0, "VALIDATION": 0, "HOLDOUT": 100},
        )
        split = result["reports"]["lifecycle_summary.json"]["horizons"]["4h"]["chronologicalSplit"]
        self.assertEqual(
            split["actualDayCounts"],
            {"DEVELOPMENT": 0, "VALIDATION": 0, "HOLDOUT": 3},
        )

    def test_timeline_join_supplies_exact_snapshot_setup_type(self):
        timeline = [{
            "effectiveTimeUtc": "2026-08-01T11:00:00+00:00",
            "status": "COMPLETED",
            "matchedResults": [{
                "symbol": "AAAUSDT", "setupType": "BREAKOUT_RETEST",
                "initialVisibleBreakoutAttempt": {"status": "HOLDING"},
                "latestBreakoutAttempt": {"status": "FAILED"},
            }],
        }]
        write_jsonl(self.run_dir / "timeline.jsonl", timeline)
        result = lab.run_lab(self.run_dir)
        groups = result["reports"]["snapshot_summary.json"]["horizons"]["4h"]["groups"]
        self.assertIn("BREAKOUT_RETEST", groups["setupType"])
        self.assertIn("HOLDING", groups["initialBreakoutStatus"])
        self.assertIn("FAILED", groups["latestBreakoutStatus"])


class CalibrationStage18Test(unittest.TestCase):
    def calibration_row(self, index, *, split="DEVELOPMENT", value=1.0,
                        setup=80, confidence=90, risk=20,
                        opportunity=70, opportunity_type="QUALITY_BREAKOUT",
                        data_quality="COMPLETE", legacy_confirmed=False,
                        day="2026-08-01", symbol=None, tags=None):
        return {
            "runId": "R1",
            "lifecycleId": f"L{index}",
            "symbol": symbol or f"S{index % 20}",
            "firstSeenAt": f"{day}T10:00:00+00:00",
            "tradingDay": day,
            "split": split,
            "legacyStatus": "CONFIRMED" if legacy_confirmed else "WATCH",
            "legacyConfirmed": legacy_confirmed,
            "legacyScore": 70 if legacy_confirmed else 50,
            "scores": {
                "opportunity": opportunity,
                "setupQuality": setup,
                "risk": risk,
                "confidence": confidence,
            },
            "opportunityType": opportunity_type,
            "opportunityTags": list(tags or []),
            "blockers": sorted(set(tags or []).intersection(lab.CALIBRATION_BLOCKER_TAGS)),
            "dataQuality": data_quality,
            "returnPct": value,
            "isPositive": value > 0,
            "mfePct": value + 2,
            "maePct": min(-1, value - 3),
            "modelMetadataRef": copy.deepcopy(MODEL_REF),
        }

    def write_run(self, root, run_id, rows, *, config_hash="config-a", snapshots=None):
        run_dir = root / run_id
        run_dir.mkdir(parents=True)
        reference = copy.deepcopy(MODEL_REF)
        reference["configHash"] = config_hash
        metadata = {
            "runId": run_id,
            "mode": "BATCH_HISTORICAL",
            "status": "COMPLETED",
            "pointCount": len(rows),
            "processedPointCount": len(rows),
            "failedPointCount": 0,
            "modelMetadata": copy.deepcopy(reference),
        }
        (run_dir / "run_metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        lifecycle = []
        for row in rows:
            scores = copy.deepcopy(row["scores"])
            lifecycle.append({
                "signalId": row["lifecycleId"],
                "symbol": row["symbol"],
                "firstSeenAt": row["firstSeenAt"],
                "initialSignalStatus": (
                    "CONFIRMED" if row["legacyConfirmed"] else "WATCH"
                ),
                "initialScore": row["legacyScore"],
                "initialSetupType": "BREAKOUT_NOW",
                "initialOpportunityType": row["opportunityType"],
                "initialScores": scores,
                "modelMetadataRef": copy.deepcopy(reference),
                "initialSnapshot": {
                    "legacyScore": row["legacyScore"],
                    "score": row["legacyScore"],
                    "scores": scores,
                    "opportunityType": row["opportunityType"],
                    "opportunityTags": list(row["opportunityTags"]),
                    "dataQuality": row["dataQuality"],
                    "setupType": "BREAKOUT_NOW",
                    "modelMetadataRef": copy.deepcopy(reference),
                },
                "outcomes": {
                    name: {
                        "status": "EVALUATED",
                        "returnPct": row["returnPct"],
                        "isPositive": row["returnPct"] > 0,
                    }
                    for name in lab.OUTCOME_HORIZONS
                },
                "excursions": {
                    "1h": {
                        "status": "EVALUATED",
                        "mfePct": row["mfePct"],
                        "maePct": row["maePct"],
                    },
                    "4h": {
                        "status": "EVALUATED",
                        "mfePct": row["mfePct"],
                        "maePct": row["maePct"],
                    },
                },
                "outcomeTrackingStatus": "COMPLETED",
            })
        (run_dir / "lifecycle_history.json").write_text(
            json.dumps({"signals": lifecycle}), encoding="utf-8"
        )
        if snapshots is not None:
            adjusted = []
            for snapshot in snapshots:
                snapshot = copy.deepcopy(snapshot)
                snapshot["modelMetadataRef"]["configHash"] = config_hash
                adjusted.append(snapshot)
            write_jsonl(run_dir / "snapshot_outcomes.jsonl", adjusted)
        return run_dir

    def ten_day_rows(self, *, bad_holdout=False):
        rows = []
        index = 0
        for day_number in range(1, 11):
            day = f"2026-08-{day_number:02d}"
            split = "DEVELOPMENT" if day_number <= 6 else "VALIDATION" if day_number <= 8 else "HOLDOUT"
            for within_day in range(10):
                index += 1
                high_quality = within_day < 5
                if bad_holdout and split == "HOLDOUT":
                    value = -5.0 if high_quality else 5.0
                    legacy = not high_quality
                else:
                    value = 4.0 if high_quality else -2.0
                    legacy = high_quality
                rows.append(self.calibration_row(
                    index, split=split, value=value,
                    setup=(82 + within_day % 3) if high_quality else (22 + within_day % 3),
                    confidence=(88 + within_day % 3) if high_quality else (28 + within_day % 3),
                    risk=(12 + within_day % 3) if high_quality else (82 + within_day % 3),
                    opportunity=(72 + within_day % 3) if high_quality else (32 + within_day % 3),
                    opportunity_type=(
                        "QUALITY_BREAKOUT" if high_quality
                        else "SPECULATIVE_ACCELERATION"
                    ),
                    legacy_confirmed=legacy,
                    day=day,
                    symbol=f"S{within_day}",
                ))
        return rows

    def test_score_diagnostics_reports_missing_saturation_and_rank_correlation(self):
        rows = [
            self.calibration_row(1, value=-1, opportunity=0),
            self.calibration_row(2, value=1, opportunity=100),
            self.calibration_row(3, value=2, opportunity=50),
            self.calibration_row(4, value=3, opportunity=50),
        ]
        rows[3]["scores"]["opportunity"] = None
        result = lab.score_diagnostic(rows, "opportunity")
        self.assertEqual(result["missingCount"], 1)
        self.assertEqual(result["missingRatePct"], 25)
        self.assertEqual(result["saturation"]["saturationCount"], 2)
        self.assertAlmostEqual(result["saturation"]["saturationRatePct"], 2 / 3 * 100)
        self.assertGreater(result["rankCorrelationWithReturn"], 0)

    def test_risk_diagnostic_uses_inverse_expected_direction(self):
        rows = [
            self.calibration_row(1, value=5, risk=10),
            self.calibration_row(2, value=2, risk=50),
            self.calibration_row(3, value=-3, risk=90),
        ]
        result = lab.score_diagnostic(rows, "risk")
        self.assertEqual(result["expectedCorrelationDirection"], "DECREASING")
        self.assertLess(result["rankCorrelationWithReturn"], 0)

    def test_overlap_correlation_warning_is_report_only(self):
        rows = [
            self.calibration_row(index, setup=index, opportunity=index, risk=100-index)
            for index in range(1, 20)
        ]
        result = lab.score_overlap_report(rows, threshold=0.8)
        pair = result["pairs"]["opportunityVsSetupQuality"]
        self.assertTrue(pair["excessiveCorrelation"])
        self.assertIn("HIGH_CORRELATION_OPPORTUNITY_SETUPQUALITY", result["warnings"])

    def test_candidate_policy_search_rejects_non_development_input(self):
        rows = [self.calibration_row(1, split="VALIDATION")]
        with self.assertRaises(lab.LabError):
            lab.search_candidate_policy(rows)

    def test_exact_tie_prefers_stricter_report_only_policy(self):
        rows = [
            self.calibration_row(
                index, split="DEVELOPMENT", value=4.0,
                setup=90, confidence=90, risk=10,
                opportunity_type="QUALITY_BREAKOUT",
            )
            for index in range(1, 31)
        ]
        selected = lab.search_candidate_policy(rows)["selected"]["policy"]
        self.assertEqual(selected["setupQualityMinimum"], 80)
        self.assertEqual(selected["confidenceMinimum"], 80)
        self.assertEqual(selected["riskMaximum"], 20)
        self.assertTrue(selected["decisionImpact"] == "REPORT_ONLY")

    def test_validation_and_holdout_do_not_change_development_policy(self):
        development = [
            self.calibration_row(i, split="DEVELOPMENT", value=4 if i % 2 else -2,
                                 setup=85 if i % 2 else 25,
                                 confidence=90 if i % 2 else 30,
                                 risk=15 if i % 2 else 85,
                                 opportunity_type="QUALITY_BREAKOUT" if i % 2 else "SPECULATIVE_ACCELERATION")
            for i in range(1, 61)
        ]
        first = lab.search_candidate_policy(copy.deepcopy(development))
        validation_and_holdout = [
            self.calibration_row(100+i, split="HOLDOUT", value=1000,
                                 setup=100, confidence=100, risk=0)
            for i in range(10)
        ]
        second = lab.search_candidate_policy(copy.deepcopy(development))
        self.assertEqual(first["selected"]["policy"], second["selected"]["policy"])
        self.assertFalse(first["validationUsedForSearch"])
        self.assertFalse(first["holdoutUsedForSearch"])
        self.assertTrue(validation_and_holdout)  # Explicitly not supplied to search.

    def test_legacy_v2_confusion_matrix_and_error_sets(self):
        policy = lab._candidate_policy_dict(60, 60, 40)
        rows = [
            self.calibration_row(1, value=5, legacy_confirmed=True, setup=80, confidence=80, risk=20),
            self.calibration_row(2, value=5, legacy_confirmed=True, setup=20, confidence=20, risk=80),
            self.calibration_row(3, value=-5, legacy_confirmed=True, setup=20, confidence=20, risk=80),
            self.calibration_row(4, value=3, legacy_confirmed=False, setup=80, confidence=80, risk=20),
            self.calibration_row(5, value=-1, legacy_confirmed=False, setup=20, confidence=20, risk=80),
        ]
        result = lab.legacy_v2_comparison(rows, policy)
        self.assertEqual(result["confusionMatrix"], {
            "legacyConfirmedV2Confirmed": 1,
            "legacyConfirmedV2Rejected": 2,
            "legacyWatchV2Confirmed": 1,
            "legacyWatchV2Rejected": 1,
        })
        self.assertEqual(result["missedLegacyWinners"]["count"], 1)
        self.assertEqual(result["removedLegacyLosers"]["count"], 1)
        self.assertEqual(result["newV2Signals"]["count"], 1)

    def test_score_stability_reports_day_and_symbol_groups(self):
        rows = [
            self.calibration_row(index, value=float(index), setup=10*index,
                                 day=f"2026-08-{(index % 3)+1:02d}", symbol=f"S{index % 2}")
            for index in range(1, 10)
        ]
        result = lab.score_diagnostic(rows, "setupQuality")
        self.assertEqual(result["stabilityAcrossTradingDays"]["groupCount"], 3)
        self.assertEqual(result["stabilityAcrossSymbols"]["groupCount"], 2)

    def test_insufficient_sample_recommends_collect_more_data(self):
        rows = [self.calibration_row(i, value=1) for i in range(1, 20)]
        split = {"ratios": lab.DEFAULT_SPLIT_RATIOS}
        search = lab.search_candidate_policy(rows)
        self.assertIsNone(search["selected"])
        policy = None
        comparisons = {
            "splits": {
                split_name: lab.legacy_v2_comparison(rows, policy)
                for split_name in lab.SPLIT_ORDER
            }
        }
        diagnostics = {
            "scores": {name: lab.score_diagnostic(rows, name) for name in lab.SCORE_NAMES}
        }
        result = lab.migration_recommendation(rows, split, diagnostics, comparisons, search)
        self.assertEqual(result["migrationRecommendation"], "COLLECT_MORE_DATA")
        self.assertIn("UNIQUE_LIFECYCLE_COUNT_BELOW_100", result["reasons"])

    def test_bad_holdout_recommends_do_not_migrate(self):
        rows = self.ten_day_rows(bad_holdout=True)
        search = lab.search_candidate_policy([row for row in rows if row["split"] == "DEVELOPMENT"])
        policy = search["selected"]["policy"]
        comparisons = {
            "splits": {
                split: lab.legacy_v2_comparison(
                    [row for row in rows if row["split"] == split], policy
                ) for split in lab.SPLIT_ORDER
            }
        }
        diagnostics = {
            "scores": {name: lab.score_diagnostic(rows, name) for name in lab.SCORE_NAMES}
        }
        result = lab.migration_recommendation(
            rows, {"ratios": lab.DEFAULT_SPLIT_RATIOS}, diagnostics, comparisons, search
        )
        self.assertEqual(result["migrationRecommendation"], "DO_NOT_MIGRATE")
        self.assertTrue(any(reason.startswith("HOLDOUT_") for reason in result["reasons"]))

    def test_run_calibration_writes_four_reports_and_preserves_sources(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()
            run_dir = self.write_run(root, "run-a", rows)
            before = lab.input_file_digests(run_dir)
            output = root / "calibration"
            result = lab.run_calibration([run_dir], output)
            after = lab.input_file_digests(run_dir)
            self.assertEqual(before, after)
            self.assertEqual(
                {path.name for path in output.iterdir()},
                set(lab.CALIBRATION_OUTPUT_FILES),
            )
            self.assertEqual(result["reports"]["calibration_report.json"]["candidatePolicySearch"]["optimizedOn"], "DEVELOPMENT")
            self.assertFalse(result["reports"]["migration_recommendation.json"]["productionConfigChanged"])

    def test_multi_run_version_mismatch_is_rejected(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()[:50]
            first = self.write_run(root, "run-a", rows, config_hash="a")
            second_rows = copy.deepcopy(self.ten_day_rows()[50:])
            for index, row in enumerate(second_rows, 1000):
                row["lifecycleId"] = f"X{index}"
            second = self.write_run(root, "run-b", second_rows, config_hash="b")
            with self.assertRaises(lab.VersionIsolationError):
                lab.run_calibration([first, second], root / "calibration")

    def test_duplicate_lifecycle_records_are_suppressed_but_conflicts_fail(self):
        row = self.calibration_row(1)
        duplicate, count = lab.deduplicate_calibration_rows([copy.deepcopy(row), copy.deepcopy(row)])
        self.assertEqual(len(duplicate), 1)
        self.assertEqual(count, 1)
        conflict = copy.deepcopy(row)
        conflict["returnPct"] = 99
        with self.assertRaises(lab.LabError):
            lab.deduplicate_calibration_rows([row, conflict])

    def test_calibration_cli_completes_and_does_not_allow_incomplete_flag(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            output = root / "out"
            completed = subprocess.run(
                [sys.executable, str(Path(lab.__file__)), "--calibrate", str(run_dir),
                 "--output", str(output)], capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            denied = subprocess.run(
                [sys.executable, str(Path(lab.__file__)), "--calibrate", str(run_dir),
                 "--allow-incomplete"], capture_output=True, text=True,
            )
            self.assertNotEqual(denied.returncode, 0)

    def test_calibration_does_not_modify_main_or_tp_sl(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            project = Path(lab.__file__).resolve().parent
            before = {
                "main": lab.sha256_file(project / "main.py"),
                "tpSl": lab.sha256_file(project / "tp_sl.py"),
            }
            lab.run_calibration([run_dir], root / "out")
            after = {
                "main": lab.sha256_file(project / "main.py"),
                "tpSl": lab.sha256_file(project / "tp_sl.py"),
            }
            self.assertEqual(before, after)

    def test_ready_report_never_changes_decision_mode_or_production_config(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            result = lab.run_calibration([run_dir], root / "out")
            recommendation = result["reports"]["migration_recommendation.json"]
            report = result["reports"]["calibration_report.json"]
            self.assertFalse(recommendation["productionConfigChanged"])
            self.assertFalse(recommendation["automaticThresholdChanges"])
            self.assertFalse(report["productionDecisionModeChanged"])
            self.assertEqual(report["runVersionContract"]["configHash"], "config-a")
            self.assertEqual(report["runVersionContract"]["decisionMode"], "LEGACY")
            self.assertEqual(recommendation["migrationRecommendation"], "READY_FOR_CONTROLLED_TRIAL")
            self.assertEqual(report["holdoutPolicy"], "ONE_FINAL_EVALUATION_NOT_FOR_THRESHOLD_RETUNING")


    def test_collapsed_score_distribution_blocks_migration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()
            for row in rows:
                row["scores"]["opportunity"] = 50
            run_dir = self.write_run(root, "run-a", rows)
            result = lab.run_calibration([run_dir], root / "out")
            recommendation = result["reports"]["migration_recommendation.json"]
            self.assertEqual(recommendation["migrationRecommendation"], "DO_NOT_MIGRATE")
            self.assertIn("OPPORTUNITY_DISTRIBUTION_COLLAPSED", recommendation["reasons"])
            self.assertFalse(recommendation["gates"]["scoreDistributionsNotCollapsed"])

    def test_holdout_day_concentration_blocks_migration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()
            for row in rows:
                if row["tradingDay"] == "2026-08-09" and row["scores"]["setupQuality"] >= 80:
                    row["returnPct"] = 100.0
                    row["isPositive"] = True
                    row["mfePct"] = 102.0
                    row["maePct"] = -1.0
                elif row["tradingDay"] == "2026-08-10" and row["scores"]["setupQuality"] >= 80:
                    row["returnPct"] = 0.1
                    row["isPositive"] = True
                    row["mfePct"] = 2.1
                    row["maePct"] = -1.0
            run_dir = self.write_run(root, "run-a", rows)
            result = lab.run_calibration([run_dir], root / "out")
            recommendation = result["reports"]["migration_recommendation.json"]
            self.assertEqual(recommendation["migrationRecommendation"], "DO_NOT_MIGRATE")
            self.assertIn(
                "HOLDOUT_DAY_CONCENTRATION_TOO_HIGH_OR_UNAVAILABLE",
                recommendation["reasons"],
            )
            self.assertFalse(recommendation["gates"]["dayConcentrationAcceptable"])

    def test_snapshot_confidence_stability_is_included_and_deduplicated(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()
            snapshots = [
                snapshot_record("SNAP-1", "L1", "S1", "2026-08-01", 1, 2, 1.0),
                snapshot_record("SNAP-2", "L1", "S1", "2026-08-01", 2, 2, 1.0),
                snapshot_record("SNAP-3", "L2", "S2", "2026-08-01", 1, 1, 1.0),
            ]
            snapshots[0]["prediction"]["scores"]["confidence"] = 80
            snapshots[1]["prediction"]["scores"]["confidence"] = 60
            snapshots[2]["prediction"]["scores"]["confidence"] = 90
            run_dir = self.write_run(root, "run-a", rows, snapshots=snapshots)
            result = lab.run_calibration([run_dir], root / "out")
            diagnostics = result["reports"]["score_diagnostics.json"]["confidenceDataQuality"]
            report = result["reports"]["calibration_report.json"]
            self.assertEqual(diagnostics["snapshotRecordCount"], 3)
            self.assertEqual(diagnostics["lifecycleWithMultipleSnapshotsCount"], 1)
            self.assertEqual(diagnostics["meanWithinLifecycleConfidenceStdDev"], 10)
            self.assertEqual(diagnostics["medianWithinLifecycleConfidenceRange"], 20)
            self.assertEqual(report["snapshotConfidenceRecordCount"], 3)

    def test_conflicting_duplicate_snapshot_confidence_rows_fail(self):
        row = {
            "runId": "R1", "snapshotId": "S1", "lifecycleId": "L1",
            "symbol": "X", "tradingDay": "2026-08-01", "confidence": 80,
            "dataQuality": "COMPLETE", "modelMetadataRef": copy.deepcopy(MODEL_REF),
        }
        duplicate, count = lab.deduplicate_snapshot_confidence_rows(
            [copy.deepcopy(row), copy.deepcopy(row)]
        )
        self.assertEqual((len(duplicate), count), (1, 1))
        conflict = copy.deepcopy(row)
        conflict["confidence"] = 20
        with self.assertRaises(lab.LabError):
            lab.deduplicate_snapshot_confidence_rows([row, conflict])


    def test_non_legacy_decision_mode_is_rejected(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            metadata_path = run_dir / "run_metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["modelMetadata"]["decisionMode"] = "V2_ACTIVE"
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaises(lab.VersionIsolationError):
                lab.run_calibration([run_dir], root / "out")

    def test_incomplete_source_run_is_rejected_for_calibration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            metadata_path = run_dir / "run_metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["status"] = "PARTIAL"
            metadata["processedPointCount"] -= 1
            metadata["failedPointCount"] = 1
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaisesRegex(
                    lab.LabError, "yalnız COMPLETED ve eksiksiz shadow run"):
                lab.run_calibration([run_dir], root / "out")

    def test_two_compatible_runs_are_aggregated_without_threshold_leakage(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()
            first = self.write_run(root, "run-a", rows[:50])
            second = self.write_run(root, "run-b", rows[50:])
            result = lab.run_calibration([first, second], root / "out")
            report = result["reports"]["calibration_report.json"]
            search = report["candidatePolicySearch"]
            self.assertEqual(report["uniqueLifecycleCount"], 100)
            self.assertEqual(len(report["sourceRuns"]), 2)
            self.assertEqual(search["optimizedOn"], "DEVELOPMENT")
            self.assertFalse(search["validationUsedForSearch"])
            self.assertFalse(search["holdoutUsedForSearch"])

    def test_calibration_outputs_share_config_hash_and_source_contract(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            result = lab.run_calibration([run_dir], root / "out")
            reports = result["reports"]
            hashes = {
                reports[name]["calibrationConfigHash"]
                for name in lab.CALIBRATION_OUTPUT_FILES
            }
            contracts = {
                json.dumps(
                    reports[name]["sourceRunVersionContract"], sort_keys=True
                )
                for name in lab.CALIBRATION_OUTPUT_FILES
            }
            self.assertEqual(len(hashes), 1)
            self.assertEqual(len(contracts), 1)
            self.assertEqual(
                reports["migration_recommendation.json"]["decisionModeAfterReport"],
                "LEGACY",
            )

    def test_candidate_policy_rejects_blocker_and_partial_data(self):
        policy = lab._candidate_policy_dict(60, 60, 40)
        clean = self.calibration_row(
            1, setup=90, confidence=90, risk=10,
            opportunity_type="QUALITY_BREAKOUT",
        )
        blocked = copy.deepcopy(clean)
        blocked["blockers"] = ["FAILED_SETUP"]
        partial = copy.deepcopy(clean)
        partial["dataQuality"] = "PARTIAL"
        self.assertTrue(lab.candidate_policy_confirms(clean, policy))
        self.assertFalse(lab.candidate_policy_confirms(blocked, policy))
        self.assertFalse(lab.candidate_policy_confirms(partial, policy))


    def rows_with_v2_selected_counts(self, development, validation, holdout):
        rows = self.ten_day_rows()
        targets = {
            "DEVELOPMENT": development,
            "VALIDATION": validation,
            "HOLDOUT": holdout,
        }
        seen = {split: 0 for split in targets}
        for row in rows:
            split = row["split"]
            if seen[split] < targets[split]:
                seen[split] += 1
                row["scores"].update({
                    "setupQuality": 90,
                    "confidence": 90,
                    "risk": 10,
                    "opportunity": 75,
                })
                row["opportunityType"] = "QUALITY_BREAKOUT"
                row["opportunityTags"] = []
                row["blockers"] = []
                row["dataQuality"] = "COMPLETE"
            else:
                row["scores"].update({
                    "setupQuality": 20,
                    "confidence": 20,
                    "risk": 90,
                    "opportunity": 25,
                })
                row["opportunityType"] = "UNCLASSIFIED"
                row["opportunityTags"] = []
                row["blockers"] = []
                row["dataQuality"] = "COMPLETE"
        self.assertEqual(seen, targets)
        return rows

    def test_source_sample_can_be_sufficient_while_v2_sample_is_insufficient(self):
        rows = self.rows_with_v2_selected_counts(10, 2, 2)
        policy = lab._candidate_policy_dict(60, 60, 40)
        search = {
            "selected": {"policy": policy},
            "searchSampleWarning": None,
        }
        comparisons = {
            "v2EvaluationStatus": "EVALUATED",
            "splits": {
                split: lab.legacy_v2_comparison(
                    [row for row in rows if row["split"] == split], policy
                )
                for split in lab.SPLIT_ORDER
            },
        }
        diagnostics = {
            "scores": {
                name: lab.score_diagnostic(rows, name)
                for name in lab.SCORE_NAMES
            }
        }
        result = lab.migration_recommendation(
            rows,
            {"actualDayCounts": {"DEVELOPMENT": 6, "VALIDATION": 2, "HOLDOUT": 2}},
            diagnostics,
            comparisons,
            search,
        )
        sample = result["sample"]
        self.assertEqual(sample["sourceEvaluatedBySplit"], {
            "DEVELOPMENT": 60, "VALIDATION": 20, "HOLDOUT": 20,
        })
        self.assertEqual(sample["v2CandidateEvaluatedBySplit"], {
            "DEVELOPMENT": 10, "VALIDATION": 2, "HOLDOUT": 2,
        })
        self.assertEqual(result["migrationRecommendation"], "COLLECT_MORE_DATA")
        self.assertFalse(result["gates"]["sampleAdequate"])
        self.assertIn(
            "V2_DEVELOPMENT_EVALUATED_COUNT_BELOW_30", result["reasons"]
        )
        self.assertIn(
            "V2_VALIDATION_EVALUATED_COUNT_BELOW_10", result["reasons"]
        )
        self.assertIn(
            "V2_HOLDOUT_EVALUATED_COUNT_BELOW_10", result["reasons"]
        )

    def test_candidate_search_requires_thirty_development_evaluated(self):
        rows_29 = [
            self.calibration_row(
                index, split="DEVELOPMENT", setup=90, confidence=90,
                risk=10, opportunity_type="QUALITY_BREAKOUT",
            )
            for index in range(1, 30)
        ]
        search_29 = lab.search_candidate_policy(rows_29)
        self.assertIsNone(search_29["selected"])
        self.assertEqual(
            search_29["searchSampleWarning"],
            "NO_ELIGIBLE_POLICY_WITH_MINIMUM_DEVELOPMENT_SAMPLE",
        )
        rows_30 = rows_29 + [
            self.calibration_row(
                30, split="DEVELOPMENT", setup=90, confidence=90,
                risk=10, opportunity_type="QUALITY_BREAKOUT",
            )
        ]
        search_30 = lab.search_candidate_policy(rows_30)
        self.assertIsNotNone(search_30["selected"])
        self.assertGreaterEqual(search_30["selected"]["metrics"]["n"], 30)

    def test_no_candidate_policy_has_no_fallback_or_holdout_evaluation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.ten_day_rows()
            for row in rows:
                row["opportunityType"] = "UNCLASSIFIED"
                row["scores"].update({
                    "setupQuality": 10, "confidence": 90, "risk": 10,
                })
            run_dir = self.write_run(root, "run-a", rows)
            result = lab.run_calibration([run_dir], root / "out")
            reports = result["reports"]
            calibration = reports["calibration_report.json"]
            comparison = reports["legacy_vs_v2.json"]
            recommendation = reports["migration_recommendation.json"]
            self.assertIsNone(calibration["candidatePolicySearch"]["selected"])
            self.assertIsNone(calibration["candidatePolicy"])
            self.assertIsNone(comparison["candidatePolicy"])
            self.assertIsNone(recommendation["candidatePolicy"])
            self.assertEqual(
                comparison["v2EvaluationStatus"],
                "NOT_EVALUATED_NO_DEVELOPMENT_POLICY",
            )
            self.assertEqual(
                comparison["splits"]["HOLDOUT"]["v2Candidate"]["metrics"]["n"],
                0,
            )
            self.assertEqual(
                comparison["splits"]["HOLDOUT"]["v2Candidate"]["evaluationStatus"],
                "NOT_EVALUATED_NO_DEVELOPMENT_POLICY",
            )
            self.assertFalse(
                comparison["policySelection"]["holdoutEvaluationPerformed"]
            )
            self.assertNotIn("80/80/20", json.dumps(reports, sort_keys=True))
            self.assertEqual(
                recommendation["migrationRecommendation"], "COLLECT_MORE_DATA"
            )

    def test_validation_v2_sample_below_ten_collects_more_data(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.rows_with_v2_selected_counts(30, 9, 10)
            run_dir = self.write_run(root, "run-a", rows)
            result = lab.run_calibration([run_dir], root / "out")
            recommendation = result["reports"]["migration_recommendation.json"]
            self.assertEqual(
                recommendation["migrationRecommendation"], "COLLECT_MORE_DATA"
            )
            self.assertIn(
                "V2_VALIDATION_EVALUATED_COUNT_BELOW_10",
                recommendation["reasons"],
            )
            self.assertEqual(
                recommendation["sample"]["v2CandidateEvaluatedBySplit"]["VALIDATION"],
                9,
            )

    def test_holdout_v2_sample_below_ten_collects_more_data(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.rows_with_v2_selected_counts(30, 10, 9)
            run_dir = self.write_run(root, "run-a", rows)
            result = lab.run_calibration([run_dir], root / "out")
            recommendation = result["reports"]["migration_recommendation.json"]
            self.assertEqual(
                recommendation["migrationRecommendation"], "COLLECT_MORE_DATA"
            )
            self.assertIn(
                "V2_HOLDOUT_EVALUATED_COUNT_BELOW_10",
                recommendation["reasons"],
            )
            self.assertEqual(
                recommendation["sample"]["v2CandidateEvaluatedBySplit"]["HOLDOUT"],
                9,
            )

    def test_adequate_v2_sample_can_be_ready_for_controlled_trial(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = self.write_run(root, "run-a", self.ten_day_rows())
            result = lab.run_calibration([run_dir], root / "out")
            recommendation = result["reports"]["migration_recommendation.json"]
            self.assertEqual(
                recommendation["sample"]["v2CandidateEvaluatedBySplit"],
                {"DEVELOPMENT": 30, "VALIDATION": 10, "HOLDOUT": 10},
            )
            self.assertEqual(
                recommendation["migrationRecommendation"],
                "READY_FOR_CONTROLLED_TRIAL",
            )
            self.assertTrue(recommendation["gates"]["sampleAdequate"])


    def test_sample_population_counters_separate_source_legacy_and_v2(self):
        policy = lab._candidate_policy_dict(60, 60, 40)
        rows = [
            self.calibration_row(
                1, split="DEVELOPMENT", legacy_confirmed=True,
                setup=90, confidence=90, risk=10,
                opportunity_type="QUALITY_BREAKOUT",
            ),
            self.calibration_row(
                2, split="DEVELOPMENT", legacy_confirmed=True,
                setup=20, confidence=20, risk=90,
                opportunity_type="UNCLASSIFIED",
            ),
            self.calibration_row(
                3, split="DEVELOPMENT", legacy_confirmed=False,
                setup=20, confidence=20, risk=90,
                opportunity_type="UNCLASSIFIED",
            ),
            self.calibration_row(
                4, split="DEVELOPMENT", legacy_confirmed=False,
                setup=20, confidence=20, risk=90,
                opportunity_type="UNCLASSIFIED",
            ),
        ]
        populations = lab.calibration_sample_populations(rows, policy)
        self.assertEqual(
            populations["sourceEvaluatedBySplit"]["DEVELOPMENT"], 4
        )
        self.assertEqual(
            populations["legacySelectedEvaluatedBySplit"]["DEVELOPMENT"], 2
        )
        self.assertEqual(
            populations["v2CandidateEvaluatedBySplit"]["DEVELOPMENT"], 1
        )

    def test_comparison_gate_requires_minimum_v2_evaluated(self):
        policy = lab._candidate_policy_dict(60, 60, 40)
        rows = []
        for index in range(1, 11):
            selected = index <= 9
            rows.append(self.calibration_row(
                index,
                legacy_confirmed=True,
                setup=90 if selected else 20,
                confidence=90 if selected else 20,
                risk=10 if selected else 90,
                opportunity_type=(
                    "QUALITY_BREAKOUT" if selected else "UNCLASSIFIED"
                ),
            ))
        comparison = lab.legacy_v2_comparison(rows, policy)
        accepted, reasons = lab._comparison_gate(
            comparison,
            positive_decline=100.0,
            median_decline=100.0,
            minimum_v2_evaluated=10,
        )
        self.assertFalse(accepted)
        self.assertEqual(reasons, ["V2_EVALUATED_COUNT_BELOW_10"])



class CalibrationStage18ConfigTest(unittest.TestCase):
    def test_calibration_config_hash_is_deterministic_and_report_only(self):
        first = lab.build_calibration_config_hash("1h", lab.DEFAULT_SPLIT_RATIOS)
        second = lab.build_calibration_config_hash("1h", lab.DEFAULT_SPLIT_RATIOS)
        changed = lab.build_calibration_config_hash("4h", lab.DEFAULT_SPLIT_RATIOS)
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed)
        config = lab.build_calibration_config("1h", lab.DEFAULT_SPLIT_RATIOS)
        self.assertFalse(config["candidateSearch"]["usesTotalScore"])
        self.assertFalse(config["candidateSearch"]["holdoutUsedForSearch"])
        changed_correlation = lab.build_calibration_config_hash(
            "1h", lab.DEFAULT_SPLIT_RATIOS, 0.75
        )
        self.assertNotEqual(first, changed_correlation)
        self.assertEqual(config["productionDecisionImpact"], "NONE_REPORT_ONLY")

    def test_candidate_search_and_sample_gate_contract_are_hashed(self):
        base = lab.build_calibration_config_hash(
            "1h", lab.DEFAULT_SPLIT_RATIOS
        )
        with patch.object(
                lab,
                "CALIBRATION_CANDIDATE_OBJECTIVE_ORDER",
                tuple(reversed(lab.CALIBRATION_CANDIDATE_OBJECTIVE_ORDER)),
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )
        with patch.object(
                lab,
                "CALIBRATION_CANDIDATE_TIE_BREAK_ORDER",
                tuple(reversed(lab.CALIBRATION_CANDIDATE_TIE_BREAK_ORDER)),
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )
        changed_minimum = copy.deepcopy(
            lab.CALIBRATION_MIN_V2_SELECTED_BY_SPLIT
        )
        changed_minimum["VALIDATION"] = 11
        with patch.object(
                lab, "CALIBRATION_MIN_V2_SELECTED_BY_SPLIT", changed_minimum
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )
        with patch.object(
                lab,
                "CALIBRATION_NO_ELIGIBLE_DEVELOPMENT_POLICY_BEHAVIOR",
                "DIFFERENT_NO_POLICY_BEHAVIOR",
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )
        with patch.object(
                lab,
                "CALIBRATION_SAMPLE_GATE_POPULATION",
                "DIFFERENT_SAMPLE_POPULATION",
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )
        with patch.object(
                lab,
                "CALIBRATION_CANDIDATE_ELIGIBILITY_POPULATION",
                "DIFFERENT_CANDIDATE_POPULATION",
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )
        with patch.object(
                lab, "CALIBRATION_FALLBACK_POLICY_ALLOWED", True
                ):
            self.assertNotEqual(
                base,
                lab.build_calibration_config_hash(
                    "1h", lab.DEFAULT_SPLIT_RATIOS
                ),
            )

    def test_calibration_config_declares_no_fallback_and_v2_population(self):
        config = lab.build_calibration_config(
            "1h", lab.DEFAULT_SPLIT_RATIOS
        )
        search = config["candidateSearch"]
        self.assertEqual(
            search["objectiveOrder"],
            list(lab.CALIBRATION_CANDIDATE_OBJECTIVE_ORDER),
        )
        self.assertEqual(
            search["tieBreakOrder"],
            list(lab.CALIBRATION_CANDIDATE_TIE_BREAK_ORDER),
        )
        self.assertEqual(
            search["minimumV2SelectedEvaluatedBySplit"],
            {"DEVELOPMENT": 30, "VALIDATION": 10, "HOLDOUT": 10},
        )
        self.assertEqual(
            search["candidateEligibilityPopulation"],
            "V2_SELECTED_EVALUATED_LIFECYCLES",
        )
        self.assertEqual(
            search["noEligibleDevelopmentPolicyBehavior"],
            "NO_V2_VALIDATION_OR_HOLDOUT_EVALUATION",
        )
        self.assertFalse(search["fallbackPolicyAllowed"])
        self.assertEqual(
            config["migration"]["sampleGatePopulation"],
            "V2_SELECTED_EVALUATED_LIFECYCLES",
        )


if __name__ == "__main__":
    unittest.main()
