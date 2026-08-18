import copy
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import main
from market_structure_research.payload_store import ResearchPayloadStore
from pareto_selection import (
    DATA_UNAVAILABLE,
    MATCHED,
    NEITHER_WITHIN_4H,
    NOT_MATCHED,
    P0,
    P1,
    P2,
    PARETO_BALANCED_V1,
    PARETO_BASELINE_V1,
    PARETO_CONSERVATIVE_V1,
    PARETO_SELECTION_ENGINE_VERSION,
    PENDING,
    SAME_CANDLE_AMBIGUOUS,
    SL3_BEFORE_TP3,
    TP3_BEFORE_SL3,
    UNCERTAIN,
    ParetoSelectionError,
    build_pending_first_touch_results,
    build_pareto_summary,
    calculate_recovery_from_recent_low_atr,
    evaluate_first_touch_record,
    evaluate_first_touch_results,
    evaluate_pareto_patterns,
    load_pareto_artifacts,
    pareto_selection_config_hash,
    pareto_variant_eligibility,
    rebuild_pareto_lifecycles,
    validate_pareto_metadata,
    write_pareto_artifacts,
)


BASE = 1_800_000_000_000
INTERVAL = 15 * 60_000


def observation_window(signal_close, lows=(96.0, 94.0, 90.0)):
    first_open = signal_close + 1 - 3 * INTERVAL
    return [
        {
            "openTime": first_open + index * INTERVAL,
            "closeTime": first_open + (index + 1) * INTERVAL - 1,
            "low": low,
            "close": 100.0,
        }
        for index, low in enumerate(lows)
    ]


def item_at(signal_time, *, symbol="TESTUSDT", price=100.0, rvol=2.0,
            setup="BREAKOUT_HOLD", oi=0.0, normalized=1.2,
            price_change=2.0, spot="STRONG", atr=10.0):
    source = json.loads(
        (Path(__file__).parent / "fixtures/post_entry_stage2_scanner_candidate_prod_v2.json")
        .read_text(encoding="utf-8")
    )["cases"]["matchedComplete"]["output"]["results"][0]
    value = copy.deepcopy(source)
    signal_close = signal_time - 1
    value.update({
        "symbol": symbol,
        "signalTimeMs": signal_time,
        "signalTimeUtc": datetime.fromtimestamp(
            signal_time / 1000, timezone.utc
        ).isoformat(timespec="seconds"),
        "signalCandleOpenTime": signal_time - INTERVAL,
        "signalCandleCloseTime": signal_close,
        "signalPrice": price,
        "analysisPrice": price,
        "currentPrice": price,
        "lastPrice": price,
        "relativeVolume15m": rvol,
        "setupType": setup,
        "openInterestChange1hPct": oi,
        "normalizedMove1h": normalized,
        "priceChange1hPct": price_change,
        "spotConfirmation": spot,
        "atr14_1h": atr,
        "breakoutObservationWindow": observation_window(signal_close),
        "dataQuality": "COMPLETE",
    })
    value.update(main.create_outcome_contract(signal_close))
    return value


def timeline_row(signal_time, items):
    return {
        "effectiveTimeUtc": datetime.fromtimestamp(
            signal_time / 1000, timezone.utc
        ).isoformat(timespec="seconds"),
        "status": "COMPLETED",
        "matchedResults": copy.deepcopy(items),
        "uncertainSymbols": [],
        "modelMetadataRef": main.build_model_metadata_ref(),
    }


def candles(signal_time, *, tp_index=None, sl_index=None, both_index=None,
            count=16, gap_index=None):
    rows = []
    for index in range(count):
        if index == gap_index:
            continue
        high, low = 101.0, 99.0
        if index == tp_index:
            high = 103.0
        if index == sl_index:
            low = 97.0
        if index == both_index:
            high, low = 103.0, 97.0
        open_time = signal_time + index * INTERVAL
        rows.append([
            open_time, "100", str(high), str(low), "100", "1",
            open_time + INTERVAL - 1, "100",
        ])
    return rows


