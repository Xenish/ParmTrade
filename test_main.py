import copy
import json
import os
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import requests
import tp_sl

import main as scanner_module
from market_structure_research.lifecycle_storage import materialize_lifecycle_tree

from main import (HISTORICAL_MODE, LIVE_MODE, SPOT_SYMBOL_ALIASES, build_analysis_context,
                  BATCH_CONTINUITY_GRACE_STEPS, apply_lifecycle_step, build_backtest_summary,
                  build_batch_analysis_context, evaluate_outcome_fields, run_batch_historical, run_historical_snapshot,
                  analyze_symbol, build_historical_ticker, calculate_breakout, calculate_ema, get_historical_funding_rate,
                  get_historical_symbols, get_open_interest_history, get_futures_klines, get_spot_klines,
                  build_initial_snapshot, create_outcome_contract, directional_return_pct, migrate_legacy_history_record,
                  directional_excursion_pct, outcome_summary, update_pending_outcomes, sync_outcomes_to_results, main as scanner_main,
                  build_historical_signals, create_historical_run_directory, evaluate_historical_outcomes,
                  historical_outcome_summary, write_historical_run_artifacts, positioning_details, score_parts, spot_confirmation,
                  scan_filters,
                  update_signal_lifecycle)

_ORIGINAL_RUN_PRE_ENTRY_MARKET_CONTEXT = (
    scanner_module.run_pre_entry_market_context_artifacts
)
_MARKET_CONTEXT_TEST_PATCHER = None


def _test_market_context_noop(*args, **kwargs):
    return {
        "status": "COMPLETE",
        "analysisVersion": "2.5-test-noop",
        "canonicalMarketContextSchemaVersion": "1.0",
        "candidateCount": 0,
        "preEntryContextBoundLifecycleCount": 0,
        "canonicalLifecyclePromoted": False,
        "marketContextRequestCount": 0,
        "cacheHitCount": 0,
        "cacheMissCount": 0,
        "universeRegistry": {},
    }


def setUpModule():
    global _MARKET_CONTEXT_TEST_PATCHER
    _MARKET_CONTEXT_TEST_PATCHER = patch(
        "main.run_pre_entry_market_context_artifacts",
        side_effect=_test_market_context_noop,
    )
    _MARKET_CONTEXT_TEST_PATCHER.start()


def tearDownModule():
    global _MARKET_CONTEXT_TEST_PATCHER
    if _MARKET_CONTEXT_TEST_PATCHER is not None:
        _MARKET_CONTEXT_TEST_PATCHER.stop()
        _MARKET_CONTEXT_TEST_PATCHER = None



def candle(open_time, high, close):
    return [open_time, "1", str(high), "0", str(close), "0", str(open_time + 1), "1", "0", "0", "0"]


def lifecycle_item(status="WATCH", score=60, setup="MOMENTUM_BELOW_RESISTANCE",
                   analysis_price=100, current_price=102, data_quality="COMPLETE",
                   signal_candle_open_time=1_000, signal_candle_close_time=1_999):
    item = {
        "symbol": "TESTUSDT", "signalCandleOpenTime": signal_candle_open_time,
        "signalCandleCloseTime": signal_candle_close_time,
        "signalStatus": status, "score": score, "setupType": setup,
        "positioningScenario": "MIXED_POSITIONING", "analysisPrice": analysis_price,
        "signalPrice": analysis_price, "currentPrice": current_price,
        "dataQuality": data_quality,
    }
    item.update(create_outcome_contract(item["signalCandleCloseTime"]))
    return item


def outcome_candle(open_time, high, low, close):
    return [open_time, str(close), str(high), str(low), str(close), "0",
            str(open_time + 900_000 - 1), "1", "0", "0", "0"]


def tracked_outcome_record(symbol="TESTUSDT", signal_time_ms=2_000, signal_price=100, direction="LONG"):
    contract = create_outcome_contract(signal_time_ms - 1)
    contract["signalDirection"] = direction
    return {
        "signalId": f"{symbol}-{signal_time_ms}", "symbol": symbol,
        "signalPrice": signal_price, "outcomeTrackingStatus": "PENDING",
        **contract,
    }

def noop_tp_sl_evaluator(record_sets, server_time_ms):
    return {name: set() for name in record_sets}



class ScannerCalculationsTest(unittest.TestCase):
    def test_role_policy_untouched_validation_is_prereg_hard_locked(self):
        self.assertTrue(
            scanner_module.role_policy_untouched_validation_locked(
                "UNTOUCHED_VALIDATION"
            )
        )
        self.assertFalse(
            scanner_module.role_policy_untouched_validation_locked("VALIDATION")
        )
        report = scanner_module.role_policy_prereg_locked_report(
            "UNTOUCHED_VALIDATION"
        )
        self.assertEqual(report["validationStatus"], "BLOCKED_PREREG_NOT_READY")
        self.assertFalse(report["episodeInspectionPerformed"])
        self.assertFalse(report["counterfactualOutcomeEvaluationPerformed"])
        self.assertEqual(report["clusteredBootstrapStatus"], "BLOCKED_NOT_RUN")
        self.assertEqual(report["hypotheses"], {})

    def test_ema_starts_with_simple_average(self):
        self.assertEqual(calculate_ema([1, 2, 3, 4, 5], 3), [2.0, 3.0, 4.0])

    def test_recent_breakout_can_hold_below_breakout_candle_high(self):
        candles = [candle(index, 100, 99) for index in range(28)]
        candles.append(candle(28, 102, 101))
        candles.append(candle(29, 101.8, 101.5))
        level, holding, bars_since, freshness, score = calculate_breakout(candles)
        self.assertEqual(level, 100.0)
        self.assertTrue(holding)
        self.assertEqual(bars_since, 1)
        self.assertEqual(freshness, "RECENT_BREAKOUT")
        self.assertEqual(score, 12)

    def test_breakout_fails_when_price_closes_below_broken_level(self):
        candles = [candle(index, 100, 99) for index in range(28)]
        candles.append(candle(28, 102, 101))
        candles.append(candle(29, 101, 99.5))
        _, holding, bars_since, freshness, score = calculate_breakout(candles)
        self.assertFalse(holding)
        self.assertIsNone(bars_since)
        self.assertEqual(freshness, "FAILED_BREAKOUT")
        self.assertEqual(score, 0)

    def test_old_breakout_is_not_reactivated_after_failure(self):
        candles = [candle(index, 100, 99) for index in range(26)]
        candles.append(candle(26, 102, 101))
        candles.append(candle(27, 100, 99.5))
        candles.append(candle(28, 101, 100.5))
        candles.append(candle(29, 101.5, 101))
        _, holding, _, freshness, _ = calculate_breakout(candles)
        self.assertFalse(holding)
        self.assertEqual(freshness, "NO_BREAKOUT")

    def test_short_squeeze_requires_negative_funding_and_taker_buying(self):
        scenario, score, risk, _, warning = positioning_details(6, -0.02, 53, True, 0.8)
        self.assertEqual((scenario, score, risk, warning), ("SHORT_SQUEEZE_SETUP", 20, 0, None))

    def test_short_pressure_absorbed_requires_negative_taker_delta(self):
        scenario, score, _, _, _ = positioning_details(6, -0.02, 51, True, 0.8)
        self.assertNotEqual(scenario, "SHORT_PRESSURE_ABSORBED")
        scenario, score, _, _, _ = positioning_details(6, -0.02, 48, True, 0.8)
        self.assertEqual((scenario, score), ("SHORT_PRESSURE_ABSORBED", 17))

    def test_missing_funding_cannot_become_fresh_long_momentum(self):
        scenario, score, risk, _, warning = positioning_details(6, None, 53, True, 0.8)
        self.assertEqual((scenario, score, risk), ("MOMENTUM_FUNDING_UNAVAILABLE", 10, 0))

    def test_spot_rvol_uses_the_same_target_candle_as_futures_rvol(self):
        candles = [candle(index * 900_000, 1, 1) for index in range(30)]
        for item in candles:
            item[7] = "100"
        candles[28][7] = "300"
        with patch("main.get_spot_klines", return_value=candles):
            rvol, status, score = spot_confirmation("TESTUSDT", {"TESTUSDT"}, 0, candles[28][0])
        self.assertEqual((rvol, status, score), (3.0, "STRONG", 5))

    def test_oi_request_uses_the_provided_cutoff_time(self):
        with patch("main.get_json", return_value=[]) as get_json:
            get_open_interest_history("TESTUSDT", 1_234_567)
        self.assertEqual(get_json.call_args.args[1], "/futures/data/openInterestHist")
        self.assertEqual(get_json.call_args.args[2]["endTime"], 1_234_567)

    def test_score_components_weight_spot_as_confirmation(self):
        liquidity, momentum, futures_rvol = score_parts(100_000_000, 1.5, 5.0)
        self.assertEqual(liquidity + momentum + futures_rvol + 15 + 5 + 5 + 20, 95)

    def test_explicit_spot_aliases_do_not_infer_symbol_names(self):
        self.assertEqual(SPOT_SYMBOL_ALIASES["1000PEPEUSDT"], "PEPEUSDT")
        self.assertNotIn("1000FLOKIUSDT", SPOT_SYMBOL_ALIASES)


class SignalLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        directory = Path(self.temporary_directory.name)
        self.paths = patch.multiple("main", STATE_PATH=directory / "state.json",
                                    HISTORY_PATH=directory / "history.json")
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temporary_directory.cleanup()

    def test_original_signal_price_and_returns_are_preserved(self):
        first = lifecycle_item()
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        second = lifecycle_item(analysis_price=110, current_price=111)
        update_signal_lifecycle([second], "2026-08-05T08:15:00+00:00")
        self.assertEqual(second["signalPrice"], 100)
        self.assertEqual(second["analysisPrice"], 110)
        self.assertAlmostEqual(second["currentReturnPct"], 11)
        self.assertAlmostEqual(second["bestObservedReturnPct"], 11)
        self.assertEqual(second["firstObservedPrice"], 102)
        self.assertAlmostEqual(second["entryGapPct"], 2)
        self.assertIn("worstObservedReturnPct", second)

    def test_legacy_eligibility_state_is_closed_and_new_lifecycle_restarts(self):
        legacy = lifecycle_item(analysis_price=100, current_price=100)
        update_signal_lifecycle([legacy], "2026-08-05T12:00:00+00:00")
        state = json.loads(scanner_module.STATE_PATH.read_text(encoding="utf-8"))
        history = json.loads(scanner_module.HISTORY_PATH.read_text(encoding="utf-8"))
        state["TESTUSDT"]["eligibilityVersion"] = (
            scanner_module.LEGACY_CANDIDATE_ELIGIBILITY_VERSION
        )
        history["signals"][0]["eligibilityVersion"] = (
            scanner_module.LEGACY_CANDIDATE_ELIGIBILITY_VERSION
        )
        scanner_module.write_json_file(scanner_module.STATE_PATH, state)
        scanner_module.write_json_file(scanner_module.HISTORY_PATH, history)

        current = lifecycle_item(analysis_price=110, current_price=110)
        counts = update_signal_lifecycle(
            [current], "2026-08-05T12:15:00+00:00"
        )
        stored_state = json.loads(
            scanner_module.STATE_PATH.read_text(encoding="utf-8")
        )
        stored = json.loads(
            scanner_module.HISTORY_PATH.read_text(encoding="utf-8")
        )["signals"]

        self.assertEqual(counts["EXPIRED"], 1)
        self.assertEqual(counts["NEW"], 1)
        self.assertEqual(len(stored), 2)
        self.assertEqual(stored[0]["lifecycleStatus"], "EXPIRED")
        self.assertEqual(stored[0]["closedReason"], "ELIGIBILITY_VERSION_CHANGED")
        self.assertEqual(stored[0]["signalPrice"], 100)
        self.assertEqual(stored[1]["signalPrice"], 110)
        self.assertEqual(stored[1]["firstSeenAt"], "2026-08-05T12:15:00+00:00")
        self.assertEqual(
            stored_state["TESTUSDT"]["eligibilityVersion"],
            scanner_module.CANDIDATE_ELIGIBILITY_VERSION,
        )

    def test_watch_upgrade_and_confirmed_downgrade_events(self):
        update_signal_lifecycle([lifecycle_item()], "2026-08-05T08:00:00+00:00")
        upgraded = lifecycle_item(status="CONFIRMED", score=80, setup="BREAKOUT_NOW")
        update_signal_lifecycle([upgraded], "2026-08-05T08:15:00+00:00")
        self.assertEqual(upgraded["signalEvent"], "UPGRADED")
        downgraded = lifecycle_item(status="WATCH", score=65, setup="BREAKOUT_HOLD")
        update_signal_lifecycle([downgraded], "2026-08-05T08:30:00+00:00")
        self.assertEqual(downgraded["signalEvent"], "DOWNGRADED")

    def test_uncertain_symbol_is_not_expired(self):
        item = lifecycle_item()
        update_signal_lifecycle([item], "2026-08-05T08:00:00+00:00")
        counts = update_signal_lifecycle([], "2026-08-05T08:15:00+00:00", {"TESTUSDT"})
        self.assertEqual(counts["EXPIRED"], 0)

    def test_partial_external_data_does_not_downgrade_lifecycle(self):
        confirmed = lifecycle_item(status="CONFIRMED", score=80, setup="BREAKOUT_NOW")
        update_signal_lifecycle([confirmed], "2026-08-05T08:00:00+00:00")
        partial = lifecycle_item(status="WATCH", score=55, data_quality="PARTIAL")
        update_signal_lifecycle([partial], "2026-08-05T08:15:00+00:00")
        self.assertEqual(partial["score"], partial["legacyScore"])
        self.assertEqual(partial["rawEvaluation"]["legacyScore"], 55)
        self.assertEqual(partial["signalEvent"], "UNCHANGED")
        self.assertEqual(partial["signalStatus"], "CONFIRMED")
        self.assertEqual(partial["score"], 80)
        self.assertEqual(partial["rawEvaluation"]["score"], 55)
        from main import STATE_PATH
        import json
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(state["TESTUSDT"]["signalStatus"], "CONFIRMED")

    def test_partial_retention_does_not_overwrite_role_policy_raw_status_live_or_rebuild(self):
        def role_bound(item):
            item["marketStructureRolePolicy"] = (
                scanner_module.evaluate_role_policy(
                    role_lifecycle_stage="ESTABLISHED_CURRENT_ROLE"
                )
            )
            scanner_module.finalize_role_policy_status(item)
            return item

        first = role_bound(lifecycle_item(
            status="CONFIRMED", score=80, setup="BREAKOUT_NOW",
            signal_candle_open_time=1_000, signal_candle_close_time=1_999,
        ))
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        scanner_module.update_long_signal_lifecycle(
            [first], "2026-08-05T08:00:00+00:00"
        )

        partial = role_bound(lifecycle_item(
            status="WATCH", score=55, data_quality="PARTIAL",
            signal_candle_open_time=901_000,
            signal_candle_close_time=901_999,
        ))
        update_signal_lifecycle([partial], "2026-08-05T08:15:00+00:00")
        # Base lifecycle retains CONFIRMED, while the immutable current
        # classifier evaluation remains WATCH for OBSERVE/LONG research.
        self.assertEqual(partial["signalStatus"], "CONFIRMED")
        self.assertEqual(partial["rawSignalStatus"], "WATCH")
        self.assertEqual(partial["effectiveSignalStatus"], "WATCH")
        self.assertEqual(
            partial["marketStructureRolePolicy"]["rawSignalStatus"], "WATCH"
        )
        self.assertEqual(
            partial["marketStructureRolePolicy"]["effectiveSignalStatus"],
            "WATCH",
        )
        scanner_module.update_long_signal_lifecycle(
            [partial], "2026-08-05T08:15:00+00:00"
        )
        self.assertEqual(partial["longSignalEvent"], "DOWNGRADED")
        self.assertEqual(partial["rawSignalStatus"], "WATCH")
        self.assertEqual(partial["effectiveSignalStatus"], "WATCH")

        batch_first = role_bound(lifecycle_item(
            status="CONFIRMED", score=80, setup="BREAKOUT_NOW",
            signal_candle_open_time=1_000, signal_candle_close_time=1_999,
        ))
        batch_partial = role_bound(lifecycle_item(
            status="WATCH", score=55, data_quality="PARTIAL",
            signal_candle_open_time=901_000,
            signal_candle_close_time=901_999,
        ))
        timeline = [
            {
                "effectiveTimeUtc": "2026-08-05T08:00:00+00:00",
                "status": "COMPLETED",
                "matchedResults": [batch_first],
                "uncertainSymbols": [],
            },
            {
                "effectiveTimeUtc": "2026-08-05T08:15:00+00:00",
                "status": "COMPLETED",
                "matchedResults": [batch_partial],
                "uncertainSymbols": [],
            },
        ]
        scanner_module.rebuild_batch_lifecycle(timeline)
        self.assertEqual(
            timeline[1]["lifecycleResults"][0]["signalStatus"], "CONFIRMED"
        )
        batch_observation = timeline[1]["candidateObservations"][0]
        self.assertEqual(batch_observation["rawSignalStatus"], "WATCH")
        self.assertEqual(batch_observation["effectiveSignalStatus"], "WATCH")
        self.assertEqual(
            timeline[1]["longLifecycleResults"][0]["rawSignalStatus"],
            "WATCH",
        )
        self.assertEqual(
            timeline[1]["longLifecycleResults"][0]["effectiveSignalStatus"],
            "WATCH",
        )
        self.assertEqual(
            timeline[1]["longLifecycleResults"][0]["longSignalEvent"],
            "DOWNGRADED",
        )

    def test_expired_signal_keeps_last_seen_and_reactivation_gets_new_id(self):
        first = lifecycle_item()
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        first_id = first["signalId"]
        update_signal_lifecycle([], "2026-08-05T08:15:00+00:00", current_prices={"TESTUSDT": 105})
        from main import HISTORY_PATH
        import json
        history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]
        self.assertEqual(history["lastSeenAt"], "2026-08-05T08:00:00+00:00")
        self.assertEqual(history["closedAt"], "2026-08-05T08:15:00+00:00")
        self.assertAlmostEqual(history["currentReturnPct"], 5)
        reactivated = lifecycle_item()
        update_signal_lifecycle([reactivated], "2026-08-05T08:16:00+00:00")
        self.assertNotEqual(reactivated["signalId"], first_id)

    def test_lifecycle_keeps_initial_snapshot_immutable(self):
        first = lifecycle_item()
        first.update({"scoreBreakdown": {"liquidity": 10}, "labels": ["WATCH"]})
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        from main import HISTORY_PATH
        initial_snapshot = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]["initialSnapshot"]

        upgraded = lifecycle_item(status="CONFIRMED", score=85, setup="BREAKOUT_NOW")
        upgraded.update({"scoreBreakdown": {"liquidity": 4}, "labels": ["CONFIRMED"]})
        update_signal_lifecycle([upgraded], "2026-08-05T08:15:00+00:00")
        stored = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]

        self.assertEqual(stored["initialSnapshot"], initial_snapshot)
        self.assertEqual(stored["initialSnapshot"]["score"], 60)
        self.assertEqual(stored["latestScore"], 85)

    def test_expired_signal_keeps_pending_outcome_contract(self):
        first = lifecycle_item()
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        from main import HISTORY_PATH
        before = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]

        update_signal_lifecycle([], "2026-08-05T08:15:00+00:00")
        after = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]

        self.assertEqual(after["lifecycleStatus"], "EXPIRED")
        self.assertEqual(after["outcomeTrackingStatus"], "PENDING")
        self.assertEqual(after["outcomes"], before["outcomes"])
        self.assertEqual(after["excursions"], before["excursions"])

    def test_new_record_starts_as_long_with_pending_outcomes(self):
        item = lifecycle_item()
        update_signal_lifecycle([item], "2026-08-05T08:00:00+00:00")
        from main import HISTORY_PATH
        record = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]

        self.assertEqual(record["signalDirection"], "LONG")
        self.assertEqual(record["outcomeTrackingStatus"], "PENDING")
        self.assertTrue(all(outcome["status"] == "PENDING" for outcome in record["outcomes"].values()))

    def test_existing_signal_time_and_due_times_remain_frozen(self):
        first = lifecycle_item()
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        first_due_time = first["outcomes"]["15m"]["dueTimeMs"]

        second = lifecycle_item(
            analysis_price=110, current_price=111,
            signal_candle_open_time=2_000, signal_candle_close_time=2_999,
        )
        self.assertNotEqual(second["outcomes"]["15m"]["dueTimeMs"], first_due_time)
        update_signal_lifecycle([second], "2026-08-05T08:15:00+00:00")
        from main import HISTORY_PATH
        record = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]

        self.assertEqual(second["signalTimeMs"], 2_000)
        self.assertEqual(second["signalTimeMs"], record["signalTimeMs"])
        self.assertEqual(second["outcomes"]["15m"]["dueTimeMs"], first_due_time)
        self.assertEqual(second["outcomes"]["15m"]["dueTimeMs"], record["outcomes"]["15m"]["dueTimeMs"])
        self.assertEqual(second["signalPrice"], 100)
        self.assertEqual(second["analysisPrice"], 110)

    def test_evaluated_outcome_is_not_replaced_by_new_pending_skeleton(self):
        first = lifecycle_item()
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        from main import HISTORY_PATH
        history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        horizon = history["signals"][0]["outcomes"]["15m"]
        horizon.update({"status": "EVALUATED", "price": 105, "returnPct": 5, "isPositive": True})
        history["signals"][0]["outcomeSummary"] = {
            "evaluatedHorizonCount": 1, "positiveHorizonCount": 1,
            "negativeOrFlatHorizonCount": 0, "pendingHorizonCount": 4,
        }
        HISTORY_PATH.write_text(json.dumps(history), encoding="utf-8")

        second = lifecycle_item(signal_candle_open_time=2_000, signal_candle_close_time=2_999)
        update_signal_lifecycle([second], "2026-08-05T08:15:00+00:00")
        stored = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["signals"][0]

        self.assertEqual(stored["outcomes"]["15m"]["status"], "EVALUATED")
        self.assertEqual(second["outcomes"]["15m"]["status"], "EVALUATED")
        self.assertEqual(second["outcomeSummary"]["evaluatedHorizonCount"], 1)

    def test_result_outcomes_are_deep_copied_from_history_record(self):
        first = lifecycle_item()
        update_signal_lifecycle([first], "2026-08-05T08:00:00+00:00")
        captured_history = {}

        def capture_history_write(path, data):
            if path.name == "history.json":
                captured_history["record"] = data["signals"][0]

        second = lifecycle_item(signal_candle_open_time=2_000, signal_candle_close_time=2_999)
        with patch("main.write_json_file", side_effect=capture_history_write):
            update_signal_lifecycle([second], "2026-08-05T08:15:00+00:00")

        record = captured_history["record"]
        second["outcomes"]["15m"]["status"] = "EVALUATED"
        self.assertEqual(record["outcomes"]["15m"]["status"], "PENDING")
        record["outcomes"]["30m"]["status"] = "EVALUATED"
        self.assertEqual(second["outcomes"]["30m"]["status"], "PENDING")

    def test_live_role_policy_path_persists_independently_and_stays_pending(self):
        first = scanner_module.build_candidate_observation(lifecycle_item())
        first["marketStructureRolePolicy"] = {
            "selectedSupportId": "S1",
            "selectedSupport": {
                "roleLifecycleStage": "NEW_ROLE_UNCONFIRMED",
                "contestationState": "NORMAL",
            },
            "roleLifecycleStage": "NEW_ROLE_UNCONFIRMED",
            "contestationState": "NORMAL",
            "desiredDecision": "FORCE_WATCH",
            "selectorOutcome": "SELECTED",
        }
        scanned = "2026-08-05T08:00:00+00:00"
        update_signal_lifecycle([first], scanned)
        with patch("main.get_evaluation_candles") as candles_provider:
            summary = scanner_module.update_live_role_policy_tracking(
                [first], scanned, first["signalTimeMs"] + 60_000
            )
        candles_provider.assert_not_called()
        self.assertEqual(summary["episodeCount"], 1)
        self.assertEqual(summary["pendingOutcomeCount"], 1)
        episode_store = json.loads(
            scanner_module.STATE_PATH.with_name(
                "role_policy_live_episodes.json"
            ).read_text(encoding="utf-8")
        )
        episode = episode_store["episodes"][0]
        self.assertEqual(episode["marketEpisodeId"], first["signalId"])
        self.assertEqual(episode["canonicalSignalAnchorStatus"], "BOUND_TO_HISTORY")
        self.assertEqual(len(episode["counterfactualPolicyPathEvents"]), 1)
        self.assertTrue(
            scanner_module.STATE_PATH.with_name(
                "role_policy_live_observations.jsonl"
            ).exists()
        )
        observation_row = json.loads(
            scanner_module.STATE_PATH.with_name(
                "role_policy_live_observations.jsonl"
            ).read_text(encoding="utf-8").splitlines()[0]
        )
        self.assertEqual(observation_row["effectiveDecision"], "PASS_THROUGH")
        self.assertIsNone(observation_row["policyStatusCap"])
        self.assertEqual(observation_row["policyMode"], "OBSERVE")
        self.assertEqual(observation_row["consumerScope"], "LONG_ENTRY")
        self.assertIn("evidenceGateHypothesisId", observation_row)
        self.assertIn("evidenceGateStatus", observation_row)
        self.assertIn("evidenceGateVersion", observation_row)
        self.assertTrue(
            scanner_module.STATE_PATH.with_name(
                "role_policy_live_validation.json"
            ).exists()
        )
        live_validation = json.loads(
            scanner_module.STATE_PATH.with_name(
                "role_policy_live_validation.json"
            ).read_text(encoding="utf-8")
        )
        for field, value in (
            scanner_module.role_policy_validation_identity().items()
        ):
            self.assertEqual(live_validation[field], value)

    def test_standalone_role_policy_validation_persists_full_identity_header(self):
        run_dir = Path(self.temporary_directory.name) / "role-validation"
        run_dir.mkdir()
        scanner_module.write_role_policy_artifacts(
            run_dir,
            [],
            validation_report={
                "validationStatus": "OBSERVE_EVIDENCE_ONLY",
                "enforcementAllowed": False,
            },
        )
        report = json.loads(
            (run_dir / "role_policy_validation.json").read_text(
                encoding="utf-8"
            )
        )
        identity = scanner_module.role_policy_validation_identity()
        self.assertEqual(
            set(identity),
            {
                "rolePolicyVersion", "rolePolicyMode",
                "rolePolicySemanticManifestHash",
                "rolePolicyEvidenceManifestVersion",
                "rolePolicyEvidenceManifestHash",
                "roleLifecycleKernelVersion",
                "roleLifecycleKernelSemanticManifestHash",
                "episodeSchemaVersion", "outcomeSchemaVersion",
                "validationSchemaVersion",
            },
        )
        for field, value in identity.items():
            self.assertEqual(report[field], value)

    def test_live_role_policy_store_identity_is_strict_before_mutation(self):
        empty = {"episodes": []}
        scanner_module.validate_live_role_policy_store(
            empty, store_kind="EPISODE"
        )
        for kind in ("EPISODE", "OUTCOME"):
            identity = scanner_module.live_role_policy_store_identity(kind)
            self.assertEqual(
                identity["candidateObservationVersion"],
                scanner_module.CANDIDATE_OBSERVATION_VERSION,
            )
            self.assertEqual(
                identity["marketEpisodeIdentityVersion"],
                "CANONICAL_BASE_LIFECYCLE_SIGNAL_ID_TIME_PRICE_V2",
            )
            valid = {**identity, "episodes": [{"policyEpisodeId": "P1"}]}
            scanner_module.validate_live_role_policy_store(
                valid, store_kind=kind
            )
            for field in identity:
                with self.subTest(kind=kind, field=field, condition="missing"):
                    missing = copy.deepcopy(valid)
                    missing.pop(field)
                    with self.assertRaisesRegex(ValueError, field):
                        scanner_module.validate_live_role_policy_store(
                            missing, store_kind=kind
                        )
                with self.subTest(kind=kind, field=field, condition="mismatch"):
                    mismatch = copy.deepcopy(valid)
                    mismatch[field] = f"MISMATCH:{field}"
                    with self.assertRaisesRegex(ValueError, field):
                        scanner_module.validate_live_role_policy_store(
                            mismatch, store_kind=kind
                        )

    def test_live_tracking_rejects_legacy_store_before_writing(self):
        episode_path = scanner_module.STATE_PATH.with_name(
            "role_policy_live_episodes.json"
        )
        legacy = {
            "policyVersion": "role-lifecycle-policy-observe-v1",
            "policyMode": "OBSERVE",
            "schemaVersion": "role-policy-live-store-v1.0.0",
            "episodes": [{"policyEpisodeId": "LEGACY"}],
        }
        episode_path.write_text(json.dumps(legacy), encoding="utf-8")
        before = episode_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "identity"):
            scanner_module.update_live_role_policy_tracking(
                [], "2026-08-05T08:00:00+00:00", 0
            )
        self.assertEqual(episode_path.read_bytes(), before)


class OutcomeUpdaterTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        self.history_path = Path(self.temporary_directory.name) / "history.json"
        self.paths = patch.multiple("main", HISTORY_PATH=self.history_path)
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temporary_directory.cleanup()

    def write_history(self, records):
        self.history_path.write_text(json.dumps({"signals": records}), encoding="utf-8")

    def read_record(self, index=0):
        return json.loads(self.history_path.read_text(encoding="utf-8"))["signals"][index]

    def test_active_and_expired_pending_records_are_evaluated_at_exact_close(self):
        active = tracked_outcome_record()
        expired = tracked_outcome_record(symbol="EXPIREDUSDT")
        expired["lifecycleStatus"] = "EXPIRED"
        self.write_history([active, expired])
        candle_at_due = outcome_candle(2_000, 105, 99, 105)
        with patch("main.get_outcome_klines", return_value=[candle_at_due]):
            stats = update_pending_outcomes(902_000)

        active_record, expired_record = self.read_record(), self.read_record(1)
        self.assertEqual(stats["evaluatedHorizons"], 2)
        for record in (active_record, expired_record):
            outcome = record["outcomes"]["15m"]
            self.assertEqual((outcome["status"], outcome["price"], outcome["isPositive"]), ("EVALUATED", 105.0, True))
            self.assertEqual(outcome["sourceCandleCloseTime"], 901_999)

    def test_legacy_and_future_due_records_remain_pending_without_requests(self):
        legacy = tracked_outcome_record()
        legacy["outcomeTrackingStatus"] = "LEGACY_UNAVAILABLE"
        future = tracked_outcome_record(symbol="FUTUREUSDT")
        self.write_history([legacy, future])
        with patch("main.get_outcome_klines") as get_klines:
            stats = update_pending_outcomes(2_000)

        get_klines.assert_not_called()
        self.assertEqual(stats["pendingSignals"], 1)
        self.assertEqual(self.read_record(1)["outcomes"]["15m"]["status"], "PENDING")

    def test_nearby_but_not_exact_candle_is_not_used(self):
        self.write_history([tracked_outcome_record()])
        nearby = outcome_candle(3_000, 150, 90, 150)
        with patch("main.get_outcome_klines", return_value=[nearby]):
            update_pending_outcomes(902_000)

        self.assertEqual(self.read_record()["outcomes"]["15m"]["status"], "PENDING")

    def test_flat_long_outcome_is_evaluated_but_not_positive(self):
        self.write_history([tracked_outcome_record()])
        with patch("main.get_outcome_klines", return_value=[outcome_candle(2_000, 100, 100, 100)]):
            update_pending_outcomes(902_000)

        outcome = self.read_record()["outcomes"]["15m"]
        self.assertEqual((outcome["status"], outcome["returnPct"], outcome["isPositive"]), ("EVALUATED", 0.0, False))

    def test_evaluated_horizon_is_immutable(self):
        record = tracked_outcome_record()
        record["outcomes"]["15m"].update({
            "status": "EVALUATED", "price": 105, "returnPct": 5,
            "isPositive": True, "evaluatedAt": "old",
        })
        self.write_history([record])
        with patch("main.get_outcome_klines", return_value=[outcome_candle(2_000, 200, 90, 200)]):
            update_pending_outcomes(1_802_000)

        stored = self.read_record()["outcomes"]["15m"]
        self.assertEqual((stored["status"], stored["price"], stored["evaluatedAt"]), ("EVALUATED", 105, "old"))

    def test_same_symbol_uses_one_kline_request(self):
        self.write_history([tracked_outcome_record(), tracked_outcome_record(signal_time_ms=902_000)])
        with patch("main.get_outcome_klines", return_value=[]) as get_klines:
            update_pending_outcomes(1_802_000)

        get_klines.assert_called_once()

    def test_one_hour_and_four_hour_excursions_require_exact_candle_counts(self):
        record = tracked_outcome_record()
        candles = [outcome_candle(2_000 + index * 900_000, 101 + index, 99 - index, 100)
                   for index in range(16)]
        self.write_history([record])
        with patch("main.get_outcome_klines", return_value=candles):
            stats = update_pending_outcomes(14_402_000)

        stored = self.read_record()
        self.assertEqual(stored["excursions"]["1h"]["candleCount"], 4)
        self.assertEqual(stored["excursions"]["4h"]["candleCount"], 16)
        self.assertEqual(stored["excursions"]["4h"]["status"], "EVALUATED")
        self.assertEqual(stats["completedSignals"], 1)
        self.assertEqual(stored["outcomeTrackingStatus"], "COMPLETED")

    def test_missing_excursion_candle_keeps_excursion_pending(self):
        candles = [outcome_candle(2_000 + index * 900_000, 110, 90, 100) for index in range(4)]
        self.write_history([tracked_outcome_record()])
        with patch("main.get_outcome_klines", return_value=candles[:3]):
            update_pending_outcomes(3_602_000)

        self.assertEqual(self.read_record()["excursions"]["1h"]["status"], "PENDING")

    def test_short_excursion_math_is_direction_aware(self):
        candles = [outcome_candle(0, 110, 80, 100)]
        self.assertEqual(directional_excursion_pct(100, candles, "SHORT"), (20.0, -10.0))

    def test_timeout_preserves_pending_history_and_atomic_write(self):
        self.write_history([tracked_outcome_record()])
        with patch("main.get_outcome_klines", side_effect=RuntimeError("timeout")):
            stats = update_pending_outcomes(902_000)

        self.assertEqual(stats["failedSymbols"], 1)
        self.assertEqual(self.read_record()["outcomes"]["15m"]["status"], "PENDING")
        self.assertFalse(self.history_path.with_suffix(".json.tmp").exists())


class OutcomeResultSyncTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        self.history_path = Path(self.temporary_directory.name) / "history.json"
        self.paths = patch.multiple("main", HISTORY_PATH=self.history_path)
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temporary_directory.cleanup()

    def test_syncs_evaluated_outcome_and_excursion_with_deep_copy(self):
        record = tracked_outcome_record()
        record["outcomes"]["15m"].update({"status": "EVALUATED", "price": 105, "returnPct": 5, "isPositive": True})
        record["excursions"]["1h"].update({"status": "EVALUATED", "mfePct": 8, "maePct": -2, "candleCount": 4})
        self.history_path.write_text(json.dumps({"signals": [record]}), encoding="utf-8")
        result = {"signalId": record["signalId"], **create_outcome_contract(9_999)}

        sync_outcomes_to_results([result])
        result["outcomes"]["15m"]["status"] = "PENDING"
        result["excursions"]["1h"]["mfePct"] = 999
        stored = json.loads(self.history_path.read_text(encoding="utf-8"))["signals"][0]

        self.assertEqual(stored["outcomes"]["15m"]["status"], "EVALUATED")
        self.assertEqual(stored["excursions"]["1h"]["mfePct"], 8)

    def test_sync_propagates_completed_status_and_ignores_missing_signal_id(self):
        record = tracked_outcome_record()
        record["outcomeTrackingStatus"] = "COMPLETED"
        self.history_path.write_text(json.dumps({"signals": [record]}), encoding="utf-8")
        matching = {"signalId": record["signalId"], **create_outcome_contract(9_999)}
        missing = {"signalId": None, **create_outcome_contract(9_999)}
        original_missing = copy.deepcopy(missing)

        sync_outcomes_to_results([matching, missing])

        self.assertEqual(matching["outcomeTrackingStatus"], "COMPLETED")
        self.assertEqual(missing, original_missing)

    def test_live_main_writes_same_run_evaluated_outcome_to_results(self):
        directory = Path(self.temporary_directory.name)
        state_path = directory / "state.json"
        results_path = directory / "results.json"
        ticker = {"symbol": "TESTUSDT", "lastPrice": "100", "quoteVolume": "20000000", "priceChangePercent": "1"}
        result = lifecycle_item()
        result.update({"priceChange1hPct": 1.5, "normalizedMove1h": 1.5, "relativeVolume15m": 2.5,
                       "spotRvol15m": None, "warnings": [], "spotConfirmation": "NO_SPOT_PAIR", "trend1h": "BULLISH"})
        captured = {}

        def capture_results(scanned_at, context, summary, rejection_summary, results):
            captured["summary"] = summary
            captured["results"] = copy.deepcopy(results)

        with patch.multiple("main", STATE_PATH=state_path, RESULTS_PATH=results_path), \
             patch("main.get_server_time", return_value=902_000), \
             patch("main.get_active_symbols", return_value={"TESTUSDT"}), \
             patch("main.get_all_tickers", side_effect=[[ticker], [ticker]]), \
             patch("main.get_all_funding_rates", return_value={}), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.analyze_symbol", return_value=result), \
             patch("main.get_outcome_klines", return_value=[outcome_candle(2_000, 105, 99, 105)]), \
             patch("main.write_results_json", side_effect=capture_results), \
             patch("main.print_results"):
            self.assertEqual(scanner_main([]), 0)

        written = captured["results"][0]
        self.assertEqual(written["outcomes"]["15m"]["status"], "EVALUATED")
        self.assertEqual(captured["summary"]["evaluatedOutcomeHorizons"], 1)

    def test_live_main_writes_same_run_completed_status_to_result(self):
        directory = Path(self.temporary_directory.name)
        state_path = directory / "state.json"
        ticker = {"symbol": "TESTUSDT", "lastPrice": "100", "quoteVolume": "20000000", "priceChangePercent": "1"}
        result = lifecycle_item()
        result.update({"priceChange1hPct": 1.5, "normalizedMove1h": 1.5, "relativeVolume15m": 2.5,
                       "spotRvol15m": None, "warnings": [], "spotConfirmation": "NO_SPOT_PAIR", "trend1h": "BULLISH"})
        captured = {}
        candles = [outcome_candle(2_000 + index * 900_000, 105, 95, 100) for index in range(16)]

        def capture_results(scanned_at, context, summary, rejection_summary, results):
            captured["results"] = copy.deepcopy(results)

        with patch("main.STATE_PATH", state_path), \
             patch("main.get_server_time", return_value=14_402_000), \
             patch("main.get_active_symbols", return_value={"TESTUSDT"}), \
             patch("main.get_all_tickers", side_effect=[[ticker], [ticker]]), \
             patch("main.get_all_funding_rates", return_value={}), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.analyze_symbol", return_value=result), \
             patch("main.get_outcome_klines", return_value=candles), \
             patch("main.write_results_json", side_effect=capture_results), \
             patch("main.print_results"):
            self.assertEqual(scanner_main([]), 0)

        self.assertEqual(captured["results"][0]["outcomeTrackingStatus"], "COMPLETED")