class RecoveryTest(unittest.TestCase):
    def test_exact_three_closed_candles_and_boundary_math(self):
        value = item_at(BASE, price=100.0, atr=10.0)
        result = calculate_recovery_from_recent_low_atr(value)
        self.assertEqual(result["status"], "AVAILABLE")
        self.assertEqual(result["candleCount"], 3)
        self.assertEqual(result["recentLow45m"], 90.0)
        self.assertEqual(result["recoveryFromRecentLowAtr"], 1.0)

    def test_more_than_three_uses_last_three(self):
        value = item_at(BASE)
        extra_close = value["breakoutObservationWindow"][0]["openTime"] - 1
        value["breakoutObservationWindow"].insert(0, {
            "openTime": extra_close + 1 - INTERVAL,
            "closeTime": extra_close,
            "low": 1.0,
            "close": 100.0,
        })
        self.assertEqual(
            calculate_recovery_from_recent_low_atr(value)["recentLow45m"], 90.0
        )

    def test_gap_future_mismatch_and_invalid_atr_are_uncertain(self):
        cases = []
        gap = item_at(BASE)
        gap["breakoutObservationWindow"][1]["openTime"] += 1
        cases.append(gap)
        mismatch = item_at(BASE)
        mismatch["signalCandleCloseTime"] -= INTERVAL
        cases.append(mismatch)
        future = item_at(BASE)
        future["breakoutObservationWindow"][-1]["closeTime"] += INTERVAL
        cases.append(future)
        zero = item_at(BASE, atr=0)
        cases.append(zero)
        invalid = item_at(BASE)
        invalid["atr14_1h"] = float("nan")
        cases.append(invalid)
        for value in cases:
            with self.subTest(reason=value):
                self.assertEqual(
                    calculate_recovery_from_recent_low_atr(value)["status"],
                    UNCERTAIN,
                )


class PatternTest(unittest.TestCase):
    def test_all_thresholds_are_inclusive(self):
        value = item_at(
            BASE, rvol=3.0, setup="MOMENTUM_BELOW_RESISTANCE",
            oi=-2.0, normalized=1.2, price_change=5.5,
            spot="WEAK", atr=10.0,
        )
        patterns = evaluate_pareto_patterns(value)["patterns"]
        self.assertEqual({key: row["status"] for key, row in patterns.items()}, {
            P0: MATCHED, P1: MATCHED, P2: NOT_MATCHED,
        })
        # P2 is exactly inclusive when recovery is 1.5.
        value["breakoutObservationWindow"][-3]["low"] = 85.0
        self.assertEqual(evaluate_pareto_patterns(value)["patterns"][P2]["status"], MATCHED)

    def test_absolute_positive_and_negative_oi_match(self):
        for oi in (-2.0, 2.0):
            value = item_at(BASE, oi=oi, normalized=1.2, spot="ABSENT")
            self.assertEqual(evaluate_pareto_patterns(value)["patterns"][P1]["status"], MATCHED)

    def test_spot_sets_and_fail_open_statuses(self):
        for spot in ("NO_SPOT_PAIR", "WEAK", "ABSENT"):
            self.assertEqual(
                evaluate_pareto_patterns(item_at(BASE, oi=2, spot=spot))["patterns"][P1]["status"],
                MATCHED,
            )
        for spot in ("UNAVAILABLE", "TIME_MISMATCH"):
            evaluation = evaluate_pareto_patterns(item_at(
                BASE, rvol=1, oi=3, normalized=3, price_change=8, spot=spot
            ))
            self.assertEqual(evaluation["patterns"][P1]["status"], UNCERTAIN)
            self.assertEqual(evaluation["patterns"][P2]["status"], UNCERTAIN)
            eligibility = pareto_variant_eligibility(evaluation)
            self.assertTrue(eligibility[PARETO_CONSERVATIVE_V1])
            self.assertTrue(eligibility[PARETO_BALANCED_V1])

    def test_or_overlap_rejects_only_matched(self):
        value = item_at(
            BASE, rvol=3, setup="MOMENTUM_BELOW_RESISTANCE",
            oi=2, normalized=2, spot="WEAK",
        )
        eligibility = pareto_variant_eligibility(evaluate_pareto_patterns(value))
        self.assertTrue(eligibility[PARETO_BASELINE_V1])
        self.assertFalse(eligibility[PARETO_CONSERVATIVE_V1])
        self.assertFalse(eligibility[PARETO_BALANCED_V1])

    def test_known_false_dominates_unrelated_missing_input(self):
        value = item_at(BASE, rvol=2.0, setup="BREAKOUT_HOLD")
        value["atr14_1h"] = None
        self.assertEqual(
            evaluate_pareto_patterns(value)["patterns"][P0]["status"],
            NOT_MATCHED,
        )

    def test_production_config_hash_is_unchanged(self):
        before = main.build_config_hash()
        evaluate_pareto_patterns(item_at(BASE))
        self.assertEqual(main.build_config_hash(), before)


class LifecycleTest(unittest.TestCase):
    def test_baseline_parity_and_delayed_independent_entries(self):
        first = item_at(
            BASE, price=100, rvol=3,
            setup="MOMENTUM_BELOW_RESISTANCE",
        )
        second = item_at(BASE + INTERVAL, price=105, rvol=2.5)
        timeline = [
            timeline_row(BASE, [first]),
            timeline_row(BASE + INTERVAL, [second]),
        ]
        result = rebuild_pareto_lifecycles(
            timeline, main.apply_lifecycle_step, continuity_grace_steps=1
        )
        baseline = result["histories"][PARETO_BASELINE_V1]["signals"]
        conservative = result["histories"][PARETO_CONSERVATIVE_V1]["signals"]
        balanced = result["histories"][PARETO_BALANCED_V1]["signals"]
        self.assertEqual(len(baseline), 1)
        self.assertEqual(baseline[0]["signalPrice"], 100)
        for records in (conservative, balanced):
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["signalTimeMs"], BASE + INTERVAL)
            self.assertEqual(records[0]["signalPrice"], 105)
            self.assertEqual(records[0]["entryDelayFromBaselineMinutes"], 15)
            self.assertEqual(records[0]["baselineLineageStatus"], "DELAYED")
            self.assertEqual(
                records[0]["parentBaselineLifecycleId"], baseline[0]["signalId"]
            )

    def test_never_cleared_candidate_has_no_shadow_entry(self):
        values = [
            item_at(BASE + index * INTERVAL, rvol=3,
                    setup="MOMENTUM_BELOW_RESISTANCE")
            for index in range(3)
        ]
        timeline = [
            timeline_row(BASE + index * INTERVAL, [value])
            for index, value in enumerate(values)
        ]
        result = rebuild_pareto_lifecycles(
            timeline, main.apply_lifecycle_step, continuity_grace_steps=1
        )
        self.assertEqual(
            len(result["histories"][PARETO_BASELINE_V1]["signals"]), 1
        )
        self.assertEqual(
            result["histories"][PARETO_CONSERVATIVE_V1]["signals"], []
        )