class HistoricalRunTest(unittest.TestCase):
    server_time_ms = int(datetime(2026, 8, 31, 12, tzinfo=timezone.utc).timestamp() * 1000)

    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.run_root = self.directory / "historical_runs"
        self.paths = patch.multiple(
            "main", HISTORICAL_RUNS_PATH=self.run_root,
            STATE_PATH=self.directory / "state.json", HISTORY_PATH=self.directory / "history.json",
            RESULTS_PATH=self.directory / "results.json",
        )
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temporary_directory.cleanup()

    def test_run_directory_creates_three_artifacts_without_overwriting(self):
        context = build_analysis_context("2026-08-02 14:37", "Europe/Istanbul", self.server_time_ms)
        result = lifecycle_item()
        signals = build_historical_signals([result])
        outcome_data = historical_outcome_summary(signals)
        summary = {"matchedSymbols": 1, "watchSymbols": 1, "confirmedSymbols": 0}
        first = create_historical_run_directory(context.effective_time_utc)
        write_historical_run_artifacts(first, context, "2026-08-05T00:00:00+00:00", summary, {}, [result], signals, outcome_data)
        second = create_historical_run_directory(context.effective_time_utc)

        self.assertNotEqual(first, second)
        self.assertTrue(second.name.endswith("__run-001"))
        self.assertEqual({path.name for path in first.iterdir()}, {
            "run_metadata.json", "scan_results.json", "outcome_results.json",
            "long_lifecycle_history.json",
            "role_policy_observations.jsonl",
            "role_policy_episodes.jsonl",
            "role_policy_validation.json",
        })
        metadata = json.loads((first / "run_metadata.json").read_text(encoding="utf-8"))
        scan_output = json.loads(
            (first / "scan_results.json").read_text(encoding="utf-8")
        )
        self.assertEqual(metadata["outcomePolicy"], "FUTURE_DATA_USED_ONLY_AFTER_SIGNAL_GENERATION")
        self.assertEqual(scan_output["views"]["rawCandidates"]["count"], 1)
        self.assertEqual(
            scan_output["views"]["reverseShortSourceResults"],
            scan_output["views"]["rawCandidates"],
        )

    def test_historical_outcomes_use_future_exact_candles_and_keep_unavailable_4h_pending(self):
        signals = build_historical_signals([lifecycle_item()])
        candles = [outcome_candle(2_000 + index * 900_000, 101 + index, 99 - index, 100 + index)
                   for index in range(8)]
        with patch("main.get_outcome_klines", return_value=candles):
            summary = evaluate_historical_outcomes(signals, 7_202_000)

        signal = signals[0]
        self.assertTrue(all(signal["outcomes"][name]["status"] == "EVALUATED"
                            for name in ("15m", "30m", "1h", "2h")))
        self.assertEqual(signal["outcomes"]["4h"]["status"], "PENDING")
        self.assertEqual(signal["excursions"]["1h"]["candleCount"], 4)
        self.assertEqual(signal["excursions"]["4h"]["status"], "PENDING")
        self.assertEqual(summary["evaluated2h"], 1)
        self.assertIsNone(summary["horizons"]["4h"]["positiveRatePct"])

    def test_historical_full_four_hour_summary_and_filter_metadata(self):
        signals = build_historical_signals([lifecycle_item()])
        candles = [outcome_candle(2_000 + index * 900_000, 101 + index, 99 - index, 100 + index)
                   for index in range(16)]
        with patch("main.get_outcome_klines", return_value=candles):
            summary = evaluate_historical_outcomes(signals, 14_402_000)
        signal = signals[0]
        self.assertTrue(all(signal["outcomes"][name]["status"] == "EVALUATED"
                            for name in ("15m", "30m", "1h", "2h", "4h")))
        self.assertEqual(signal["excursions"]["1h"]["candleCount"], 4)
        self.assertEqual(signal["excursions"]["4h"]["candleCount"], 16)
        self.assertEqual(signal["outcomeTrackingStatus"], "COMPLETED")
        self.assertEqual((summary["evaluatedHorizonCount"], summary["completedSignalCount"], summary["pendingSignalCount"]), (5, 1, 0))
        self.assertIn("confirmedMinNormalizedMoveAtr", scan_filters())

    def test_historical_main_creates_artifacts_without_touching_live_files(self):
        for path, value in ((self.directory / "state.json", "state"), (self.directory / "history.json", "history"),
                            (self.directory / "results.json", "results")):
            path.write_text(value, encoding="utf-8")
        before = {path: path.read_bytes() for path in self.directory.glob("*.json")}
        with patch("main.get_server_time", return_value=self.server_time_ms), \
             patch("main.get_historical_symbols", return_value=set()), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.get_all_tickers") as get_all_tickers, \
             patch("main.get_all_funding_rates") as get_all_funding_rates, \
             patch("main.update_signal_lifecycle") as lifecycle, \
             patch("main.update_pending_outcomes") as update_outcomes, \
             patch("main.sync_outcomes_to_results") as sync_outcomes, \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(scanner_main(["--at", "2026-08-02 14:37", "--timezone", "Europe/Istanbul"]), 0)

        self.assertEqual(before, {path: path.read_bytes() for path in self.directory.glob("*.json")})
        self.assertEqual(len(list(self.run_root.iterdir())), 1)
        get_all_tickers.assert_not_called()
        get_all_funding_rates.assert_not_called()
        lifecycle.assert_not_called()
        update_outcomes.assert_not_called()
        sync_outcomes.assert_not_called()


class BatchHistoricalTest(unittest.TestCase):
    def point(self, minute):
        return datetime(2026, 8, 5, 16, minute, tzinfo=timezone.utc)

    def test_grid_has_six_ordered_inclusive_points(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_batch_analysis_context("2026-08-05T19:30:00", "2026-08-05T20:45:00", "15m", "Europe/Istanbul", server)
        self.assertEqual(len(context.effective_times_utc), 6)
        self.assertEqual(context.effective_times_utc, tuple(sorted(set(context.effective_times_utc))))

    def test_lifecycle_sequence_grace_partial_uncertain_and_reentry(self):
        state, history = {}, {"signals": []}
        first = lifecycle_item(score=60); first["dataQuality"] = "COMPLETE"
        self.assertEqual(apply_lifecycle_step(state, history, [first], self.point(30), set())[0]["event"], "NEW")
        partial = lifecycle_item(status="WATCH", score=50, data_quality="PARTIAL")
        state["TESTUSDT"]["signalStatus"] = "CONFIRMED"; state["TESTUSDT"]["score"] = 80
        history["signals"][0]["latestSignalStatus"] = "CONFIRMED"; history["signals"][0]["latestScore"] = 80
        event = apply_lifecycle_step(state, history, [partial], self.point(45), set())[0]
        self.assertEqual(event["event"], "UNCHANGED")
        self.assertEqual((history["signals"][0]["latestSignalStatus"], history["signals"][0]["latestScore"]), ("CONFIRMED", 80))
        apply_lifecycle_step(state, history, [], self.point(0), {"TESTUSDT"})
        self.assertEqual(history["signals"][0]["missingStepCount"], 0)
        self.assertEqual(apply_lifecycle_step(state, history, [], self.point(15), set()), [])
        expired = apply_lifecycle_step(state, history, [], self.point(30), set())
        self.assertEqual(expired[0]["event"], "EXPIRED")
        old_id = history["signals"][0]["signalId"]
        reentry = lifecycle_item(signal_candle_close_time=2_999)
        apply_lifecycle_step(state, history, [reentry], self.point(45), set())
        self.assertNotEqual(reentry["signalId"], old_id)

    def test_backtest_summary_uses_exact_event_keys_and_statistics(self):
        context = build_batch_analysis_context("2026-08-05T19:30:00", "2026-08-05T19:30:00", "15m", "Europe/Istanbul", int(datetime(2026,8,6,tzinfo=timezone.utc).timestamp()*1000))
        item = lifecycle_item(); state, history = {}, {"signals": []}
        apply_lifecycle_step(state, history, [item], context.effective_times_utc[0], set())
        history["signals"][0]["lifecycleStatus"] = "ACTIVE_AT_RANGE_END"
        outcomes = historical_outcome_summary(history["signals"])
        summary = build_backtest_summary(context, history, [{"matchedResults":[item]}], 0, outcomes)
        self.assertEqual(summary["newCount"], 1)
        self.assertNotIn("nEWCount", summary)
        self.assertIn("averageReturnPct", summary["horizons"]["15m"])
        self.assertIn("averageMfePct", summary["excursions"]["1h"])
        self.assertEqual(summary["openAtEndSignalCount"], 1)

    def test_batch_lifecycle_direction_supports_long_and_short_outcomes(self):
        for direction, close, expected in (("LONG", 110, 10), ("SHORT", 90, 10)):
            item = lifecycle_item(); item["signalDirection"] = direction
            state, history = {}, {"signals": []}
            apply_lifecycle_step(state, history, [item], self.point(30), set())
            record = history["signals"][0]
            due = record["outcomes"]["15m"]["dueTimeMs"]
            source = outcome_candle(record["signalTimeMs"], max(110, close), min(90, close), close)
            evaluate_outcome_fields(record, {due: source}, due, "2026-08-05T16:45:00+00:00")
            self.assertEqual(record["signalDirection"], direction)
            self.assertEqual(record["outcomes"]["15m"]["status"], "EVALUATED")
            self.assertEqual(record["outcomes"]["15m"]["returnPct"], expected)

    def test_spot_catalog_failure_is_passed_as_unavailable(self):
        context = build_analysis_context("2026-08-05T16:30:00+00:00", "UTC", int(datetime(2026,8,6,tzinfo=timezone.utc).timestamp()*1000))
        catalog = [{"symbol":"TESTUSDT","contractType":"PERPETUAL","quoteAsset":"USDT","marginAsset":"USDT","onboardDate":0,"deliveryDate":0}]
        ticker = {"symbol":"TESTUSDT","quoteVolume":"20000000","lastPrice":"100","priceChangePercent":"1"}
        with patch("main.build_historical_ticker", return_value=(ticker, [])), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.analyze_symbol_phase_1", return_value={"status": "CONTINUE", "context": {}}), \
             patch("main.analyze_symbol", return_value={"rejected":"x"}) as analyze:
            run_historical_snapshot(context, futures_catalog=catalog, spot_symbols_cache=set(), spot_catalog_available=False)
        self.assertFalse(analyze.call_args.args[6])

    def test_market_structure_history_uses_phase2_workers_from_parallel_config(self):
        context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC",
            int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000),
        )
        output = run_historical_snapshot(
            context,
            futures_catalog=[],
            spot_symbols_cache=set(),
            spot_catalog_available=True,
            parallel_config=scanner_module.profile_config("P0"),
            market_structure_history_cache={},
            market_structure_history_start_ms=0,
            market_structure_history_end_ms=1,
        )
        self.assertEqual(output["summary"]["activeSymbols"], 0)

    def test_all_failed_points_return_failed_and_partial_continues(self):
        server = int(datetime(2026,8,6,tzinfo=timezone.utc).timestamp()*1000)
        context = build_batch_analysis_context("2026-08-05T19:30:00", "2026-08-05T19:45:00", "15m", "Europe/Istanbul", server)
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", side_effect=RuntimeError("point failed")):
                self.assertEqual(run_batch_historical(context, enable_post_entry_collection=False), 1)
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text(encoding="utf-8"))
            summary = json.loads((run_dir / "backtest_summary.json").read_text(encoding="utf-8"))
            timeline = [json.loads(line) for line in (run_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual((metadata["status"], metadata["processedPointCount"], metadata["failedPointCount"]), ("FAILED", 0, 2))
            self.assertEqual((summary["processedPointCount"], summary["failedPointCount"]), (0, 2))
            self.assertTrue(all(point["status"] == "FAILED" and not point["lifecycleEvents"] for point in timeline))

    def test_catalog_failure_leaves_no_run_directory(self):
        server = int(datetime(2026,8,6,tzinfo=timezone.utc).timestamp()*1000)
        context = build_batch_analysis_context("2026-08-05T19:30:00", "2026-08-05T19:30:00", "15m", "Europe/Istanbul", server)
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), patch("main.get_exchange_symbols", side_effect=RuntimeError("catalog")):
                with self.assertRaises(RuntimeError): run_batch_historical(context, enable_post_entry_collection=False)
            self.assertFalse(root.exists())

    def test_partial_run_continues_after_failed_point(self):
        server = int(datetime(2026,8,6,tzinfo=timezone.utc).timestamp()*1000)
        context = build_batch_analysis_context("2026-08-05T19:30:00", "2026-08-05T19:45:00", "15m", "Europe/Istanbul", server)
        successful = {"analysisContext":{}, "summary":{"matchedSymbols":0}, "rejectionSummary":{}, "results":[], "uncertainSymbols":set(), "failedSymbols":0}
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", side_effect=[RuntimeError("first"), successful]) as runner:
                self.assertEqual(run_batch_historical(context, enable_post_entry_collection=False), 0)
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual((metadata["status"], metadata["processedPointCount"], metadata["failedPointCount"]), ("PARTIAL", 1, 1))
            self.assertEqual(runner.call_count, 2)
            self.assertEqual({path.name for path in run_dir.iterdir()}, {"run_metadata.json", "timeline_journal.jsonl", "point_checkpoint_metrics.jsonl", ".timeline_journal.lock", "timeline.jsonl", "lifecycle_history.json", "long_lifecycle_history.json", "role_policy_observations.jsonl", "role_policy_episodes.jsonl", "role_policy_counterfactual_outcomes.jsonl", "role_policy_validation.json", "backtest_summary.json", "progress.json", "snapshot_outcomes.jsonl", "snapshot_outcome_summary.json", "lifecycle_tp_sl_simulations.jsonl", "snapshot_tp_sl_simulations.jsonl", "tp_sl_simulation_summary.json", "candidate_variants", "pareto_selection", "movement_viability", "mfe_path", "research_payload_store"})


class BatchOperationalSafetyTest(unittest.TestCase):
    def context(self, points=2):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        end_minute = 30 + (points - 1) * 15
        end = datetime(2026, 8, 5, 16, end_minute, tzinfo=timezone.utc)
        return build_batch_analysis_context(
            "2026-08-05T19:30:00+03:00", end.isoformat(), "15m", "UTC", server
        )

    @staticmethod
    def snapshot(results=None):
        results = copy.deepcopy(results or [])
        return {"analysisContext": {}, "summary": {"matchedSymbols": len(results)},
                "rejectionSummary": {}, "results": results, "uncertainSymbols": set(),
                "failedSymbols": 0}

    def run_patched(
        self, root, context, side_effect=None, return_value=None, resume=None,
        enable_post_entry_collection=False,
    ):
        outcome = lambda signals, cutoff: historical_outcome_summary(signals)
        with patch("main.BACKTEST_RUNS_PATH", root), \
             patch("main.get_exchange_symbols", return_value=[]), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.evaluate_historical_outcomes", side_effect=outcome), \
             patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator), \
             patch("main.run_historical_snapshot", side_effect=side_effect,
                   return_value=return_value or self.snapshot()) as runner:
            code = run_batch_historical(
                context, resume_directory=resume,
                enable_post_entry_collection=enable_post_entry_collection,
            )
        return code, runner

    def test_completed_control_batch_runs_canonical_market_context_finalization(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            scanner_module.run_pre_entry_market_context_artifacts.reset_mock()
            code, _ = self.run_patched(root, self.context(1))
            run_dir = next(root.iterdir())
            metadata = json.loads(
                (run_dir / "run_metadata.json").read_text(encoding="utf-8")
            )
        self.assertEqual(code, 0)
        scanner_module.run_pre_entry_market_context_artifacts.assert_called_once()
        stage = metadata["finalization"]["stages"]["PRE_ENTRY_MARKET_CONTEXT"]
        self.assertEqual(stage["status"], "COMPLETED")

    def test_each_point_prints_start_finish_and_eta(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()) as stdout:
            code, _ = self.run_patched(Path(temporary) / "runs", self.context(2))
        output = stdout.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(output.count("başladı"), 2)
        self.assertEqual(output.count("Point duration:"), 2)
        self.assertIn("ETA:", output)
        self.assertIn("Average point duration:", output)

    def test_untouched_dataset_never_opens_role_policy_evidence_path(self):
        context = self.context(1)
        with TemporaryDirectory() as temporary, \
             patch("main.BACKTEST_RUNS_PATH", Path(temporary) / "runs"), \
             patch("main.get_exchange_symbols", return_value=[]), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.run_historical_snapshot", return_value=self.snapshot()), \
             patch(
                 "main.evaluate_historical_outcomes",
                 side_effect=lambda signals, cutoff: historical_outcome_summary(
                     signals
                 ),
             ), \
             patch("main.get_evaluation_candles", return_value=[]), \
             patch("main.rebuild_policy_episodes") as rebuild_policy, \
             patch("main.evaluate_policy_episodes") as evaluate_policy, \
             patch("main.build_policy_validation_report") as validate_policy, \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = run_batch_historical(
                context,
                dataset_role="UNTOUCHED_VALIDATION",
                enable_tp_sl=False,
                enable_post_entry_collection=False,
            )
            run_dir = next((Path(temporary) / "runs").iterdir())
            report = json.loads(
                (run_dir / "role_policy_validation.json").read_text(
                    encoding="utf-8"
                )
            )
        self.assertEqual(code, 0)
        rebuild_policy.assert_not_called()
        evaluate_policy.assert_not_called()
        validate_policy.assert_not_called()
        self.assertEqual(report["validationStatus"], "BLOCKED_PREREG_NOT_READY")
        self.assertFalse(report["episodeInspectionPerformed"])
        self.assertEqual(report["hypotheses"], {})

    def test_snapshot_stage_progress_is_visible(self):
        messages = []
        context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC",
            int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000),
        )
        run_historical_snapshot(
            context, futures_catalog=[], spot_symbols_cache=set(),
            spot_catalog_available=True, progress_callback=messages.append,
        )
        self.assertEqual(messages, [
            "Historical ticker: 0/0", "Volume candidates: 0",
            "Phase 1 local analysis: 0/0", "Phase 1 passed: 0",
            "Funding: 0/0", "Detailed analysis: 0/0", "Matches: 0",
        ])

    def test_retry_429_is_logged_without_changing_retry(self):
        class Response:
            def __init__(self, status):
                self.status_code, self.headers = status, {}
            def raise_for_status(self):
                return None
            def json(self):
                return {"ok": True}
        session = unittest.mock.Mock()
        session.get.side_effect = [Response(429), Response(200)]
        metrics = scanner_module.RequestMetrics()
        previous_metrics = scanner_module.ACTIVE_REQUEST_METRICS
        scanner_module.ACTIVE_REQUEST_METRICS = metrics
        try:
            with patch("main.get_session", return_value=session), patch("main.time.sleep") as sleep, \
                 redirect_stderr(StringIO()) as stderr:
                result = scanner_module.get_json("https://example.test", "/fapi/v1/klines",
                                                 {"symbol": "BTCUSDT", "interval": "15m"})
        finally:
            scanner_module.ACTIVE_REQUEST_METRICS = previous_metrics
        self.assertEqual(result, {"ok": True})
        sleep.assert_called_once_with(1)
        self.assertIn("HTTP 429, attempt 2/3, wait 1.0s", stderr.getvalue())
        self.assertNotIn("{'symbol'", stderr.getvalue())
        self.assertEqual(metrics.snapshot()["retryCount"], 1)
        self.assertEqual(metrics.snapshot()["rateLimitCount"], 1)

    def test_timeline_is_materialized_once_and_journal_appends_per_point(self):
        with TemporaryDirectory() as temporary, \
             patch("main.write_timeline_checkpoint", wraps=scanner_module.write_timeline_checkpoint) as checkpoint, \
             patch("main.write_compact_json_file", wraps=scanner_module.write_compact_json_file) as lifecycle_writer, \
             patch("main.write_compact_candidate_variant_artifacts", wraps=scanner_module.write_compact_candidate_variant_artifacts) as candidate_writer, \
             patch("main.write_pareto_artifacts", wraps=scanner_module.write_pareto_artifacts) as pareto_writer, \
             redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            self.run_patched(root, self.context(2))
            run_dir = next(root.iterdir())
            journal_line_count = len(
                (run_dir / "timeline_journal.jsonl").read_text().splitlines()
            )
            timeline_entries = [
                json.loads(line)
                for line in (run_dir / "timeline_journal.jsonl").read_text().splitlines()
            ]
            manifest_entries = [
                json.loads(line)
                for line in (
                    run_dir / "research_payload_store" / "manifest_journal.jsonl"
                ).read_text().splitlines()
            ]
            point_manifest_entries = [
                entry for entry in manifest_entries
                if entry.get("checkpoint") is not None
            ]
            self.assertEqual(checkpoint.call_count, 1)
            self.assertEqual(journal_line_count, 2)
            self.assertEqual(len(point_manifest_entries), 2)
            self.assertEqual(
                [
                    entry["checkpoint"]["timelineEntrySha256"]
                    for entry in point_manifest_entries
                ],
                [entry["entrySha256"] for entry in timeline_entries],
            )
            self.assertEqual(lifecycle_writer.call_count, 2)
            self.assertEqual(candidate_writer.call_count, 1)
            self.assertEqual(pareto_writer.call_count, 1)

    def test_progress_transitions_from_running_to_completed(self):
        statuses = []
        original = scanner_module.write_json_file
        def capture(path, data):
            if path.name == "progress.json":
                statuses.append(data["status"])
            original(path, data)
        with TemporaryDirectory() as temporary, patch("main.write_json_file", side_effect=capture), \
             redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            self.run_patched(root, self.context(1))
            progress = json.loads((next(root.iterdir()) / "progress.json").read_text())
        self.assertEqual(statuses[0], "RUNNING")
        self.assertIn("FINALIZING", statuses)
        self.assertEqual(statuses[-1], "COMPLETED")
        self.assertEqual(progress["processedPointCount"], 1)
        self.assertIsNotNone(progress["estimatedRemainingSeconds"])

    def test_finalization_failure_is_durable_and_resumable(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()), \
             patch(
                 "main.evaluate_tp_sl_simulation_sets",
                 side_effect=noop_tp_sl_evaluator,
             ):
            root = Path(temporary) / "runs"
            with patch(
                "main.run_micro_reversal_research_pass",
                side_effect=RuntimeError("micro finalization failed"),
            ), patch(
                "main.Q10FiveMinuteSource", return_value=lambda *args, **kwargs: []
            ):
                with self.assertRaisesRegex(RuntimeError, "micro finalization failed"):
                    self.run_patched(
                        root, self.context(1), enable_post_entry_collection=True
                    )
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            progress = json.loads((run_dir / "progress.json").read_text())
            resumed_context, resumed_dir, _ = scanner_module.load_batch_resume_context(
                run_dir, self.context(1).server_time_ms
            )
        self.assertEqual(metadata["status"], "FINALIZATION_FAILED")
        self.assertEqual(progress["status"], "FINALIZATION_FAILED")
        self.assertEqual(metadata["finalization"]["currentStage"], "MICRO_REVERSAL")
        self.assertEqual(
            metadata["finalization"]["stages"]["MICRO_REVERSAL"]["status"],
            "FAILED",
        )
        self.assertEqual(resumed_context.effective_times_utc, self.context(1).effective_times_utc)
        self.assertEqual(resumed_dir, run_dir.resolve())

    def test_post_entry_completion_rejects_incomplete_structural_coverage(self):
        summary = {
            "trackerCount": 1,
            "completedTrackerCount": 0,
            "incompleteTrackerCount": 1,
            "activeTrackerCount": 0,
            "plannedSnapshotCount": 17,
            "writtenSnapshotCount": 1,
        }
        with self.assertRaisesRegex(
            RuntimeError, "written=1/17"
        ):
            scanner_module.validate_post_entry_collection_completion(summary)

    def test_post_entry_completion_accepts_exact_structural_coverage(self):
        summary = {
            "trackerCount": 2,
            "completedTrackerCount": 2,
            "incompleteTrackerCount": 0,
            "activeTrackerCount": 0,
            "plannedSnapshotCount": 34,
            "writtenSnapshotCount": 34,
        }
        self.assertIs(
            scanner_module.validate_post_entry_collection_completion(summary),
            summary,
        )

    def test_resume_accepts_running_status_left_by_crash(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            metadata = {
                **self.context(1).to_dict(), "status": "RUNNING",
                "requestedFromUtc": "2026-08-05T16:30:00+00:00",
                "requestedToUtc": "2026-08-05T16:30:00+00:00",
            }
            (run_dir / "run_metadata.json").write_text(json.dumps(metadata))
            resumed_context, resumed_dir, _ = scanner_module.load_batch_resume_context(
                run_dir, self.context(1).server_time_ms
            )
        self.assertEqual(
            resumed_context.effective_times_utc,
            self.context(1).effective_times_utc,
        )
        self.assertEqual(resumed_dir, run_dir.resolve())

    def test_interrupt_preserves_checkpoint_and_marks_artifacts(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            code, _ = self.run_patched(
                root, self.context(2), side_effect=[self.snapshot(), KeyboardInterrupt()]
            )
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            progress = json.loads((run_dir / "progress.json").read_text())
            timeline = (run_dir / "timeline.jsonl").read_text().splitlines()
        self.assertNotEqual(code, 0)
        self.assertEqual((metadata["status"], progress["status"]), ("INTERRUPTED", "INTERRUPTED"))
        self.assertEqual(len(timeline), 1)
        self.assertEqual(json.loads(timeline[0])["status"], "COMPLETED")

    def test_interrupt_cleans_batch_lock(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            code, _ = self.run_patched(root, self.context(1), side_effect=[KeyboardInterrupt()])
            self.assertNotEqual(code, 0)
            self.assertFalse((root / ".batch.lock").exists())

    def test_interrupt_during_outcome_evaluation_is_persisted(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=self.snapshot()), \
                 patch("main.evaluate_historical_outcomes", side_effect=KeyboardInterrupt()):
                code = run_batch_historical(self.context(1), enable_post_entry_collection=False)
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
        self.assertEqual(code, 130)
        self.assertEqual(metadata["status"], "INTERRUPTED")
        self.assertFalse((root / ".batch.lock").exists())

    def test_active_lock_rejects_second_batch(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"; root.mkdir()
            (root / ".batch.lock").write_text(json.dumps({"pid": os.getpid()}))
            with patch("main.BACKTEST_RUNS_PATH", root):
                with self.assertRaisesRegex(RuntimeError, "Başka bir batch"):
                    run_batch_historical(self.context(1), enable_post_entry_collection=False)

    def test_stale_lock_is_replaced_and_normal_completion_cleans_it(self):
        with TemporaryDirectory() as temporary, patch("main.process_is_running", return_value=False), \
             redirect_stdout(StringIO()) as stdout:
            root = Path(temporary) / "runs"; root.mkdir()
            (root / ".batch.lock").write_text(json.dumps({"pid": 999999}))
            code, _ = self.run_patched(root, self.context(1))
            self.assertEqual(code, 0)
            self.assertFalse((root / ".batch.lock").exists())
            self.assertIn("[lock] Stale batch lock temizlendi: PID 999999", stdout.getvalue())

    def test_catalog_error_cleans_lock_and_leaves_no_run(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", side_effect=RuntimeError("catalog")):
                with self.assertRaises(RuntimeError):
                    run_batch_historical(self.context(1), enable_post_entry_collection=False)
            self.assertFalse(root.exists())

    def test_resume_skips_completed_and_retries_failed_point(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            code, _ = self.run_patched(
                root, self.context(2), side_effect=[self.snapshot(), RuntimeError("failed")]
            )
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            code, runner = self.run_patched(root, self.context(2), resume=run_dir)
            timeline = scanner_module.read_timeline(run_dir / "timeline.jsonl")
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
        self.assertEqual(code, 0)
        self.assertEqual(runner.call_count, 1)
        self.assertTrue(all(row["status"] == "COMPLETED" for row in timeline))
        self.assertEqual(len({row["effectiveTimeUtc"] for row in timeline}), 2)
        self.assertEqual(metadata["resumeCount"], 1)

    def test_resume_rolls_phase0_seals_back_before_replaying_finalization(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            code, _ = self.run_patched(root, self.context(1))
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            self.assertTrue((run_dir / "timeline.jsonl.zst").exists())
            self.assertFalse((run_dir / "timeline.jsonl").exists())

            metadata_path = run_dir / "run_metadata.json"
            progress_path = run_dir / "progress.json"
            metadata = json.loads(metadata_path.read_text())
            progress = json.loads(progress_path.read_text())
            metadata["status"] = scanner_module.RUN_STATUS_FINALIZING
            metadata["runCompletedAtUtc"] = None
            metadata["finalization"]["status"] = scanner_module.RUN_STATUS_FINALIZING
            metadata["finalization"]["currentStage"] = "PHASE_0_ARTIFACT_SEAL"
            progress["status"] = scanner_module.RUN_STATUS_FINALIZING
            progress["finalization"] = copy.deepcopy(metadata["finalization"])
            metadata_path.write_text(json.dumps(metadata))
            progress_path.write_text(json.dumps(progress))

            resumed_code, runner = self.run_patched(
                root, self.context(1), resume=run_dir
            )
            resumed = json.loads(metadata_path.read_text())
            sealed_exists = (run_dir / "timeline.jsonl.zst").exists()
            legacy_exists = (run_dir / "timeline.jsonl").exists()
            manifest_exists = (run_dir / "manifest" / "ARTIFACT_MANIFEST.json").exists()

        self.assertEqual(resumed_code, 0)
        self.assertEqual(runner.call_count, 0)
        self.assertEqual(resumed["status"], scanner_module.RUN_STATUS_COMPLETED)
        self.assertTrue(sealed_exists)
        self.assertFalse(legacy_exists)
        self.assertTrue(manifest_exists)

    def test_resume_rejects_completed_or_non_batch_metadata(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            metadata = {
                **self.context(1).to_dict(), "status": "COMPLETED",
                "requestedFromUtc": "2026-08-05T16:30:00+00:00",
                "requestedToUtc": "2026-08-05T16:30:00+00:00",
            }
            (run_dir / "run_metadata.json").write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, "INTERRUPTED"):
                scanner_module.load_batch_resume_context(run_dir, self.context(1).server_time_ms)
            metadata.update({"mode": "HISTORICAL", "status": "FAILED"})
            (run_dir / "run_metadata.json").write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, "BATCH_HISTORICAL"):
                scanner_module.load_batch_resume_context(run_dir, self.context(1).server_time_ms)

    def test_resume_cli_dispatches_to_same_run_directory(self):
        context = self.context(1)
        run_dir = Path("/tmp/existing-batch-run")
        with patch("main.get_server_time", return_value=context.server_time_ms), \
             patch("main.load_batch_resume_context", return_value=(context, run_dir, {})) as loader, \
             patch("main.run_batch_historical", return_value=0) as runner, \
             redirect_stdout(StringIO()):
            code = scanner_main(["--resume", str(run_dir)])
        self.assertEqual(code, 0)
        loader.assert_called_once_with(str(run_dir), context.server_time_ms)
        runner.assert_called_once_with(
            context, resume_directory=run_dir, enable_tp_sl=True,
            enable_post_entry_collection=True,
        )

    def test_failed_point_checkpoint_is_valid_jsonl(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            root = Path(temporary) / "runs"
            self.run_patched(root, self.context(2), side_effect=[RuntimeError("first"), self.snapshot()])
            lines = (next(root.iterdir()) / "timeline.jsonl").read_text().splitlines()
            rows = [json.loads(line) for line in lines]
        self.assertEqual([row["status"] for row in rows], ["FAILED", "COMPLETED"])
        self.assertEqual(len({row["effectiveTimeUtc"] for row in rows}), 2)

    def test_resume_preserves_signal_id_and_lifecycle_continuity(self):
        first, second = lifecycle_item(), lifecycle_item(score=61, signal_candle_close_time=3_999)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            self.run_patched(root, self.context(2), side_effect=[self.snapshot([first]), KeyboardInterrupt()])
            run_dir = next(root.iterdir())
            initial = json.loads((run_dir / "lifecycle_history.json").read_text())["signals"][0]["signalId"]
            self.run_patched(root, self.context(2), return_value=self.snapshot([second]), resume=run_dir)
            history = json.loads((run_dir / "lifecycle_history.json").read_text())["signals"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["signalId"], initial)
        self.assertEqual([event["event"] for event in history[0]["events"]], ["NEW", "UNCHANGED"])

    def test_partial_timeline_raw_result_survives_rebuild_disk_resume_and_new_point(self):
        first = lifecycle_item(status="CONFIRMED", score=80, data_quality="COMPLETE")
        second = lifecycle_item(
            status="WATCH", score=50, setup="MOMENTUM_BELOW_RESISTANCE",
            data_quality="PARTIAL", signal_candle_close_time=3_999,
        )
        second.update({
            "positioningScenario": "WEAK_PARTICIPATION",
            "scoreBreakdown": {"rawScore": 50}, "labels": ["DATA_INCOMPLETE"],
            "warnings": ["Spot catalog unavailable"],
        })
        timeline = [
            {"effectiveTimeUtc": "2026-08-05T16:30:00+00:00", "status": "COMPLETED",
             "matchedResults": [first], "uncertainSymbols": [], "lifecycleEvents": []},
            {"effectiveTimeUtc": "2026-08-05T16:45:00+00:00", "status": "COMPLETED",
             "matchedResults": [second], "uncertainSymbols": [], "lifecycleEvents": []},
        ]
        original_matched_results = copy.deepcopy(
            [row["matchedResults"] for row in timeline]
        )
        _, history = scanner_module.rebuild_batch_lifecycle(timeline)
        raw = timeline[1]["matchedResults"][0]
        self.assertEqual((raw["signalStatus"], raw["score"]), ("WATCH", 50))
        self.assertEqual([row["matchedResults"] for row in timeline], original_matched_results)
        self.assertEqual((history["signals"][0]["latestSignalStatus"],
                          history["signals"][0]["latestScore"]), ("CONFIRMED", 80))
        lifecycle_raw = timeline[1]["lifecycleResults"][0]["rawEvaluation"]
        self.assertEqual((lifecycle_raw["signalStatus"], lifecycle_raw["score"]),
                         ("WATCH", 50))

        scanner_module.rebuild_batch_lifecycle(timeline)
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            scanner_module.write_timeline_checkpoint(run_dir, timeline)
            restored = scanner_module.read_timeline(run_dir / "timeline.jsonl")
        scanner_module.rebuild_batch_lifecycle(restored)
        restored.append({
            "effectiveTimeUtc": "2026-08-05T17:00:00+00:00", "status": "COMPLETED",
            "matchedResults": [], "uncertainSymbols": [], "lifecycleEvents": [],
        })
        _, resumed_history = scanner_module.rebuild_batch_lifecycle(restored)
        restored_raw = restored[1]["matchedResults"][0]
        self.assertEqual((restored_raw["signalStatus"], restored_raw["score"]), ("WATCH", 50))
        restored_lifecycle_raw = restored[1]["lifecycleResults"][0]["rawEvaluation"]
        self.assertEqual((restored_lifecycle_raw["signalStatus"],
                          restored_lifecycle_raw["score"]), ("WATCH", 50))
        self.assertEqual((resumed_history["signals"][0]["latestSignalStatus"],
                          resumed_history["signals"][0]["latestScore"]), ("CONFIRMED", 80))
        self.assertEqual([row["matchedResults"] for row in restored[:2]],
                         original_matched_results)

    def test_interrupted_resume_matches_uninterrupted_summary(self):
        first = lifecycle_item(status="CONFIRMED", score=80, data_quality="COMPLETE")
        first.update({"scoreBreakdown": {"rawScore": 80}, "labels": [], "warnings": []})
        partial = lifecycle_item(status="WATCH", score=50, data_quality="PARTIAL",
                                 signal_candle_close_time=3_999)
        partial.update({"positioningScenario": "WEAK_PARTICIPATION",
                        "scoreBreakdown": {"rawScore": 50},
                        "labels": ["DATA_INCOMPLETE"], "warnings": ["partial"]})
        snapshots = [self.snapshot([first]), self.snapshot([partial])]
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()), \
             patch(
                 "main.evaluate_tp_sl_simulation_sets",
                 side_effect=noop_tp_sl_evaluator,
             ), patch(
                 "main.get_evaluation_candles",
                 return_value=[],
             ):
            full_root = Path(temporary) / "full"
            self.run_patched(full_root, self.context(2), side_effect=copy.deepcopy(snapshots))
            full_dir = next(full_root.iterdir())
            interrupted_root = Path(temporary) / "resumed"
            self.run_patched(interrupted_root, self.context(2), side_effect=[copy.deepcopy(snapshots[0]), KeyboardInterrupt()])
            resumed_dir = next(interrupted_root.iterdir())
            self.run_patched(interrupted_root, self.context(2), return_value=copy.deepcopy(snapshots[1]), resume=resumed_dir)
            full_summary = json.loads((full_dir / "backtest_summary.json").read_text())
            resumed_summary = json.loads((resumed_dir / "backtest_summary.json").read_text())
            full_timeline = scanner_module.read_timeline(full_dir / "timeline.jsonl")
            resumed_timeline = scanner_module.read_timeline(resumed_dir / "timeline.jsonl")
            full_store = scanner_module.ResearchPayloadStore(full_dir, create=False)
            resumed_store = scanner_module.ResearchPayloadStore(resumed_dir, create=False)
            full_history = materialize_lifecycle_tree(
                json.loads((full_dir / "lifecycle_history.json").read_text()),
                full_store,
            )
            resumed_history = materialize_lifecycle_tree(
                json.loads((resumed_dir / "lifecycle_history.json").read_text()),
                resumed_store,
            )
            full_long = materialize_lifecycle_tree(
                json.loads((full_dir / "long_lifecycle_history.json").read_text()),
                full_store,
            )
            resumed_long = materialize_lifecycle_tree(
                json.loads((resumed_dir / "long_lifecycle_history.json").read_text()),
                resumed_store,
            )
            full_candidates = materialize_lifecycle_tree(
                scanner_module.load_candidate_variant_artifacts(full_dir), full_store
            )
            resumed_candidates = materialize_lifecycle_tree(
                scanner_module.load_candidate_variant_artifacts(resumed_dir), resumed_store
            )
            full_pareto = materialize_lifecycle_tree(
                scanner_module.load_pareto_artifacts(full_dir), full_store
            )
            resumed_pareto = materialize_lifecycle_tree(
                scanner_module.load_pareto_artifacts(resumed_dir), resumed_store
            )
            full_candidates.pop("root", None)
            resumed_candidates.pop("root", None)
            full_pareto.pop("root", None)
            resumed_pareto.pop("root", None)
            full_pareto.pop("manifest", None)
            resumed_pareto.pop("manifest", None)
            full_snapshots = scanner_module.read_snapshot_outcomes(
                full_dir / "snapshot_outcomes.jsonl",
                payload_store=full_store,
            )
            resumed_snapshots = scanner_module.read_snapshot_outcomes(
                resumed_dir / "snapshot_outcomes.jsonl",
                payload_store=resumed_store,
            )
            full_lifecycle_tp_sl = scanner_module.read_tp_sl_simulations(
                full_dir / "lifecycle_tp_sl_simulations.jsonl",
                payload_store=full_store,
            )
            resumed_lifecycle_tp_sl = scanner_module.read_tp_sl_simulations(
                resumed_dir / "lifecycle_tp_sl_simulations.jsonl",
                payload_store=resumed_store,
            )
            full_snapshot_tp_sl = scanner_module.read_tp_sl_simulations(
                full_dir / "snapshot_tp_sl_simulations.jsonl",
                payload_store=full_store,
            )
            resumed_snapshot_tp_sl = scanner_module.read_tp_sl_simulations(
                resumed_dir / "snapshot_tp_sl_simulations.jsonl",
                payload_store=resumed_store,
            )
        self.assertEqual(full_summary, resumed_summary)
        fields = ("signalStatus", "score", "setupType", "positioningScenario",
                  "dataQuality", "rawEvaluation", "scoreBreakdown", "labels", "warnings")
        full_raw = [{field: row["matchedResults"][0].get(field) for field in fields}
                    for row in full_timeline]
        resumed_raw = [{field: row["matchedResults"][0].get(field) for field in fields}
                       for row in resumed_timeline]
        self.assertEqual(full_raw, resumed_raw)
        self.assertEqual((full_raw[1]["signalStatus"], full_raw[1]["score"]), ("WATCH", 50))
        self.assertEqual(full_timeline[1]["lifecycleResults"],
                         resumed_timeline[1]["lifecycleResults"])
        self.assertEqual(full_timeline[1]["lifecycleResults"][0]["rawEvaluation"]["score"], 50)
        self.assertEqual(full_history, resumed_history)
        self.assertEqual(full_long, resumed_long)
        self.assertEqual(full_candidates, resumed_candidates)
        self.assertEqual(full_pareto, resumed_pareto)
        self.assertEqual(full_snapshots, resumed_snapshots)
        self.assertEqual(full_lifecycle_tp_sl, resumed_lifecycle_tp_sl)
        self.assertEqual(full_snapshot_tp_sl, resumed_snapshot_tp_sl)

    def test_resume_progress_preserves_elapsed_and_previous_average(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            self.run_patched(
                root, self.context(2), side_effect=[self.snapshot(), KeyboardInterrupt()]
            )
            run_dir = next(root.iterdir())
            progress_path = run_dir / "progress.json"
            progress = json.loads(progress_path.read_text())
            progress.update({
                "elapsedSeconds": 120.0,
                "averagePointDurationSeconds": 40.0,
                "successfulPointDurationTotalSeconds": 40.0,
                "successfulPointDurationCount": 1,
            })
            progress_path.write_text(json.dumps(progress))
            written_progress = []
            original_write = scanner_module.write_json_file
            def capture(path, data):
                if path.name == "progress.json":
                    written_progress.append(copy.deepcopy(data))
                original_write(path, data)
            # Finalization stages may add timing probes without changing the
            # elapsed-time contract under test. Keep the clock at the final
            # value after the point-level measurements instead of coupling
            # this regression to an exact internal call count.
            monotonic_values = iter([0, 0, 0, 0, 30, 30, 30] + [30] * 20)
            with patch("main.time.monotonic", side_effect=lambda: next(monotonic_values)), \
                 patch("main.write_json_file", side_effect=capture):
                code, runner = self.run_patched(root, self.context(2), resume=run_dir)
            final_progress = json.loads(progress_path.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(runner.call_count, 1)
        self.assertAlmostEqual(final_progress["elapsedSeconds"], 150.0)
        self.assertAlmostEqual(final_progress["averagePointDurationSeconds"], 35.0)
        self.assertTrue(any(item["estimatedRemainingSeconds"] == 40.0
                            for item in written_progress if item["status"] == "RUNNING"))

    def test_live_mode_ignores_batch_lock(self):
        event_counts = {name: 0 for name in ("NEW", "UPDATED", "UPGRADED", "DOWNGRADED", "UNCHANGED", "EXPIRED")}
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"; root.mkdir()
            (root / ".batch.lock").write_text(json.dumps({"pid": os.getpid()}))
            with patch("main.BACKTEST_RUNS_PATH", root), patch("main.get_server_time", return_value=self.context(1).server_time_ms), \
                 patch("main.get_active_symbols", return_value=set()), patch("main.get_all_tickers", side_effect=[[], []]), \
                 patch("main.get_all_funding_rates", return_value={}), patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.update_signal_lifecycle", return_value=event_counts), \
                 patch("main.update_pending_outcomes", return_value={"evaluatedHorizons":0,"completedSignals":0,"pendingSignals":0,"failedSymbols":0}), \
                 patch("main.write_results_json"), redirect_stdout(StringIO()):
                code = scanner_main([])
        self.assertEqual(code, 0)

    def test_batch_does_not_mutate_live_files_and_writes_five_artifacts(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            directory = Path(temporary); root = directory / "runs"
            live_paths = [directory / name for name in ("state.json", "history.json", "results.json")]
            for index, path in enumerate(live_paths):
                path.write_bytes(f"live-{index}".encode())
            before = [path.read_bytes() for path in live_paths]
            with patch.multiple("main", STATE_PATH=live_paths[0], HISTORY_PATH=live_paths[1], RESULTS_PATH=live_paths[2]):
                self.run_patched(root, self.context(1))
            run_dir = next(root.iterdir())
            self.assertEqual(before, [path.read_bytes() for path in live_paths])
            self.assertEqual({path.name for path in run_dir.iterdir()}, {
                "run_metadata.json", "timeline_journal.jsonl",
                "point_checkpoint_metrics.jsonl", ".timeline_journal.lock",
                "timeline.jsonl.zst", "lifecycle_history.json",
                "long_lifecycle_history.json",
                "role_policy_observations.jsonl",
                "role_policy_episodes.jsonl",
                "role_policy_counterfactual_outcomes.jsonl",
                "role_policy_validation.json",
                "backtest_summary.json", "progress.json",
                "snapshot_outcomes.jsonl.zst", "snapshot_outcome_summary.json",
                "lifecycle_tp_sl_simulations.jsonl.zst",
                "snapshot_tp_sl_simulations.jsonl.zst",
                "tp_sl_simulation_summary.json",
                "candidate_variants",
                "pareto_selection",
                "movement_viability",
                "mfe_path",
                "research_payload_store",
                "manifest",
                "summaries",
            })
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["artifactCatalog"]["manifestSchemaVersion"], "1.0")
            self.assertEqual(metadata["artifactCatalog"]["artifactLayoutVersion"], "1.1")
            self.assertEqual(
                metadata["finalization"]["stages"]["PHASE_0_ARTIFACT_SEAL"]["status"],
                "COMPLETED",
            )
            self.assertTrue((run_dir / "manifest" / "ARTIFACT_MANIFEST.json").exists())
            self.assertTrue((run_dir / "summaries" / "ARTIFACT_SIZE_REPORT.json").exists())
            variant_root = run_dir / "candidate_variants"
            self.assertTrue((variant_root / "manifest.json").exists())
            self.assertTrue((variant_root / "timeline.jsonl").exists())
            self.assertTrue((variant_root / "summary.json").exists())


class BatchParallelizationTest(unittest.TestCase):
    def setUp(self):
        self.server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        self.context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC", self.server
        )

    @staticmethod
    def catalog(symbols):
        return [{"symbol": symbol, "contractType": "PERPETUAL", "quoteAsset": "USDT",
                 "marginAsset": "USDT", "onboardDate": 0, "deliveryDate": 0}
                for symbol in symbols]

    @staticmethod
    def ticker(symbol):
        return ({"symbol": symbol, "quoteVolume": "20000000", "lastPrice": "100",
                 "priceChangePercent": "1"}, [symbol])

    @staticmethod
    def result(symbol, *, data_quality="COMPLETE"):
        item = lifecycle_item(status="WATCH", score=60, data_quality=data_quality)
        item.update({"symbol": symbol, "scoreBreakdown": {"rawScore": 60},
                     "labels": [], "warnings": []})
        return item

    def snapshot(self, symbols, config, ticker_side_effect=None,
                 funding_side_effect=None, analysis_side_effect=None,
                 phase_1_side_effect=None, historical_ticker_cache=None,
                 context=None):
        with patch("main.build_historical_ticker",
                   side_effect=ticker_side_effect or (lambda symbol, cutoff: self.ticker(symbol))), \
             patch("main.analyze_symbol_phase_1",
                   side_effect=phase_1_side_effect or
                   (lambda ticker, *args: {"status": "CONTINUE", "context": {}})), \
             patch("main.get_historical_funding_rate",
                   side_effect=funding_side_effect or (lambda symbol, cutoff: 0.0)), \
             patch("main.analyze_symbol",
                   side_effect=analysis_side_effect or
                   (lambda ticker, *args: self.result(ticker["symbol"]))):
            return run_historical_snapshot(
                context or self.context, futures_catalog=self.catalog(symbols),
                spot_symbols_cache=set(), spot_catalog_available=True,
                worker_config=config,
                historical_ticker_cache=historical_ticker_cache,
            )

    def test_hourly_ticker_cache_reuses_same_hour_without_result_drift(self):
        calls = []

        def ticker(symbol, cutoff):
            calls.append((symbol, cutoff))
            return self.ticker(symbol)

        cache = {}
        config = scanner_module.HistoricalWorkerConfig(2, 1, 1)
        first = self.snapshot(
            ["AUSDT", "BUSDT"], config,
            ticker_side_effect=ticker, historical_ticker_cache=cache,
        )
        second_context = build_analysis_context(
            "2026-08-05T16:45:00+00:00", "UTC", self.server
        )
        second = self.snapshot(
            ["AUSDT", "BUSDT"], config, ticker_side_effect=ticker,
            historical_ticker_cache=cache, context=second_context,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(first["results"], second["results"])
        self.assertEqual(len(cache), 2)
        third_context = build_analysis_context(
            "2026-08-05T17:00:00+00:00", "UTC", self.server
        )
        self.snapshot(
            ["AUSDT", "BUSDT"], config, ticker_side_effect=ticker,
            historical_ticker_cache=cache, context=third_context,
        )
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(cache), 2)

    @staticmethod
    def concurrent_probe(parties=2):
        lock = threading.Lock()
        release = threading.Event()
        state = {"current": 0, "maximum": 0}
        def enter():
            with lock:
                state["current"] += 1
                state["maximum"] = max(state["maximum"], state["current"])
                if state["current"] >= parties:
                    release.set()
            release.wait(1)
        def leave():
            with lock:
                state["current"] -= 1
        return state, enter, leave

    def test_historical_ticker_stage_runs_in_parallel(self):
        state, enter, leave = self.concurrent_probe()
        def ticker(symbol, cutoff):
            enter()
            try:
                return self.ticker(symbol)
            finally:
                leave()
        self.snapshot(
            ["AUSDT", "BUSDT"],
            scanner_module.HistoricalWorkerConfig(2, 1, 1),
            ticker_side_effect=ticker,
        )
        self.assertEqual(state["maximum"], 2)

    def test_funding_stage_runs_in_parallel(self):
        state, enter, leave = self.concurrent_probe()
        def funding(symbol, cutoff):
            enter()
            try:
                return 0.0
            finally:
                leave()
        self.snapshot(
            ["AUSDT", "BUSDT"],
            scanner_module.HistoricalWorkerConfig(1, 2, 1),
            funding_side_effect=funding,
        )
        self.assertEqual(state["maximum"], 2)

    def test_detailed_analysis_stage_runs_in_parallel(self):
        state, enter, leave = self.concurrent_probe()
        def analyze(ticker, *args):
            enter()
            try:
                return self.result(ticker["symbol"])
            finally:
                leave()
        self.snapshot(
            ["AUSDT", "BUSDT"],
            scanner_module.HistoricalWorkerConfig(1, 1, 2),
            analysis_side_effect=analyze,
        )
        self.assertEqual(state["maximum"], 2)

    def test_worker_config_enforces_positive_safe_limits(self):
        self.assertEqual(scanner_module.build_historical_worker_config(1, 4, 16).to_dict(), {
            "tickerWorkers": 1, "fundingWorkers": 4, "analysisWorkers": 16,
        })
        for values in ((0, 1, 1), (1, 17, 1), (1, 1, -1)):
            with self.assertRaises(ValueError):
                scanner_module.build_historical_worker_config(*values)
        with self.assertRaises(ValueError):
            self.snapshot(["AUSDT"], scanner_module.HistoricalWorkerConfig(17, 1, 1))

    def test_endpoint_semaphore_caps_http_concurrency(self):
        state, enter, leave = self.concurrent_probe(parties=2)
        class Response:
            status_code, headers = 200, {}
            def raise_for_status(self):
                return None
            def json(self):
                return []
        class Session:
            def get(self, *args, **kwargs):
                enter()
                try:
                    return Response()
                finally:
                    leave()
        with patch("main.KLINE_SEMAPHORE", threading.BoundedSemaphore(2)), \
             patch("main.get_session", return_value=Session()):
            with scanner_module.ThreadPoolExecutor(max_workers=7) as executor:
                futures = [executor.submit(
                    scanner_module.get_json, scanner_module.FUTURES_BASE_URL,
                    "/fapi/v1/klines", {"symbol": str(index), "interval": "15m"}
                ) for index in range(6)]
                for future in futures:
                    future.result()
        self.assertEqual(state["maximum"], 2)
        self.assertIs(scanner_module.endpoint_semaphore(
            scanner_module.FUTURES_BASE_URL, "/fapi/v1/fundingRate"),
            scanner_module.FUNDING_SEMAPHORE)
        self.assertIs(scanner_module.endpoint_semaphore(
            scanner_module.FUTURES_BASE_URL, "/futures/data/openInterestHist"),
            scanner_module.OI_SEMAPHORE)
        self.assertIs(scanner_module.endpoint_semaphore(
            scanner_module.SPOT_BASE_URL, "/api/v3/klines"),
            scanner_module.SPOT_SEMAPHORE)

    def test_single_ticker_failure_does_not_stop_other_symbols(self):
        def ticker(symbol, cutoff):
            if symbol == "AUSDT":
                raise RuntimeError("ticker failed")
            return self.ticker(symbol)
        snapshot = self.snapshot(
            ["AUSDT", "BUSDT"], scanner_module.HistoricalWorkerConfig(2, 1, 1),
            ticker_side_effect=ticker,
        )
        self.assertEqual(snapshot["failedSymbols"], 1)
        self.assertEqual([item["symbol"] for item in snapshot["results"]], ["BUSDT"])

    def test_funding_failure_marks_only_affected_symbol_partial(self):
        observed = {}
        def funding(symbol, cutoff):
            if symbol == "AUSDT":
                raise RuntimeError("funding failed")
            return 0.0
        def analyze(ticker, funding_value, cutoff, scanned_at, spot_symbols,
                    funding_available, *args):
            observed[ticker["symbol"]] = (funding_value, funding_available)
            return self.result(
                ticker["symbol"], data_quality="COMPLETE" if funding_available else "PARTIAL"
            )
        snapshot = self.snapshot(
            ["AUSDT", "BUSDT"], scanner_module.HistoricalWorkerConfig(2, 2, 2),
            funding_side_effect=funding, analysis_side_effect=analyze,
        )
        quality = {item["symbol"]: item["dataQuality"] for item in snapshot["results"]}
        self.assertEqual(observed["AUSDT"], (None, False))
        self.assertEqual(observed["BUSDT"], (0.0, True))
        self.assertEqual(quality, {"AUSDT": "PARTIAL", "BUSDT": "COMPLETE"})

    def test_parallel_and_sequential_raw_results_are_equal(self):
        symbols = ["CUSDT", "AUSDT", "BUSDT"]
        sequential = self.snapshot(
            symbols, scanner_module.HistoricalWorkerConfig(1, 1, 1)
        )
        parallel = self.snapshot(
            symbols, scanner_module.HistoricalWorkerConfig(3, 3, 3)
        )
        self.assertEqual(sequential["results"], parallel["results"])
        for field in ("activeSymbols", "matchedSymbols", "watchSymbols", "confirmedSymbols"):
            self.assertEqual(sequential["summary"][field], parallel["summary"][field])
        for field in ("tickerStageDurationSeconds", "phase1StageDurationSeconds", "fundingStageDurationSeconds",
                      "analysisStageDurationSeconds"):
            self.assertIn(field, parallel["summary"])
            self.assertGreaterEqual(parallel["summary"][field], 0)

    def test_parallel_and_sequential_lifecycle_are_equal(self):
        symbols = ["CUSDT", "AUSDT", "BUSDT"]
        snapshots = [
            self.snapshot(symbols, scanner_module.HistoricalWorkerConfig(1, 1, 1)),
            self.snapshot(symbols, scanner_module.HistoricalWorkerConfig(3, 3, 3)),
        ]
        histories = []
        for snapshot in snapshots:
            timeline = [{"effectiveTimeUtc": self.context.effective_time_utc.isoformat(),
                         "status": "COMPLETED", "matchedResults": snapshot["results"],
                         "uncertainSymbols": [], "lifecycleEvents": []}]
            _, history = scanner_module.rebuild_batch_lifecycle(timeline)
            histories.append(history)
        self.assertEqual(histories[0], histories[1])

    def test_batch_points_remain_sequential(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T17:00:00+00:00",
            "15m", "UTC", self.server,
        )
        seen = []
        empty = {"summary": {"matchedSymbols": 0}, "rejectionSummary": {}, "results": [],
                 "uncertainSymbols": set(), "failedSymbols": 0}
        with TemporaryDirectory() as temporary, patch("main.BACKTEST_RUNS_PATH", Path(temporary) / "runs"), \
             patch("main.get_exchange_symbols", return_value=[]), patch("main.get_spot_symbols", return_value=set()), \
             patch("main.evaluate_historical_outcomes", side_effect=lambda signals, cutoff: historical_outcome_summary(signals)), \
             patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator), \
             patch("main.run_historical_snapshot", side_effect=lambda context, **kwargs: (seen.append(context.effective_time_utc) or copy.deepcopy(empty))), \
             redirect_stdout(StringIO()):
            self.assertEqual(run_batch_historical(batch_context, enable_post_entry_collection=False), 0)
        self.assertEqual(seen, list(batch_context.effective_times_utc))

    def test_final_result_order_is_deterministic(self):
        snapshot = self.snapshot(
            ["CUSDT", "AUSDT", "BUSDT"],
            scanner_module.HistoricalWorkerConfig(3, 3, 3),
        )
        self.assertEqual([item["symbol"] for item in snapshot["results"]],
                         ["AUSDT", "BUSDT", "CUSDT"])

    def test_keyboard_interrupt_shuts_down_stage_executor(self):
        def ticker(symbol, cutoff):
            if symbol == "AUSDT":
                raise KeyboardInterrupt()
            return self.ticker(symbol)
        with self.assertRaises(KeyboardInterrupt):
            self.snapshot(
                ["AUSDT", "BUSDT"], scanner_module.HistoricalWorkerConfig(2, 1, 1),
                ticker_side_effect=ticker,
            )
        self.assertFalse(any(thread.name.startswith("historical-ticker")
                             for thread in threading.enumerate()))

    def test_controlled_pool_cancels_pending_futures_on_interrupt(self):
        executor = unittest.mock.Mock()
        with patch("main.ThreadPoolExecutor", return_value=executor):
            with self.assertRaises(KeyboardInterrupt):
                with scanner_module.controlled_thread_pool(2, "test-pool"):
                    raise KeyboardInterrupt()
        executor.shutdown.assert_called_once_with(wait=True, cancel_futures=True)

    def test_batch_metadata_contains_workers_and_endpoint_limits(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", self.server,
        )
        config = scanner_module.HistoricalWorkerConfig(2, 3, 4)
        empty = {"summary": {"matchedSymbols": 0}, "rejectionSummary": {}, "results": [],
                 "uncertainSymbols": set(), "failedSymbols": 0}
        with TemporaryDirectory() as temporary, patch("main.BACKTEST_RUNS_PATH", Path(temporary) / "runs"), \
             patch("main.get_exchange_symbols", return_value=[]), patch("main.get_spot_symbols", return_value=set()), \
             patch("main.run_historical_snapshot", return_value=empty), redirect_stdout(StringIO()):
            self.assertEqual(run_batch_historical(batch_context, worker_config=config, enable_post_entry_collection=False), 0)
            metadata = json.loads((next((Path(temporary) / "runs").iterdir()) / "run_metadata.json").read_text())
            summary = json.loads((next((Path(temporary) / "runs").iterdir()) / "backtest_summary.json").read_text())
        self.assertEqual((metadata["tickerWorkers"], metadata["fundingWorkers"],
                          metadata["analysisWorkers"]), (2, 3, 4))
        self.assertEqual(metadata["endpointConcurrency"], {
            "klines": 8, "funding": 4, "openInterest": 6, "spot": 4,
        })
        for field in ("tickerStageDurationSeconds", "phase1StageDurationSeconds", "fundingStageDurationSeconds",
                      "analysisStageDurationSeconds"):
            self.assertIn(field, summary)

    def test_invalid_worker_cli_values_are_rejected_before_api_calls(self):
        with patch("main.get_server_time") as server_time, redirect_stderr(StringIO()):
            self.assertEqual(scanner_main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:30:00+00:00", "--step", "15m",
                "--ticker-workers", "17", "--dataset-role", "CONTROL",
            ]), 1)
        server_time.assert_not_called()

    def test_pre_entry_finalization_promotes_enriched_canonical_lifecycle(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            output_dir = run_dir / "research_market_context"
            output_dir.mkdir()
            enriched = {
                "signals": [{
                    "signalId": "S1",
                    "initialSnapshot": {"marketMedianRvol15m": 2.5},
                }],
            }
            (output_dir / "lifecycle_history_pre_entry_context.json").write_text(
                json.dumps(enriched), encoding="utf-8"
            )
            (run_dir / "run_metadata.json").write_text(
                json.dumps({"datasetRole": "UNTOUCHED_VALIDATION"}), encoding="utf-8"
            )
            result = {"manifest": {
                "status": "COMPLETE",
                "analysisVersion": "test",
                "candidateCount": 1,
                "preEntryContextBoundLifecycleCount": 1,
                "preEntryBindingEnabled": True,
                "universeRegistry": {},
            }}
            with patch("market_breadth.run_analysis", return_value=result) as analysis:
                finalized = _ORIGINAL_RUN_PRE_ENTRY_MARKET_CONTEXT(run_dir)
            canonical = json.loads(
                (run_dir / "lifecycle_history.json").read_text(encoding="utf-8")
            )
        self.assertEqual(canonical, enriched)
        self.assertTrue(finalized["canonicalLifecyclePromoted"])
        self.assertTrue(finalized["preEntryBindingEnabled"])
        self.assertTrue(analysis.call_args.kwargs["enable_pre_entry_binding"])

    def test_market_context_finalization_does_not_promote_genesis_overlay_for_control_role(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            output_dir = run_dir / "research_market_context"
            output_dir.mkdir()
            (run_dir / "run_metadata.json").write_text(
                json.dumps({"datasetRole": "CONTROL"}), encoding="utf-8"
            )
            result = {"manifest": {
                "status": "COMPLETE",
                "analysisVersion": "2.5",
                "canonicalMarketContextSchemaVersion": "1.0",
                "candidateCount": 0,
                "preEntryContextBoundLifecycleCount": 0,
                "marketContextRequestCount": 0,
                "cacheHitCount": 0,
                "cacheMissCount": 0,
                "preEntryBindingEnabled": False,
                "universeRegistry": {},
            }}
            with patch("market_breadth.run_analysis", return_value=result) as analysis:
                finalized = _ORIGINAL_RUN_PRE_ENTRY_MARKET_CONTEXT(run_dir)
            self.assertFalse((run_dir / "lifecycle_history.json").exists())
            self.assertFalse(finalized["canonicalLifecyclePromoted"])
            self.assertFalse(finalized["preEntryBindingEnabled"])
            self.assertEqual(finalized["datasetRole"], "CONTROL")
            self.assertFalse(analysis.call_args.kwargs["enable_pre_entry_binding"])
            for name in (
                "candidate_context_features.jsonl",
                "candidate_context_features.csv",
                "hypothesis_summary.json",
                "lifecycle_history_pre_entry_context.json",
            ):
                self.assertFalse((output_dir / name).exists())

    def test_batch_dataset_role_is_required_before_api_calls(self):
        with patch("main.get_server_time") as server_time, redirect_stderr(StringIO()):
            self.assertEqual(scanner_main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:30:00+00:00", "--step", "15m",
            ]), 1)
        server_time.assert_not_called()

    def test_untouched_validation_requires_git_lineage_before_api_calls(self):
        with patch("main.get_code_commit_sha", return_value=None), \
             patch("main.get_server_time") as server_time, \
             redirect_stderr(StringIO()):
            self.assertEqual(scanner_main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:30:00+00:00", "--step", "15m",
                "--dataset-role", "UNTOUCHED_VALIDATION",
            ]), 1)
        server_time.assert_not_called()

    def test_untouched_validation_rejects_dirty_tree_before_api_calls(self):
        with patch("main.get_code_commit_sha", return_value="a" * 40), \
             patch("main.get_working_tree_dirty", return_value=True), \
             patch("main.get_server_time") as server_time, \
             redirect_stderr(StringIO()):
            self.assertEqual(scanner_main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:30:00+00:00", "--step", "15m",
                "--dataset-role", "UNTOUCHED_VALIDATION",
            ]), 1)
        server_time.assert_not_called()

    def test_smoke_integrity_role_reaches_batch_runner_with_clean_lineage(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", self.server,
        )
        with patch("main.get_code_commit_sha", return_value="a" * 40), \
             patch("main.get_working_tree_dirty", return_value=False), \
             patch("main.get_server_time", return_value=self.server), \
             patch("main.build_batch_analysis_context", return_value=batch_context), \
             patch("main.run_batch_historical", return_value=0) as runner, \
             redirect_stdout(StringIO()):
            code = scanner_main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:30:00+00:00", "--step", "15m",
                "--dataset-role", "SMOKE_INTEGRITY_RERUN",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(
            runner.call_args.kwargs["dataset_role"], "SMOKE_INTEGRITY_RERUN"
        )
        self.assertIn(
            "SMOKE_INTEGRITY_RERUN",
            scanner_module.PRE_ENTRY_CONTEXT_DATASET_ROLES,
        )

    def test_valid_worker_cli_values_reach_batch_runner(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", self.server,
        )
        with patch("main.get_server_time", return_value=self.server), \
             patch("main.build_batch_analysis_context", return_value=batch_context), \
             patch("main.run_batch_historical", return_value=0) as runner, \
             redirect_stdout(StringIO()):
            code = scanner_main([
                "--from", "2026-08-05T16:30:00+00:00",
                "--to", "2026-08-05T16:30:00+00:00", "--step", "15m",
                "--ticker-workers", "2", "--funding-workers", "3",
                "--analysis-workers", "4", "--dataset-role", "CONTROL",
            ])
        self.assertEqual(code, 0)
        config = runner.call_args.kwargs["worker_config"]
        self.assertEqual((config.ticker_workers, config.funding_workers,
                          config.analysis_workers), (2, 3, 4))

    def test_live_mode_does_not_use_batch_worker_pools(self):
        event_counts = {name: 0 for name in
                        ("NEW", "UPDATED", "UPGRADED", "DOWNGRADED", "UNCHANGED", "EXPIRED")}
        with patch("main.get_server_time", return_value=self.server), \
             patch("main.get_active_symbols", return_value=set()), \
             patch("main.get_all_tickers", side_effect=[[], []]), \
             patch("main.get_all_funding_rates", return_value={}), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.update_signal_lifecycle", return_value=event_counts), \
             patch("main.update_pending_outcomes", return_value={"evaluatedHorizons": 0,
                   "completedSignals": 0, "pendingSignals": 0, "failedSymbols": 0}), \
             patch("main.write_results_json"), \
             patch("main.controlled_thread_pool") as controlled_pool, \
             redirect_stdout(StringIO()):
            self.assertEqual(scanner_main([]), 0)
        controlled_pool.assert_not_called()

    def test_single_historical_mode_does_not_use_batch_worker_pools(self):
        with TemporaryDirectory() as temporary, \
             patch("main.HISTORICAL_RUNS_PATH", Path(temporary) / "historical"), \
             patch("main.get_server_time", return_value=self.server), \
             patch("main.get_historical_symbols", return_value=set()), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.evaluate_historical_outcomes",
                   side_effect=lambda signals, cutoff: historical_outcome_summary(signals)), \
             patch("main.controlled_thread_pool") as controlled_pool, \
             redirect_stdout(StringIO()):
            self.assertEqual(scanner_main([
                "--at", "2026-08-05T16:30:00+00:00", "--timezone", "UTC"
            ]), 0)
        controlled_pool.assert_not_called()

    def test_http_session_pool_matches_safe_worker_limit(self):
        with patch("main.THREAD_LOCAL", threading.local()):
            session = scanner_module.get_session()
        self.assertEqual(session.adapters["https://"]._pool_maxsize,
                         scanner_module.MAX_HISTORICAL_WORKERS)


class DeferredExpensiveRequestsTest(unittest.TestCase):
    def setUp(self):
        self.server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        self.context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC", self.server
        )
        self.ticker = {"symbol": "TESTUSDT", "quoteVolume": "20000000",
                       "lastPrice": "102", "priceChangePercent": "2"}
        self.catalog = [{"symbol": "TESTUSDT", "contractType": "PERPETUAL",
                         "quoteAsset": "USDT", "marginAsset": "USDT",
                         "onboardDate": 0, "deliveryDate": 0}]

    @staticmethod
    def hourly(atr=1):
        return {"atr14_1h": atr, "atrPct1h": atr, "smaAtrPct1h": atr,
                "smaAtr14_1h": atr, "ema20_1h": 100, "ema50_1h": 99,
                "trend1h": "BULLISH", "trendScore": 5}

    @staticmethod
    def candles(latest_close=102, latest_volume=30):
        items = []
        for index in range(30):
            item = candle(index * 900_000, 101, 100)
            item[1], item[3], item[6], item[7], item[10] = (
                "100", "99", str(index * 900_000 + 899_999), "10", "6"
            )
            items.append(item)
        items[-5][4] = "100"
        items[-1][2], items[-1][4] = "103", str(latest_close)
        items[-1][7], items[-1][10] = str(latest_volume), str(latest_volume * .6)
        return items

    @staticmethod
    def oi(candles, latest=110):
        end = int(candles[-1][6]) + 1
        return [{"timestamp": end - (4 - index) * 900_000,
                 "sumOpenInterest": str(100 + (latest - 100) * index / 4),
                 "sumOpenInterestValue": str(1000 + index * 25)}
                for index in range(5)]

    def snapshot(self, *, latest_close=102, latest_volume=30, atr=1,
                 hourly_available=True, candles_effect=None,
                 funding_effect=0.0, oi_effect=None, spot_effect=(2.0, "STRONG", 10)):
        candles_15m = (
            self.candles(latest_close, latest_volume)
            if candles_effect is None else copy.deepcopy(candles_effect)
        )
        oi_effect = self.oi(candles_15m) if oi_effect is None else oi_effect
        with patch("main.build_historical_ticker", return_value=(self.ticker, ["hourly"])), \
             patch("main.get_futures_klines", return_value=candles_15m), \
             patch("main.calculate_hourly_metrics", return_value=(
                 self.hourly(atr) if hourly_available else None
             )), \
             patch("main.get_historical_funding_rate", side_effect=funding_effect
                   if isinstance(funding_effect, Exception) else None,
                   return_value=None if isinstance(funding_effect, Exception) else funding_effect) as funding, \
             patch("main.get_open_interest_history", side_effect=oi_effect
                   if isinstance(oi_effect, Exception) else None,
                   return_value=None if isinstance(oi_effect, Exception) else oi_effect) as oi_call, \
             patch("main.spot_confirmation", return_value=spot_effect) as spot:
            output = run_historical_snapshot(
                self.context, futures_catalog=self.catalog,
                spot_symbols_cache={"TESTUSDT"}, spot_catalog_available=True,
                worker_config=scanner_module.HistoricalWorkerConfig(2, 2, 2),
            )
        return output, funding, oi_call, spot

    def test_price_change_rejection_skips_funding_oi_and_spot(self):
        output, funding, oi_call, spot = self.snapshot(latest_close=100.5, latest_volume=30)
        self.assertEqual(output["rejectionSummary"], {"priceChangeTooLow": 1})
        funding.assert_not_called(); oi_call.assert_not_called(); spot.assert_not_called()

    def test_candidate_price_boundary_is_inclusive_at_1_5(self):
        rejected, _, _, _ = self.snapshot(latest_close=101.4999, atr=1.2)
        accepted, _, _, _ = self.snapshot(latest_close=101.5, atr=1.2)
        self.assertEqual(rejected["rejectionSummary"], {"priceChangeTooLow": 1})
        self.assertEqual(accepted["summary"]["matchedSymbols"], 1)

    def test_atr_pct_boundary_is_inclusive_at_1_0(self):
        rejected, funding, oi_call, spot = self.snapshot(
            latest_close=101.7, atr=0.9999,
            oi_effect=RuntimeError("OI bu aşamada çağrılmamalı"),
        )
        accepted, _, _, _ = self.snapshot(latest_close=101.7, atr=1.0)
        self.assertEqual(rejected["rejectionSummary"], {"atrPct1hTooLow": 1})
        self.assertEqual(rejected["summary"]["preOiEligibleSymbols"], 1)
        funding.assert_not_called(); oi_call.assert_not_called(); spot.assert_not_called()
        self.assertEqual(accepted["summary"]["matchedSymbols"], 1)

    def test_normalized_move_gate_remains_independent_of_atr_pct_gate(self):
        rejected, _, oi_call, _ = self.snapshot(
            latest_close=102.0, atr=2.3,
            oi_effect=RuntimeError("OI bu aşamada çağrılmamalı"),
        )
        self.assertEqual(rejected["rejectionSummary"], {"normalizedMoveTooLow": 1})
        oi_call.assert_not_called()

    def test_delayed_price_eligibility_starts_at_first_passing_snapshot(self):
        rejected, _, _, _ = self.snapshot(latest_close=101.3, atr=1.2)
        accepted, _, _, _ = self.snapshot(latest_close=101.6, atr=1.2)
        state, history = {}, {"signals": []}
        first = self.context.effective_time_utc
        apply_lifecycle_step(state, history, [], first, rejected["uncertainSymbols"])
        second = datetime.fromtimestamp(first.timestamp() + 900, timezone.utc)
        events = apply_lifecycle_step(
            state, history, copy.deepcopy(accepted["results"]), second, set()
        )
        self.assertEqual(events[0]["event"], "NEW")
        self.assertEqual(history["signals"][0]["firstSeenAt"], second.isoformat(timespec="seconds"))
        self.assertEqual(
            history["signals"][0]["signalPrice"],
            accepted["results"][0]["analysisPrice"],
        )

    def test_delayed_atr_eligibility_starts_at_first_passing_snapshot(self):
        rejected, _, _, _ = self.snapshot(latest_close=101.8, atr=0.9)
        accepted, _, _, _ = self.snapshot(latest_close=101.8, atr=1.1)
        state, history = {}, {"signals": []}
        first = self.context.effective_time_utc
        apply_lifecycle_step(state, history, [], first, rejected["uncertainSymbols"])
        second = datetime.fromtimestamp(first.timestamp() + 900, timezone.utc)
        events = apply_lifecycle_step(
            state, history, copy.deepcopy(accepted["results"]), second, set()
        )
        self.assertEqual(events[0]["event"], "NEW")
        self.assertEqual(history["signals"][0]["firstSeenAt"], second.isoformat(timespec="seconds"))
        self.assertEqual(
            history["signals"][0]["signalPrice"],
            accepted["results"][0]["analysisPrice"],
        )

    def test_rvol_rejection_skips_funding_oi_and_spot(self):
        output, funding, oi_call, spot = self.snapshot(latest_close=102, latest_volume=10)
        self.assertEqual(output["rejectionSummary"], {"rvolTooLow": 1})
        funding.assert_not_called(); oi_call.assert_not_called(); spot.assert_not_called()

    def test_normalized_move_rejection_skips_funding_oi_and_spot(self):
        output, funding, oi_call, spot = self.snapshot(
            latest_close=102, latest_volume=30, atr=3,
            oi_effect=RuntimeError("OI bu aşamada çağrılmamalı"),
        )
        self.assertEqual(output["rejectionSummary"], {"normalizedMoveTooLow": 1})
        self.assertEqual(output["summary"]["preOiEligibleSymbols"], 1)
        self.assertEqual(output["uncertainSymbols"], set())
        funding.assert_not_called(); oi_call.assert_not_called(); spot.assert_not_called()

    def test_hourly_data_rejection_skips_oi_and_is_definitive(self):
        output, funding, oi_call, spot = self.snapshot(
            hourly_available=False,
            oi_effect=RuntimeError("OI bu aşamada çağrılmamalı"),
        )
        self.assertEqual(output["rejectionSummary"], {"hourlyDataInsufficient": 1})
        self.assertEqual(output["summary"]["preOiEligibleSymbols"], 1)
        self.assertEqual(output["uncertainSymbols"], set())
        funding.assert_not_called(); oi_call.assert_not_called(); spot.assert_not_called()

    def test_normalized_rejection_advances_definitive_lifecycle_absence(self):
        active, _, _, _ = self.snapshot()
        rejected, _, oi_call, _ = self.snapshot(
            atr=3, oi_effect=RuntimeError("OI bu aşamada çağrılmamalı")
        )
        self.assertEqual(rejected["rejectionSummary"], {"normalizedMoveTooLow": 1})
        self.assertEqual(rejected["uncertainSymbols"], set())
        oi_call.assert_not_called()

        state, history = {}, {"signals": []}
        first = self.context.effective_time_utc
        apply_lifecycle_step(state, history, copy.deepcopy(active["results"]), first, set())
        apply_lifecycle_step(
            state, history, [],
            datetime.fromtimestamp(first.timestamp() + 900, timezone.utc),
            rejected["uncertainSymbols"],
        )
        self.assertEqual(history["signals"][0]["missingStepCount"], 1)
        self.assertIn("TESTUSDT", state)
        events = apply_lifecycle_step(
            state, history, [],
            datetime.fromtimestamp(first.timestamp() + 1800, timezone.utc), set(),
        )
        self.assertEqual(events[0]["event"], "EXPIRED")
        self.assertNotIn("TESTUSDT", state)

    def test_phase_one_survivor_calls_funding_oi_and_spot(self):
        output, funding, oi_call, spot = self.snapshot()
        self.assertEqual(output["summary"]["phase1PassedSymbols"], 1)
        funding.assert_called_once(); oi_call.assert_called_once(); spot.assert_called_once()
        self.assertEqual(len(output["results"]), 1)

    def test_funding_failure_continues_as_partial(self):
        output, funding, oi_call, spot = self.snapshot(
            funding_effect=RuntimeError("funding")
        )
        result = output["results"][0]
        self.assertEqual(result["dataQuality"], "PARTIAL")
        self.assertEqual(result["signalStatus"], "WATCH")
        self.assertIn("DATA_INCOMPLETE", result["labels"])
        oi_call.assert_called_once(); spot.assert_called_once()

    def test_oi_failure_is_uncertain_and_does_not_call_spot(self):
        output, funding, oi_call, spot = self.snapshot(
            oi_effect=RuntimeError("oi")
        )
        self.assertEqual(output["results"], [])
        self.assertEqual(output["uncertainSymbols"], {"TESTUSDT"})
        self.assertEqual(output["failedSymbols"], 1)
        funding.assert_called_once(); oi_call.assert_called_once(); spot.assert_not_called()

    def test_futures_15m_failure_is_uncertain_and_never_enters_phase_two(self):
        with patch("main.get_futures_klines", side_effect=RuntimeError("15m")), \
             patch("main.get_open_interest_history") as oi_call, \
             patch("main.spot_confirmation") as spot:
            phase_1 = scanner_module.analyze_symbol_phase_1(
                self.ticker, self.context.effective_time_ms, True, ["hourly"]
            )
            result = analyze_symbol(
                self.ticker, 0.0, self.context.effective_time_ms,
                self.context.effective_time_utc.isoformat(), {"TESTUSDT"},
                True, True, True, ["hourly"], phase_1,
            )
        self.assertEqual(phase_1["status"], "UNCERTAIN")
        self.assertIn("error", result)
        oi_call.assert_not_called(); spot.assert_not_called()

    def test_refactored_result_matches_frozen_expected_fixture(self):
        output, _, _, _ = self.snapshot()
        result = output["results"][0]
        expected = {
            "symbol": "TESTUSDT", "signalStatus": "CONFIRMED", "score": 88,
            "setupType": "BREAKOUT_NOW", "positioningScenario": "FRESH_LONG_MOMENTUM",
            "signalPrice": 102.0, "analysisPrice": 102.0, "dataQuality": "COMPLETE",
        }
        self.assertEqual({field: result[field] for field in expected}, expected)
        self.assertEqual(result["scoreBreakdown"], {
            "liquidity": 4, "normalizedMomentum": 20, "futuresRvol": 16,
            "breakoutFreshness": 15, "trend1h": 5, "spotConfirmation": 10,
            "positioning": 18, "fundingModifier": 0, "riskModifier": 0,
            "rawScore": 88, "maxPossibleScore": 95,
        })
        self.assertEqual(result["warnings"], [])

    def test_lifecycle_and_outcome_contract_remain_unchanged(self):
        output, _, _, _ = self.snapshot()
        item = copy.deepcopy(output["results"][0])
        state, history = {}, {"signals": []}
        events = apply_lifecycle_step(
            state, history, [item], self.context.effective_time_utc, set()
        )
        self.assertEqual(events[0]["event"], "NEW")
        record = history["signals"][0]
        due = record["outcomes"]["15m"]["dueTimeMs"]
        source = outcome_candle(record["signalTimeMs"], 105, 99, 103)
        evaluate_outcome_fields(record, {due: source}, due, "2026-08-05T16:45:00+00:00")
        self.assertEqual(record["outcomes"]["15m"]["status"], "EVALUATED")
        self.assertAlmostEqual(record["outcomes"]["15m"]["returnPct"], 100 / 102)

    def test_103_candidates_only_four_reach_funding_and_oi(self):
        symbols = [f"S{index:03d}USDT" for index in range(103)]
        catalog = [{"symbol": symbol, "contractType": "PERPETUAL", "quoteAsset": "USDT",
                    "marginAsset": "USDT", "onboardDate": 0, "deliveryDate": 0}
                   for symbol in symbols]
        survivors = set(symbols[:4])
        def phase_1(ticker, *args):
            if ticker["symbol"] in survivors:
                return {"status": "CONTINUE", "context": {}}
            return {"status": "REJECTED", "result": {
                "rejected": "priceChangeTooLow", "prefilterPassed": False,
                "hourlyAnalyzed": False,
            }}
        def phase_2(ticker, *args):
            oi_call(ticker["symbol"], 0)
            return {"rejected": "oiUnavailable"}
        with patch("main.build_historical_ticker", side_effect=lambda symbol, cutoff: (
                {"symbol": symbol, "quoteVolume": "20000000", "lastPrice": "1",
                 "priceChangePercent": "1"}, [])), \
             patch("main.analyze_symbol_phase_1", side_effect=phase_1), \
             patch("main.get_historical_funding_rate", return_value=0.0) as funding, \
             patch("main.get_open_interest_history", return_value=[]) as oi_call, \
             patch("main.analyze_symbol", side_effect=phase_2):
            output = run_historical_snapshot(
                self.context, futures_catalog=catalog, spot_symbols_cache=set(),
                spot_catalog_available=True,
                worker_config=scanner_module.HistoricalWorkerConfig(8, 4, 8),
            )
        self.assertEqual(output["summary"]["phase1PassedSymbols"], 4)
        self.assertEqual(output["summary"]["preOiEligibleSymbols"], 4)
        self.assertEqual(funding.call_count, 4)
        self.assertEqual(oi_call.call_count, 4)
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", self.server,
        )
        counts = {field: 0 for field in scanner_module.REQUEST_COUNT_FIELDS}
        counts.update({"fundingRequestCount": 4, "openInterestRequestCount": 4})
        output["summary"]["requestCounts"] = copy.deepcopy(counts)
        summary = build_backtest_summary(
            batch_context, {"signals": []},
            [{"status": "COMPLETED", "summary": output["summary"],
              "matchedResults": []}], 0, historical_outcome_summary([]), counts,
        )
        benchmark = summary["expensiveRequestBenchmark"]
        self.assertEqual(benchmark, {
            "completedPointCount": 1,
            "fundingBaselineRequestCount": 103,
            "openInterestBaselineRequestCount": 4,
            "baselineRequestCount": 107,
            "actualRequestCount": 8,
            "reductionPct": benchmark["reductionPct"],
        })
        self.assertAlmostEqual(benchmark["reductionPct"], 92.5233644859813)

    def test_benchmark_uses_only_completed_point_request_counts(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:45:00+00:00",
            "15m", "UTC", self.server,
        )
        completed_counts = {field: 0 for field in scanner_module.REQUEST_COUNT_FIELDS}
        completed_counts.update({"fundingRequestCount": 4, "openInterestRequestCount": 4})
        failed_counts = {field: 0 for field in scanner_module.REQUEST_COUNT_FIELDS}
        failed_counts.update({"fundingRequestCount": 20, "openInterestRequestCount": 30})
        global_counts = {field: completed_counts[field] + failed_counts[field]
                         for field in scanner_module.REQUEST_COUNT_FIELDS}
        timeline = [
            {"status": "COMPLETED", "matchedResults": [], "summary": {
                "volumeCandidateSymbols": 103, "preOiEligibleSymbols": 4,
                "requestCounts": completed_counts,
            }},
            {"status": "FAILED", "matchedResults": [], "summary": {
                "volumeCandidateSymbols": 999, "preOiEligibleSymbols": 999,
                "requestCounts": failed_counts,
            }},
        ]
        summary = build_backtest_summary(
            batch_context, {"signals": []}, timeline, 1,
            historical_outcome_summary([]), global_counts,
        )
        self.assertEqual(summary["requestCounts"]["fundingRequestCount"], 24)
        self.assertEqual(summary["requestCounts"]["openInterestRequestCount"], 34)
        self.assertEqual(summary["expensiveRequestBenchmark"]["actualRequestCount"], 8)
        self.assertEqual(summary["expensiveRequestBenchmark"]["baselineRequestCount"], 107)

    def test_interrupted_resume_benchmark_does_not_double_count_requests(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:45:00+00:00",
            "15m", "UTC", self.server,
        )
        snapshot_result = {
            "analysisContext": {},
            "summary": {
                "matchedSymbols": 0, "volumeCandidateSymbols": 10,
                "preOiEligibleSymbols": 2,
            },
            "rejectionSummary": {}, "results": [], "uncertainSymbols": set(),
            "failedSymbols": 0,
        }

        def successful_snapshot(*args, **kwargs):
            scanner_module.ACTIVE_REQUEST_METRICS.increment("fundingRequestCount", 4)
            scanner_module.ACTIVE_REQUEST_METRICS.increment("openInterestRequestCount", 2)
            return copy.deepcopy(snapshot_result)

        call_count = 0
        def interrupted_snapshot(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return successful_snapshot()
            scanner_module.ACTIVE_REQUEST_METRICS.increment("fundingRequestCount", 5)
            scanner_module.ACTIVE_REQUEST_METRICS.increment("openInterestRequestCount", 3)
            raise KeyboardInterrupt

        outcomes = lambda signals, cutoff: historical_outcome_summary(signals)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            common = (
                patch("main.BACKTEST_RUNS_PATH", root),
                patch("main.get_exchange_symbols", return_value=[]),
                patch("main.get_spot_symbols", return_value=set()),
                patch("main.evaluate_historical_outcomes", side_effect=outcomes),
                patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator),
            )
            with common[0], common[1], common[2], common[3], common[4], \
                 patch("main.run_historical_snapshot", side_effect=interrupted_snapshot):
                self.assertEqual(run_batch_historical(batch_context, enable_post_entry_collection=False), 130)
            run_dir = next(root.iterdir())
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.evaluate_historical_outcomes", side_effect=outcomes), \
                 patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator), \
                 patch("main.run_historical_snapshot", side_effect=successful_snapshot):
                self.assertEqual(
                    run_batch_historical(batch_context, resume_directory=run_dir, enable_post_entry_collection=False), 0
                )
            summary = json.loads((run_dir / "backtest_summary.json").read_text())

        benchmark = summary["expensiveRequestBenchmark"]
        self.assertEqual(benchmark["completedPointCount"], 2)
        self.assertEqual(benchmark["baselineRequestCount"], 24)
        self.assertEqual(benchmark["actualRequestCount"], 12)
        self.assertEqual(summary["requestCounts"]["fundingRequestCount"], 13)
        self.assertEqual(summary["requestCounts"]["openInterestRequestCount"], 7)

    def test_request_metrics_are_thread_safe_and_classify_endpoints(self):
        metrics = scanner_module.RequestMetrics()
        previous = scanner_module.ACTIVE_REQUEST_METRICS
        scanner_module.ACTIVE_REQUEST_METRICS = metrics
        class Response:
            status_code, headers = 200, {}
            def raise_for_status(self): return None
            def json(self): return []
        try:
            with patch("main.get_session") as session:
                session.return_value.get.return_value = Response()
                calls = [
                    (scanner_module.FUTURES_BASE_URL, "/fapi/v1/klines", {"interval": "1h"}),
                    (scanner_module.FUTURES_BASE_URL, "/fapi/v1/klines", {"interval": "15m"}),
                    (scanner_module.FUTURES_BASE_URL, "/fapi/v1/klines", {"interval": "5m", "startTime": 1}),
                    (scanner_module.FUTURES_BASE_URL, "/fapi/v1/fundingRate", {}),
                    (scanner_module.FUTURES_BASE_URL, "/futures/data/openInterestHist", {}),
                    (scanner_module.SPOT_BASE_URL, "/api/v3/klines", {"interval": "15m"}),
                    (scanner_module.FUTURES_BASE_URL, "/fapi/v1/klines", {"interval": "15m", "startTime": 1}),
                ]
                with scanner_module.ThreadPoolExecutor(max_workers=6) as executor:
                    futures = [executor.submit(scanner_module.get_json, *call) for call in calls]
                    for future in futures: future.result()
        finally:
            scanner_module.ACTIVE_REQUEST_METRICS = previous
        counts = metrics.snapshot()
        for field in ("historicalTickerRequestCount", "futures15mRequestCount",
                      "futures5mRequestCount", "fundingRequestCount",
                      "openInterestRequestCount", "spotKlineRequestCount",
                      "outcomeRequestCount"):
            self.assertEqual(counts[field], 1)
        with scanner_module.ThreadPoolExecutor(max_workers=16) as executor:
            futures = [executor.submit(metrics.increment, "fundingRequestCount")
                       for _ in range(1000)]
            for future in futures:
                future.result()
        self.assertEqual(metrics.snapshot()["fundingRequestCount"], 1001)

    def test_request_counts_are_written_to_all_batch_artifacts(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", self.server,
        )
        empty = {"summary": {"matchedSymbols": 0}, "rejectionSummary": {}, "results": [],
                 "uncertainSymbols": set(), "failedSymbols": 0}
        def snapshot(*args, **kwargs):
            scanner_module.ACTIVE_REQUEST_METRICS.increment("futures15mRequestCount", 3)
            return copy.deepcopy(empty)
        def outcomes(signals, cutoff):
            scanner_module.ACTIVE_REQUEST_METRICS.increment("outcomeRequestCount", 2)
            return historical_outcome_summary(signals)
        with TemporaryDirectory() as temporary, patch("main.BACKTEST_RUNS_PATH", Path(temporary) / "runs"), \
             patch("main.get_exchange_symbols", return_value=[]), patch("main.get_spot_symbols", return_value=set()), \
             patch("main.run_historical_snapshot", side_effect=snapshot), \
             patch("main.evaluate_historical_outcomes", side_effect=outcomes), \
             patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator), \
             redirect_stdout(StringIO()):
            self.assertEqual(run_batch_historical(batch_context, enable_post_entry_collection=False), 0)
            run_dir = next((Path(temporary) / "runs").iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            summary = json.loads((run_dir / "backtest_summary.json").read_text())
            progress = json.loads((run_dir / "progress.json").read_text())
            timeline = scanner_module.read_timeline(run_dir / "timeline.jsonl")
        for artifact in (metadata, summary, progress):
            self.assertEqual(artifact["requestCounts"]["futures15mRequestCount"], 3)
            self.assertEqual(artifact["requestCounts"]["outcomeRequestCount"], 2)
        self.assertEqual(timeline[0]["summary"]["requestCounts"]["futures15mRequestCount"], 3)
        self.assertEqual(timeline[0]["summary"]["requestCounts"]["outcomeRequestCount"], 0)
        self.assertEqual(
            metadata["localRejectionPolicy"], "DEFINITIVE_BEFORE_EXTERNAL_OI"
        )


class VersionedSchemaBaselineTest(unittest.TestCase):
    def setUp(self):
        self.server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        self.context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC", self.server
        )

    @staticmethod
    def empty_snapshot():
        return {
            "analysisContext": {},
            "summary": {
                "matchedSymbols": 0, "volumeCandidateSymbols": 0,
                "preOiEligibleSymbols": 0,
            },
            "rejectionSummary": {}, "results": [], "uncertainSymbols": set(),
            "failedSymbols": 0,
        }

    def test_model_metadata_is_present_in_all_run_types_and_initial_snapshot(self):
        with TemporaryDirectory() as temporary, \
             patch("main.RESULTS_PATH", Path(temporary) / "live.json"):
            scanner_module.write_results_json(
                "2026-08-05T16:30:00+00:00", self.context, {}, {}, []
            )
            live = json.loads((Path(temporary) / "live.json").read_text())
            historical_dir = Path(temporary) / "historical"
            historical_dir.mkdir()
            scanner_module.write_historical_run_artifacts(
                historical_dir, self.context, "2026-08-05T16:30:00+00:00",
                {"matchedSymbols": 0}, {}, [], [], historical_outcome_summary([]),
            )
            historical = json.loads(
                (historical_dir / "run_metadata.json").read_text()
            )

        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", self.server,
        )
        with TemporaryDirectory() as temporary, \
             patch("main.BACKTEST_RUNS_PATH", Path(temporary) / "runs"), \
             patch("main.get_exchange_symbols", return_value=[]), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.run_historical_snapshot", return_value=self.empty_snapshot()), \
             patch("main.evaluate_historical_outcomes",
                   side_effect=lambda signals, cutoff: historical_outcome_summary(signals)), \
             patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator), \
             redirect_stdout(StringIO()):
            self.assertEqual(run_batch_historical(batch_context, enable_post_entry_collection=False), 0)
            run_dir = next((Path(temporary) / "runs").iterdir())
            batch_metadata = json.loads((run_dir / "run_metadata.json").read_text())
            batch_summary = json.loads((run_dir / "backtest_summary.json").read_text())
            timeline = scanner_module.read_timeline(run_dir / "timeline.jsonl")

        for metadata in (live["modelMetadata"], historical["modelMetadata"],
                         batch_metadata["modelMetadata"], batch_summary["modelMetadata"]):
            self.assertEqual(metadata["schemaVersion"], "2.0")
            self.assertEqual(metadata["modelVersion"], "1.4.0")
            self.assertEqual(
                metadata["candidateEligibilityVersion"],
                scanner_module.CANDIDATE_ELIGIBILITY_VERSION,
            )
            self.assertEqual(metadata["decisionMode"], "LEGACY")
            self.assertEqual(len(metadata["configHash"]), 64)
        self.assertEqual(
            timeline[0]["modelMetadataRef"]["configHash"],
            batch_metadata["modelMetadata"]["configHash"],
        )
        initial = build_initial_snapshot(lifecycle_item())
        self.assertEqual(initial["modelMetadataRef"]["schemaVersion"], "2.0")

    def test_config_hash_is_deterministic_and_ignores_worker_settings(self):
        first = scanner_module.build_config_hash()
        second = scanner_module.build_config_hash()
        with patch("main.HISTORICAL_TICKER_WORKERS", 16), \
             patch("main.FUNDING_WORKERS", 15), \
             patch("main.DETAILED_ANALYSIS_WORKERS", 14):
            worker_changed = scanner_module.build_config_hash()
        self.assertEqual(first, second)
        self.assertEqual(first, worker_changed)

    def test_filter_threshold_changes_config_hash(self):
        original = scanner_module.build_config_hash()
        with patch("main.MIN_NORMALIZED_MOVE_ATR",
                   scanner_module.MIN_NORMALIZED_MOVE_ATR + 0.01):
            changed = scanner_module.build_config_hash()
        self.assertNotEqual(original, changed)

    def test_data_window_and_excursion_constants_change_config_hash(self):
        original = scanner_module.build_config_hash()
        with patch("main.OI_WINDOW_MAXIMUM_MINUTES", 66):
            oi_window_changed = scanner_module.build_config_hash()
        with patch("main.MINIMUM_CLOSED_15M_CANDLES", 29):
            minimum_candles_changed = scanner_module.build_config_hash()
        with patch("main.OUTCOME_EXCURSION_HORIZONS_MINUTES", {"1h": 60, "4h": 300}):
            excursion_changed = scanner_module.build_config_hash()
        self.assertNotEqual(original, oi_window_changed)
        self.assertNotEqual(original, minimum_candles_changed)
        self.assertNotEqual(original, excursion_changed)

    def test_feature_ownership_reports_missing_and_unknown_features(self):
        definitions = copy.deepcopy(scanner_module.FEATURE_DEFINITIONS)
        definitions.pop("normalizedMove1h")
        definitions["futureUnknownFeature"] = {
            "owner": "opportunity", "source": "scanner_result",
            "missingPolicy": "UNAVAILABLE",
        }
        report = scanner_module.feature_ownership_report(
            definitions, scanner_module.MODEL_INPUT_FEATURES
        )
        self.assertFalse(report["valid"])
        self.assertIn("normalizedMove1h", scanner_module.MODEL_INPUT_FEATURES)
        self.assertEqual(report["missingFeatures"], ["normalizedMove1h"])
        self.assertEqual(report["unknownFeatures"], ["futureUnknownFeature"])

    def test_unauthorized_dual_feature_ownership_is_rejected(self):
        definitions = copy.deepcopy(scanner_module.FEATURE_DEFINITIONS)
        definitions["normalizedMove1h"]["secondaryOwners"] = ["risk"]
        report = scanner_module.feature_ownership_report(definitions)
        self.assertFalse(report["valid"])
        self.assertTrue(any("izinsiz çift sahiplik" in error
                            for error in report["errors"]))

    def test_secondary_owners_must_be_allowed_unique_and_documented(self):
        definitions = copy.deepcopy(scanner_module.FEATURE_DEFINITIONS)
        definitions["normalizedMove1h"]["secondaryOwners"] = [
            "NOT_AN_ALLOWED_OWNER", "risk", "risk",
        ]
        report = scanner_module.feature_ownership_report(definitions)
        self.assertFalse(report["valid"])
        self.assertTrue(any("geçersiz" in error for error in report["errors"]))
        self.assertTrue(any("birden fazla" in error for error in report["errors"]))
        self.assertTrue(any("izinsiz çift sahiplik" in error for error in report["errors"]))

    def test_feature_ownership_matches_frozen_primary_matrix(self):
        expected = {
            "normalizedMove1h": "opportunity", "relativeVolume15m": "opportunity",
            "breakoutCandleRvol15m": "opportunity", "quoteVolume24h": "opportunity",
            "openInterestChange1hPct": "opportunity", "takerBuyShare1hPct": "opportunity",
            "cvdDeltaRatio1hPct": "opportunity", "breakoutHolding": "setupQuality",
            "breakoutFreshness": "setupQuality", "trend1h": "setupQuality",
            "spotConfirmation": "setupQuality", "positioningScenario": "setupQuality",
            "initialSetupHolding": "setupQuality",
            "latestBreakoutAttemptHolding": "setupQuality",
            "breakoutAttemptCount": "setupQuality", "retestCount": "setupQuality",
            "emaDistanceAtr": "risk", "breakoutExtensionAtr": "risk",
            "fundingRatePct": "risk", "excessVolatilityRisk": "risk",
            "buyerAbsorptionRisk": "risk", "leverageOnlyMove": "risk",
            "dataQuality": "confidence",
            "oiDataAvailable": "confidence", "fundingDataAvailable": "confidence",
            "spotDataAvailable": "confidence", "spotDataQuality": "confidence",
            "timeAlignmentAvailable": "confidence",
            "openInterestWindowMinutes": "confidence",
        }
        self.assertEqual(
            {name: owners[0] for name, owners in scanner_module.FEATURE_OWNERSHIP.items()},
            expected,
        )

    def test_default_feature_ownership_is_complete_and_confidence_is_data_only(self):
        report = scanner_module.feature_ownership_report()
        self.assertEqual(report, {
            "valid": True, "missingFeatures": [], "unknownFeatures": [], "errors": [],
        })
        confidence_features = {
            name for name, definition in scanner_module.FEATURE_DEFINITIONS.items()
            if definition["owner"] == "confidence"
        }
        self.assertTrue(confidence_features)
        self.assertTrue(all(
            scanner_module.FEATURE_DEFINITIONS[name]["source"] == "data_quality"
            for name in confidence_features
        ))
        self.assertFalse(any("lifecycle" in name.lower() or "marketphase" in name.lower()
                             for name in confidence_features))

    def test_commit_sha_failure_is_non_fatal_and_returns_null(self):
        scanner_module.get_code_commit_sha.cache_clear()
        try:
            with patch("main.subprocess.run", side_effect=OSError("git unavailable")):
                metadata = scanner_module.build_model_metadata()
            self.assertIsNone(metadata["codeCommitSha"])
        finally:
            scanner_module.get_code_commit_sha.cache_clear()

    def test_legacy_artifact_normalizes_in_memory_without_rewrite(self):
        legacy = {"summary": {"matchedSymbols": 1}, "results": [{"score": 88}]}
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "legacy.json"
            path.write_text(json.dumps(legacy, separators=(",", ":")), encoding="utf-8")
            before = path.read_bytes()
            loaded = scanner_module.load_json_file(path, {})
            normalized = scanner_module.normalize_artifact_model_metadata(loaded)
            after = path.read_bytes()
        self.assertEqual(before, after)
        self.assertNotIn("modelMetadata", loaded)
        self.assertEqual(normalized["modelMetadata"], {
            "schemaVersion": "1.x-legacy", "modelVersion": "UNKNOWN_LEGACY",
        })

    def test_versioned_metadata_and_ref_artifacts_are_not_legacy_normalized(self):
        full = {"modelMetadata": scanner_module.build_model_metadata(), "summary": {}}
        ref = {"modelMetadataRef": scanner_module.build_model_metadata_ref(), "summary": {}}
        full_normalized = scanner_module.normalize_artifact_model_metadata(full)
        ref_normalized = scanner_module.normalize_artifact_model_metadata(ref)
        self.assertEqual(full_normalized, full)
        self.assertEqual(ref_normalized, ref)
        self.assertNotIn("modelMetadata", ref_normalized)
        self.assertEqual(full["modelMetadata"]["schemaVersion"], "2.0")

    def test_metadata_ref_includes_decision_and_score_versions(self):
        reference = scanner_module.build_model_metadata_ref()
        self.assertEqual(set(reference), {
            "schemaVersion", "modelVersion", "candidateEligibilityVersion",
            "candidateObservationVersion", "prod4ManifestVersion",
            "prod4ManifestHash", "prod4EnforcementSwitchVersion",
            "prod4EnforcementEnabled", "longEligibilityVersion",
            "longLifecycleVersion", "longEntryViewsVersion",
            "longEntryViewsManifestHash", "roleLifecycleKernelVersion",
            "roleLifecycleKernelSemanticManifestHash", "rolePolicyVersion",
            "rolePolicyMode", "rolePolicySemanticManifestHash",
            "rolePolicyEvidenceManifestVersion",
            "rolePolicyEvidenceManifestHash",
            "decisionMode", "legacyScoreVersion",
            "shadowScoreVersion", "opportunityClassificationVersion",
            "marketPhaseVersion", "snapshotOutcomeVersion",
            "tpSlSimulationVersion", "marketStructureIntegrationVersion",
            "marketStructureEngineVersion", "marketStructureSchemaVersion",
            "marketStructureConfigHash", "configHash",
        })

    def test_additive_resume_identity_contract_matches_model_metadata(self):
        metadata = scanner_module.build_model_metadata()
        contract = scanner_module.additive_resume_identity_contract()
        self.assertEqual(set(contract), {
            "candidateObservationVersion",
            "prod4ManifestVersion", "prod4ManifestHash",
            "prod4EnforcementSwitchVersion", "prod4EnforcementEnabled",
            "longEligibilityVersion", "longLifecycleVersion",
            "longEntryViewsVersion", "longEntryViewsManifestHash",
            "roleLifecycleKernelVersion",
            "roleLifecycleKernelSemanticManifestHash",
            "rolePolicyVersion", "rolePolicyMode",
            "rolePolicySemanticManifestHash",
            "rolePolicyEvidenceManifestVersion",
            "rolePolicyEvidenceManifestHash",
        })
        self.assertEqual(
            {field: metadata[field] for field in contract}, contract
        )
        scanner_module.validate_additive_resume_identities(metadata)

    def test_additive_resume_rejects_every_missing_or_mismatched_identity(self):
        metadata = scanner_module.build_model_metadata()
        contract = scanner_module.additive_resume_identity_contract()
        for field in contract:
            with self.subTest(field=field, condition="missing"):
                missing = copy.deepcopy(metadata)
                missing.pop(field)
                with self.assertRaisesRegex(ValueError, field):
                    scanner_module.validate_additive_resume_identities(missing)
            with self.subTest(field=field, condition="mismatch"):
                mismatched = copy.deepcopy(metadata)
                mismatched[field] = f"MISMATCH:{field}"
                with self.assertRaisesRegex(ValueError, field):
                    scanner_module.validate_additive_resume_identities(mismatched)

    def test_additive_resume_rejects_prod4_switch_transition(self):
        metadata = scanner_module.build_model_metadata()
        with patch.object(
            scanner_module,
            "PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED",
            not metadata["prod4EnforcementEnabled"],
        ):
            with self.assertRaisesRegex(ValueError, "prod4EnforcementEnabled"):
                scanner_module.validate_additive_resume_identities(metadata)

    def test_live_output_is_identical_when_model_metadata_is_removed(self):
        expected = {
            "scannedAt": "2026-08-05T16:30:00+00:00",
            "analysisContext": self.context.to_dict(),
            "filters": scan_filters(), "summary": {"matchedSymbols": 0},
            "rejectionSummary": {"normalizedMoveTooLow": 1}, "results": [],
        }
        with TemporaryDirectory() as temporary, \
             patch("main.RESULTS_PATH", Path(temporary) / "scan_results.json"):
            scanner_module.write_results_json(
                expected["scannedAt"], self.context, expected["summary"],
                expected["rejectionSummary"], expected["results"],
            )
            actual = json.loads(
                (Path(temporary) / "scan_results.json").read_text()
            )
        actual.pop("modelMetadata")
        views = actual.pop("views")
        self.assertEqual(views["rawCandidates"]["count"], 0)
        self.assertEqual(views["longEntryResults"]["count"], 0)
        self.assertEqual(views["reverseShortSourceResults"]["count"], 0)
        self.assertEqual(actual, expected)

    def test_live_state_and_history_decisions_are_unchanged(self):
        item = lifecycle_item(status="CONFIRMED", score=81, setup="BREAKOUT_NOW")
        scanned_at = "2026-08-05T16:30:00+00:00"
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            counts = update_signal_lifecycle([item], scanned_at)
            state = json.loads((Path(temporary) / "state.json").read_text())
            history = json.loads((Path(temporary) / "history.json").read_text())
        record = history["signals"][0]
        self.assertEqual(counts["NEW"], 1)
        self.assertEqual(state["TESTUSDT"]["signalStatus"], "CONFIRMED")
        self.assertEqual(state["TESTUSDT"]["score"], 81)
        self.assertEqual(record["initialSignalStatus"], "CONFIRMED")
        self.assertEqual(record["latestSignalStatus"], "CONFIRMED")
        self.assertEqual(record["initialScore"], 81)
        self.assertEqual(record["latestScore"], 81)
        self.assertEqual(record["events"][0]["event"], "NEW")
        self.assertEqual(record["initialSnapshot"]["modelMetadataRef"]["schemaVersion"], "2.0")

    def test_frozen_legacy_baseline_fixture(self):
        fixture = json.loads(
            (Path(__file__).resolve().parent / "fixtures" / "legacy_baseline_v1.json")
            .read_text(encoding="utf-8")
        )
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        output, _, _, _ = helper.snapshot()
        rejected, _, _, _ = helper.snapshot(atr=3)
        result = copy.deepcopy(output["results"][0])
        expected_result = fixture["result"]
        self.assertEqual(output["summary"]["matchedSymbols"], 1)
        self.assertEqual([result["symbol"]], fixture["matchedSymbols"])
        self.assertEqual(
            next(iter(rejected["rejectionSummary"])), fixture["rejectionReason"]
        )
        self.assertEqual(
            {key: result[key] for key in expected_result}, expected_result
        )

        state, history = {}, {"signals": []}
        point = helper.context.effective_time_utc
        rows = []
        for offset in (0, 900):
            point_time = datetime.fromtimestamp(point.timestamp() + offset, timezone.utc)
            items = [copy.deepcopy(result)]
            events = apply_lifecycle_step(state, history, items, point_time, set())
            rows.append({"status": "COMPLETED", "matchedResults": items,
                         "lifecycleEvents": events, "summary": {}})
        for offset in (1800, 2700):
            point_time = datetime.fromtimestamp(point.timestamp() + offset, timezone.utc)
            events = apply_lifecycle_step(state, history, [], point_time, set())
            rows.append({"status": "COMPLETED", "matchedResults": [],
                         "lifecycleEvents": events, "summary": {}})
        record = history["signals"][0]
        due = record["outcomes"]["15m"]["dueTimeMs"]
        evaluate_outcome_fields(
            record, {due: outcome_candle(record["signalTimeMs"], 105, 99, 103)},
            due, "2026-08-05T16:45:00+00:00",
        )
        event_names = [event["event"] for event in record["events"]]
        self.assertEqual(event_names, fixture["lifecycleEvents"])
        self.assertAlmostEqual(
            record["outcomes"]["15m"]["returnPct"], fixture["outcome15mReturnPct"]
        )
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T17:15:00+00:00",
            "15m", "UTC", self.server,
        )
        summary = build_backtest_summary(
            batch_context, history, rows, 0, historical_outcome_summary(history["signals"])
        )
        self.assertEqual(
            {key: summary[key] for key in fixture["batchSummary"]},
            fixture["batchSummary"],
        )

    def test_batch_resume_preserves_original_model_metadata(self):
        batch_context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:45:00+00:00",
            "15m", "UTC", self.server,
        )
        calls = 0
        def interrupt_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt
            return copy.deepcopy(self.empty_snapshot())
        outcomes = lambda signals, cutoff: historical_outcome_summary(signals)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", side_effect=interrupt_second), \
                 patch("main.evaluate_historical_outcomes", side_effect=outcomes), \
                 patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator):
                self.assertEqual(run_batch_historical(batch_context, enable_post_entry_collection=False), 130)
            run_dir = next(root.iterdir())
            original = json.loads((run_dir / "run_metadata.json").read_text())[
                "modelMetadata"
            ]
            replacement = {**original, "configHash": "f" * 64,
                           "modelVersion": "SHOULD_NOT_REPLACE"}
            resumed_snapshot = self.empty_snapshot()
            resumed_snapshot["results"] = [lifecycle_item()]
            resumed_snapshot["summary"]["matchedSymbols"] = 1
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=resumed_snapshot), \
                 patch("main.evaluate_historical_outcomes", side_effect=outcomes), \
                 patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator), \
                 patch("main.build_model_metadata", return_value=replacement):
                self.assertEqual(
                    run_batch_historical(batch_context, resume_directory=run_dir, enable_post_entry_collection=False), 0
                )
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            summary = json.loads((run_dir / "backtest_summary.json").read_text())
            timeline = scanner_module.read_timeline(run_dir / "timeline.jsonl")
            history = json.loads((run_dir / "lifecycle_history.json").read_text())
            logical_record = scanner_module.materialize_lifecycle_record(
                history["signals"][0],
                scanner_module.ResearchPayloadStore(run_dir, create=False),
                mode="CORE_WITH_REFS",
            )
        self.assertEqual(metadata["modelMetadata"], original)
        self.assertEqual(summary["modelMetadata"], original)
        self.assertTrue(all(
            row["modelMetadataRef"]["configHash"] == original["configHash"]
            for row in timeline
        ))
        self.assertEqual(
            logical_record["initialSnapshot"]["modelMetadataRef"]["configHash"],
            original["configHash"],
        )