class FirstTouchTest(unittest.TestCase):
    def row(self):
        result = rebuild_pareto_lifecycles(
            [timeline_row(BASE, [item_at(BASE)])],
            main.apply_lifecycle_step, continuity_grace_steps=1,
        )
        return build_pending_first_touch_results(result)[0]

    def test_tp_sl_same_candle_and_neither(self):
        cases = (
            (candles(BASE, tp_index=1), TP3_BEFORE_SL3),
            (candles(BASE, sl_index=1), SL3_BEFORE_TP3),
            (candles(BASE, both_index=1), SAME_CANDLE_AMBIGUOUS),
            (candles(BASE), NEITHER_WITHIN_4H),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                evaluated = evaluate_first_touch_record(
                    self.row(), source, BASE + 240 * 60_000
                )
                self.assertEqual(evaluated["status"], expected)

    def test_gap_is_unavailable_and_incomplete_window_pending(self):
        gap = evaluate_first_touch_record(
            self.row(), candles(BASE, gap_index=4), BASE + 240 * 60_000
        )
        self.assertEqual(gap["status"], DATA_UNAVAILABLE)
        pending = evaluate_first_touch_record(
            self.row(), candles(BASE, count=8), BASE + 120 * 60_000
        )
        self.assertEqual(pending["status"], PENDING)

    def test_touch_before_later_gap_remains_definitive(self):
        evaluated = evaluate_first_touch_record(
            self.row(), candles(BASE, tp_index=0, gap_index=4),
            BASE + 240 * 60_000,
        )
        self.assertEqual(evaluated["status"], TP3_BEFORE_SL3)
        self.assertEqual(evaluated["pathDataQualityStatus"], "INCOMPLETE")
        self.assertEqual(
            evaluated["pathDataQualityReason"], "MISSING_OR_GAPPED_CANDLE"
        )
        self.assertIsNone(evaluated["mfe4hPct"])
        self.assertIsNone(evaluated["mae4hPct"])

    def test_touch_before_later_malformed_candle_remains_definitive(self):
        source = candles(BASE, tp_index=0)
        source[5][2] = "malformed-high"
        evaluated = evaluate_first_touch_record(
            self.row(), source, BASE + 240 * 60_000
        )
        self.assertEqual(evaluated["status"], TP3_BEFORE_SL3)
        self.assertEqual(evaluated["pathDataQualityStatus"], "INCOMPLETE")
        self.assertEqual(evaluated["pathDataQualityReason"], "INVALID_CANDLE")
        self.assertIsNone(evaluated["mfe4hPct"])
        self.assertIsNone(evaluated["mae4hPct"])

        malformed_before_touch = candles(BASE, tp_index=2)
        malformed_before_touch[1][2] = "malformed-high"
        rejected = evaluate_first_touch_record(
            self.row(), malformed_before_touch, BASE + 240 * 60_000
        )
        self.assertEqual(rejected["status"], DATA_UNAVAILABLE)

    def test_exact_lifecycle_entry_is_passed_to_provider(self):
        row = self.row()
        calls = []

        def provider(symbol, start, end, server):
            calls.append((symbol, start, end, server))
            return candles(start, tp_index=0)

        output = evaluate_first_touch_results(
            [row], BASE + 240 * 60_000, provider
        )
        self.assertEqual(calls[0][1], row["signalTimeMs"])
        self.assertEqual(output[0]["signalPrice"], row["signalPrice"])

    def test_quota_emergency_is_not_downgraded_to_data_unavailable(self):
        class QuotaEmergencyError(RuntimeError):
            pass

        def provider(*_args):
            raise QuotaEmergencyError("stop")

        with self.assertRaises(QuotaEmergencyError):
            evaluate_first_touch_results(
                [self.row()], BASE + 240 * 60_000, provider
            )


class ArtifactTest(unittest.TestCase):
    def bundle(self):
        return rebuild_pareto_lifecycles(
            [timeline_row(BASE, [item_at(BASE)])],
            main.apply_lifecycle_step, continuity_grace_steps=1,
        )

    def test_deterministic_write_and_strict_load(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self.bundle()
            rows = build_pending_first_touch_results(result)
            write_pareto_artifacts(root, result, rows)
            first = {
                path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (root / "pareto_selection").rglob("*") if path.is_file()
            }
            write_pareto_artifacts(root, result, rows)
            second = {
                path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (root / "pareto_selection").rglob("*") if path.is_file()
            }
            self.assertEqual(first, second)
            loaded = load_pareto_artifacts(root)
            self.assertEqual(set(loaded["histories"]), {
                PARETO_BASELINE_V1, PARETO_CONSERVATIVE_V1,
                PARETO_BALANCED_V1,
            })
            (root / "pareto_selection" / "extra.json").write_text("{}")
            with self.assertRaises(ParetoSelectionError):
                load_pareto_artifacts(root)

    def test_metadata_absence_is_legacy_and_hash_mismatch_fails(self):
        self.assertFalse(validate_pareto_metadata({}))
        with self.assertRaises(ParetoSelectionError):
            validate_pareto_metadata({
                "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
                "paretoSelectionConfigHash": "wrong",
            })
        self.assertTrue(validate_pareto_metadata({
            "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
            "paretoSelectionConfigHash": pareto_selection_config_hash(),
        }))

    def test_loader_rejects_semantic_tamper_even_with_refreshed_file_hash(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self.bundle()
            write_pareto_artifacts(
                root, result, build_pending_first_touch_results(result)
            )
            artifact_root = root / "pareto_selection"
            relative = Path(PARETO_BASELINE_V1) / "lifecycle_history.json"
            history_path = artifact_root / relative
            history = json.loads(history_path.read_text(encoding="utf-8"))
            history["signals"][0]["signalPrice"] = 999999
            history_path.write_text(
                json.dumps(history, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            manifest_path = artifact_root / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["artifactHashes"][relative.as_posix()] = hashlib.sha256(
                history_path.read_bytes()
            ).hexdigest()
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(ParetoSelectionError):
                load_pareto_artifacts(root)


class SummaryTest(unittest.TestCase):
    @staticmethod
    def _evaluation(p0_status):
        return {"patterns": {
            P0: {"status": p0_status},
            P1: {"status": NOT_MATCHED},
            P2: {"status": NOT_MATCHED},
        }}

    def test_counterfactual_and_mfe5_sacrifice_rates_are_explicit(self):
        baseline = [
            {"signalId": "b1", "paretoEntryEvaluation": self._evaluation(MATCHED)},
            {"signalId": "b2", "paretoEntryEvaluation": self._evaluation(MATCHED)},
            {"signalId": "b3", "paretoEntryEvaluation": self._evaluation(NOT_MATCHED)},
        ]
        retained = [{
            "signalId": "c3", "parentBaselineLifecycleId": "b3",
            "baselineLineageStatus": "DELAYED", "entryDelayFromBaselineMinutes": 15,
        }]
        result = {"histories": {
            PARETO_BASELINE_V1: {"signals": baseline},
            PARETO_CONSERVATIVE_V1: {"signals": retained},
            PARETO_BALANCED_V1: {"signals": copy.deepcopy(retained)},
        }}

        def outcome(variant, lifecycle, status, mfe):
            return {
                "variantId": variant, "lifecycleId": lifecycle,
                "status": status, "mfe4hPct": mfe,
                "symbol": "TESTUSDT", "signalTimeMs": BASE,
            }

        rows = [
            outcome(PARETO_BASELINE_V1, "b1", SL3_BEFORE_TP3, 1.0),
            outcome(PARETO_BASELINE_V1, "b2", TP3_BEFORE_SL3, 6.0),
            outcome(PARETO_BASELINE_V1, "b3", TP3_BEFORE_SL3, 7.0),
            outcome(PARETO_CONSERVATIVE_V1, "c3", SL3_BEFORE_TP3, 1.0),
            outcome(PARETO_BALANCED_V1, "c3", SL3_BEFORE_TP3, 1.0),
        ]
        summary = build_pareto_summary(result, rows)
        conservative = summary["variants"][PARETO_CONSERVATIVE_V1]
        self.assertEqual(conservative["tp3FirstRatePct"], 0.0)
        self.assertEqual(conservative["postSelectionTp3FirstRatePct"], 100.0)
        self.assertEqual(conservative["mfe5WinnerSacrificeRatePct"], 50.0)
        self.assertEqual(summary["patterns"][P0]["mfe5WinnerSacrificeRatePct"], 50.0)


class EvaluationOnlyIntegrationTest(unittest.TestCase):
    def test_scan_only_keeps_all_first_touch_results_pending(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            point = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
            signal_time = int(point.timestamp() * 1000)
            snapshot = {
                "analysisContext": {},
                "summary": {"matchedSymbols": 1, "volumeCandidateSymbols": 1},
                "rejectionSummary": {},
                "results": [item_at(signal_time)],
                "uncertainSymbols": set(),
                "failedSymbols": 0,
            }
            context = main.build_batch_analysis_context(
                point.isoformat(), point.isoformat(), "15m", "UTC",
                signal_time + 6 * 60 * 60_000,
            )
            original_pareto_rebuild = main.rebuild_pareto_lifecycles

            def slow_pareto_rebuild(*args, **kwargs):
                time.sleep(0.025)
                return original_pareto_rebuild(*args, **kwargs)

            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=snapshot), \
                 patch("main.rebuild_pareto_lifecycles", side_effect=slow_pareto_rebuild), \
                 patch("main.get_evaluation_candles") as candle_provider:
                self.assertEqual(main.run_batch_historical(
                    context, enable_tp_sl=False,
                    benchmark_scope=main.BENCHMARK_SCAN_ONLY,
                    enable_post_entry_collection=False,
                ), 0)

            candle_provider.assert_not_called()
            run_dir = next(path for path in root.iterdir() if path.is_dir())
            timeline = main.read_timeline(run_dir / "timeline.jsonl")
            self.assertIn("paretoSelectionRebuildDurationSeconds", timeline[0])
            self.assertLess(
                timeline[0]["candidateVariantRebuildDurationSeconds"],
                timeline[0]["paretoSelectionRebuildDurationSeconds"],
            )
            loaded = load_pareto_artifacts(run_dir)
            self.assertTrue(loaded["firstTouchResults"])
            self.assertTrue(all(
                row["status"] == PENDING
                for row in loaded["firstTouchResults"]
            ))

    def test_full_run_writes_evaluated_shadow_without_changing_production_lifecycle(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            point = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
            signal_time = int(point.timestamp() * 1000)
            source_item = item_at(signal_time, price=100.0)
            snapshot = {
                "analysisContext": {},
                "summary": {"matchedSymbols": 1, "volumeCandidateSymbols": 1},
                "rejectionSummary": {},
                "results": [copy.deepcopy(source_item)],
                "uncertainSymbols": set(),
                "failedSymbols": 0,
            }
            context = main.build_batch_analysis_context(
                point.isoformat(), point.isoformat(), "15m", "UTC",
                signal_time + 6 * 60 * 60_000,
            )

            def market_candles(symbol, start_time_ms, end_time_ms):
                count = max(0, (int(end_time_ms) - int(start_time_ms)) // INTERVAL)
                return candles(start_time_ms, tp_index=0, count=count)

            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=snapshot), \
                 patch("main.get_outcome_klines_paginated", side_effect=market_candles), \
                 patch("main.run_micro_reversal_research_pass", return_value={}):
                self.assertEqual(main.run_batch_historical(
                    context, enable_tp_sl=False,
                    benchmark_scope=main.BENCHMARK_FULL_RUN,
                    enable_post_entry_collection=False,
                ), 0)

            run_dir = next(path for path in root.iterdir() if path.is_dir())
            loaded = load_pareto_artifacts(run_dir)
            self.assertTrue(loaded["firstTouchResults"])
            self.assertTrue(all(
                row["status"] == TP3_BEFORE_SL3
                for row in loaded["firstTouchResults"]
            ))
            production = json.loads(
                (run_dir / "lifecycle_history.json").read_text(encoding="utf-8")
            )["signals"]
            self.assertEqual(len(production), 1)
            self.assertEqual(production[0]["signalPrice"], source_item["signalPrice"])
            self.assertNotIn("paretoEntryEvaluation", production[0])

    def test_scan_only_source_evaluates_in_output_without_source_mutation(self):
        from test_candidate_variants import CandidateVariantEvaluationOnlyIntegrationTest

        helper = CandidateVariantEvaluationOnlyIntegrationTest
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, _, _ = helper._build_scan_only_source(root)
            metadata_path = source / "run_metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata.update({
                "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
                "paretoSelectionConfigHash": pareto_selection_config_hash(),
            })
            main.write_json_file(metadata_path, metadata)
            payload_store = ResearchPayloadStore(source, create=False)
            source_timeline = main.read_timeline(
                source / "timeline.jsonl", payload_store=payload_store
            )
            pareto_result = rebuild_pareto_lifecycles(
                source_timeline, main.apply_lifecycle_step,
                continuity_grace_steps=main.BATCH_CONTINUITY_GRACE_STEPS,
            )
            source_rows = build_pending_first_touch_results(pareto_result)
            write_pareto_artifacts(
                source, pareto_result, source_rows,
                payload_store=payload_store,
            )
            before = {
                path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in source.rglob("*") if path.is_file()
            }

            def market_candles(symbol, start_time_ms, end_time_ms):
                return candles(start_time_ms, tp_index=0)

            output_root = root / "runs"
            server_time = int(datetime(
                2026, 8, 5, 22, 0, tzinfo=timezone.utc
            ).timestamp() * 1000)
            with patch.object(main, "BACKTEST_RUNS_PATH", output_root), \
                 patch("main.get_outcome_klines_paginated", side_effect=market_candles):
                self.assertEqual(main.run_evaluation_only_benchmark(
                    source, server_time, parallel_profile="P0"
                ), 0)

            after = {
                path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in source.rglob("*") if path.is_file()
            }
            self.assertEqual(before, after)
            output = next((output_root / "evaluation_benchmarks").iterdir())
            loaded = load_pareto_artifacts(output)
            self.assertTrue(loaded["firstTouchResults"])
            self.assertTrue(all(
                row["status"] == TP3_BEFORE_SL3
                for row in loaded["firstTouchResults"]
            ))
            output_metadata = json.loads(
                (output / "run_metadata.json").read_text(encoding="utf-8")
            )
            self.assertTrue(output_metadata["paretoSelectionEvaluationIncluded"])
            self.assertTrue(output_metadata["sourceArtifactsImmutable"])


class ResumeIntegrationTest(unittest.TestCase):
    @staticmethod
    def _resume_fixture(root, *, pareto_fields=None):
        point = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
        signal_time = int(point.timestamp() * 1000)
        context = main.build_batch_analysis_context(
            point.isoformat(), point.isoformat(), "15m", "UTC",
            signal_time + 6 * 60 * 60_000,
        )
        run_dir = Path(root) / "legacy_resume"
        run_dir.mkdir(parents=True)
        timeline = [timeline_row(signal_time, [item_at(signal_time)])]
        worker = main.build_historical_worker_config()
        metadata = main.batch_metadata(
            context, run_dir, point, "INTERRUPTED", timeline, worker,
            pareto_selection_enabled=False,
        )
        metadata.update(pareto_fields or {})
        payload_store = ResearchPayloadStore(
            run_dir, create=True, defer_manifest_materialization=True
        )
        payload_store.checkpoint_manifest(materialize=False)
        journal = main.TimelineJournal(run_dir, create=True)
        for source_timeline_row in timeline:
            journal.append({
                key: copy.deepcopy(value)
                for key, value in source_timeline_row.items()
                if key not in {
                    "views", "lifecycleResults", "longLifecycleResults",
                    "candidateObservations", "lifecycleEvents",
                    "retryAttemptHistory",
                }
            }, payload_store=payload_store)
        payload_store.checkpoint_manifest(materialize=False)
        main.write_json_file(run_dir / "run_metadata.json", metadata)
        main.write_json_file(run_dir / "progress.json", {
            "elapsedSeconds": 0,
            "processedPointCount": 1,
            "requestCounts": {},
        })
        main.write_timeline_checkpoint(
            run_dir, timeline, payload_store=payload_store
        )
        payload_store.materialize_manifest(observed_point_count=len(timeline))
        return context, run_dir

    def test_pre_stage21_resume_does_not_backfill_pareto(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            root.mkdir()
            context, run_dir = self._resume_fixture(root)
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()):
                self.assertEqual(main.run_batch_historical(
                    context, resume_directory=run_dir, enable_tp_sl=False,
                    benchmark_scope=main.BENCHMARK_SCAN_ONLY,
                    enable_post_entry_collection=False,
                ), 0)
            self.assertFalse((run_dir / "pareto_selection").exists())
            metadata = json.loads(
                (run_dir / "run_metadata.json").read_text(encoding="utf-8")
            )
            self.assertNotIn("paretoSelectionEngineVersion", metadata)

    def test_resume_rejects_pareto_config_mismatch_before_catalog(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            root.mkdir()
            context, run_dir = self._resume_fixture(root, pareto_fields={
                "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
                "paretoSelectionConfigHash": "wrong",
            })
            with patch.object(main, "BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols") as catalog:
                with self.assertRaises(ParetoSelectionError):
                    main.run_batch_historical(
                        context, resume_directory=run_dir, enable_tp_sl=False,
                        benchmark_scope=main.BENCHMARK_SCAN_ONLY,
                        enable_post_entry_collection=False,
                    )
            catalog.assert_not_called()


if __name__ == "__main__":
    unittest.main()