class AnalysisContextTest(unittest.TestCase):
    server_time_ms = int(datetime(2026, 8, 31, 12, tzinfo=timezone.utc).timestamp() * 1000)

    def test_naive_time_uses_requested_timezone(self):
        context = build_analysis_context("2026-08-02 14:37", "Europe/Istanbul", self.server_time_ms)
        self.assertEqual(context.requested_time_utc.isoformat(), "2026-08-02T11:37:00+00:00")

    def test_offset_time_is_not_shifted_by_timezone_argument(self):
        context = build_analysis_context("2026-08-02T14:37:00+03:00", "America/New_York", self.server_time_ms)
        self.assertEqual(context.requested_time_utc.isoformat(), "2026-08-02T11:37:00+00:00")

    def test_effective_time_floors_to_fifteen_minutes(self):
        context = build_analysis_context("2026-08-02 14:37", "Europe/Istanbul", self.server_time_ms)
        self.assertEqual(context.effective_time_utc.isoformat(), "2026-08-02T11:30:00+00:00")

    def test_live_context_uses_server_time(self):
        context = build_analysis_context(None, "Europe/Istanbul", self.server_time_ms + 123_456)
        self.assertEqual(context.mode, LIVE_MODE)
        self.assertEqual(context.requested_time_ms, self.server_time_ms + 123_456)
        self.assertEqual(context.effective_time_ms % 900_000, 0)

    def test_future_time_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "ileride"):
            build_analysis_context("2026-09-01T12:00:00+00:00", "Europe/Istanbul", self.server_time_ms)

    def test_exactly_thirty_days_old_is_accepted(self):
        context = build_analysis_context("2026-08-01T12:00:00+00:00", "Europe/Istanbul", self.server_time_ms)
        self.assertEqual(context.mode, HISTORICAL_MODE)

    def test_more_than_thirty_days_old_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "30 gün"):
            build_analysis_context("2026-08-01T11:45:00+00:00", "Europe/Istanbul", self.server_time_ms)

    def test_historical_mode_skips_current_ticker_and_funding_calls(self):
        stdout, stderr = StringIO(), StringIO()
        with patch("main.get_server_time", return_value=self.server_time_ms), \
             patch("main.get_exchange_symbols", return_value=[]), \
             patch("main.get_all_tickers") as get_all_tickers, \
             patch("main.get_all_funding_rates") as get_all_funding_rates, \
             patch("main.get_spot_symbols", return_value=set()), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            exit_code = scanner_main(["--at", "2026-08-02 14:37", "--timezone", "Europe/Istanbul"])
        self.assertEqual(exit_code, 0)
        get_all_tickers.assert_not_called()
        get_all_funding_rates.assert_not_called()
        self.assertIn("2026-08-02T11:37:00+00:00", stdout.getvalue())
        self.assertIn("2026-08-02T11:30:00+00:00", stdout.getvalue())
        self.assertIn("Europe/Istanbul", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

    def test_historical_gate_does_not_change_runtime_files(self):
        with TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            state_path = directory / "state.json"
            history_path = directory / "history.json"
            results_path = directory / "results.json"
            state_path.write_text('{"saved": "state"}', encoding="utf-8")
            history_path.write_text('{"saved": "history"}', encoding="utf-8")
            results_path.write_text('{"saved": "results"}', encoding="utf-8")
            before = {path: path.read_text(encoding="utf-8") for path in (state_path, history_path, results_path)}
            with patch.multiple("main", STATE_PATH=state_path, HISTORY_PATH=history_path, RESULTS_PATH=results_path), \
                 patch("main.get_server_time", return_value=self.server_time_ms), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_all_tickers") as get_all_tickers, \
                 patch("main.get_all_funding_rates") as get_all_funding_rates, \
                 patch("main.get_spot_symbols", return_value=set()), \
                 redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                exit_code = scanner_main(["--at", "2026-08-01T12:00:00+00:00"])
            self.assertEqual(exit_code, 0)
            get_all_tickers.assert_not_called()
            get_all_funding_rates.assert_not_called()
            self.assertEqual(before, {path: path.read_text(encoding="utf-8") for path in before})

    def test_live_mode_continues_scanner_flow(self):
        event_counts = {"NEW": 0, "UPDATED": 0, "UPGRADED": 0, "DOWNGRADED": 0, "UNCHANGED": 0, "EXPIRED": 0}
        with patch("main.get_server_time", return_value=self.server_time_ms), \
             patch("main.get_active_symbols", return_value=set()) as get_active_symbols, \
             patch("main.get_all_tickers", side_effect=[[], []]), \
             patch("main.get_all_funding_rates", return_value={}), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.update_signal_lifecycle", return_value=event_counts), \
             patch("main.update_pending_outcomes", return_value={"evaluatedHorizons": 0, "completedSignals": 0, "pendingSignals": 0, "failedSymbols": 0}) as update_outcomes, \
             patch("main.write_results_json"):
            exit_code = scanner_main([])
        self.assertEqual(exit_code, 0)
        get_active_symbols.assert_called_once()
        update_outcomes.assert_called_once_with(self.server_time_ms)

    def test_context_metadata_is_json_serializable_and_timezone_aware(self):
        context = build_analysis_context(None, "Europe/Istanbul", self.server_time_ms)
        metadata = context.to_dict()
        json.dumps(metadata)
        self.assertIsNotNone(datetime.fromisoformat(metadata["requestedTimeUtc"]).tzinfo)
        self.assertIsNotNone(datetime.fromisoformat(metadata["effectiveTimeUtc"]).tzinfo)


class HistoricalAdapterTest(unittest.TestCase):
    def test_futures_klines_send_end_time_and_filter_cutoff(self):
        cutoff = 1_000
        data = [candle(0, 2, 1), candle(900, 2, 1), candle(1_000, 2, 1)]
        data[0][6], data[1][6], data[2][6] = 899, 999, 1_000
        with patch("main.get_json", return_value=data) as get_json:
            filtered = get_futures_klines("TESTUSDT", "15m", 30, cutoff, historical=True)
        self.assertEqual(len(filtered), 2)
        self.assertEqual(get_json.call_args.args[2]["endTime"], cutoff)

    def test_spot_klines_send_end_time_and_filter_cutoff(self):
        cutoff = 1_000
        data = [candle(0, 2, 1), candle(900, 2, 1)]
        data[0][6], data[1][6] = 999, 1_000
        with patch("main.get_json", return_value=data) as get_json:
            filtered = get_spot_klines("TESTUSDT", cutoff, historical=True)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(get_json.call_args.args[2]["endTime"], cutoff)

    def test_future_candle_is_excluded_before_signal_calculations(self):
        cutoff = 30_000
        candles = []
        for index in range(30):
            item = candle(index * 1_000, 101, 100)
            item[6], item[7] = index * 1_000 + 999, "10"
            candles.append(item)
        future = candle(30_000, 999, 999)
        future[6], future[7] = 30_999, "999999"
        with patch("main.get_json", return_value=candles + [future]):
            filtered = get_futures_klines("TESTUSDT", "15m", 70, cutoff, historical=True)
        self.assertEqual(float(filtered[-1][4]), 100)
        self.assertEqual(max(float(item[2]) for item in filtered), 101)


class OutcomeModelTest(unittest.TestCase):
    def test_directional_returns_cover_long_short_and_flat(self):
        self.assertEqual(directional_return_pct(100, 110, "LONG"), 10)
        self.assertEqual(directional_return_pct(100, 90, "LONG"), -10)
        self.assertEqual(directional_return_pct(100, 90, "SHORT"), 10)
        self.assertEqual(directional_return_pct(100, 110, "SHORT"), -10)
        self.assertEqual(directional_return_pct(100, 100, "LONG"), 0)

    def test_directional_return_rejects_invalid_inputs(self):
        with self.assertRaises(ValueError):
            directional_return_pct(0, 100, "LONG")
        with self.assertRaises(ValueError):
            directional_return_pct(100, 110, "SIDEWAYS")

    def test_outcome_contract_has_due_times_and_pending_summary(self):
        contract = create_outcome_contract(1_999)
        self.assertEqual(contract["signalTimeMs"], 2_000)
        self.assertEqual(len(contract["outcomes"]), 5)
        self.assertEqual(contract["outcomes"]["15m"]["dueTimeMs"], 902_000)
        self.assertEqual(contract["outcomes"]["4h"]["dueTimeMs"], 14_402_000)
        self.assertEqual(contract["outcomeSummary"], {
            "evaluatedHorizonCount": 0, "positiveHorizonCount": 0,
            "negativeOrFlatHorizonCount": 0, "pendingHorizonCount": 5,
        })
        self.assertTrue(all(item["status"] == "PENDING" for item in contract["outcomes"].values()))

    def test_outcome_summary_counts_flat_as_not_positive(self):
        outcomes = create_outcome_contract(0)["outcomes"]
        outcomes["15m"].update({"status": "EVALUATED", "isPositive": True})
        outcomes["30m"].update({"status": "EVALUATED", "isPositive": False})
        self.assertEqual(outcome_summary(outcomes), {
            "evaluatedHorizonCount": 2, "positiveHorizonCount": 1,
            "negativeOrFlatHorizonCount": 1, "pendingHorizonCount": 3,
        })

    def test_initial_snapshot_is_deep_copy(self):
        item = lifecycle_item()
        item["scoreBreakdown"] = {"liquidity": 10}
        item["labels"] = ["WATCH"]
        snapshot = build_initial_snapshot(item)
        item["scoreBreakdown"]["liquidity"] = 1
        item["labels"].append("CHANGED")
        self.assertEqual(snapshot["scoreBreakdown"]["liquidity"], 10)
        self.assertEqual(snapshot["labels"], ["WATCH"])

    def test_initial_snapshot_preserves_compact_refs_without_null_inline_twins(self):
        item = lifecycle_item()
        item.pop("marketStructure", None)
        item["marketStructurePayloadRef"] = {
            "storageSchemaVersion": "1.0",
            "payloadKind": "marketStructure",
            "sha256": "a" * 64,
            "codec": "zstd",
            "rawBytes": 10,
            "compressedBytes": 8,
        }
        snapshot = build_initial_snapshot(item)
        self.assertNotIn("marketStructure", snapshot)
        self.assertEqual(
            snapshot["marketStructurePayloadRef"],
            item["marketStructurePayloadRef"],
        )

    def test_legacy_migration_is_idempotent_and_preserves_record(self):
        legacy = {"signalId": "old", "symbol": "TESTUSDT", "signalPrice": 100}
        migrate_legacy_history_record(legacy)
        first = copy.deepcopy(legacy)
        migrate_legacy_history_record(legacy)
        self.assertEqual(legacy, first)
        self.assertEqual(legacy["signalDirection"], "LONG")
        self.assertEqual(legacy["outcomeTrackingStatus"], "LEGACY_UNAVAILABLE")

    def test_legacy_migration_derives_time_only_from_trustworthy_close_time(self):
        legacy = {
            "signalId": "old", "symbol": "TESTUSDT", "signalPrice": 100,
            "signalCandleCloseTime": 1_999,
        }
        migrate_legacy_history_record(legacy)

        self.assertEqual(legacy["signalTimeMs"], 2_000)
        self.assertEqual(legacy["outcomes"]["15m"]["status"], "PENDING")
        self.assertIsNone(legacy["initialSnapshot"])
        self.assertEqual(legacy["outcomeTrackingStatus"], "LEGACY_UNAVAILABLE")

    def test_historical_ticker_uses_last_twenty_four_hourly_candles(self):
        hourly = []
        for index in range(70):
            item = candle(index, index + 2, index + 1)
            item[1] = str(index + 1)
            item[4] = str(index + 2)
            item[6] = index
            item[7] = "10"
            hourly.append(item)
        with patch("main.get_futures_klines", return_value=hourly):
            ticker, cached = build_historical_ticker("TESTUSDT", 1_000)
        self.assertEqual(float(ticker["quoteVolume"]), 240)
        self.assertEqual(float(ticker["lastPrice"]), 71)
        self.assertEqual(float(ticker["priceChangePercent"]), (71 - 47) / 47 * 100)
        self.assertIs(cached, hourly)

    def test_historical_universe_filters_listing_and_delivery_dates(self):
        cutoff = 1_000
        symbols = [
            {"symbol": "GOOD", "contractType": "PERPETUAL", "quoteAsset": "USDT", "marginAsset": "USDT", "onboardDate": 900, "deliveryDate": 0},
            {"symbol": "LATE", "contractType": "PERPETUAL", "quoteAsset": "USDT", "marginAsset": "USDT", "onboardDate": 1_001, "deliveryDate": 0},
            {"symbol": "DELIVERED", "contractType": "PERPETUAL", "quoteAsset": "USDT", "marginAsset": "USDT", "onboardDate": 900, "deliveryDate": 1_000},
        ]
        with patch("main.get_exchange_symbols", return_value=symbols):
            self.assertEqual(get_historical_symbols(cutoff), {"GOOD"})

    def test_gaibusdt_is_excluded_from_live_and_historical_universes(self):
        symbols = [
            {"symbol": "GOODUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT", "marginAsset": "USDT", "onboardDate": 0, "deliveryDate": 0},
            {"symbol": "GAIBUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT", "marginAsset": "USDT", "onboardDate": 0, "deliveryDate": 0},
        ]
        with patch("main.get_exchange_symbols", return_value=symbols):
            self.assertEqual(scanner_module.get_active_symbols(), {"GOODUSDT"})
            self.assertEqual(get_historical_symbols(1_000), {"GOODUSDT"})

    def test_historical_funding_ignores_records_after_cutoff_and_has_no_fallback(self):
        records = [
            {"fundingTime": 900, "fundingRate": "0.0001"},
            {"fundingTime": 1_001, "fundingRate": "0.0099"},
        ]
        with patch("main.get_json", return_value=records):
            self.assertEqual(get_historical_funding_rate("TESTUSDT", 1_000), 0.01)
        with patch("main.get_json", return_value=[]):
            self.assertIsNone(get_historical_funding_rate("TESTUSDT", 1_000))

    def test_historical_analysis_reuses_cached_hourly_klines(self):
        candles_15m = []
        for index in range(30):
            item = candle(index * 900_000, 101, 100)
            item[1], item[2], item[3], item[4], item[6], item[7], item[10] = "100", "101", "99", "100", index * 900_000 + 899_999, "10", "6"
            candles_15m.append(item)
        candles_15m[-5][4] = "98"
        candles_15m[-1][4], candles_15m[-1][7] = "101", "100"
        hourly = [candle(index * 3_600_000, 101, 100) for index in range(70)]
        oi_history = [{"timestamp": 0 + index * 900_000, "sumOpenInterest": "100", "sumOpenInterestValue": "1000"} for index in range(5)]
        ticker = {"symbol": "TESTUSDT", "lastPrice": "999", "quoteVolume": "20000000", "priceChangePercent": "1"}
        with patch("main.get_futures_klines", return_value=candles_15m) as get_klines, \
             patch("main.get_open_interest_history", return_value=oi_history) as get_oi_history, \
             patch("main.calculate_hourly_metrics", return_value={"atr14_1h": 1, "atrPct1h": 1, "smaAtrPct1h": 1, "smaAtr14_1h": 1, "ema20_1h": 100, "ema50_1h": 99, "trend1h": "BULLISH", "trendScore": 5}), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            result = analyze_symbol(ticker, 0.0, 30 * 900_000, "2026-08-01T00:00:00+00:00", set(), historical=True, hourly_klines=hourly)
            live_result = analyze_symbol(ticker, 0.0, 30 * 900_000, "2026-08-01T00:00:00+00:00", set(), hourly_klines=hourly)
        phase_1_calls = [
            call for call in get_klines.call_args_list
            if call.args[1] == "15m" and call.args[2] == 30
        ]
        market_structure_calls = [
            call for call in get_klines.call_args_list
            if call.args[2] == scanner_module.MARKET_STRUCTURE_FETCH_LIMIT
        ]
        self.assertEqual(len(phase_1_calls), 2)
        self.assertEqual(len(market_structure_calls), 4)
        self.assertFalse(any(
            call.args[1] == "1h"
            and call.args[2] == scanner_module.HISTORICAL_HOURLY_FETCH_LIMIT
            for call in get_klines.call_args_list
        ))
        self.assertEqual(get_oi_history.call_args.args[1], int(candles_15m[-1][6]) + 1)
        self.assertEqual((result["lastPrice"], result["analysisPrice"], result["currentPrice"]), (101.0, 101.0, 101.0))
        self.assertEqual(result["signalDirection"], "LONG")
        self.assertEqual(result["signalTimeMs"], int(candles_15m[-1][6]) + 1)
        self.assertEqual(result["outcomeSummary"]["pendingHorizonCount"], 5)
        self.assertTrue(all(item["status"] == "PENDING" for item in result["outcomes"].values()))
        self.assertIn("marketStructureStatus", result)
        self.assertIn("marketStructure", result)
        self.assertEqual(result["dataQuality"], "COMPLETE")
        self.assertIn("marketStructureStatus", live_result)
        for field in (
            "signalDirection", "signalTimeMs", "signalTimeUtc", "outcomes",
            "excursions", "outcomeSummary", "breakoutAttempts",
            "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
            "initialBreakoutLevel", "latestBreakoutLevel",
            "initialSetupHolding", "latestBreakoutAttemptHolding",
            "breakoutAttemptCount", "retestCount", "breakoutObservationWindow",
        ):
            self.assertEqual(live_result[field], result[field])

    def test_historical_main_passes_effective_cutoff_to_analysis(self):
        server_time = AnalysisContextTest.server_time_ms
        ticker = {"symbol": "TESTUSDT", "lastPrice": "100", "quoteVolume": "20000000", "priceChangePercent": "1"}
        with patch("main.get_server_time", return_value=server_time), \
             patch("main.get_historical_symbols", return_value={"TESTUSDT"}), \
             patch("main.build_historical_ticker", return_value=(ticker, ["cached"])), \
             patch("main.get_historical_funding_rate", return_value=None), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.analyze_symbol", return_value={"rejected": "priceChangeTooLow", "prefilterPassed": False, "hourlyAnalyzed": False}) as analyze, \
             patch("main.update_pending_outcomes") as update_outcomes, \
             patch("main.sync_outcomes_to_results") as sync_outcomes, \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(scanner_main(["--at", "2026-08-02 14:37", "--timezone", "Europe/Istanbul"]), 0)
        expected = build_analysis_context("2026-08-02 14:37", "Europe/Istanbul", server_time).effective_time_ms
        self.assertEqual(analyze.call_args.args[2], expected)
        self.assertNotEqual(analyze.call_args.args[2], server_time)
        update_outcomes.assert_not_called()
        sync_outcomes.assert_not_called()

    def test_live_main_passes_server_time_to_analysis(self):
        server_time = AnalysisContextTest.server_time_ms
        ticker = {"symbol": "TESTUSDT", "lastPrice": "100", "quoteVolume": "20000000", "priceChangePercent": "1"}
        event_counts = {"NEW": 0, "UPDATED": 0, "UPGRADED": 0, "DOWNGRADED": 0, "UNCHANGED": 0, "EXPIRED": 0}
        with patch("main.get_server_time", return_value=server_time), \
             patch("main.get_active_symbols", return_value={"TESTUSDT"}), \
             patch("main.get_all_tickers", side_effect=[[ticker], [ticker]]), \
             patch("main.get_all_funding_rates", return_value={}), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.analyze_symbol", return_value={"rejected": "priceChangeTooLow", "prefilterPassed": False, "hourlyAnalyzed": False}) as analyze, \
             patch("main.update_signal_lifecycle", return_value=event_counts), \
             patch("main.update_pending_outcomes", return_value={"evaluatedHorizons": 0, "completedSignals": 0, "pendingSignals": 0, "failedSymbols": 0}), \
             patch("main.write_results_json"), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(scanner_main([]), 0)
        self.assertEqual(analyze.call_args.args[2], server_time)


class BreakoutAttemptTrackingTest(unittest.TestCase):
    @staticmethod
    def market_candle(index, high=100, low=98, close=99):
        open_time = index * 900_000
        return [
            open_time, str(close), str(high), str(low), str(close), "0",
            str(open_time + 899_999), "100", "0", "0", "50",
        ]

    @classmethod
    def single_attempt_candles(cls):
        candles = [cls.market_candle(index) for index in range(29)]
        candles.append(cls.market_candle(29, high=102, low=99, close=101))
        return candles

    @classmethod
    def two_attempt_candles(cls, include_failure=False):
        candles = [cls.market_candle(index) for index in range(28)]
        candles.append(cls.market_candle(28, high=102, low=99, close=101))
        candles.append(cls.market_candle(29, high=105, low=101, close=104))
        if include_failure:
            candles.append(cls.market_candle(30, high=104, low=99.5, close=101.5))
        return candles

    @staticmethod
    def lifecycle_result(candles, data_quality="COMPLETE", score=60):
        item = lifecycle_item(
            score=score, data_quality=data_quality,
            signal_candle_open_time=int(candles[-1][0]),
            signal_candle_close_time=int(candles[-1][6]),
        )
        attempts = scanner_module.detect_breakout_attempts(candles)
        item.update(scanner_module.build_breakout_snapshot_fields(attempts))
        item["breakoutObservationWindow"] = (
            scanner_module.build_breakout_observation_window(candles)
        )
        item["analysisPrice"] = float(candles[-1][4])
        item["currentPrice"] = float(candles[-1][4])
        item["signalPrice"] = float(candles[-1][4])
        return item

    def test_single_fresh_breakout_creates_one_holding_attempt(self):
        candles = self.single_attempt_candles()
        attempts = scanner_module.detect_breakout_attempts(candles)
        self.assertEqual(len(attempts), 1)
        attempt = attempts[0]
        self.assertEqual(attempt["level"], 100.0)
        self.assertEqual(attempt["status"], scanner_module.BREAKOUT_ATTEMPT_HOLDING)
        self.assertEqual(attempt["barsSinceBreakout"], 0)
        self.assertIsNone(attempt["firstFailureTime"])
        self.assertEqual(
            attempt["attemptId"],
            scanner_module._build_breakout_attempt_id(candles[-1][0], 100.0),
        )

    def test_second_local_breakout_creates_distinct_deterministic_attempt(self):
        candles = self.two_attempt_candles()
        first = scanner_module.detect_breakout_attempts(candles)
        second = scanner_module.detect_breakout_attempts(copy.deepcopy(candles))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 2)
        self.assertEqual([item["level"] for item in first], [100.0, 102.0])
        self.assertEqual(len({item["attemptId"] for item in first}), 2)
        self.assertTrue(all(
            item["status"] == scanner_module.BREAKOUT_ATTEMPT_HOLDING
            for item in first
        ))

    def test_initial_attempt_can_hold_while_latest_attempt_fails(self):
        candles = self.two_attempt_candles(include_failure=True)
        attempts = scanner_module.detect_breakout_attempts(candles)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["status"], scanner_module.BREAKOUT_ATTEMPT_HOLDING)
        self.assertEqual(attempts[1]["status"], scanner_module.BREAKOUT_ATTEMPT_FAILED)
        self.assertEqual(attempts[1]["firstFailureTime"], int(candles[-1][6]))
        fields = scanner_module.build_breakout_snapshot_fields(attempts)
        self.assertTrue(fields["initialSetupHolding"])
        self.assertFalse(fields["latestBreakoutAttemptHolding"])
        self.assertEqual(fields["initialBreakoutLevel"], 100.0)
        self.assertEqual(fields["latestBreakoutLevel"], 102.0)
        self.assertEqual(
            scanner_module.calculate_breakout(candles),
            (102.0, False, None, "FAILED_BREAKOUT", 0),
        )

    def test_calculate_breakout_accepts_precomputed_attempts_without_legacy_change(self):
        for candles in (
            self.single_attempt_candles(),
            self.two_attempt_candles(),
            self.two_attempt_candles(include_failure=True),
        ):
            attempts = scanner_module.detect_breakout_attempts(candles)
            self.assertEqual(
                scanner_module.calculate_breakout(candles),
                scanner_module.calculate_breakout(candles, attempts),
            )

    def test_lifecycle_initial_attempt_is_immutable_and_latest_updates(self):
        first_item = self.lifecycle_result(self.two_attempt_candles()[:-1])
        second_item = self.lifecycle_result(self.two_attempt_candles(include_failure=True))
        state, history = {}, {"signals": []}
        first_time = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
        second_time = datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc)
        scanner_module.apply_lifecycle_step(
            state, history, [first_item], first_time, set()
        )
        initial = copy.deepcopy(history["signals"][0]["initialBreakoutAttempt"])
        scanner_module.apply_lifecycle_step(
            state, history, [second_item], second_time, set()
        )
        record = history["signals"][0]
        self.assertEqual(record["initialBreakoutAttempt"], initial)
        self.assertEqual(record["breakoutAttemptCount"], 2)
        self.assertEqual(record["latestBreakoutAttempt"]["level"], 102.0)
        self.assertEqual(
            record["latestBreakoutAttempt"]["status"],
            scanner_module.BREAKOUT_ATTEMPT_FAILED,
        )
        self.assertTrue(record["initialSetupHolding"])
        self.assertFalse(record["latestBreakoutAttemptHolding"])

    def test_rebuild_and_disk_roundtrip_do_not_duplicate_attempts(self):
        first_item = self.lifecycle_result(self.two_attempt_candles()[:-1])
        second_item = self.lifecycle_result(self.two_attempt_candles(include_failure=True))
        timeline = [
            {
                "effectiveTimeUtc": "2026-08-05T16:30:00+00:00",
                "status": "COMPLETED", "matchedResults": [first_item],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
            {
                "effectiveTimeUtc": "2026-08-05T16:45:00+00:00",
                "status": "COMPLETED", "matchedResults": [second_item],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
        ]
        _, first_history = scanner_module.rebuild_batch_lifecycle(timeline)
        _, second_history = scanner_module.rebuild_batch_lifecycle(timeline)
        self.assertEqual(
            first_history["signals"][0]["breakoutAttemptHistory"],
            second_history["signals"][0]["breakoutAttemptHistory"],
        )
        self.assertEqual(
            len(second_history["signals"][0]["breakoutAttemptHistory"]), 2
        )
        with TemporaryDirectory() as directory:
            run_dir = Path(directory)
            scanner_module.write_timeline_checkpoint(run_dir, timeline)
            restored = scanner_module.read_timeline(run_dir / "timeline.jsonl")
            _, resumed_history = scanner_module.rebuild_batch_lifecycle(restored)
        self.assertEqual(
            resumed_history["signals"][0]["breakoutAttemptHistory"],
            second_history["signals"][0]["breakoutAttemptHistory"],
        )

    def test_partial_snapshot_does_not_mutate_lifecycle_breakout_history(self):
        complete = self.lifecycle_result(self.two_attempt_candles()[:-1])
        partial = self.lifecycle_result(
            self.two_attempt_candles(include_failure=True),
            data_quality="PARTIAL", score=50,
        )
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [complete],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        before = copy.deepcopy(history["signals"][0]["breakoutAttemptHistory"])
        scanner_module.apply_lifecycle_step(
            state, history, [partial],
            datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        self.assertEqual(record["breakoutAttemptHistory"], before)
        self.assertEqual(record["breakoutAttemptCount"], 1)
        self.assertEqual(len(partial["breakoutAttempts"]), 2)

    def test_live_lifecycle_persists_attempt_history_without_duplicates(self):
        complete = self.lifecycle_result(self.two_attempt_candles()[:-1])
        updated = self.lifecycle_result(self.two_attempt_candles(include_failure=True))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.multiple(
                "main", STATE_PATH=root / "state.json",
                HISTORY_PATH=root / "history.json",
            ):
                scanner_module.update_signal_lifecycle(
                    [complete], "2026-08-05T16:30:00+00:00"
                )
                scanner_module.update_signal_lifecycle(
                    [updated], "2026-08-05T16:45:00+00:00"
                )
                scanner_module.update_signal_lifecycle(
                    [copy.deepcopy(updated)], "2026-08-05T17:00:00+00:00"
                )
                history = json.loads(
                    (root / "history.json").read_text(encoding="utf-8")
                )
        record = history["signals"][0]
        self.assertEqual(record["breakoutAttemptCount"], 2)
        self.assertEqual(len(record["breakoutAttemptHistory"]), 2)
        self.assertEqual(record["latestBreakoutAttempt"]["status"], "FAILED")

    @classmethod
    def aged_attempt_snapshots(cls, event="RETEST"):
        candles = [cls.market_candle(index) for index in range(20)]
        candles.append(cls.market_candle(20, high=101, low=99, close=100.5))
        candles.extend(
            cls.market_candle(index, high=100.9, low=100.2, close=100.5)
            for index in range(21, 28)
        )
        first_snapshot = copy.deepcopy(candles)
        candles.append(cls.market_candle(28, high=100.9, low=100.2, close=100.6))
        if event == "FAILURE":
            candles.append(cls.market_candle(29, high=100.7, low=98.5, close=99.0))
            candles.append(cls.market_candle(30, high=101.0, low=99.5, close=100.5))
        else:
            candles.append(cls.market_candle(29, high=100.9, low=100.2, close=100.6))
            candles.append(cls.market_candle(30, high=100.8, low=99.5, close=100.5))
        return first_snapshot, candles

    def test_observation_window_is_compact_and_covers_local_thirty_candles(self):
        candles = [self.market_candle(index) for index in range(35)]
        window = scanner_module.build_breakout_observation_window(candles)
        self.assertEqual(len(window), scanner_module.BREAKOUT_OBSERVATION_WINDOW_CANDLES)
        self.assertEqual(window[0]["openTime"], int(candles[-30][0]))
        self.assertEqual(window[-1]["closeTime"], int(candles[-1][6]))
        self.assertEqual(set(window[-1]), {"openTime", "closeTime", "low", "close"})

    def test_aged_out_attempt_receives_retest_from_observation_window(self):
        first_candles, second_candles = self.aged_attempt_snapshots("RETEST")
        first_item = self.lifecycle_result(first_candles)
        second_item = self.lifecycle_result(second_candles)
        self.assertEqual(second_item["breakoutAttempts"], [])
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [first_item],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        scanner_module.apply_lifecycle_step(
            state, history, [second_item],
            datetime(2026, 8, 5, 17, 15, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        attempt = record["breakoutAttemptHistory"][0]
        self.assertEqual(attempt["status"], scanner_module.BREAKOUT_ATTEMPT_HOLDING)
        self.assertEqual(attempt["retestCount"], 1)
        self.assertEqual(attempt["retestCandleCloseTimes"], [int(second_candles[-1][6])])
        self.assertEqual(record["retestCount"], 1)
        self.assertTrue(record["initialSetupHolding"])

    def test_wide_step_failure_is_detected_before_recovery(self):
        first_candles, second_candles = self.aged_attempt_snapshots("FAILURE")
        first_item = self.lifecycle_result(first_candles)
        second_item = self.lifecycle_result(second_candles)
        self.assertEqual(second_item["breakoutAttempts"], [])
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [first_item],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        scanner_module.apply_lifecycle_step(
            state, history, [second_item],
            datetime(2026, 8, 5, 17, 15, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        attempt = record["breakoutAttemptHistory"][0]
        self.assertEqual(attempt["status"], scanner_module.BREAKOUT_ATTEMPT_FAILED)
        self.assertEqual(attempt["firstFailureTime"], int(second_candles[-2][6]))
        self.assertFalse(record["initialSetupHolding"])
        self.assertFalse(record["latestBreakoutAttemptHolding"])

    def test_observation_retest_is_deduplicated_across_rebuilds(self):
        first_candles, second_candles = self.aged_attempt_snapshots("RETEST")
        timeline = [
            {
                "effectiveTimeUtc": "2026-08-05T16:30:00+00:00",
                "status": "COMPLETED",
                "matchedResults": [self.lifecycle_result(first_candles)],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
            {
                "effectiveTimeUtc": "2026-08-05T17:15:00+00:00",
                "status": "COMPLETED",
                "matchedResults": [self.lifecycle_result(second_candles)],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
        ]
        _, first_history = scanner_module.rebuild_batch_lifecycle(timeline)
        _, second_history = scanner_module.rebuild_batch_lifecycle(timeline)
        first_attempt = first_history["signals"][0]["breakoutAttemptHistory"][0]
        second_attempt = second_history["signals"][0]["breakoutAttemptHistory"][0]
        self.assertEqual(first_attempt["retestCandleCloseTimes"], second_attempt["retestCandleCloseTimes"])
        self.assertEqual(second_attempt["retestCount"], 1)

    def test_breakout_observation_resume_matches_uninterrupted_run(self):
        first_candles, second_candles = self.aged_attempt_snapshots("FAILURE")
        third_candles = copy.deepcopy(second_candles)
        third_candles.append(self.market_candle(31, high=100.9, low=100.1, close=100.6))
        timeline = [
            {
                "effectiveTimeUtc": "2026-08-05T16:30:00+00:00",
                "status": "COMPLETED", "matchedResults": [self.lifecycle_result(first_candles)],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
            {
                "effectiveTimeUtc": "2026-08-05T17:15:00+00:00",
                "status": "COMPLETED", "matchedResults": [self.lifecycle_result(second_candles)],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
            {
                "effectiveTimeUtc": "2026-08-05T17:30:00+00:00",
                "status": "COMPLETED", "matchedResults": [self.lifecycle_result(third_candles)],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
        ]
        _, uninterrupted = scanner_module.rebuild_batch_lifecycle(copy.deepcopy(timeline))
        with TemporaryDirectory() as directory:
            run_dir = Path(directory)
            scanner_module.write_timeline_checkpoint(run_dir, copy.deepcopy(timeline[:2]))
            resumed_timeline = scanner_module.read_timeline(run_dir / "timeline.jsonl")
            resumed_timeline.append(copy.deepcopy(timeline[2]))
            _, resumed = scanner_module.rebuild_batch_lifecycle(resumed_timeline)
        fields = (
            "breakoutAttemptHistory", "initialSetupHolding",
            "latestBreakoutAttemptHolding", "lastBreakoutObservationCloseTime",
            "breakoutTrackingQuality", "breakoutObservationGapDetected",
        )
        left = uninterrupted["signals"][0]
        right = resumed["signals"][0]
        for field in fields:
            self.assertEqual(left[field], right[field])
        left_attempt = left["breakoutAttemptHistory"][0]
        right_attempt = right["breakoutAttemptHistory"][0]
        for field in ("firstFailureTime", "retestCandleCloseTimes", "retestCount"):
            self.assertEqual(left_attempt[field], right_attempt[field])

    def test_partial_snapshot_does_not_advance_observation_tracking(self):
        first_candles, second_candles = self.aged_attempt_snapshots("FAILURE")
        complete = self.lifecycle_result(first_candles)
        partial = self.lifecycle_result(second_candles, data_quality="PARTIAL", score=50)
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [complete],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        before = copy.deepcopy(scanner_module.breakout_lifecycle_view(history["signals"][0]))
        scanner_module.apply_lifecycle_step(
            state, history, [partial],
            datetime(2026, 8, 5, 17, 15, tzinfo=timezone.utc), set(),
        )
        after = scanner_module.breakout_lifecycle_view(history["signals"][0])
        self.assertEqual(after, before)
        self.assertTrue(partial["breakoutObservationWindow"])

    def test_observation_gap_marks_tracking_quality_without_false_complete(self):
        first_candles = self.single_attempt_candles()
        first_item = self.lifecycle_result(first_candles)
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [first_item],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        cursor = record["lastBreakoutObservationCloseTime"]
        gap_item = copy.deepcopy(first_item)
        gap_item["breakoutAttempts"] = []
        gap_item["breakoutObservationWindow"] = [{
            "openTime": cursor + scanner_module.FIFTEEN_MINUTES_MS + 1,
            "closeTime": cursor + 2 * scanner_module.FIFTEEN_MINUTES_MS,
            "low": 100.2,
            "close": 100.5,
        }]
        gap_item["signalCandleCloseTime"] = gap_item["breakoutObservationWindow"][-1]["closeTime"]
        scanner_module.apply_lifecycle_step(
            state, history, [gap_item],
            datetime(2026, 8, 5, 17, 0, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        self.assertTrue(record["breakoutObservationGapDetected"])
        self.assertEqual(record["breakoutTrackingQuality"], scanner_module.BREAKOUT_TRACKING_GAP)
        self.assertNotEqual(record["breakoutTrackingQuality"], scanner_module.BREAKOUT_TRACKING_COMPLETE)
        self.assertTrue(record["initialSetupHolding"])

    def test_gap_window_still_applies_explicit_failure(self):
        first_candles = self.single_attempt_candles()
        first_item = self.lifecycle_result(first_candles)
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [first_item],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        cursor = record["lastBreakoutObservationCloseTime"]
        failure_time = cursor + 2 * scanner_module.FIFTEEN_MINUTES_MS
        gap_item = copy.deepcopy(first_item)
        gap_item["breakoutAttempts"] = []
        gap_item["breakoutObservationWindow"] = [{
            "openTime": failure_time - scanner_module.FIFTEEN_MINUTES_MS + 1,
            "closeTime": failure_time,
            "low": 98.5,
            "close": 99.0,
        }]
        gap_item["signalCandleCloseTime"] = failure_time
        scanner_module.apply_lifecycle_step(
            state, history, [gap_item],
            datetime(2026, 8, 5, 17, 0, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        attempt = record["breakoutAttemptHistory"][0]
        self.assertEqual(attempt["status"], scanner_module.BREAKOUT_ATTEMPT_FAILED)
        self.assertEqual(attempt["firstFailureTime"], failure_time)
        self.assertEqual(record["breakoutTrackingQuality"], scanner_module.BREAKOUT_TRACKING_GAP)
        self.assertTrue(record["breakoutObservationGapDetected"])

    def test_legacy_breakout_tracking_without_cursor_migrates_as_unknown(self):
        attempt = scanner_module.detect_breakout_attempts(self.single_attempt_candles())[0]
        record = {
            "breakoutAttemptHistory": [attempt],
            "initialBreakoutAttempt": copy.deepcopy(attempt),
            "latestBreakoutAttempt": copy.deepcopy(attempt),
        }
        scanner_module.migrate_breakout_lifecycle_tracking(record)
        self.assertIsNone(record["lastBreakoutObservationCloseTime"])
        self.assertEqual(
            record["breakoutTrackingQuality"],
            scanner_module.BREAKOUT_TRACKING_UNKNOWN_LEGACY,
        )
        self.assertFalse(record["breakoutObservationGapDetected"])

    def test_batch_and_direct_historical_breakout_snapshot_fields_are_equal(self):
        candles_15m = []
        for index in range(30):
            candle_item = candle(index * 900_000, 101, 100)
            candle_item[1], candle_item[2], candle_item[3], candle_item[4] = (
                "100", "101", "99", "100"
            )
            candle_item[6], candle_item[7], candle_item[10] = (
                index * 900_000 + 899_999, "10", "6"
            )
            candles_15m.append(candle_item)
        candles_15m[-5][4] = "98"
        candles_15m[-1][4], candles_15m[-1][7] = "101", "100"
        hourly = [candle(index * 3_600_000, 101, 100) for index in range(70)]
        oi_history = [
            {
                "timestamp": index * 900_000,
                "sumOpenInterest": "100",
                "sumOpenInterestValue": "1000",
            }
            for index in range(5)
        ]
        ticker = {
            "symbol": "TESTUSDT", "lastPrice": "101",
            "quoteVolume": "20000000", "priceChangePercent": "1",
        }
        cutoff = 30 * 900_000
        effective = datetime.fromtimestamp(cutoff / 1000, timezone.utc)
        context = scanner_module.AnalysisContext(
            scanner_module.HISTORICAL_MODE, "UTC", effective, effective,
            cutoff, cutoff, cutoff,
        )
        catalog = [{
            "symbol": "TESTUSDT", "contractType": "PERPETUAL",
            "quoteAsset": "USDT", "marginAsset": "USDT",
            "onboardDate": 0, "deliveryDate": 0,
        }]
        hourly_metrics = {
            "atr14_1h": 1, "atrPct1h": 1, "smaAtrPct1h": 1,
            "smaAtr14_1h": 1, "ema20_1h": 100, "ema50_1h": 99,
            "trend1h": "BULLISH", "trendScore": 5,
        }
        with patch("main.build_historical_ticker", return_value=(ticker, hourly)),              patch("main.get_historical_funding_rate", return_value=0.0),              patch("main.get_futures_klines", return_value=candles_15m),              patch("main.get_open_interest_history", return_value=oi_history),              patch("main.calculate_hourly_metrics", return_value=hourly_metrics),              patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            batch_snapshot = scanner_module.run_historical_snapshot(
                context, futures_catalog=catalog, spot_symbols_cache=set(),
                spot_catalog_available=True,
                worker_config=scanner_module.HistoricalWorkerConfig(1, 1, 1),
            )["results"][0]
            direct_snapshot = scanner_module.analyze_symbol(
                ticker, 0.0, cutoff, effective.isoformat(timespec="seconds"),
                set(), historical=True, hourly_klines=hourly,
            )
        for field in (
            "breakoutObservationWindow", "breakoutAttempts",
            "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
            "initialBreakoutLevel", "latestBreakoutLevel",
            "initialSetupHolding", "latestBreakoutAttemptHolding",
            "breakoutAttemptCount", "retestCount",
        ):
            self.assertEqual(batch_snapshot[field], direct_snapshot[field])

    def test_new_partial_lifecycle_does_not_claim_complete_observation_tracking(self):
        candles = self.single_attempt_candles()
        partial = self.lifecycle_result(candles, data_quality="PARTIAL", score=50)
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [partial],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        self.assertIsNone(record["lastBreakoutObservationCloseTime"])
        self.assertEqual(
            record["breakoutTrackingQuality"], scanner_module.BREAKOUT_TRACKING_GAP,
        )
        self.assertEqual(record["breakoutAttemptHistory"], [])

    def test_legacy_record_with_quality_but_without_cursor_remains_unknown(self):
        attempt = scanner_module.detect_breakout_attempts(self.single_attempt_candles())[0]
        record = {
            "breakoutAttemptHistory": [attempt],
            "initialBreakoutAttempt": copy.deepcopy(attempt),
            "latestBreakoutAttempt": copy.deepcopy(attempt),
            "breakoutTrackingQuality": scanner_module.BREAKOUT_TRACKING_COMPLETE,
            "breakoutObservationGapDetected": False,
        }
        scanner_module.migrate_breakout_lifecycle_tracking(record)
        self.assertIsNone(record["lastBreakoutObservationCloseTime"])
        self.assertEqual(
            record["breakoutTrackingQuality"],
            scanner_module.BREAKOUT_TRACKING_UNKNOWN_LEGACY,
        )

    def test_attempt_fields_do_not_change_legacy_sort_key(self):
        legacy = [
            {"symbol": "B", "signalStatus": "WATCH", "score": 80},
            {"symbol": "A", "signalStatus": "CONFIRMED", "score": 70},
            {"symbol": "C", "signalStatus": "WATCH", "score": 60},
        ]
        enriched = copy.deepcopy(legacy)
        fields = scanner_module.build_breakout_snapshot_fields(
            scanner_module.detect_breakout_attempts(self.single_attempt_candles())
        )
        for item in enriched:
            item.update(copy.deepcopy(fields))
        key = lambda item: (
            item["signalStatus"] != "CONFIRMED", -item["score"], item["symbol"]
        )
        self.assertEqual(
            [item["symbol"] for item in sorted(legacy, key=key)],
            [item["symbol"] for item in sorted(enriched, key=key)],
        )



if __name__ == "__main__":
    unittest.main()


class ShadowScoreStage12Test(unittest.TestCase):
    @staticmethod
    def complete_features(**overrides):
        features = {
            "normalizedMove1h": 2.0,
            "relativeVolume15m": 3.0,
            "breakoutCandleRvol15m": 3.0,
            "quoteVolume24h": 100_000_000,
            "openInterestChange1hPct": 6.0,
            "takerBuyShare1hPct": 56.0,
            "cvdDeltaRatio1hPct": 12.0,
            "breakoutHolding": True,
            "breakoutFreshness": "FRESH_BREAKOUT",
            "trend1h": "BULLISH",
            "spotConfirmation": "STRONG",
            "positioningScenario": "FRESH_LONG_MOMENTUM",
            "initialSetupHolding": True,
            "latestBreakoutAttemptHolding": True,
            "breakoutAttemptCount": 1,
            "retestCount": 1,
            "emaDistanceAtr": 0.5,
            "breakoutExtensionAtr": 0.25,
            "fundingRatePct": 0.005,
            "excessVolatilityRisk": False,
            "buyerAbsorptionRisk": False,
            "leverageOnlyMove": False,
            "dataQuality": "COMPLETE",
            "oiDataAvailable": True,
            "fundingDataAvailable": True,
            "spotDataAvailable": True,
            "spotDataQuality": "AVAILABLE",
            "timeAlignmentAvailable": True,
            "openInterestWindowMinutes": 60.0,
        }
        features.update(overrides)
        return features

    @staticmethod
    def lifecycle_shadow_item(scores, *, data_quality="COMPLETE", score=60,
                              status="WATCH", setup="MOMENTUM_BELOW_RESISTANCE"):
        item = lifecycle_item(status=status, score=score, setup=setup,
                              data_quality=data_quality)
        item.update({
            "legacyScore": score,
            "scores": copy.deepcopy(scores),
            "scoreDetails": {
                name: {
                    "value": value, "components": {},
                    "availableComponentCount": 0,
                    "missingComponents": [], "clamped": False,
                }
                for name, value in scores.items()
            },
            "scoreVersion": scanner_module.SHADOW_SCORE_VERSION,
            "decisionScoreVersion": scanner_module.LEGACY_SCORE_VERSION,
        })
        return item

    def test_four_scores_and_details_are_bounded(self):
        contract = scanner_module.calculate_shadow_scores(self.complete_features())
        self.assertEqual(set(contract["scores"]), set(scanner_module.SHADOW_SCORE_NAMES))
        self.assertEqual(set(contract["scoreDetails"]), set(scanner_module.SHADOW_SCORE_NAMES))
        for name, value in contract["scores"].items():
            self.assertGreaterEqual(value, 0, name)
            self.assertLessEqual(value, 100, name)
            detail = contract["scoreDetails"][name]
            self.assertEqual(detail["value"], value)
            self.assertIn("components", detail)
            self.assertIn("availableComponentCount", detail)
            self.assertIn("missingComponents", detail)
            self.assertIn("clamped", detail)

    def test_risk_direction_is_zero_low_and_hundred_high(self):
        low = scanner_module.calculate_shadow_scores(self.complete_features(
            emaDistanceAtr=0.0, breakoutExtensionAtr=0.0, fundingRatePct=-0.02,
            positioningScenario="SHORT_SQUEEZE_SETUP", quoteVolume24h=300_000_000,
            spotConfirmation="STRONG",
        ))["scores"]["risk"]
        high = scanner_module.calculate_shadow_scores(self.complete_features(
            emaDistanceAtr=4.0, breakoutExtensionAtr=3.0, fundingRatePct=0.12,
            positioningScenario="WEAK_PARTICIPATION", quoteVolume24h=10_000_000,
            spotConfirmation="ABSENT", excessVolatilityRisk=True,
            buyerAbsorptionRisk=True, leverageOnlyMove=True,
        ))["scores"]["risk"]
        self.assertLess(low, high)
        self.assertLessEqual(low, 25)
        self.assertGreaterEqual(high, 85)

    def test_no_spot_pair_is_not_a_confidence_data_error(self):
        available = scanner_module.calculate_shadow_scores(self.complete_features())
        no_pair = scanner_module.calculate_shadow_scores(self.complete_features(
            spotConfirmation="NO_SPOT_PAIR", spotDataAvailable=True,
            spotDataQuality="NOT_APPLICABLE", dataQuality="COMPLETE",
        ))
        self.assertEqual(
            available["scores"]["confidence"], no_pair["scores"]["confidence"]
        )
        self.assertNotIn(
            "spotDataQuality",
            no_pair["scoreDetails"]["confidence"]["missingComponents"],
        )

    def test_spot_time_mismatch_reduces_confidence(self):
        complete = scanner_module.calculate_shadow_scores(self.complete_features())
        mismatch = scanner_module.calculate_shadow_scores(self.complete_features(
            spotConfirmation="TIME_MISMATCH", spotDataAvailable=False,
            spotDataQuality="UNAVAILABLE", dataQuality="PARTIAL",
        ))
        self.assertLess(
            mismatch["scores"]["confidence"], complete["scores"]["confidence"]
        )

    def test_real_time_mismatch_marks_alignment_unavailable_and_confidence_47(self):
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        output, _, _, _ = helper.snapshot(
            spot_effect=(None, "TIME_MISMATCH", 0)
        )
        result = output["results"][0]
        self.assertFalse(result["spotDataAvailable"])
        self.assertEqual(result["spotDataQuality"], "UNAVAILABLE")
        self.assertFalse(result["timeAlignmentAvailable"])
        self.assertEqual(result["dataQuality"], "PARTIAL")
        detail = result["scoreDetails"]["confidence"]
        self.assertEqual(result["scores"]["confidence"], 47)
        self.assertEqual(detail["components"]["timeAlignment"], 0.0)
        self.assertIs(detail["componentInputs"]["timeAlignment"], False)

    def test_no_spot_pair_keeps_time_alignment_available(self):
        contract = scanner_module.calculate_shadow_scores(self.complete_features(
            spotConfirmation="NO_SPOT_PAIR", spotDataAvailable=True,
            spotDataQuality="NOT_APPLICABLE", timeAlignmentAvailable=True,
        ))
        self.assertEqual(contract["scores"]["confidence"], 100)

    def test_derived_risk_features_raise_only_risk_score(self):
        base_features = self.complete_features()
        base = scanner_module.calculate_shadow_scores(base_features)
        for feature_name in (
            "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove"
        ):
            changed_features = copy.deepcopy(base_features)
            changed_features[feature_name] = True
            changed = scanner_module.calculate_shadow_scores(changed_features)
            self.assertGreater(
                changed["scores"]["risk"], base["scores"]["risk"], feature_name
            )
            for score_name in ("opportunity", "setupQuality", "confidence"):
                self.assertEqual(
                    changed["scores"][score_name], base["scores"][score_name],
                    (feature_name, score_name),
                )
            self.assertIs(
                changed["scoreDetails"]["risk"]["componentInputs"][feature_name],
                True,
            )

    def test_excessive_normalized_move_has_higher_risk(self):
        low = scanner_module.calculate_shadow_scores(self.complete_features(
            normalizedMove1h=2.0, excessVolatilityRisk=False,
        ))
        high = scanner_module.calculate_shadow_scores(self.complete_features(
            normalizedMove1h=10.0, excessVolatilityRisk=True,
        ))
        self.assertGreater(high["scores"]["risk"], low["scores"]["risk"])

    def test_legacy_labels_share_the_same_derived_risk_values(self):
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        leverage_output, _, _, _ = helper.snapshot(
            spot_effect=(0.5, "WEAK", 0)
        )
        leverage = leverage_output["results"][0]
        self.assertTrue(leverage["leverageOnlyMove"])
        self.assertIn("LEVERAGE_ONLY_MOVE", leverage["labels"])
        # LEVERAGE_ONLY_MOVE was never a legacy confirmation blocker.
        self.assertEqual(leverage["signalStatus"], "CONFIRMED")

        excessive_output, _, _, _ = helper.snapshot(latest_close=104, atr=1)
        excessive = excessive_output["results"][0]
        self.assertTrue(excessive["excessVolatilityRisk"])
        self.assertIn("OVEREXTENDED_MOVE", excessive["labels"])
        self.assertEqual(excessive["signalStatus"], "WATCH")

        absorption_candles = helper.candles(latest_close=102, latest_volume=30)
        for item in absorption_candles[:22]:
            item[2] = "105"
        absorption_candles[-1][1] = "100"
        absorption_candles[-1][2] = "110"
        absorption_candles[-1][3] = "99"
        absorption_candles[-1][4] = "102"
        absorption_candles[-1][7] = "30"
        absorption_candles[-1][10] = "20"
        absorption_output, _, _, _ = helper.snapshot(
            candles_effect=absorption_candles
        )
        absorption = absorption_output["results"][0]
        self.assertTrue(absorption["buyerAbsorptionRisk"])
        self.assertIn("BUYER_ABSORPTION_RISK", absorption["labels"])
        self.assertEqual(absorption["signalStatus"], "WATCH")

    def test_buyer_absorption_uses_shared_legacy_boolean_and_blocks_confirmation(self):
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        candles = helper.candles(latest_close=102.5, latest_volume=50)
        candles[-1][1] = "100"
        candles[-1][2] = "106"
        candles[-1][3] = "99"
        candles[-1][4] = "102.5"
        candles[-1][10] = "30"
        with patch(
            "main.calculate_breakout",
            return_value=(100.0, False, None, "NO_BREAKOUT", 0),
        ):
            output, _, _, _ = helper.snapshot(
                latest_close=102.5, latest_volume=50,
                candles_effect=candles,
                spot_effect=(2.0, "STRONG", 10),
            )
        result = output["results"][0]
        self.assertTrue(result["buyerAbsorptionRisk"])
        self.assertIn("BUYER_ABSORPTION_RISK", result["labels"])
        self.assertEqual(result["signalStatus"], "WATCH")
        self.assertIs(
            result["scoreDetails"]["risk"]["componentInputs"]["buyerAbsorptionRisk"],
            True,
        )

    def test_risk_component_weights_sum_to_one_hundred(self):
        self.assertEqual(
            sum(scanner_module.SHADOW_SCORE_COMPONENT_WEIGHTS["risk"].values()),
            100,
        )

    def test_shadow_transforms_change_hash_without_changing_decision_mode(self):
        original_hash = scanner_module.build_config_hash()
        original_mode = scanner_module.DECISION_MODE
        mutations = (
            ("opportunity", "normalizedMomentumRange", [1.0, 4.0]),
            ("setupQuality", "freshnessRatios", {
                **scanner_module.SHADOW_SCORE_TRANSFORMS["setupQuality"]["freshnessRatios"],
                "FRESH_BREAKOUT": 0.95,
            }),
            ("risk", "derivedRiskRatios", {"false": 0.0, "true": 0.9}),
            ("confidence", "dataQualityRatios", {"COMPLETE": 1.0, "PARTIAL": 0.25}),
        )
        for score_name, key, value in mutations:
            changed = copy.deepcopy(scanner_module.SHADOW_SCORE_TRANSFORMS)
            changed[score_name][key] = value
            with patch.object(scanner_module, "SHADOW_SCORE_TRANSFORMS", changed):
                self.assertNotEqual(scanner_module.build_config_hash(), original_hash)
                self.assertEqual(scanner_module.DECISION_MODE, original_mode)
        with patch.object(scanner_module, "HISTORICAL_TICKER_WORKERS", 16):
            self.assertEqual(scanner_module.build_config_hash(), original_hash)

    def test_shadow_feature_usage_requires_exact_score_sets(self):
        usage = copy.deepcopy(scanner_module.SHADOW_SCORE_FEATURE_USAGE)
        usage.pop("confidence")
        self.assertFalse(
            scanner_module.shadow_score_feature_usage_report(usage=usage)["valid"]
        )

        weights = copy.deepcopy(scanner_module.SHADOW_SCORE_COMPONENT_WEIGHTS)
        weights.pop("risk")
        self.assertFalse(
            scanner_module.shadow_score_feature_usage_report(weights=weights)["valid"]
        )

        usage = copy.deepcopy(scanner_module.SHADOW_SCORE_FEATURE_USAGE)
        usage["unknownScore"] = {}
        self.assertFalse(
            scanner_module.shadow_score_feature_usage_report(usage=usage)["valid"]
        )

    def test_shadow_feature_usage_requires_explicit_ownership(self):
        self.assertEqual(
            scanner_module.shadow_score_feature_usage_report(),
            {"valid": True, "errors": []},
        )
        usage = copy.deepcopy(scanner_module.SHADOW_SCORE_FEATURE_USAGE)
        usage["risk"]["unauthorizedMomentumRisk"] = "normalizedMove1h"
        report = scanner_module.shadow_score_feature_usage_report(usage)
        self.assertFalse(report["valid"])
        self.assertTrue(any("ownership izni yok" in error for error in report["errors"]))

    def test_shadow_score_calculation_does_not_mutate_features(self):
        features = self.complete_features()
        before = copy.deepcopy(features)
        scanner_module.calculate_shadow_scores(features)
        self.assertEqual(features, before)

    def test_analyzed_result_keeps_legacy_decision_and_adds_shadow_contract(self):
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        output, _, _, _ = helper.snapshot()
        result = output["results"][0]
        self.assertEqual((result["score"], result["legacyScore"]), (88, 88))
        self.assertEqual(result["signalStatus"], "CONFIRMED")
        self.assertEqual(result["setupType"], "BREAKOUT_NOW")
        self.assertEqual(result["scoreVersion"], "2.0-shadow")
        self.assertEqual(result["decisionScoreVersion"], "1.x")
        self.assertEqual(set(result["scores"]), set(scanner_module.SHADOW_SCORE_NAMES))

    def test_shadow_scores_do_not_change_legacy_sort_order(self):
        legacy = [
            {"symbol": "A", "signalStatus": "WATCH", "score": 80,
             "normalizedMove1h": 1.5, "relativeVolume15m": 2.0},
            {"symbol": "B", "signalStatus": "WATCH", "score": 70,
             "normalizedMove1h": 3.0, "relativeVolume15m": 5.0},
        ]
        enriched = copy.deepcopy(legacy)
        enriched[0]["scores"] = {"opportunity": 1, "setupQuality": 1,
                                  "risk": 99, "confidence": 1}
        enriched[1]["scores"] = {"opportunity": 99, "setupQuality": 99,
                                  "risk": 1, "confidence": 99}
        key = lambda item: (
            item["signalStatus"] != "CONFIRMED", -item["score"],
            -item["normalizedMove1h"], -item["relativeVolume15m"],
        )
        self.assertEqual(
            [item["symbol"] for item in sorted(legacy, key=key)],
            [item["symbol"] for item in sorted(enriched, key=key)],
        )

    def test_shadow_only_change_does_not_create_updated_event(self):
        first_scores = {"opportunity": 40, "setupQuality": 50,
                        "risk": 60, "confidence": 70}
        second_scores = {"opportunity": 90, "setupQuality": 90,
                         "risk": 10, "confidence": 95}
        state, history = {}, {"signals": []}
        first_time = datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc)
        first = self.lifecycle_shadow_item(first_scores)
        second = self.lifecycle_shadow_item(second_scores)
        apply_lifecycle_step(state, history, [first], first_time, set())
        events = apply_lifecycle_step(
            state, history, [second],
            datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc), set(),
        )
        self.assertEqual(events[0]["event"], "UNCHANGED")
        self.assertEqual(second["signalEvent"], "UNCHANGED")

    def test_lifecycle_initial_latest_and_extremes(self):
        first_scores = {"opportunity": 40, "setupQuality": 50,
                        "risk": 60, "confidence": 70}
        second_scores = {"opportunity": 80, "setupQuality": 55,
                         "risk": 30, "confidence": 75}
        third_scores = {"opportunity": 65, "setupQuality": 90,
                        "risk": 85, "confidence": 60}
        state, history = {}, {"signals": []}
        for minute, scores in ((30, first_scores), (45, second_scores), (60, third_scores)):
            item = self.lifecycle_shadow_item(scores)
            apply_lifecycle_step(
                state, history, [item],
                datetime(2026, 8, 5, 16 + minute // 60, minute % 60,
                         tzinfo=timezone.utc), set(),
            )
        record = history["signals"][0]
        self.assertEqual(record["initialScores"], first_scores)
        self.assertEqual(record["latestScores"], third_scores)
        self.assertEqual(record["scoreExtremes"], {
            "maxOpportunity": 80,
            "maxSetupQuality": 90,
            "minRisk": 30,
            "maxRisk": 85,
            "maxConfidence": 75,
        })

    def test_partial_raw_scores_are_separate_and_lifecycle_latest_is_preserved(self):
        complete_scores = {"opportunity": 40, "setupQuality": 70,
                           "risk": 35, "confidence": 100}
        partial_scores = {"opportunity": 90, "setupQuality": 20,
                          "risk": 80, "confidence": 35}
        state, history = {}, {"signals": []}
        first = self.lifecycle_shadow_item(
            complete_scores, score=80, status="CONFIRMED", setup="BREAKOUT_NOW"
        )
        apply_lifecycle_step(
            state, history, [first],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        partial = self.lifecycle_shadow_item(
            partial_scores, data_quality="PARTIAL", score=55, status="WATCH"
        )
        apply_lifecycle_step(
            state, history, [partial],
            datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        self.assertEqual(record["latestScores"], complete_scores)
        self.assertEqual(partial["scores"], partial_scores)
        self.assertEqual(partial["rawEvaluation"]["scores"], partial_scores)
        self.assertEqual(
            partial["lifecycleShadowScores"]["latestScores"], complete_scores
        )
        self.assertEqual(partial["score"], partial["legacyScore"])
        self.assertEqual(partial["rawEvaluation"]["legacyScore"], 55)
        self.assertEqual(partial["signalEvent"], "UNCHANGED")

    def test_batch_rebuild_and_resume_preserve_shadow_history(self):
        first_scores = {"opportunity": 35, "setupQuality": 55,
                        "risk": 50, "confidence": 100}
        second_scores = {"opportunity": 75, "setupQuality": 80,
                         "risk": 25, "confidence": 95}
        partial_scores = {"opportunity": 95, "setupQuality": 10,
                          "risk": 90, "confidence": 30}
        rows = []
        for time_value, item in (
            ("2026-08-05T16:30:00+00:00", self.lifecycle_shadow_item(first_scores)),
            ("2026-08-05T16:45:00+00:00", self.lifecycle_shadow_item(second_scores)),
            ("2026-08-05T17:00:00+00:00", self.lifecycle_shadow_item(
                partial_scores, data_quality="PARTIAL"
            )),
        ):
            rows.append({
                "effectiveTimeUtc": time_value, "status": "COMPLETED",
                "matchedResults": [item], "uncertainSymbols": [],
                "lifecycleEvents": [],
            })
        direct_rows = copy.deepcopy(rows)
        _, direct_history = scanner_module.rebuild_batch_lifecycle(direct_rows)
        resumed_rows = json.loads(json.dumps(rows))
        scanner_module.rebuild_batch_lifecycle(resumed_rows[:2])
        _, resumed_history = scanner_module.rebuild_batch_lifecycle(resumed_rows)
        direct = direct_history["signals"][0]
        resumed = resumed_history["signals"][0]
        for field in ("initialScores", "latestScores", "scoreExtremes",
                      "shadowScoreVersion"):
            self.assertEqual(direct[field], resumed[field])
        self.assertEqual(direct["latestScores"], second_scores)

    def test_shadow_score_weights_change_config_hash_but_not_decision_mode(self):
        original_hash = scanner_module.build_config_hash()
        original_weight = scanner_module.SHADOW_SCORE_COMPONENT_WEIGHTS[
            "opportunity"
        ]["normalizedMomentum"]
        try:
            scanner_module.SHADOW_SCORE_COMPONENT_WEIGHTS[
                "opportunity"
            ]["normalizedMomentum"] = original_weight + 1
            changed_hash = scanner_module.build_config_hash()
        finally:
            scanner_module.SHADOW_SCORE_COMPONENT_WEIGHTS[
                "opportunity"
            ]["normalizedMomentum"] = original_weight
        self.assertNotEqual(original_hash, changed_hash)
        self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")


class ShadowScoreStage12LiveLifecycleTest(unittest.TestCase):
    @staticmethod
    def item(scores, *, data_quality="COMPLETE", score=80, status="CONFIRMED"):
        value = lifecycle_item(
            status=status, score=score, setup="BREAKOUT_NOW",
            data_quality=data_quality,
        )
        value.update({
            "legacyScore": score,
            "scores": copy.deepcopy(scores),
            "scoreDetails": {name: {"value": number, "components": {},
                "availableComponentCount": 0, "missingComponents": [],
                "clamped": False} for name, number in scores.items()},
            "scoreVersion": scanner_module.SHADOW_SCORE_VERSION,
            "decisionScoreVersion": scanner_module.LEGACY_SCORE_VERSION,
        })
        return value

    def test_live_partial_preserves_lifecycle_shadow_scores_and_exposes_raw_scores(self):
        complete_scores = {"opportunity": 50, "setupQuality": 75,
                           "risk": 30, "confidence": 100}
        partial_scores = {"opportunity": 90, "setupQuality": 25,
                          "risk": 85, "confidence": 35}
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            first = self.item(complete_scores)
            update_signal_lifecycle([first], "2026-08-05T16:30:00+00:00")
            partial = self.item(
                partial_scores, data_quality="PARTIAL", score=55, status="WATCH"
            )
            update_signal_lifecycle([partial], "2026-08-05T16:45:00+00:00")
            history = json.loads(
                (Path(temporary) / "history.json").read_text(encoding="utf-8")
            )
        self.assertEqual(history["signals"][0]["latestScores"], complete_scores)
        self.assertEqual(partial["scores"], partial_scores)
        self.assertEqual(partial["rawEvaluation"]["scores"], partial_scores)
        self.assertEqual(
            partial["lifecycleShadowScores"]["latestScores"], complete_scores
        )
        self.assertEqual(partial["signalEvent"], "UNCHANGED")


class OpportunityTypeShadowTest(unittest.TestCase):
    def base_features(self, **overrides):
        features = {
            "setupType": "MOMENTUM_BELOW_RESISTANCE",
            "positioningScenario": "MIXED_POSITIONING",
            "normalizedMove1h": 2.0,
            "relativeVolume15m": 2.0,
            "spotRvol15m": None,
            "spotConfirmation": "NO_SPOT_PAIR",
            "fundingRatePct": 0.0,
            "openInterestChange1hPct": 0.0,
            "takerBuyShare1hPct": 50.0,
            "breakoutHolding": False,
            "breakoutFreshness": "NO_BREAKOUT",
            "barsSinceBreakout": None,
            "initialSetupHolding": False,
            "latestBreakoutAttemptHolding": None,
            "latestBreakoutAttempt": {},
            "breakoutAttemptCount": 0,
            "retestCount": 0,
            "trend1h": "NEUTRAL_OR_BEARISH",
            "emaDistanceAtr": 0.5,
            "breakoutExtensionAtr": None,
            "excessVolatilityRisk": False,
            "buyerAbsorptionRisk": False,
            "leverageOnlyMove": False,
            "dataQuality": "COMPLETE",
        }
        features.update(overrides)
        return features

    def classified_item(self, opportunity_type, *, quality="COMPLETE", score=60):
        item = lifecycle_item(status="WATCH", score=score, data_quality=quality)
        item.update({
            "opportunityType": opportunity_type,
            "opportunityTags": ["EARLY_STAGE"],
            "opportunityReasonCodes": [f"TYPE_{opportunity_type}"],
            "classificationQuality": quality,
            "opportunityClassificationVersion": (
                scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION
            ),
            "opportunityTypeChanged": False,
        })
        return item

    def test_each_primary_type_has_a_positive_fixture(self):
        fixtures = {
            "SQUEEZE_SETUP": self.base_features(
                fundingRatePct=-0.02, openInterestChange1hPct=5.0,
                takerBuyShare1hPct=55.0, breakoutHolding=True,
            ),
            "SPOT_LED_BREAKOUT": self.base_features(
                breakoutHolding=True, spotConfirmation="STRONG",
                spotRvol15m=4.0, relativeVolume15m=3.0,
            ),
            "BREAKOUT_RETEST": self.base_features(
                initialSetupHolding=True, latestBreakoutAttemptHolding=True,
                breakoutAttemptCount=1, retestCount=1,
                latestBreakoutAttempt={"status": "HOLDING"},
            ),
            "QUALITY_BREAKOUT": self.base_features(
                breakoutHolding=True, breakoutFreshness="FRESH_BREAKOUT",
                trend1h="BULLISH", latestBreakoutAttemptHolding=True,
                breakoutAttemptCount=1,
                latestBreakoutAttempt={"status": "HOLDING"},
            ),
            "PRE_BREAKOUT_MOMENTUM": self.base_features(),
            "SPECULATIVE_ACCELERATION": self.base_features(
                normalizedMove1h=0.5, relativeVolume15m=0.5,
                leverageOnlyMove=True,
            ),
            "UNCLASSIFIED": self.base_features(
                normalizedMove1h=0.5, relativeVolume15m=0.5,
            ),
        }
        for expected, features in fixtures.items():
            with self.subTest(expected=expected):
                result = scanner_module.classify_opportunity(features)
                self.assertEqual(result["opportunityType"], expected)

    def test_priority_collision_prefers_squeeze(self):
        features = self.base_features(
            fundingRatePct=-0.02, openInterestChange1hPct=6.0,
            takerBuyShare1hPct=56.0, breakoutHolding=True,
            spotConfirmation="STRONG", spotRvol15m=5.0,
            relativeVolume15m=4.0, initialSetupHolding=True,
            latestBreakoutAttemptHolding=True, breakoutAttemptCount=1,
            retestCount=1, latestBreakoutAttempt={"status": "HOLDING"},
            breakoutFreshness="FRESH_BREAKOUT", trend1h="BULLISH",
        )
        self.assertEqual(
            scanner_module.classify_opportunity(features)["opportunityType"],
            "SQUEEZE_SETUP",
        )

    def test_classifier_does_not_use_legacy_or_shadow_scores(self):
        features = self.base_features()
        first = scanner_module.classify_opportunity({
            **features, "score": 1, "scores": {"opportunity": 1}
        })
        second = scanner_module.classify_opportunity({
            **features, "score": 99, "scores": {"opportunity": 99}
        })
        self.assertEqual(first, second)

    def test_failed_and_exhaustion_are_tags_not_primary_types(self):
        result = scanner_module.classify_opportunity(self.base_features(
            breakoutFreshness="FAILED_BREAKOUT", breakoutAttemptCount=1,
            latestBreakoutAttemptHolding=False,
            latestBreakoutAttempt={"status": "FAILED"},
            excessVolatilityRisk=True, buyerAbsorptionRisk=True,
        ))
        self.assertNotIn(result["opportunityType"], {"FAILED_SETUP", "EXHAUSTION_RISK"})
        self.assertIn("FAILED_SETUP", result["opportunityTags"])
        self.assertIn("EXHAUSTION_RISK", result["opportunityTags"])

    def test_setup_type_input_is_not_mutated(self):
        features = self.base_features(setupType="BREAKOUT_HOLD")
        before = copy.deepcopy(features)
        scanner_module.classify_opportunity(features)
        self.assertEqual(features, before)

    def test_partial_snapshot_has_partial_classification_quality(self):
        result = scanner_module.classify_opportunity(
            self.base_features(dataQuality="PARTIAL")
        )
        self.assertEqual(result["classificationQuality"], "PARTIAL")

    def test_type_change_updates_history_but_not_legacy_event(self):
        state, history = {}, {"signals": []}
        first = self.classified_item("PRE_BREAKOUT_MOMENTUM")
        scanner_module.apply_lifecycle_step(
            state, history, [first], datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set()
        )
        second = self.classified_item("BREAKOUT_RETEST")
        events = scanner_module.apply_lifecycle_step(
            state, history, [second], datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc), set()
        )
        record = history["signals"][0]
        self.assertEqual(events[0]["event"], "UNCHANGED")
        self.assertTrue(second["opportunityTypeChanged"])
        self.assertEqual(record["initialOpportunityType"], "PRE_BREAKOUT_MOMENTUM")
        self.assertEqual(record["latestOpportunityType"], "BREAKOUT_RETEST")
        self.assertEqual(
            [entry["type"] for entry in record["opportunityTypeHistory"]],
            ["PRE_BREAKOUT_MOMENTUM", "BREAKOUT_RETEST"],
        )

    def test_same_type_does_not_duplicate_history(self):
        state, history = {}, {"signals": []}
        for minute in (30, 45, 59):
            item = self.classified_item("QUALITY_BREAKOUT")
            scanner_module.apply_lifecycle_step(
                state, history, [item],
                datetime(2026, 8, 5, 16, minute, tzinfo=timezone.utc), set(),
            )
        self.assertEqual(len(history["signals"][0]["opportunityTypeHistory"]), 1)

    def test_partial_preserves_latest_type_and_keeps_raw_classification(self):
        state, history = {}, {"signals": []}
        first = self.classified_item("QUALITY_BREAKOUT")
        scanner_module.apply_lifecycle_step(
            state, history, [first], datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set()
        )
        partial = self.classified_item(
            "SPECULATIVE_ACCELERATION", quality="PARTIAL"
        )
        events = scanner_module.apply_lifecycle_step(
            state, history, [partial], datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc), set()
        )
        record = history["signals"][0]
        self.assertEqual(events[0]["event"], "UNCHANGED")
        self.assertEqual(partial["rawEvaluation"]["opportunityType"], "SPECULATIVE_ACCELERATION")
        self.assertEqual(partial["opportunityType"], "QUALITY_BREAKOUT")
        self.assertEqual(partial["classificationQuality"], "PARTIAL")
        self.assertEqual(record["latestOpportunityType"], "QUALITY_BREAKOUT")
        self.assertEqual(len(record["opportunityTypeHistory"]), 1)

    def test_rebuild_is_idempotent_and_preserves_type_history(self):
        first = self.classified_item("PRE_BREAKOUT_MOMENTUM")
        second = self.classified_item("BREAKOUT_RETEST")
        timeline = [
            {
                "effectiveTimeUtc": "2026-08-05T16:30:00+00:00",
                "status": "COMPLETED", "matchedResults": [first],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
            {
                "effectiveTimeUtc": "2026-08-05T16:45:00+00:00",
                "status": "COMPLETED", "matchedResults": [second],
                "uncertainSymbols": [], "lifecycleEvents": [],
            },
        ]
        _, first_history = scanner_module.rebuild_batch_lifecycle(timeline)
        first_view = copy.deepcopy(first_history["signals"][0]["opportunityTypeHistory"])
        _, second_history = scanner_module.rebuild_batch_lifecycle(timeline)
        self.assertEqual(
            second_history["signals"][0]["opportunityTypeHistory"], first_view
        )
        self.assertEqual(len(first_view), 2)

    def test_classifier_version_and_rules_are_in_model_config(self):
        config = scanner_module.build_model_config()["opportunityClassification"]
        self.assertEqual(config["version"], scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION)
        self.assertEqual(config["priority"], list(scanner_module.OPPORTUNITY_TYPE_PRIORITY))
        self.assertEqual(config["decisionImpact"], "SHADOW_ONLY")

    def test_classifier_rule_change_changes_hash_without_changing_decision_mode(self):
        original_hash = scanner_module.build_config_hash()
        changed = copy.deepcopy(scanner_module.OPPORTUNITY_CLASSIFICATION_RULES)
        changed["spotLed"]["minimumSpotToFuturesRvolRatio"] = 0.95
        with patch.object(scanner_module, "OPPORTUNITY_CLASSIFICATION_RULES", changed):
            self.assertNotEqual(scanner_module.build_config_hash(), original_hash)
            self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")

    def test_primary_type_and_priority_contracts_are_complete(self):
        self.assertEqual(
            set(scanner_module.OPPORTUNITY_TYPE_PRIORITY),
            set(scanner_module.OPPORTUNITY_PRIMARY_TYPES),
        )
        self.assertEqual(scanner_module.OPPORTUNITY_TYPE_PRIORITY[-1], "UNCLASSIFIED")
        self.assertNotIn("FAILED_SETUP", scanner_module.OPPORTUNITY_PRIMARY_TYPES)
        self.assertNotIn("EXHAUSTION_RISK", scanner_module.OPPORTUNITY_PRIMARY_TYPES)

class OpportunityTypeIntegrationTest(unittest.TestCase):
    def test_matched_result_contains_additive_classification_fields(self):
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        output, _, _, _ = helper.snapshot()
        result = output["results"][0]
        self.assertIn(result["opportunityType"], scanner_module.OPPORTUNITY_PRIMARY_TYPES)
        self.assertIsInstance(result["opportunityTags"], list)
        self.assertIsInstance(result["opportunityReasonCodes"], list)
        self.assertEqual(result["classificationQuality"], "COMPLETE")
        self.assertEqual(
            result["opportunityClassificationVersion"],
            scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION,
        )
        self.assertEqual(result["score"], 88)
        self.assertEqual(result["signalStatus"], "CONFIRMED")
        self.assertEqual(result["setupType"], "BREAKOUT_NOW")

    def test_live_lifecycle_persists_type_history_without_new_legacy_event(self):
        first = lifecycle_item(status="WATCH", score=60)
        first.update({
            "opportunityType": "PRE_BREAKOUT_MOMENTUM",
            "opportunityTags": [],
            "opportunityReasonCodes": ["PRE"],
            "classificationQuality": "COMPLETE",
            "opportunityClassificationVersion": scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION,
        })
        second = copy.deepcopy(first)
        second.update({
            "opportunityType": "BREAKOUT_RETEST",
            "opportunityReasonCodes": ["RETEST"],
        })
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            first_counts = update_signal_lifecycle(
                [first], "2026-08-05T16:30:00+00:00"
            )
            second_counts = update_signal_lifecycle(
                [second], "2026-08-05T16:45:00+00:00"
            )
            history = json.loads((Path(temporary) / "history.json").read_text())
        self.assertEqual(first_counts["NEW"], 1)
        self.assertEqual(second_counts["UNCHANGED"], 1)
        record = history["signals"][0]
        self.assertEqual(record["initialOpportunityType"], "PRE_BREAKOUT_MOMENTUM")
        self.assertEqual(record["latestOpportunityType"], "BREAKOUT_RETEST")
        self.assertEqual(len(record["opportunityTypeHistory"]), 2)

    def test_partial_first_sighting_defers_reliable_lifecycle_classification(self):
        item = lifecycle_item(data_quality="PARTIAL")
        item.update({
            "opportunityType": "SPECULATIVE_ACCELERATION",
            "opportunityTags": ["FUTURES_LED"],
            "opportunityReasonCodes": ["PARTIAL"],
            "classificationQuality": "PARTIAL",
            "opportunityClassificationVersion": scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION,
        })
        state, history = {}, {"signals": []}
        scanner_module.apply_lifecycle_step(
            state, history, [item],
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc), set(),
        )
        record = history["signals"][0]
        self.assertIsNone(record["initialOpportunityType"])
        self.assertIsNone(record["latestOpportunityType"])
        self.assertEqual(record["opportunityTypeHistory"], [])
        self.assertEqual(item["opportunityType"], "SPECULATIVE_ACCELERATION")

    def test_priority_order_matches_stage_contract(self):
        self.assertEqual(scanner_module.OPPORTUNITY_TYPE_PRIORITY, (
            "SQUEEZE_SETUP", "SPOT_LED_BREAKOUT", "BREAKOUT_RETEST",
            "QUALITY_BREAKOUT", "PRE_BREAKOUT_MOMENTUM",
            "SPECULATIVE_ACCELERATION", "UNCLASSIFIED",
        ))


class MarketPhaseStage14Test(unittest.TestCase):
    def phase_item(self, *, normalized=1.2, rvol=1.7, taker=51.0, cvd=1.0,
                   oi=1.0, retest_times=None, failed=False, data_quality="COMPLETE",
                   excess=False, absorption=False, leverage=False,
                   ema_distance=1.0, breakout_extension=0.5, funding=0.0,
                   opportunity_type="QUALITY_BREAKOUT"):
        item = lifecycle_item(status="WATCH", score=60, data_quality=data_quality)
        retest_times = list(retest_times or [])
        attempt = {
            "attemptId": "1000-100.0",
            "level": 100.0,
            "breakoutCandleOpenTime": 1_000,
            "breakoutCandleCloseTime": 1_999,
            "status": "FAILED" if failed else "HOLDING",
            "barsSinceBreakout": 1,
            "firstFailureTime": 4_999 if failed else None,
            "retestCandleCloseTimes": retest_times,
            "retestCount": len(retest_times),
        }
        item.update({
            "legacyScore": item["score"],
            "scores": {"opportunity": 50, "setupQuality": 60, "risk": 30, "confidence": 100},
            "scoreDetails": {},
            "scoreVersion": scanner_module.SHADOW_SCORE_VERSION,
            "decisionScoreVersion": scanner_module.LEGACY_SCORE_VERSION,
            "opportunityType": opportunity_type,
            "opportunityTags": [],
            "opportunityReasonCodes": ["TEST_OPPORTUNITY"],
            "classificationQuality": data_quality,
            "opportunityClassificationVersion": scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION,
            "normalizedMove1h": normalized,
            "relativeVolume15m": rvol,
            "takerBuyShare1hPct": taker,
            "cvdDeltaRatio1hPct": cvd,
            "openInterestChange1hPct": oi,
            "breakoutHolding": not failed,
            "breakoutFreshness": "FAILED_BREAKOUT" if failed else "FRESH_BREAKOUT",
            "initialSetupHolding": not failed,
            "latestBreakoutAttemptHolding": not failed,
            "latestBreakoutAttempt": copy.deepcopy(attempt),
            "initialVisibleBreakoutAttempt": copy.deepcopy(attempt),
            "breakoutAttempts": [copy.deepcopy(attempt)],
            "breakoutAttemptCount": 1,
            "retestCount": len(retest_times),
            "breakoutObservationWindow": [],
            "emaDistanceAtr": ema_distance,
            "breakoutExtensionAtr": breakout_extension,
            "buyerAbsorptionRisk": absorption,
            "excessVolatilityRisk": excess,
            "leverageOnlyMove": leverage,
            "fundingRatePct": funding,
        })
        return item

    @staticmethod
    def at(minute):
        return datetime(2026, 8, 5, 16, minute, tzinfo=timezone.utc)

    def advance(self, state, history, item, minute):
        return scanner_module.apply_lifecycle_step(
            state, history, [item], self.at(minute), set()
        )

    def reach_expansion(self):
        state, history = {}, {"signals": []}
        first = self.phase_item()
        self.advance(state, history, first, 0)
        second = self.phase_item(normalized=2.0, rvol=3.0, taker=55, cvd=5, oi=4)
        events = self.advance(state, history, second, 15)
        self.assertEqual(events[0]["event"], "UNCHANGED")
        self.assertEqual(second["marketPhase"], "EXPANSION")
        return state, history, first, second

    def reach_acceptance(self):
        state, history, _, _ = self.reach_expansion()
        first = self.phase_item(
            normalized=1.8, rvol=2.5, taker=53, cvd=2, oi=3,
            retest_times=[3_999],
        )
        self.advance(state, history, first, 30)
        second = self.phase_item(
            normalized=1.7, rvol=2.3, taker=52, cvd=1, oi=2,
            retest_times=[3_999, 4_999],
        )
        self.advance(state, history, second, 45)
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "ACCEPTANCE")
        return state, history, first, second

    def reach_exhaustion(self):
        state, history, _, _ = self.reach_expansion()
        for minute in (30, 40):
            self.advance(
                state, history,
                self.phase_item(normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2),
                minute,
            )
        for minute in (50, 55):
            self.advance(
                state, history,
                self.phase_item(
                    normalized=0.8, rvol=1.4, taker=46, cvd=-7, oi=-4,
                    excess=True,
                ),
                minute,
            )
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "EXHAUSTION")
        return state, history

    def test_new_lifecycle_starts_in_ignition(self):
        state, history = {}, {"signals": []}
        item = self.phase_item()
        events = self.advance(state, history, item, 0)
        record = history["signals"][0]
        self.assertEqual(events[0]["event"], "NEW")
        self.assertEqual(item["marketPhase"], "IGNITION")
        self.assertEqual(record["initialMarketPhase"], "IGNITION")
        self.assertEqual(record["latestMarketPhase"], "IGNITION")
        self.assertEqual([row["phase"] for row in record["phaseHistory"]], ["IGNITION"])

    def test_ignition_transitions_to_expansion_without_changing_legacy_event(self):
        state, history, _, second = self.reach_expansion()
        record = history["signals"][0]
        self.assertEqual(second["signalEvent"], "UNCHANGED")
        self.assertTrue(second["marketPhaseChanged"])
        self.assertEqual(record["latestMarketPhase"], "EXPANSION")
        self.assertEqual([row["phase"] for row in record["phaseHistory"]], ["IGNITION", "EXPANSION"])

    def test_expansion_to_acceptance_requires_two_confirmations(self):
        state, history, _, _ = self.reach_expansion()
        first = self.phase_item(
            normalized=1.8, rvol=2.5, taker=53, cvd=2, oi=3,
            retest_times=[3_999],
        )
        self.advance(state, history, first, 30)
        self.assertEqual((first["marketPhaseCandidate"], first["marketPhase"]),
                         ("ACCEPTANCE", "EXPANSION"))
        self.assertEqual(first["phaseConfirmationCount"], 1)
        second = self.phase_item(
            normalized=1.7, rvol=2.3, taker=52, cvd=1, oi=2,
            retest_times=[3_999, 4_999],
        )
        self.advance(state, history, second, 45)
        self.assertEqual(second["marketPhase"], "ACCEPTANCE")
        self.assertEqual(second["phaseConfirmationCount"], 0)

    def test_expansion_to_decay_requires_two_confirmations(self):
        state, history, _, _ = self.reach_expansion()
        first = self.phase_item(normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2)
        self.advance(state, history, first, 30)
        self.assertEqual((first["marketPhaseCandidate"], first["marketPhase"]),
                         ("DECAY", "EXPANSION"))
        self.assertEqual(first["phaseConfirmationCount"], 1)
        second = self.phase_item(normalized=0.9, rvol=1.5, taker=48, cvd=-4, oi=-1)
        self.advance(state, history, second, 45)
        self.assertEqual(second["marketPhase"], "DECAY")

    def test_decay_to_exhaustion_requires_two_confirmations(self):
        state, history, _, _ = self.reach_expansion()
        for minute in (30, 45):
            self.advance(
                state, history,
                self.phase_item(normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2),
                minute,
            )
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "DECAY")
        first = self.phase_item(
            normalized=0.9, rvol=1.5, taker=47, cvd=-6, oi=-3, excess=True
        )
        self.advance(state, history, first, 50)
        self.assertEqual((first["marketPhaseCandidate"], first["marketPhase"]),
                         ("EXHAUSTION", "DECAY"))
        self.assertEqual(first["phaseConfirmationCount"], 1)
        second = self.phase_item(
            normalized=0.8, rvol=1.4, taker=46, cvd=-7, oi=-4, excess=True
        )
        self.advance(state, history, second, 55)
        self.assertEqual(second["marketPhase"], "EXHAUSTION")

    def test_structural_failure_is_immediate(self):
        state, history, _, _ = self.reach_expansion()
        failed = self.phase_item(failed=True)
        self.advance(state, history, failed, 30)
        self.assertEqual(failed["marketPhaseCandidate"], "FAILED")
        self.assertEqual(failed["marketPhase"], "FAILED")
        self.assertTrue(failed["marketPhaseChanged"])
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "FAILED")

    def test_invalid_transition_is_rejected_with_reason_code(self):
        record = scanner_module.new_market_phase_lifecycle(self.phase_item(), "2026-08-05T16:00:00+00:00")
        applied = scanner_module.apply_market_phase_candidate(
            record, "ACCEPTANCE", ["TEST_INVALID"], "2026-08-05T16:15:00+00:00"
        )
        self.assertEqual(applied["phase"], "IGNITION")
        self.assertFalse(applied["changed"])
        self.assertIn("INVALID_TRANSITION_IGNITION_TO_ACCEPTANCE", applied["reasonCodes"])

    def test_partial_does_not_change_phase_or_pending_counter(self):
        state, history, _, _ = self.reach_expansion()
        first_decay = self.phase_item(normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2)
        self.advance(state, history, first_decay, 30)
        record = history["signals"][0]
        before_snapshot = copy.deepcopy(record["latestPhaseFeatureSnapshot"])
        self.assertEqual(record["pendingPhaseCount"], 1)
        partial = self.phase_item(
            normalized=0.7, rvol=1.2, taker=45, cvd=-10, oi=-5,
            data_quality="PARTIAL", excess=True,
        )
        self.advance(state, history, partial, 45)
        self.assertEqual(record["latestMarketPhase"], "EXPANSION")
        self.assertEqual(record["pendingPhaseCandidate"], "DECAY")
        self.assertEqual(record["pendingPhaseCount"], 1)
        self.assertEqual(record["latestPhaseFeatureSnapshot"], before_snapshot)
        self.assertEqual(partial["marketPhase"], "EXPANSION")
        self.assertEqual(partial["rawEvaluation"]["marketPhaseCandidate"], "EXHAUSTION")
        self.assertEqual(partial["signalEvent"], "UNCHANGED")

    def test_rebuild_is_idempotent_and_resume_equivalent(self):
        items = [
            self.phase_item(),
            self.phase_item(normalized=2.0, rvol=3.0, taker=55, cvd=5, oi=4),
            self.phase_item(normalized=1.8, rvol=2.5, taker=53, cvd=2, oi=3,
                            retest_times=[3_999]),
            self.phase_item(normalized=1.7, rvol=2.3, taker=52, cvd=1, oi=2,
                            retest_times=[3_999, 4_999]),
        ]
        timeline = []
        for index, item in enumerate(items):
            timeline.append({
                "effectiveTimeUtc": (self.at(index * 15)).isoformat(timespec="seconds"),
                "status": "COMPLETED", "matchedResults": [item],
                "uncertainSymbols": [], "lifecycleEvents": [],
            })
        direct_rows = copy.deepcopy(timeline)
        _, direct_history = scanner_module.rebuild_batch_lifecycle(direct_rows)
        first_view = copy.deepcopy(direct_history["signals"][0]["phaseHistory"])
        scanner_module.rebuild_batch_lifecycle(direct_rows)
        self.assertEqual(direct_rows[0]["matchedResults"], timeline[0]["matchedResults"])
        resumed_rows = copy.deepcopy(timeline)
        scanner_module.rebuild_batch_lifecycle(resumed_rows[:2])
        _, resumed_history = scanner_module.rebuild_batch_lifecycle(resumed_rows)
        direct = direct_history["signals"][0]
        resumed = resumed_history["signals"][0]
        for field in (
            "initialMarketPhase", "latestMarketPhase", "phaseHistory",
            "pendingPhaseCandidate", "pendingPhaseCount", "latestPhaseFeatureSnapshot",
        ):
            self.assertEqual(direct[field], resumed[field])
        self.assertEqual(direct["phaseHistory"], first_view)

    def test_opportunity_type_and_market_phase_are_independent(self):
        state, history, _, _ = self.reach_expansion()
        for minute in (30, 45):
            item = self.phase_item(
                normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2,
                opportunity_type="QUALITY_BREAKOUT",
            )
            self.advance(state, history, item, minute)
        self.assertEqual(item["opportunityType"], "QUALITY_BREAKOUT")
        self.assertEqual(item["marketPhase"], "DECAY")

    def test_decay_to_expansion_recovery_requires_two_confirmations(self):
        state, history, _, _ = self.reach_expansion()
        for minute in (30, 45):
            self.advance(
                state, history,
                self.phase_item(normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2),
                minute,
            )
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "DECAY")
        first = self.phase_item(normalized=2.2, rvol=3.2, taker=56, cvd=6, oi=5)
        self.advance(state, history, first, 50)
        self.assertEqual((first["marketPhaseCandidate"], first["marketPhase"]),
                         ("EXPANSION", "DECAY"))
        self.assertEqual(first["phaseConfirmationCount"], 1)
        second = self.phase_item(normalized=2.4, rvol=3.4, taker=57, cvd=7, oi=6)
        self.advance(state, history, second, 55)
        self.assertEqual(second["marketPhase"], "EXPANSION")

    def test_exhaustion_remains_stable_while_pressure_is_supported(self):
        current = scanner_module.extract_market_phase_features(self.phase_item(
            normalized=0.8, rvol=1.4, taker=46, cvd=-7, oi=-4,
            excess=True, absorption=True,
        ))
        previous = scanner_module.extract_market_phase_features(self.phase_item(
            normalized=0.9, rvol=1.5, taker=47, cvd=-6, oi=-3,
            excess=True,
        ))
        inferred = scanner_module.infer_market_phase_candidate(
            current, previous, {"latestMarketPhase": "EXHAUSTION"}
        )
        self.assertEqual(inferred["candidate"], "EXHAUSTION")
        self.assertIn("CURRENT_PHASE_STABLE", inferred["reasonCodes"])

    def test_exhaustion_recovery_to_decay_requires_two_confirmations(self):
        state, history = self.reach_exhaustion()
        first = self.phase_item(
            normalized=1.2, rvol=1.8, taker=51, cvd=1, oi=1,
            excess=False, absorption=False, leverage=False,
            ema_distance=1.0, breakout_extension=0.5, funding=0.0,
        )
        self.advance(state, history, first, 56)
        self.assertEqual((first["marketPhaseCandidate"], first["marketPhase"]),
                         ("DECAY", "EXHAUSTION"))
        self.assertEqual(first["phaseConfirmationCount"], 1)
        self.assertIn("EXHAUSTION_PRESSURE_COOLING", first["marketPhaseReasonCodes"])
        second = self.phase_item(
            normalized=1.3, rvol=1.9, taker=52, cvd=2, oi=2,
            excess=False, absorption=False, leverage=False,
            ema_distance=1.0, breakout_extension=0.5, funding=0.0,
        )
        self.advance(state, history, second, 57)
        self.assertEqual(second["marketPhaseCandidate"], "DECAY")
        self.assertEqual(second["marketPhase"], "DECAY")
        self.assertTrue(second["marketPhaseChanged"])
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "DECAY")

    def test_acceptance_reacceleration_to_expansion_requires_two_confirmations(self):
        state, history, _, _ = self.reach_acceptance()
        first = self.phase_item(
            normalized=2.5, rvol=4.0, taker=58, cvd=10, oi=8,
            retest_times=[3_999, 4_999],
        )
        self.advance(state, history, first, 50)
        self.assertEqual((first["marketPhaseCandidate"], first["marketPhase"]),
                         ("EXPANSION", "ACCEPTANCE"))
        self.assertEqual(first["phaseConfirmationCount"], 1)
        self.assertIn("ACCEPTED_BREAKOUT_REENTERING_EXPANSION",
                      first["marketPhaseReasonCodes"])
        second = self.phase_item(
            normalized=2.9, rvol=4.8, taker=61, cvd=15, oi=11,
            retest_times=[3_999, 4_999],
        )
        self.advance(state, history, second, 55)
        self.assertEqual(second["marketPhaseCandidate"], "EXPANSION")
        self.assertEqual(second["marketPhase"], "EXPANSION")
        self.assertTrue(second["marketPhaseChanged"])
        self.assertEqual(history["signals"][0]["latestMarketPhase"], "EXPANSION")

    def test_stable_acceptance_does_not_reexpand_from_absolute_values_alone(self):
        state, history, _, accepted = self.reach_acceptance()
        stable = self.phase_item(
            normalized=accepted["normalizedMove1h"],
            rvol=accepted["relativeVolume15m"],
            taker=accepted["takerBuyShare1hPct"],
            cvd=accepted["cvdDeltaRatio1hPct"],
            oi=accepted["openInterestChange1hPct"],
            retest_times=[3_999, 4_999],
        )
        self.advance(state, history, stable, 50)
        self.assertEqual(stable["marketPhaseCandidate"], "ACCEPTANCE")
        self.assertEqual(stable["marketPhase"], "ACCEPTANCE")
        self.assertFalse(stable["marketPhaseChanged"])

    def test_transition_map_edges_are_reachable_through_inference(self):
        def features(**kwargs):
            return scanner_module.extract_market_phase_features(self.phase_item(**kwargs))

        ignition = features(normalized=1.2, rvol=1.7, taker=51, cvd=1, oi=1)
        expansion = features(normalized=2.0, rvol=3.0, taker=55, cvd=5, oi=4)
        acceptance = features(
            normalized=1.8, rvol=2.5, taker=53, cvd=2, oi=3,
            retest_times=[3_999],
        )
        weak = features(normalized=0.8, rvol=1.2, taker=46, cvd=-8, oi=-4)
        exhaustion = features(
            normalized=1.0, rvol=1.5, taker=48, cvd=-5, oi=-2,
            excess=True, absorption=True,
        )
        cooled = features(normalized=1.2, rvol=1.8, taker=51, cvd=1, oi=1)
        failed = features(failed=True)
        reaccelerating = features(normalized=2.5, rvol=4.0, taker=58, cvd=10, oi=8,
                                  retest_times=[3_999])

        cases = {
            ("IGNITION", "EXPANSION"): (reaccelerating, ignition),
            ("IGNITION", "FAILED"): (failed, ignition),
            ("EXPANSION", "ACCEPTANCE"): (acceptance, expansion),
            ("EXPANSION", "DECAY"): (weak, expansion),
            ("EXPANSION", "EXHAUSTION"): (exhaustion, expansion),
            ("EXPANSION", "FAILED"): (failed, expansion),
            ("ACCEPTANCE", "EXPANSION"): (reaccelerating, acceptance),
            ("ACCEPTANCE", "DECAY"): (weak, acceptance),
            ("ACCEPTANCE", "FAILED"): (failed, acceptance),
            ("DECAY", "EXPANSION"): (reaccelerating, weak),
            ("DECAY", "EXHAUSTION"): (exhaustion, weak),
            ("DECAY", "FAILED"): (failed, weak),
            ("EXHAUSTION", "DECAY"): (cooled, exhaustion),
            ("EXHAUSTION", "FAILED"): (failed, exhaustion),
        }
        self.assertEqual(set(cases), {
            (source, target)
            for source, targets in scanner_module.MARKET_PHASE_TRANSITIONS.items()
            for target in targets
        })
        for (source, target), (current, previous) in cases.items():
            with self.subTest(source=source, target=target):
                inferred = scanner_module.infer_market_phase_candidate(
                    current, previous, {"latestMarketPhase": source}
                )
                self.assertEqual(inferred["candidate"], target)

    def test_partial_recovery_and_reexpansion_do_not_mutate_lifecycle_state(self):
        scenarios = []
        exhaustion_state, exhaustion_history = self.reach_exhaustion()
        scenarios.append((
            exhaustion_state, exhaustion_history,
            self.phase_item(
                normalized=1.2, rvol=1.8, taker=51, cvd=1, oi=1,
                data_quality="PARTIAL",
            ),
            56, "DECAY",
        ))
        acceptance_state, acceptance_history, _, _ = self.reach_acceptance()
        scenarios.append((
            acceptance_state, acceptance_history,
            self.phase_item(
                normalized=2.5, rvol=4.0, taker=58, cvd=10, oi=8,
                retest_times=[3_999, 4_999], data_quality="PARTIAL",
            ),
            50, "EXPANSION",
        ))
        for state, history, partial, minute, expected_candidate in scenarios:
            record = history["signals"][0]
            before = {
                field: copy.deepcopy(record.get(field))
                for field in (
                    "latestMarketPhase", "pendingPhaseCandidate", "pendingPhaseCount",
                    "latestPhaseFeatureSnapshot", "phaseHistory",
                )
            }
            self.advance(state, history, partial, minute)
            self.assertEqual(partial["rawEvaluation"]["marketPhaseCandidate"],
                             expected_candidate)
            for field, value in before.items():
                self.assertEqual(record.get(field), value)

    def test_reexpansion_recovery_and_reason_policy_are_hashed(self):
        original = scanner_module.build_config_hash()
        changed_reexpansion = copy.deepcopy(scanner_module.MARKET_PHASE_INFERENCE_RULES)
        changed_reexpansion["reExpansion"]["minimumStrengtheningEvidenceCount"] = 3
        changed_recovery = copy.deepcopy(scanner_module.MARKET_PHASE_INFERENCE_RULES)
        changed_recovery["exhaustionRecovery"]["candidateWhenPressureCools"] = "FAILED"
        changed_reasons = copy.deepcopy(scanner_module.MARKET_PHASE_REASON_CODE_POLICY)
        changed_reasons["reExpansion"]["summary"] = "REACCELERATION_POLICY_CHANGED"
        for target, changed in (
            ("MARKET_PHASE_INFERENCE_RULES", changed_reexpansion),
            ("MARKET_PHASE_INFERENCE_RULES", changed_recovery),
            ("MARKET_PHASE_REASON_CODE_POLICY", changed_reasons),
        ):
            with self.subTest(target=target, changed=changed):
                with patch.object(scanner_module, target, changed):
                    self.assertNotEqual(scanner_module.build_config_hash(), original)
                    self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")
        config = scanner_module.build_model_config()["marketPhase"]
        self.assertIn("reExpansion", config["inferenceRules"])
        self.assertIn("exhaustionRecovery", config["inferenceRules"])
        self.assertEqual(config["reasonCodePolicy"],
                         scanner_module.MARKET_PHASE_REASON_CODE_POLICY)

    def test_phase_inference_does_not_use_scores(self):
        current = scanner_module.extract_market_phase_features(self.phase_item(
            normalized=2.0, rvol=3.0, taker=55, cvd=5, oi=4
        ))
        previous = scanner_module.extract_market_phase_features(self.phase_item())
        first = scanner_module.infer_market_phase_candidate(
            {**current, "score": 1, "scores": {"opportunity": 1}},
            previous, {"latestMarketPhase": "IGNITION"},
        )
        second = scanner_module.infer_market_phase_candidate(
            {**current, "score": 99, "scores": {"opportunity": 99}},
            previous, {"latestMarketPhase": "IGNITION"},
        )
        self.assertEqual(first, second)

    def test_market_phase_config_is_versioned_and_hashed(self):
        config = scanner_module.build_model_config()["marketPhase"]
        self.assertEqual(config["version"], scanner_module.MARKET_PHASE_VERSION)
        self.assertEqual(config["decisionImpact"], "SHADOW_ONLY")
        self.assertEqual(set(config["phases"]), set(scanner_module.MARKET_PHASES))
        original = scanner_module.build_config_hash()
        changed = copy.deepcopy(scanner_module.MARKET_PHASE_INFERENCE_RULES)
        changed["decay"]["minimumWeakeningEvidenceCount"] = 3
        with patch.object(scanner_module, "MARKET_PHASE_INFERENCE_RULES", changed):
            self.assertNotEqual(scanner_module.build_config_hash(), original)
            self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")


class MarketPhaseStage14IntegrationTest(unittest.TestCase):
    def test_matched_result_contains_phase_fields(self):
        helper = DeferredExpensiveRequestsTest()
        helper.setUp()
        output, _, _, _ = helper.snapshot()
        result = output["results"][0]
        self.assertIn(result["marketPhaseCandidate"], scanner_module.MARKET_PHASES)
        self.assertEqual(result["marketPhase"], "IGNITION")
        self.assertIsInstance(result["marketPhaseReasonCodes"], list)
        self.assertEqual(result["phaseConfirmationCount"], 0)
        self.assertEqual(result["marketPhaseVersion"], scanner_module.MARKET_PHASE_VERSION)
        self.assertEqual(result["score"], 88)
        self.assertEqual(result["signalStatus"], "CONFIRMED")
        self.assertEqual(result["setupType"], "BREAKOUT_NOW")

    def test_live_lifecycle_persists_phase_without_new_legacy_event(self):
        helper = MarketPhaseStage14Test()
        first = helper.phase_item()
        second = helper.phase_item(normalized=2.0, rvol=3.0, taker=55, cvd=5, oi=4)
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            first_counts = update_signal_lifecycle([first], "2026-08-05T16:00:00+00:00")
            second_counts = update_signal_lifecycle([second], "2026-08-05T16:15:00+00:00")
            history = json.loads((Path(temporary) / "history.json").read_text())
        self.assertEqual(first_counts["NEW"], 1)
        self.assertEqual(second_counts["UNCHANGED"], 1)
        record = history["signals"][0]
        self.assertEqual(record["initialMarketPhase"], "IGNITION")
        self.assertEqual(record["latestMarketPhase"], "EXPANSION")
        self.assertEqual([row["phase"] for row in record["phaseHistory"]],
                         ["IGNITION", "EXPANSION"])

    def test_active_at_range_end_does_not_close_phase_history(self):
        helper = MarketPhaseStage14Test()
        state, history = {}, {"signals": []}
        helper.advance(state, history, helper.phase_item(), 0)
        helper.advance(
            state, history,
            helper.phase_item(normalized=2.0, rvol=3.0, taker=55, cvd=5, oi=4), 15,
        )
        before = copy.deepcopy(history["signals"][0]["phaseHistory"])
        record = history["signals"][0]
        record["lifecycleStatus"] = "ACTIVE_AT_RANGE_END"
        self.assertEqual(record["phaseHistory"], before)
        self.assertEqual(record["latestMarketPhase"], "EXPANSION")


class SnapshotOutcomeStage15Test(unittest.TestCase):
    def snapshot_item(self, analysis_price=100.0, direction="LONG", data_quality="COMPLETE"):
        item = lifecycle_item(
            analysis_price=analysis_price,
            current_price=analysis_price,
            data_quality=data_quality,
        )
        item.update({
            "legacyScore": item["score"],
            "scores": {
                "opportunity": 50,
                "setupQuality": 55,
                "risk": 40,
                "confidence": 90,
            },
            "scoreVersion": scanner_module.SHADOW_SCORE_VERSION,
            "decisionScoreVersion": scanner_module.LEGACY_SCORE_VERSION,
            "opportunityType": "UNCLASSIFIED",
            "opportunityTags": [],
            "opportunityReasonCodes": [],
            "classificationQuality": data_quality,
            "marketPhaseCandidate": "IGNITION",
            "marketPhase": "IGNITION",
            "marketPhaseReasonCodes": ["INITIAL_PHASE"],
            "signalDirection": direction,
        })
        return item

    def completed_row(self, timestamp, item):
        return {
            "effectiveTimeUtc": timestamp,
            "status": "COMPLETED",
            "modelMetadataRef": scanner_module.build_model_metadata_ref(),
            "matchedResults": [copy.deepcopy(item)],
            "uncertainSymbols": [],
            "lifecycleEvents": [],
        }

    def three_point_timeline(self):
        rows = [
            self.completed_row("2026-08-05T16:30:00+00:00", self.snapshot_item(100)),
            self.completed_row("2026-08-05T16:45:00+00:00", self.snapshot_item(101)),
            self.completed_row("2026-08-05T17:00:00+00:00", self.snapshot_item(102)),
        ]
        scanner_module.rebuild_batch_lifecycle(rows)
        return rows

    def test_three_points_create_three_snapshots_for_one_lifecycle(self):
        records = scanner_module.rebuild_snapshot_outcomes(self.three_point_timeline())
        self.assertEqual(len(records), 3)
        self.assertEqual(len({record["lifecycleId"] for record in records}), 1)
        self.assertEqual(
            [record["snapshotSequenceInLifecycle"] for record in records], [1, 2, 3]
        )
        self.assertEqual(
            [record["lifecycleSnapshotCount"] for record in records], [3, 3, 3]
        )

    def test_snapshot_id_is_deterministic_and_versioned(self):
        first = scanner_module.build_snapshot_id("MMTUSDT", 1_785_948_300_000)
        second = scanner_module.build_snapshot_id("MMTUSDT", 1_785_948_300_000)
        self.assertEqual(first, second)
        self.assertEqual(first, "v1.4.0-MMTUSDT-1785948300000")

    def test_reference_price_uses_analysis_price_not_lifecycle_signal_price(self):
        item = self.snapshot_item(110)
        item["signalPrice"] = 100
        record = scanner_module.build_snapshot_outcome_record(
            item, 1_785_948_300_000, lifecycle_id="L1"
        )
        self.assertEqual(record["referencePrice"], 110)
        self.assertEqual(
            record["referencePriceBasis"],
            scanner_module.SNAPSHOT_REFERENCE_PRICE_BASIS,
        )
        self.assertNotIn("signalPrice", record)

    def test_exact_horizon_candle_is_used(self):
        record = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(100), 0, lifecycle_id="L1"
        )
        exact = outcome_candle(0, 103, 99, 102)
        wrong = outcome_candle(900_000, 120, 80, 110)
        scanner_module.evaluate_outcome_fields(
            record,
            {900_000: exact, 1_800_000: wrong},
            900_000,
            "2026-08-05T00:00:00+00:00",
        )
        result = record["outcomes"]["15m"]
        self.assertEqual(result["sourceCandleOpenTime"], 0)
        self.assertEqual(result["price"], 102)
        self.assertAlmostEqual(result["returnPct"], 2)

    def test_long_and_short_directional_snapshot_returns(self):
        candle_row = outcome_candle(0, 101, 89, 90)
        long_record = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(100, "LONG"), 0, lifecycle_id="LONG-1"
        )
        short_record = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(100, "SHORT"), 0, lifecycle_id="SHORT-1"
        )
        for record in (long_record, short_record):
            scanner_module.evaluate_outcome_fields(
                record, {900_000: candle_row}, 900_000, "now"
            )
        self.assertAlmostEqual(long_record["outcomes"]["15m"]["returnPct"], -10)
        self.assertAlmostEqual(short_record["outcomes"]["15m"]["returnPct"], 10)

    def test_snapshot_mfe_and_mae_are_calculated(self):
        record = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(100), 0, lifecycle_id="L1"
        )
        candles = [
            outcome_candle(0, 103, 98, 101),
            outcome_candle(900_000, 106, 97, 104),
            outcome_candle(1_800_000, 105, 95, 99),
            outcome_candle(2_700_000, 108, 96, 107),
        ]
        by_due = {int(row[6]) + 1: row for row in candles}
        scanner_module.evaluate_outcome_fields(record, by_due, 3_600_000, "now")
        self.assertEqual(record["excursions"]["1h"]["status"], "EVALUATED")
        self.assertAlmostEqual(record["excursions"]["1h"]["mfePct"], 8)
        self.assertAlmostEqual(record["excursions"]["1h"]["maePct"], -5)

    def test_future_evaluation_does_not_mutate_prediction_fields(self):
        record = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(100), 0, lifecycle_id="L1"
        )
        protected = {
            field: copy.deepcopy(record[field])
            for field in (
                "legacyScore", "scores", "marketPhase", "opportunityType",
                "features", "referencePrice", "lifecycleId",
            )
        }
        scanner_module.evaluate_outcome_fields(
            record, {900_000: outcome_candle(0, 105, 95, 104)}, 900_000, "now"
        )
        for field, value in protected.items():
            self.assertEqual(record[field], value)

    def test_timeline_matched_results_remain_immutable(self):
        timeline = self.three_point_timeline()
        raw_before = copy.deepcopy([row["matchedResults"] for row in timeline])
        scanner_module.rebuild_snapshot_outcomes(timeline)
        self.assertEqual([row["matchedResults"] for row in timeline], raw_before)

    def test_run_local_outcome_reuse_fetches_symbol_once(self):
        records = [
            scanner_module.build_snapshot_outcome_record(
                self.snapshot_item(100 + index), index * 900_000,
                lifecycle_id="L1",
            )
            for index in range(3)
        ]
        candles = [
            outcome_candle(0, 103, 99, 102),
            outcome_candle(900_000, 104, 100, 103),
            outcome_candle(1_800_000, 105, 101, 104),
        ]
        with patch(
            "main.get_outcome_klines_paginated", return_value=candles
        ) as fetch:
            scanner_module.evaluate_outcome_record_sets(
                {"snapshot": records}, 2_700_000
            )
        fetch.assert_called_once()
        self.assertTrue(all(
            record["outcomes"]["15m"]["status"] == "EVALUATED"
            for record in records
        ))

    def test_lifecycle_and_snapshot_evaluation_share_one_symbol_fetch(self):
        lifecycle = scanner_module.build_historical_signals([self.snapshot_item(100)])[0]
        snapshot = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(100), lifecycle["signalTimeMs"], lifecycle_id=lifecycle["signalId"]
        )
        due = lifecycle["outcomes"]["15m"]["dueTimeMs"]
        source = outcome_candle(due - 900_000, 103, 99, 102)
        with patch(
            "main.get_outcome_klines_paginated", return_value=[source]
        ) as fetch:
            scanner_module.evaluate_outcome_record_sets(
                {"lifecycle": [lifecycle], "snapshot": [snapshot]}, due
            )
        fetch.assert_called_once()
        self.assertEqual(lifecycle["outcomes"]["15m"]["status"], "EVALUATED")
        self.assertEqual(snapshot["outcomes"]["15m"]["status"], "EVALUATED")

    def test_resume_rebuild_is_duplicate_free_and_equivalent(self):
        full_timeline = self.three_point_timeline()
        uninterrupted = scanner_module.rebuild_snapshot_outcomes(full_timeline)
        partial_timeline = copy.deepcopy(full_timeline[:2])
        partial = scanner_module.rebuild_snapshot_outcomes(partial_timeline)
        partial[0]["outcomes"]["15m"]["status"] = "EVALUATED"
        partial[0]["outcomes"]["15m"]["returnPct"] = 1.25
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            scanner_module.write_snapshot_outcome_checkpoint(directory, partial)
            restored = scanner_module.read_snapshot_outcomes(
                directory / "snapshot_outcomes.jsonl"
            )
            resumed = scanner_module.rebuild_snapshot_outcomes(
                copy.deepcopy(full_timeline), restored
            )
        self.assertEqual(len(resumed), 3)
        self.assertEqual(len({row["snapshotId"] for row in resumed}), 3)
        self.assertEqual(
            [row["snapshotId"] for row in resumed],
            [row["snapshotId"] for row in uninterrupted],
        )
        self.assertEqual(resumed[0]["outcomes"]["15m"]["returnPct"], 1.25)
        for left, right in zip(resumed, uninterrupted):
            self.assertEqual(left["lifecycleId"], right["lifecycleId"])
            self.assertEqual(
                left["snapshotSequenceInLifecycle"],
                right["snapshotSequenceInLifecycle"],
            )
            self.assertEqual(
                left["lifecycleSnapshotCount"], right["lifecycleSnapshotCount"]
            )

    def test_failed_point_retry_creates_one_snapshot(self):
        timestamp = "2026-08-05T16:30:00+00:00"
        failed = [{
            "effectiveTimeUtc": timestamp, "status": "FAILED",
            "matchedResults": [], "lifecycleEvents": [],
        }]
        self.assertEqual(scanner_module.rebuild_snapshot_outcomes(failed), [])
        completed = [self.completed_row(timestamp, self.snapshot_item())]
        scanner_module.rebuild_batch_lifecycle(completed)
        first = scanner_module.rebuild_snapshot_outcomes(completed)
        second = scanner_module.rebuild_snapshot_outcomes(completed, first)
        self.assertEqual(len(second), 1)
        self.assertEqual(first[0]["snapshotId"], second[0]["snapshotId"])

    def test_lifecycle_and_snapshot_summaries_use_separate_counts(self):
        timeline = self.three_point_timeline()
        state, history = scanner_module.rebuild_batch_lifecycle(timeline)
        records = scanner_module.rebuild_snapshot_outcomes(timeline)
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T17:00:00+00:00",
            "15m", "UTC", server,
        )
        summary = build_backtest_summary(
            context, history, timeline, 0,
            scanner_module.historical_outcome_summary(history["signals"]),
            snapshot_outcome_data=scanner_module.snapshot_outcome_summary(records),
        )
        self.assertEqual(summary["uniqueLifecycleSignalCount"], 1)
        self.assertEqual(summary["snapshotOutcomes"]["snapshotCount"], 3)
        self.assertEqual(summary["snapshotOutcomes"]["uniqueLifecycleCount"], 1)

    def test_single_historical_artifacts_include_snapshot_files(self):
        context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC",
            int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000),
        )
        item = self.snapshot_item(100)
        item["signalEvent"] = "HISTORICAL_SNAPSHOT"
        signals = scanner_module.build_historical_signals([item])
        snapshots = scanner_module.build_single_historical_snapshot_outcomes(
            [item], context, signals
        )
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            scanner_module.write_historical_run_artifacts(
                directory, context, "now", {}, {}, [item], signals,
                scanner_module.historical_outcome_summary(signals),
                snapshots, scanner_module.snapshot_outcome_summary(snapshots),
            )
            restored = scanner_module.read_snapshot_outcomes(
                directory / "snapshot_outcomes.jsonl"
            )
            summary = json.loads(
                (directory / "snapshot_outcome_summary.json").read_text()
            )
        self.assertEqual(len(restored), 1)
        self.assertEqual(summary["snapshotCount"], 1)

    def test_partial_snapshot_keeps_raw_shadow_scores_for_measurement(self):
        first = self.snapshot_item(100)
        first["score"] = first["legacyScore"] = 80
        first["scores"]["opportunity"] = 70
        partial = self.snapshot_item(101, data_quality="PARTIAL")
        partial["score"] = partial["legacyScore"] = 55
        partial["scores"]["opportunity"] = 35
        timeline = [
            self.completed_row("2026-08-05T16:30:00+00:00", first),
            self.completed_row("2026-08-05T16:45:00+00:00", partial),
        ]
        scanner_module.rebuild_batch_lifecycle(timeline)
        self.assertEqual(timeline[1]["lifecycleResults"][0]["score"], 80)
        records = scanner_module.rebuild_snapshot_outcomes(timeline)
        self.assertEqual(records[1]["legacyScore"], 55)
        self.assertEqual(records[1]["scores"]["opportunity"], 35)
        self.assertEqual(records[1]["features"]["dataQuality"], "PARTIAL")
        self.assertIn("rawEvaluation", records[1])

    def test_snapshot_outcome_config_is_versioned_and_hashed(self):
        config = scanner_module.build_model_config()["snapshotOutcomes"]
        self.assertEqual(config["version"], scanner_module.SNAPSHOT_OUTCOME_VERSION)
        self.assertEqual(config["decisionImpact"], "MEASUREMENT_ONLY")
        self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")
        original = scanner_module.build_config_hash()
        with patch.object(
            scanner_module, "SNAPSHOT_REFERENCE_PRICE_BASIS", "OTHER_BASIS"
        ):
            self.assertNotEqual(scanner_module.build_config_hash(), original)
            self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")
        self.assertEqual(
            scanner_module.build_model_metadata_ref()["snapshotOutcomeVersion"],
            scanner_module.SNAPSHOT_OUTCOME_VERSION,
        )


class SnapshotOutcomeContractV11Test(unittest.TestCase):
    @staticmethod
    def raw_snapshot(*, data_quality="COMPLETE"):
        item = lifecycle_item(
            status="WATCH", score=55, setup="BREAKOUT_HOLD",
            analysis_price=101.0, current_price=101.0,
            data_quality=data_quality,
        )
        item.update({
            "legacyScore": 55,
            "scores": {
                "opportunity": 35,
                "setupQuality": 60,
                "risk": 45,
                "confidence": 50,
            },
            "scoreVersion": scanner_module.SHADOW_SCORE_VERSION,
            "decisionScoreVersion": scanner_module.LEGACY_SCORE_VERSION,
            "opportunityType": "SPECULATIVE_ACCELERATION",
            "opportunityTags": ["FUTURES_LED"],
            "opportunityReasonCodes": ["RISK_ACCELERATION_STRUCTURE"],
            "classificationQuality": data_quality,
            "opportunityClassificationVersion": (
                scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION
            ),
            "marketPhaseCandidate": "DECAY",
            "marketPhase": "IGNITION",
            "marketPhaseReasonCodes": ["PARTICIPATION_WEAKENING"],
            "marketPhaseVersion": scanner_module.MARKET_PHASE_VERSION,
            "phaseConfirmationCount": 0,
            "normalizedMove1h": 2.0,
            "relativeVolume15m": 3.0,
            "openInterestChange1hPct": 2.0,
            "takerBuyShare1hPct": 54.0,
            "cvdDeltaRatio1hPct": 4.0,
            "fundingRatePct": 0.01,
            "emaDistanceAtr": 1.0,
            "breakoutExtensionAtr": 0.5,
            "dataQuality": data_quality,
        })
        return item

    def test_complete_prediction_candidate_and_effective_phase_are_separated(self):
        raw = self.raw_snapshot()
        raw.update({
            "marketPhase": "IGNITION",
            "marketPhaseCandidate": "EXPANSION",
            "marketPhaseReasonCodes": ["MOMENTUM_STRENGTHENING"],
        })
        effective = copy.deepcopy(raw)
        effective.update({
            "marketPhase": "EXPANSION",
            "marketPhaseCandidate": "EXPANSION",
            "marketPhaseReasonCodes": ["MOMENTUM_STRENGTHENING"],
            "phaseConfirmationCount": 0,
            "signalEvent": "UNCHANGED",
        })
        record = scanner_module.build_snapshot_outcome_record(
            effective, 1_785_948_300_000, lifecycle_id="L1",
            feature_source=raw,
        )
        self.assertEqual(
            record["prediction"]["marketPhaseCandidate"], "EXPANSION"
        )
        self.assertEqual(
            record["lifecycleContext"]["effectiveMarketPhase"], "EXPANSION"
        )
        self.assertEqual(record["marketPhaseCandidate"], "EXPANSION")
        self.assertEqual(record["marketPhase"], "EXPANSION")
        self.assertNotIn("marketPhase", record["features"])
        self.assertNotIn("marketPhaseCandidate", record["features"])
        self.assertNotIn("marketPhaseReasonCodes", record["features"])

    def test_partial_raw_classification_and_effective_type_are_both_preserved(self):
        raw = self.raw_snapshot(data_quality="PARTIAL")
        effective = copy.deepcopy(raw)
        effective.update({
            "opportunityType": "QUALITY_BREAKOUT",
            "opportunityTags": ["INITIAL_BREAKOUT_HOLDING"],
            "opportunityReasonCodes": ["FRESH_ALIGNED_BREAKOUT_STRUCTURE"],
            "marketPhase": "EXPANSION",
            "signalEvent": "UNCHANGED",
        })
        record = scanner_module.build_snapshot_outcome_record(
            effective, 1_785_949_200_000, lifecycle_id="L1",
            feature_source=raw,
        )
        self.assertEqual(
            record["prediction"]["opportunityType"],
            "SPECULATIVE_ACCELERATION",
        )
        self.assertEqual(record["prediction"]["scores"]["opportunity"], 35)
        self.assertEqual(
            record["lifecycleContext"]["effectiveOpportunityType"],
            "QUALITY_BREAKOUT",
        )
        self.assertEqual(record["opportunityType"], "SPECULATIVE_ACCELERATION")
        self.assertEqual(record["marketPhase"], "EXPANSION")
        for field in (
            "opportunityType", "opportunityTags", "opportunityReasonCodes",
            "marketPhase", "marketPhaseReasonCodes",
        ):
            self.assertNotIn(field, record["features"])

    def test_prediction_and_lifecycle_context_are_not_mutated_by_outcome_evaluation(self):
        raw = self.raw_snapshot()
        effective = copy.deepcopy(raw)
        effective["marketPhase"] = "EXPANSION"
        record = scanner_module.build_snapshot_outcome_record(
            effective, 0, lifecycle_id="L1", feature_source=raw
        )
        protected_prediction = copy.deepcopy(record["prediction"])
        protected_context = copy.deepcopy(record["lifecycleContext"])
        scanner_module.evaluate_outcome_fields(
            record, {900_000: outcome_candle(0, 105, 95, 104)}, 900_000, "now"
        )
        self.assertEqual(record["prediction"], protected_prediction)
        self.assertEqual(record["lifecycleContext"], protected_context)

    def test_version_1_0_record_is_normalized_in_memory_without_rewrite(self):
        old = {
            "snapshotId": "v1.3.0-TESTUSDT-1",
            "snapshotOutcomeVersion": "1.0",
            "symbol": "TESTUSDT",
            "effectiveTimeMs": 1,
            "signalEvent": "UNCHANGED",
            "legacyScore": 80,
            "scores": {"opportunity": 70},
            "opportunityType": "QUALITY_BREAKOUT",
            "marketPhase": "EXPANSION",
            "features": {
                "opportunityType": "SPECULATIVE_ACCELERATION",
                "opportunityTags": ["FUTURES_LED"],
                "opportunityReasonCodes": ["RAW_REASON"],
                "classificationQuality": "PARTIAL",
                "marketPhaseCandidate": "DECAY",
                "marketPhase": "IGNITION",
                "marketPhaseReasonCodes": ["WEAKENING"],
                "normalizedMove1h": 2.0,
                "dataQuality": "PARTIAL",
            },
        }
        original_text = json.dumps(old, ensure_ascii=False) + "\n"
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "snapshot_outcomes.jsonl"
            path.write_text(original_text, encoding="utf-8")
            records = scanner_module.read_snapshot_outcomes(path)
            self.assertEqual(path.read_text(encoding="utf-8"), original_text)
        record = records[0]
        self.assertEqual(record["snapshotOutcomeVersion"], "1.0")
        self.assertEqual(record["sourceSnapshotOutcomeVersion"], "1.0")
        self.assertEqual(
            record["normalizedSnapshotOutcomeVersion"],
            scanner_module.SNAPSHOT_OUTCOME_VERSION,
        )
        self.assertEqual(
            record["prediction"]["opportunityType"],
            "SPECULATIVE_ACCELERATION",
        )
        self.assertEqual(
            record["lifecycleContext"]["effectiveOpportunityType"],
            "QUALITY_BREAKOUT",
        )
        self.assertEqual(record["prediction"]["marketPhaseCandidate"], "DECAY")
        self.assertEqual(
            record["lifecycleContext"]["effectiveMarketPhase"], "EXPANSION"
        )
        self.assertNotIn("opportunityType", record["features"])
        self.assertNotIn("marketPhase", record["features"])

    def test_snapshot_contract_version_and_source_policy_are_hashed(self):
        self.assertEqual(scanner_module.SNAPSHOT_OUTCOME_VERSION, "1.1")
        config = scanner_module.build_model_config()["snapshotOutcomes"]
        self.assertIn("predictionFields", config)
        self.assertIn("lifecycleContextFields", config)
        self.assertEqual(
            config["stateSourcePolicy"]["features"],
            "RAW_MODEL_INPUTS_ONLY",
        )
        original_hash = scanner_module.build_config_hash()
        with patch.object(scanner_module, "SNAPSHOT_OUTCOME_VERSION", "1.2"):
            self.assertNotEqual(scanner_module.build_config_hash(), original_hash)
            self.assertEqual(scanner_module.DECISION_MODE, "LEGACY")
        self.assertEqual(
            scanner_module.build_model_metadata_ref()["snapshotOutcomeVersion"],
            "1.1",
        )

    def test_new_record_top_level_compatibility_has_declared_sources(self):
        raw = self.raw_snapshot()
        effective = copy.deepcopy(raw)
        effective.update({
            "opportunityType": "QUALITY_BREAKOUT",
            "marketPhase": "EXPANSION",
            "signalEvent": "UNCHANGED",
        })
        record = scanner_module.build_snapshot_outcome_record(
            effective, 1_785_950_100_000, lifecycle_id="L1",
            feature_source=raw,
        )
        self.assertEqual(record["legacyScore"], record["prediction"]["legacyScore"])
        self.assertEqual(record["scores"], record["prediction"]["scores"])
        self.assertEqual(
            record["opportunityType"], record["prediction"]["opportunityType"]
        )
        self.assertEqual(
            record["marketPhaseCandidate"],
            record["prediction"]["marketPhaseCandidate"],
        )
        self.assertEqual(
            record["marketPhase"],
            record["lifecycleContext"]["effectiveMarketPhase"],
        )


class SnapshotOutcomeRunContractVersionTest(unittest.TestCase):
    @staticmethod
    def snapshot_item(analysis_price=100.0):
        return SnapshotOutcomeStage15Test().snapshot_item(analysis_price)

    @staticmethod
    def model_metadata(version):
        metadata = scanner_module.build_model_metadata()
        metadata["snapshotOutcomeVersion"] = version
        return metadata

    def completed_row(self, timestamp, item, version):
        metadata = self.model_metadata(version)
        return {
            "effectiveTimeUtc": timestamp,
            "status": "COMPLETED",
            "modelMetadataRef": scanner_module.build_model_metadata_ref(
                metadata, snapshot_outcome_version=version
            ),
            "summary": {"matchedSymbols": 1},
            "rejectionSummary": {},
            "matchedResults": [copy.deepcopy(item)],
            "uncertainSymbols": [],
            "lifecycleEvents": [],
        }

    def prepare_resume_run(self, temporary, context, timeline, version,
                           status="INTERRUPTED"):
        root = Path(temporary) / "runs"
        run_dir = root / "resume-run"
        run_dir.mkdir(parents=True)
        scanner_module.rebuild_batch_lifecycle(timeline)
        metadata_seed = {
            "modelMetadata": self.model_metadata(version),
            "runStartedAtUtc": "2026-08-05T00:00:00+00:00",
            "resumeCount": 0,
        }
        worker_config = scanner_module.HistoricalWorkerConfig(1, 1, 1)
        metadata = scanner_module.batch_metadata(
            context, run_dir,
            datetime(2026, 8, 5, tzinfo=timezone.utc),
            status, timeline, worker_config, metadata_seed,
        )
        payload_store = scanner_module.ResearchPayloadStore(
            run_dir, create=True, defer_manifest_materialization=True
        )
        payload_store.checkpoint_manifest(materialize=False)
        journal = scanner_module.TimelineJournal(run_dir, create=True)
        for timeline_row in timeline:
            source_row = {
                key: copy.deepcopy(value)
                for key, value in timeline_row.items()
                if key not in {
                    "views", "lifecycleResults", "longLifecycleResults",
                    "candidateObservations", "lifecycleEvents",
                    "retryAttemptHistory",
                }
            }
            journal.append(source_row, payload_store=payload_store)
        payload_store.checkpoint_manifest(materialize=False)
        scanner_module.write_json_file(run_dir / "run_metadata.json", metadata)
        scanner_module.write_json_file(run_dir / "progress.json", {
            "elapsedSeconds": 0,
            "processedPointCount": sum(
                row.get("status") == "COMPLETED" for row in timeline
            ),
            "successfulPointDurationCount": sum(
                row.get("status") == "COMPLETED" for row in timeline
            ),
            "successfulPointDurationTotalSeconds": 0,
            "requestCounts": {
                field: 0 for field in scanner_module.REQUEST_COUNT_FIELDS
            },
        })
        scanner_module.write_timeline_checkpoint(
            run_dir, timeline, payload_store=payload_store
        )
        _, history = scanner_module.rebuild_batch_lifecycle(timeline)
        scanner_module.write_json_file(
            run_dir / "lifecycle_history.json",
            payload_store.compact_copy(history),
        )
        records = scanner_module.rebuild_snapshot_outcomes(
            timeline,
            snapshot_outcome_version=version,
            model_metadata_ref=scanner_module.build_model_metadata_ref(
                metadata["modelMetadata"], snapshot_outcome_version=version
            ),
        )
        scanner_module.write_snapshot_outcome_checkpoint(
            run_dir, records, run_metadata=metadata,
            snapshot_outcome_version=version,
        )
        return root, run_dir, metadata, records

    @staticmethod
    def snapshot_result(item):
        return {
            "analysisContext": {},
            "summary": {"matchedSymbols": 1},
            "rejectionSummary": {},
            "results": [copy.deepcopy(item)],
            "uncertainSymbols": set(),
            "failedSymbols": 0,
        }

    def test_read_only_v1_record_normalizes_without_byte_change(self):
        item = self.snapshot_item()
        row = self.completed_row(
            "2026-08-05T16:30:00+00:00", item,
            scanner_module.SNAPSHOT_OUTCOME_LEGACY_VERSION,
        )
        scanner_module.rebuild_batch_lifecycle([row])
        records = scanner_module.rebuild_snapshot_outcomes(
            [row],
            snapshot_outcome_version=scanner_module.SNAPSHOT_OUTCOME_LEGACY_VERSION,
        )
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            metadata = {"modelMetadata": self.model_metadata("1.0")}
            scanner_module.write_snapshot_outcome_checkpoint(
                directory, records, run_metadata=metadata,
                snapshot_outcome_version="1.0",
            )
            path = directory / "snapshot_outcomes.jsonl"
            before = path.read_bytes()
            loaded = scanner_module.read_snapshot_outcomes(path)
            after = path.read_bytes()
        self.assertEqual(before, after)
        self.assertIn("prediction", loaded[0])
        self.assertIn("lifecycleContext", loaded[0])
        self.assertEqual(loaded[0]["snapshotOutcomeVersion"], "1.0")

    def test_noop_v1_resume_does_not_rewrite_snapshot_file(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:30:00+00:00", "15m", "UTC", server,
        )
        timeline = [self.completed_row(
            "2026-08-05T16:30:00+00:00", self.snapshot_item(), "1.0"
        )]
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root, run_dir, _, _ = self.prepare_resume_run(
                temporary, context, timeline, "1.0"
            )
            path = run_dir / "snapshot_outcomes.jsonl"
            before = path.read_bytes()
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch(
                     "main.evaluate_historical_outcomes",
                     side_effect=lambda signals, cutoff: historical_outcome_summary(signals),
                 ), \
                 patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator):
                self.assertEqual(
                    run_batch_historical(context, resume_directory=run_dir, enable_post_entry_collection=False), 0
                )
            after = path.read_bytes()
            rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(before, after)
        self.assertTrue(all(row["snapshotOutcomeVersion"] == "1.0" for row in rows))
        self.assertTrue(all(
            row["modelMetadataRef"]["snapshotOutcomeVersion"] == "1.0"
            for row in rows
        ))

    def test_v1_failed_point_retry_serializes_all_rows_as_v1(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:45:00+00:00", "15m", "UTC", server,
        )
        timeline = [
            self.completed_row(
                "2026-08-05T16:30:00+00:00", self.snapshot_item(100), "1.0"
            ),
            {
                "effectiveTimeUtc": "2026-08-05T16:45:00+00:00",
                "status": "FAILED",
                "modelMetadataRef": scanner_module.build_model_metadata_ref(
                    self.model_metadata("1.0"), snapshot_outcome_version="1.0"
                ),
                "error": "temporary",
                "matchedResults": [],
                "lifecycleEvents": [],
            },
        ]
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root, run_dir, _, _ = self.prepare_resume_run(
                temporary, context, timeline, "1.0", status="PARTIAL"
            )
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch(
                     "main.run_historical_snapshot",
                     return_value=self.snapshot_result(self.snapshot_item(101)),
                 ), \
                 patch(
                     "main.evaluate_historical_outcomes",
                     side_effect=lambda signals, cutoff: historical_outcome_summary(signals),
                 ), \
                 patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator):
                self.assertEqual(
                    run_batch_historical(context, resume_directory=run_dir, enable_post_entry_collection=False), 0
                )
            rows = [
                json.loads(line)
                for line in (run_dir / "snapshot_outcomes.jsonl").read_text().splitlines()
            ]
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["snapshotId"] for row in rows}), 2)
        self.assertTrue(all(row["snapshotOutcomeVersion"] == "1.0" for row in rows))
        self.assertTrue(all(
            row["modelMetadataRef"]["snapshotOutcomeVersion"] == "1.0"
            for row in rows
        ))
        self.assertTrue(all("prediction" not in row for row in rows))
        self.assertTrue(all("lifecycleContext" not in row for row in rows))
        self.assertEqual(metadata["modelMetadata"]["snapshotOutcomeVersion"], "1.0")

    def test_new_run_serializes_all_rows_as_v11(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:30:00+00:00", "15m", "UTC", server,
        )
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch(
                     "main.run_historical_snapshot",
                     return_value=self.snapshot_result(self.snapshot_item()),
                 ), \
                 patch(
                     "main.evaluate_historical_outcomes",
                     side_effect=lambda signals, cutoff: historical_outcome_summary(signals),
                 ), \
                 patch("main.evaluate_tp_sl_simulation_sets", side_effect=noop_tp_sl_evaluator):
                self.assertEqual(run_batch_historical(context, enable_post_entry_collection=False), 0)
            run_dir = next(root.iterdir())
            rows = [
                json.loads(line)
                for line in (run_dir / "snapshot_outcomes.jsonl").read_text().splitlines()
            ]
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["snapshotOutcomeVersion"], "1.1")
        self.assertEqual(
            rows[0]["modelMetadataRef"]["snapshotOutcomeVersion"], "1.1"
        )
        self.assertEqual(metadata["modelMetadata"]["snapshotOutcomeVersion"], "1.1")
        self.assertIn("prediction", rows[0])
        self.assertIn("lifecycleContext", rows[0])

    def test_version_mismatch_guard_rejects_checkpoint(self):
        record = scanner_module.build_snapshot_outcome_record(
            self.snapshot_item(), 1_785_947_400_000, lifecycle_id="L1"
        )
        record["modelMetadataRef"]["snapshotOutcomeVersion"] = "1.0"
        metadata = {"modelMetadata": self.model_metadata("1.1")}
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaises(RuntimeError):
                scanner_module.write_snapshot_outcome_checkpoint(
                    directory, [record], run_metadata=metadata,
                    snapshot_outcome_version="1.1",
                )
            self.assertFalse((directory / "snapshot_outcomes.jsonl").exists())

    def test_v1_resume_rebuild_matches_uninterrupted_contract(self):
        timestamps = [
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:45:00+00:00",
            "2026-08-05T17:00:00+00:00",
        ]
        full = [
            self.completed_row(timestamp, self.snapshot_item(100 + index), "1.0")
            for index, timestamp in enumerate(timestamps)
        ]
        scanner_module.rebuild_batch_lifecycle(full)
        uninterrupted = scanner_module.rebuild_snapshot_outcomes(
            copy.deepcopy(full), snapshot_outcome_version="1.0"
        )
        partial_timeline = copy.deepcopy(full[:2])
        partial = scanner_module.rebuild_snapshot_outcomes(
            partial_timeline, snapshot_outcome_version="1.0"
        )
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            metadata = {"modelMetadata": self.model_metadata("1.0")}
            scanner_module.write_snapshot_outcome_checkpoint(
                directory, partial, run_metadata=metadata,
                snapshot_outcome_version="1.0",
            )
            restored = scanner_module.read_snapshot_outcomes(
                directory / "snapshot_outcomes.jsonl"
            )
            resumed = scanner_module.rebuild_snapshot_outcomes(
                copy.deepcopy(full), restored, snapshot_outcome_version="1.0"
            )
        self.assertEqual(
            scanner_module.snapshot_outcome_serializable_records(
                uninterrupted, "1.0"
            ),
            scanner_module.snapshot_outcome_serializable_records(resumed, "1.0"),
        )

    def test_unknown_resume_contract_version_is_rejected(self):
        with self.assertRaises(RuntimeError):
            scanner_module.resolve_run_snapshot_outcome_version(
                {"modelMetadata": {"snapshotOutcomeVersion": "9.9"}},
                resume=True,
            )


class CandleByCandleTpSlStage16Test(unittest.TestCase):
    @staticmethod
    def candle(index, *, open_price=100.0, high=100.4, low=99.6,
               close=100.0, base_time=0):
        open_time = base_time + index * scanner_module.FIFTEEN_MINUTES_MS
        return [
            open_time, str(open_price), str(high), str(low), str(close), "0",
            str(open_time + scanner_module.FIFTEEN_MINUTES_MS - 1), "0",
        ]

    def test_long_take_profit(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=101.2, low=99.6, close=101.0)],
            tp_sl.LONG, 100, 101, 99.5, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["rawExitType"], tp_sl.EXIT_TAKE_PROFIT)
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_TAKE_PROFIT)
        self.assertAlmostEqual(result["returnPct"], 1.0)

    def test_long_stop_loss(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=100.4, low=99.4, close=99.5)],
            tp_sl.LONG, 100, 101, 99.5, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_STOP_LOSS)
        self.assertAlmostEqual(result["returnPct"], -0.5)

    def test_short_take_profit(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=100.4, low=98.8, close=99.0)],
            tp_sl.SHORT, 100, 99, 101, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_TAKE_PROFIT)
        self.assertAlmostEqual(result["returnPct"], 1.0)

    def test_short_stop_loss(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=101.2, low=99.6, close=101.0)],
            tp_sl.SHORT, 100, 99, 101, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_STOP_LOSS)
        self.assertAlmostEqual(result["returnPct"], -1.0)

    def test_time_stop_uses_candle_close(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0), self.candle(1, close=100.5)],
            tp_sl.LONG, 100, 102, 98, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE,
            entry_time_ms=0, time_stop_minutes=30,
        )
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_TIME_STOP)
        self.assertEqual(result["exitPrice"], 100.5)
        self.assertAlmostEqual(result["holdingMinutes"], 30)

    def test_max_hold_reached_without_time_stop(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0), self.candle(1, close=99.8)],
            tp_sl.LONG, 100, 102, 98, 30,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_MAX_HOLD_REACHED)
        self.assertEqual(result["exitPrice"], 99.8)

    def test_ambiguous_conservative_preserves_raw_and_resolves_sl(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=101.2, low=98.8)],
            tp_sl.LONG, 100, 101, 99, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["rawExitType"], tp_sl.EXIT_AMBIGUOUS_BOTH_HIT)
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_STOP_LOSS)
        self.assertTrue(result["ambiguousBothHit"])
        self.assertAlmostEqual(result["returnPct"], -1.0)

    def test_ambiguous_optimistic_preserves_raw_and_resolves_tp(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=101.2, low=98.8)],
            tp_sl.LONG, 100, 101, 99, 60,
            tp_sl.AMBIGUOUS_OPTIMISTIC, entry_time_ms=0,
        )
        self.assertEqual(result["rawExitType"], tp_sl.EXIT_AMBIGUOUS_BOTH_HIT)
        self.assertEqual(result["resolvedExitType"], tp_sl.EXIT_TAKE_PROFIT)
        self.assertAlmostEqual(result["returnPct"], 1.0)

    def test_ambiguous_exclude_has_no_resolved_return(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=101.2, low=98.8)],
            tp_sl.LONG, 100, 101, 99, 60,
            tp_sl.AMBIGUOUS_EXCLUDE, entry_time_ms=0,
        )
        self.assertEqual(result["rawExitType"], tp_sl.EXIT_AMBIGUOUS_BOTH_HIT)
        self.assertIsNone(result["resolvedExitType"])
        self.assertIsNone(result["returnPct"])
        self.assertTrue(result["excludedFromStatistics"])

    def test_signal_close_and_next_candle_open_use_distinct_entries(self):
        candles = [self.candle(0, open_price=101.0)]
        signal_close = tp_sl.resolve_entry(
            candles, signal_time_ms=0, signal_close_price=100,
            entry_model=tp_sl.ENTRY_SIGNAL_CLOSE,
        )
        next_open = tp_sl.resolve_entry(
            candles, signal_time_ms=0, signal_close_price=100,
            entry_model=tp_sl.ENTRY_NEXT_CANDLE_OPEN,
        )
        self.assertEqual(signal_close["entryPrice"], 100)
        self.assertTrue(signal_close["entryModelIdealized"])
        self.assertEqual(next_open["entryPrice"], 101)
        self.assertFalse(next_open["entryModelIdealized"])

    def test_next_candle_open_requires_exact_next_candle(self):
        result = tp_sl.resolve_entry(
            [self.candle(1, open_price=101)], signal_time_ms=0,
            signal_close_price=100,
            entry_model=tp_sl.ENTRY_NEXT_CANDLE_OPEN,
        )
        self.assertFalse(result["available"])
        self.assertEqual(result["dataUnavailableReason"], "NEXT_CANDLE_OPEN_MISSING")

    def test_missing_candle_gap_returns_data_unavailable(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0), self.candle(2)], tp_sl.LONG,
            100, 102, 98, 60, tp_sl.AMBIGUOUS_CONSERVATIVE,
            entry_time_ms=0,
        )
        self.assertEqual(result["rawExitType"], tp_sl.EXIT_DATA_UNAVAILABLE)
        self.assertEqual(result["dataUnavailableReason"], "CANDLE_GAP")

    def test_atr_levels_use_frozen_source_atr(self):
        scenario = next(
            row for row in tp_sl.TP_SL_SCENARIOS
            if row["scenarioId"] == "ATR_TP1_SL0_5"
        )
        take_profit, stop_loss = tp_sl.price_levels_for_scenario(
            100, tp_sl.LONG, scenario, atr_value=2,
        )
        self.assertEqual((take_profit, stop_loss), (102, 99))

    def test_result_basis_is_gross_and_costs_are_excluded(self):
        result = tp_sl.simulate_tp_sl(
            [self.candle(0, high=101.2, low=99.6)],
            tp_sl.LONG, 100, 101, 99.5, 60,
            tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
        )
        self.assertEqual(result["resultBasis"], "GROSS_PRICE_MOVEMENT")
        self.assertFalse(result["feesIncluded"])
        self.assertFalse(result["slippageIncluded"])
        self.assertFalse(result["fundingCostIncluded"])


class TpSlStage16IntegrationTest(unittest.TestCase):
    @staticmethod
    def source_item(*, analysis_price=100.0, direction="LONG",
                    effective_time_ms=1_785_947_400_000):
        item = SnapshotOutcomeStage15Test().snapshot_item(
            analysis_price, direction=direction
        )
        item["atr14_1h"] = 2.0
        item["signalCandleOpenTime"] = (
            effective_time_ms - scanner_module.FIFTEEN_MINUTES_MS
        )
        item["signalCandleCloseTime"] = effective_time_ms - 1
        item.update(create_outcome_contract(item["signalCandleCloseTime"]))
        return item

    @staticmethod
    def lifecycle_source(item, signal_id="TEST-LIFECYCLE"):
        return {
            "signalId": signal_id,
            "symbol": item["symbol"],
            "signalDirection": item.get("signalDirection", "LONG"),
            "signalPrice": item["analysisPrice"],
            "signalTimeMs": item["signalTimeMs"],
            "signalTimeUtc": item["signalTimeUtc"],
            "initialSnapshot": build_initial_snapshot(item),
        }

    @staticmethod
    def snapshot_source(item, lifecycle_id="TEST-LIFECYCLE"):
        return scanner_module.build_snapshot_outcome_record(
            item, item["signalTimeMs"], lifecycle_id=lifecycle_id
        )

    @staticmethod
    def neutral_candles(start_time_ms, count=16, open_price=100.0):
        rows = []
        for index in range(count):
            open_time = start_time_ms + index * scanner_module.FIFTEEN_MINUTES_MS
            rows.append([
                open_time, str(open_price), "100.2", "99.8", "100.0", "0",
                str(open_time + scanner_module.FIFTEEN_MINUTES_MS - 1), "0",
            ])
        return rows

    def test_separate_lifecycle_and_snapshot_simulation_universes(self):
        item = self.source_item()
        lifecycle = scanner_module.rebuild_tp_sl_simulations(
            [self.lifecycle_source(item)], scanner_module.TP_SL_UNIVERSE_LIFECYCLE
        )
        snapshot = scanner_module.rebuild_tp_sl_simulations(
            [self.snapshot_source(item)], scanner_module.TP_SL_UNIVERSE_SNAPSHOT
        )
        expected_per_source = (
            len(tp_sl.TP_SL_SCENARIOS)
            * len(tp_sl.ENTRY_MODELS)
            * len(tp_sl.AMBIGUOUS_POLICIES)
        )
        self.assertEqual(len(lifecycle), expected_per_source)
        self.assertEqual(len(snapshot), expected_per_source)
        self.assertEqual({row["universe"] for row in lifecycle}, {"LIFECYCLE"})
        self.assertEqual({row["universe"] for row in snapshot}, {"SNAPSHOT"})
        self.assertTrue(
            {row["simulationId"] for row in lifecycle}.isdisjoint(
                {row["simulationId"] for row in snapshot}
            )
        )

    def test_scenario_definition_is_hashed_into_simulation_identity(self):
        item = self.source_item()
        source = self.lifecycle_source(item)
        scenario = copy.deepcopy(tp_sl.TP_SL_SCENARIOS[0])
        first = scanner_module.build_tp_sl_simulation_record(
            source, scanner_module.TP_SL_UNIVERSE_LIFECYCLE,
            tp_sl.ENTRY_SIGNAL_CLOSE, scenario,
            tp_sl.AMBIGUOUS_CONSERVATIVE,
        )
        scenario["takeProfitValue"] = 1.25
        second = scanner_module.build_tp_sl_simulation_record(
            source, scanner_module.TP_SL_UNIVERSE_LIFECYCLE,
            tp_sl.ENTRY_SIGNAL_CLOSE, scenario,
            tp_sl.AMBIGUOUS_CONSERVATIVE,
        )
        self.assertNotEqual(first["scenarioConfigHash"], second["scenarioConfigHash"])
        self.assertNotEqual(first["simulationId"], second["simulationId"])

    def test_snapshot_atr_is_frozen_and_future_atr_cannot_change_levels(self):
        item = self.source_item()
        snapshot = self.snapshot_source(item)
        record = scanner_module.build_tp_sl_simulation_record(
            snapshot, scanner_module.TP_SL_UNIVERSE_SNAPSHOT,
            tp_sl.ENTRY_SIGNAL_CLOSE,
            next(row for row in tp_sl.TP_SL_SCENARIOS
                 if row["scenarioId"] == "ATR_TP1_SL0_5"),
            tp_sl.AMBIGUOUS_CONSERVATIVE,
        )
        snapshot["features"]["atr14_1h"] = 20.0
        candles = self.neutral_candles(record["signalTimeMs"])
        scanner_module.evaluate_tp_sl_simulation_record(
            record, candles,
            record["signalTimeMs"] + 4 * 60 * 60_000,
            "2026-08-05T20:30:00+00:00",
        )
        self.assertEqual(record["sourceAtr14_1h"], 2.0)
        self.assertEqual(record["takeProfitPrice"], 102.0)
        self.assertEqual(record["stopLossPrice"], 99.0)

    def test_rebuild_is_idempotent_and_preserves_evaluated_simulation(self):
        item = self.source_item()
        source = self.lifecycle_source(item)
        records = scanner_module.rebuild_tp_sl_simulations(
            [source], scanner_module.TP_SL_UNIVERSE_LIFECYCLE
        )
        target = next(
            row for row in records
            if row["entryModel"] == tp_sl.ENTRY_SIGNAL_CLOSE
            and row["scenarioId"] == "PCT_TP1_SL0_5"
            and row["ambiguousPolicy"] == tp_sl.AMBIGUOUS_CONSERVATIVE
        )
        candles = self.neutral_candles(target["signalTimeMs"])
        scanner_module.evaluate_tp_sl_simulation_record(
            target, candles,
            target["signalTimeMs"] + 4 * 60 * 60_000,
            "2026-08-05T20:30:00+00:00",
        )
        rebuilt = scanner_module.rebuild_tp_sl_simulations(
            [source], scanner_module.TP_SL_UNIVERSE_LIFECYCLE, records
        )
        self.assertEqual(len(rebuilt), len(records))
        self.assertEqual(
            len({row["simulationId"] for row in rebuilt}), len(rebuilt)
        )
        preserved = next(
            row for row in rebuilt if row["simulationId"] == target["simulationId"]
        )
        self.assertEqual(preserved["simulationStatus"], tp_sl.SIMULATION_EVALUATED)
        self.assertEqual(preserved["returnPct"], target["returnPct"])

    def test_transient_candle_request_failure_remains_retryable(self):
        item = self.source_item()
        records = scanner_module.rebuild_tp_sl_simulations(
            [self.lifecycle_source(item)], scanner_module.TP_SL_UNIVERSE_LIFECYCLE
        )
        server_time = item["signalTimeMs"] + 4 * 60 * 60_000
        with patch("main.get_evaluation_candles", side_effect=RuntimeError("temporary")):
            failed = scanner_module.evaluate_tp_sl_simulation_sets(
                {scanner_module.TP_SL_UNIVERSE_LIFECYCLE: records}, server_time
            )
        self.assertEqual(failed["LIFECYCLE"], {"TESTUSDT"})
        self.assertTrue(all(
            row["simulationStatus"] == tp_sl.SIMULATION_PENDING for row in records
        ))
        self.assertTrue(all(row["lastEvaluationError"] for row in records))

    def test_checkpoint_guards_duplicate_and_scenario_hash_mismatch(self):
        item = self.source_item()
        record = scanner_module.rebuild_tp_sl_simulations(
            [self.lifecycle_source(item)], scanner_module.TP_SL_UNIVERSE_LIFECYCLE
        )[0]
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "tp.jsonl"
            with self.assertRaises(RuntimeError):
                scanner_module.write_tp_sl_simulation_checkpoint(
                    path, [record, copy.deepcopy(record)]
                )
            broken = copy.deepcopy(record)
            broken["scenarioConfigHash"] = "0" * 64
            with self.assertRaises(RuntimeError):
                scanner_module.write_tp_sl_simulation_checkpoint(path, [broken])

    def test_enabled_empty_batch_writes_empty_tp_sl_artifacts(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", server,
        )
        empty = {
            "analysisContext": {},
            "summary": {"matchedSymbols": 0},
            "rejectionSummary": {}, "results": [], "uncertainSymbols": set(),
            "failedSymbols": 0,
        }
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=empty), \
                 patch("main.evaluate_historical_outcomes",
                       side_effect=lambda signals, cutoff: historical_outcome_summary(signals)):
                self.assertEqual(
                    run_batch_historical(context, enable_tp_sl=True, enable_post_entry_collection=False), 0
                )
            run_dir = next(root.iterdir())
            lifecycle_rows = (run_dir / scanner_module.TP_SL_LIFECYCLE_ARTIFACT).read_text()
            snapshot_rows = (run_dir / scanner_module.TP_SL_SNAPSHOT_ARTIFACT).read_text()
            summary = json.loads(
                (run_dir / scanner_module.TP_SL_SUMMARY_ARTIFACT).read_text()
            )
        self.assertEqual(lifecycle_rows, "")
        self.assertEqual(snapshot_rows, "")
        self.assertEqual(summary["lifecycle"]["simulationCount"], 0)
        self.assertEqual(summary["snapshot"]["simulationCount"], 0)

    def test_batch_artifacts_are_separate_and_share_one_candle_fetch(self):
        effective = int(
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc).timestamp() * 1000
        )
        server = effective + 4 * 60 * 60_000
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", server,
        )
        item = self.source_item(effective_time_ms=effective)
        snapshot = {
            "analysisContext": {},
            "summary": {
                "matchedSymbols": 1, "volumeCandidateSymbols": 1,
                "preOiEligibleSymbols": 1,
            },
            "rejectionSummary": {}, "results": [item],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }
        candles = self.neutral_candles(effective)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", return_value=snapshot), \
                 patch("main.get_outcome_klines_paginated", return_value=candles) as fetch:
                self.assertEqual(
                    run_batch_historical(context, enable_tp_sl=True, enable_post_entry_collection=False), 0
                )
            run_dir = next(root.iterdir())
            lifecycle_rows = scanner_module.read_tp_sl_simulations(
                run_dir / scanner_module.TP_SL_LIFECYCLE_ARTIFACT
            )
            snapshot_rows = scanner_module.read_tp_sl_simulations(
                run_dir / scanner_module.TP_SL_SNAPSHOT_ARTIFACT
            )
            summary = json.loads(
                (run_dir / scanner_module.TP_SL_SUMMARY_ARTIFACT).read_text()
            )
            timeline = scanner_module.read_timeline(run_dir / "timeline.jsonl")
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(lifecycle_rows), 36)
        self.assertEqual(len(snapshot_rows), 36)
        self.assertTrue(all(
            row["simulationStatus"] == tp_sl.SIMULATION_EVALUATED
            for row in lifecycle_rows + snapshot_rows
        ))
        self.assertEqual(summary["lifecycle"]["sourceCount"], 1)
        self.assertEqual(summary["snapshot"]["sourceCount"], 1)
        self.assertNotIn("tpSlSimulations", timeline[0]["matchedResults"][0])

    def test_tp_sl_config_is_hashed_without_changing_decision_mode(self):
        baseline = scanner_module.build_config_hash()
        modified = scanner_module.scenario_matrix()
        modified[0]["takeProfitValue"] = 1.25
        with patch("main.scenario_matrix", return_value=modified):
            changed = scanner_module.build_config_hash()
        self.assertNotEqual(baseline, changed)
        self.assertEqual(scanner_module.build_model_metadata()["decisionMode"], "LEGACY")


class TpSlStage16ResumeIntegrationTest(unittest.TestCase):
    @staticmethod
    def item_for_point(effective_time_ms):
        return TpSlStage16IntegrationTest.source_item(
            effective_time_ms=effective_time_ms
        )

    @classmethod
    def snapshot_for_context(cls, context):
        return {
            "analysisContext": {},
            "summary": {
                "matchedSymbols": 1, "volumeCandidateSymbols": 1,
                "preOiEligibleSymbols": 1,
            },
            "rejectionSummary": {},
            "results": [cls.item_for_point(context.effective_time_ms)],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }

    @staticmethod
    def candles(start_time_ms, count=17):
        return TpSlStage16IntegrationTest.neutral_candles(
            start_time_ms, count=count
        )

    def run_uninterrupted(self, root, context, candles):
        with patch("main.BACKTEST_RUNS_PATH", root), \
             patch("main.get_exchange_symbols", return_value=[]), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.run_historical_snapshot",
                   side_effect=lambda point_context, **kwargs:
                   self.snapshot_for_context(point_context)), \
             patch("main.get_outcome_klines_paginated", return_value=candles):
            self.assertEqual(
                run_batch_historical(context, enable_tp_sl=True, enable_post_entry_collection=False), 0
            )
        return next(path for path in root.iterdir() if path.is_dir())

    def test_interrupt_resume_is_duplicate_free_and_matches_uninterrupted(self):
        first_time = int(
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc).timestamp() * 1000
        )
        server = first_time + 5 * 60 * 60_000
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:45:00+00:00", "15m", "UTC", server,
        )
        candles = self.candles(first_time)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            base = Path(temporary)
            uninterrupted_dir = self.run_uninterrupted(
                base / "uninterrupted", context, candles
            )

            interrupted_root = base / "resumed"
            calls = 0

            def interrupt_second(point_context, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise KeyboardInterrupt
                return self.snapshot_for_context(point_context)

            with patch("main.BACKTEST_RUNS_PATH", interrupted_root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", side_effect=interrupt_second):
                self.assertEqual(
                    run_batch_historical(context, enable_tp_sl=True, enable_post_entry_collection=False), 130
                )
            resumed_dir = next(
                path for path in interrupted_root.iterdir() if path.is_dir()
            )
            with patch("main.BACKTEST_RUNS_PATH", interrupted_root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot",
                       side_effect=lambda point_context, **kwargs:
                       self.snapshot_for_context(point_context)), \
                 patch("main.get_outcome_klines_paginated", return_value=candles):
                self.assertEqual(
                    run_batch_historical(
                        context, resume_directory=resumed_dir,
                        enable_tp_sl=True,
                    enable_post_entry_collection=False,),
                    0,
                )

            filenames = (
                scanner_module.TP_SL_LIFECYCLE_ARTIFACT,
                scanner_module.TP_SL_SNAPSHOT_ARTIFACT,
            )
            for filename in filenames:
                uninterrupted = scanner_module.read_tp_sl_simulations(
                    uninterrupted_dir / filename
                )
                resumed = scanner_module.read_tp_sl_simulations(
                    resumed_dir / filename
                )
                self.assertEqual(uninterrupted, resumed)
                self.assertEqual(
                    len(resumed), len({row["simulationId"] for row in resumed})
                )
            lifecycle = scanner_module.read_tp_sl_simulations(
                resumed_dir / scanner_module.TP_SL_LIFECYCLE_ARTIFACT
            )
            snapshots = scanner_module.read_tp_sl_simulations(
                resumed_dir / scanner_module.TP_SL_SNAPSHOT_ARTIFACT
            )
        self.assertEqual(len(lifecycle), 36)
        self.assertEqual(len(snapshots), 72)


class TpSlStage16AdditionalContractTest(unittest.TestCase):
    def test_candles_must_be_chronological_and_unique(self):
        candles = [
            TpSlStage16IntegrationTest.neutral_candles(0, count=1)[0],
            TpSlStage16IntegrationTest.neutral_candles(0, count=1)[0],
        ]
        with self.assertRaises(ValueError):
            tp_sl.simulate_tp_sl(
                candles, tp_sl.LONG, 100, 101, 99, 60,
                tp_sl.AMBIGUOUS_CONSERVATIVE, entry_time_ms=0,
            )

    def test_standard_scenario_matrix_is_complete_and_unique(self):
        scenarios = scanner_module.scenario_matrix()
        self.assertEqual(len(scenarios), 6)
        self.assertEqual(len({row["scenarioId"] for row in scenarios}), 6)
        self.assertEqual(
            {row["basis"] for row in scenarios},
            {tp_sl.SCENARIO_BASIS_PERCENT, tp_sl.SCENARIO_BASIS_ATR},
        )
        self.assertTrue(all(row["timeStopMinutes"] == 240 for row in scenarios))
        self.assertTrue(all(row["maxHoldingMinutes"] == 240 for row in scenarios))

    def test_actual_batch_resume_does_not_duplicate_simulations(self):
        effective = int(
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc).timestamp() * 1000
        )
        server = effective + 4 * 60 * 60_000
        context = build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:30:00+00:00", "15m", "UTC", server,
        )
        item = TpSlStage16IntegrationTest.source_item(
            effective_time_ms=effective
        )
        snapshot = {
            "analysisContext": {},
            "summary": {
                "matchedSymbols": 1, "volumeCandidateSymbols": 1,
                "preOiEligibleSymbols": 1,
            },
            "rejectionSummary": {}, "results": [item],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }
        candles = TpSlStage16IntegrationTest.neutral_candles(effective)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary) / "runs"
            common = (
                patch("main.BACKTEST_RUNS_PATH", root),
                patch("main.get_exchange_symbols", return_value=[]),
                patch("main.get_spot_symbols", return_value=set()),
                patch("main.run_historical_snapshot", return_value=snapshot),
                patch("main.get_outcome_klines_paginated", return_value=candles),
            )
            with common[0], common[1], common[2], common[3], common[4]:
                self.assertEqual(
                    run_batch_historical(context, enable_tp_sl=True, enable_post_entry_collection=False), 0
                )
            run_dir = next(root.iterdir())
            lifecycle_path = run_dir / scanner_module.TP_SL_LIFECYCLE_ARTIFACT
            snapshot_path = run_dir / scanner_module.TP_SL_SNAPSHOT_ARTIFACT
            lifecycle_before = scanner_module.read_tp_sl_simulations(lifecycle_path)
            snapshot_before = scanner_module.read_tp_sl_simulations(snapshot_path)
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            metadata["status"] = "INTERRUPTED"
            scanner_module.write_json_file(run_dir / "run_metadata.json", metadata)
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.get_outcome_klines_paginated", return_value=candles):
                self.assertEqual(
                    run_batch_historical(
                        context, resume_directory=run_dir, enable_tp_sl=True
                    , enable_post_entry_collection=False),
                    0,
                )
            lifecycle_after = scanner_module.read_tp_sl_simulations(lifecycle_path)
            snapshot_after = scanner_module.read_tp_sl_simulations(snapshot_path)
            lifecycle_after_records = copy.deepcopy(lifecycle_after)
            snapshot_after_records = copy.deepcopy(snapshot_after)
        self.assertEqual(len(lifecycle_after), 36)
        self.assertEqual(len(snapshot_after), 36)
        self.assertEqual(
            len({row["simulationId"] for row in lifecycle_after}), 36
        )
        self.assertEqual(
            len({row["simulationId"] for row in snapshot_after}), 36
        )
        self.assertEqual(lifecycle_before, lifecycle_after_records)
        self.assertEqual(snapshot_before, snapshot_after_records)

    def test_single_historical_writer_keeps_lifecycle_and_snapshot_artifacts_separate(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = build_analysis_context(
            "2026-08-05T16:30:00+00:00", "UTC", server
        )
        item = TpSlStage16IntegrationTest.source_item(
            effective_time_ms=context.effective_time_ms
        )
        lifecycle_source = build_historical_signals([item])[0]
        snapshot_source = TpSlStage16IntegrationTest.snapshot_source(item)
        lifecycle_records = scanner_module.rebuild_tp_sl_simulations(
            [lifecycle_source], scanner_module.TP_SL_UNIVERSE_LIFECYCLE
        )
        snapshot_records = scanner_module.rebuild_tp_sl_simulations(
            [snapshot_source], scanner_module.TP_SL_UNIVERSE_SNAPSHOT
        )
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / "historical-run"
            run_dir.mkdir()
            scanner_module.write_historical_run_artifacts(
                run_dir, context, "2026-08-06T00:00:00+00:00",
                {}, {}, [item], [lifecycle_source],
                historical_outcome_summary([lifecycle_source]),
                [snapshot_source], scanner_module.snapshot_outcome_summary([snapshot_source]),
                lifecycle_records, snapshot_records,
                scanner_module.tp_sl_simulation_summary(
                    lifecycle_records, snapshot_records
                ),
            )
            lifecycle_rows = scanner_module.read_tp_sl_simulations(
                run_dir / scanner_module.TP_SL_LIFECYCLE_ARTIFACT
            )
            snapshot_rows = scanner_module.read_tp_sl_simulations(
                run_dir / scanner_module.TP_SL_SNAPSHOT_ARTIFACT
            )
            summary = json.loads(
                (run_dir / scanner_module.TP_SL_SUMMARY_ARTIFACT).read_text()
            )
        self.assertEqual({row["universe"] for row in lifecycle_rows}, {"LIFECYCLE"})
        self.assertEqual({row["universe"] for row in snapshot_rows}, {"SNAPSHOT"})
        self.assertEqual(summary["lifecycle"]["sourceCount"], 1)
        self.assertEqual(summary["snapshot"]["sourceCount"], 1)
