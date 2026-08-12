from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import main
from post_entry_research.micro_comparison import (
    MICRO_COMPARISON_CSV_FILENAME, MICRO_COMPARISON_JSON_FILENAME,
)
from post_entry_research.micro_fast_giveback import (
    MICRO_LEADS_15M, MICRO_REVERSAL_SIGNALS_FILENAME,
    MicroReversalSignalStore,
)
from post_entry_research.micro_integration import run_micro_reversal_research_pass
from post_entry_research.micro_reversal import FIVE_MINUTES_MS, build_watch_id
from post_entry_research.micro_reversal import (
    EXPIRED, MICRO_REVERSAL_WATCH_STATE_FILENAME, MicroReversalWatchStateStore,
)
from post_entry_research.collector import FEATURE_PATH_FILENAME
from post_entry_research.v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
)


EPISODE = 1_800_000_000_000


def iso(time_ms):
    return datetime.fromtimestamp(time_ms / 1000, timezone.utc).isoformat(timespec="seconds")


def result(state, *, fast=False, fast_time=None, deceleration_started=None):
    bridge = {
        "state": state, "episodeTimeMs": EPISODE, "analysisPrice": 108.0,
        "originalLongEntryPrice": 100.0, "runningPeakPrice": 110.0,
        "runningPeakReturnPct": 10.0,
        "runningPeakObservedAtMs": EPISODE - 30 * 60_000,
        "fastGiveback": fast,
    }
    if deceleration_started is not None:
        bridge["decelerationStarted"] = deceleration_started
    elif state == "DECELERATION":
        bridge["decelerationStarted"] = True
    if fast:
        bridge.update({
            "fastGivebackTimeMs": fast_time,
            "fastGivebackEntryPrice": 100.0,
        })
    return {
        "signalId": "LC-I", "symbol": "TESTUSDT",
        "microReversalV02": bridge,
    }


def candles(start_ms, end_ms):
    rows = []
    slot = start_ms
    while slot < end_ms:
        close = 106.0 if slot + FIVE_MINUTES_MS == EPISODE + 5 * 60_000 else 109.0
        rows.append({
            "openTimeMs": slot, "closeTimeMs": slot + FIVE_MINUTES_MS - 1,
            "high": 110.0, "low": min(105.0, close), "close": close,
        })
        slot += FIVE_MINUTES_MS
    return rows


class MicroIntegrationTest(unittest.TestCase):
    def test_final_outcome_as_of_completes_tail_horizon_after_last_replay_point(self):
        signal_time = EPISODE + 15 * 60_000
        timeline = [{
            "effectiveTimeUtc": iso(signal_time), "status": "COMPLETED",
            "lifecycleResults": [result(
                "STALL", fast=True, fast_time=signal_time
            )],
        }]
        with TemporaryDirectory() as temporary:
            run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                allow_timeline_bridge_fallback=True,
                outcome_as_of_time_ms=signal_time + 120 * 60_000,
            )
            outcome = V02Reversal5mOutcomeStore(
                Path(temporary) / V02_REVERSAL_5M_OUTCOMES_FILENAME
            ).rows()[0]["v02Outcome"]
            self.assertEqual(outcome["status"], "COMPLETE")
            self.assertEqual(
                outcome["horizons"]["120m"]["observed5mBarCount"], 24
            )

    def test_v02_only_event_gets_durable_5m_outcome_and_stage3_row(self):
        signal_time = EPISODE + 15 * 60_000
        timeline = [
            {
                "effectiveTimeUtc": iso(signal_time), "status": "COMPLETED",
                "lifecycleResults": [result(
                    "STALL", fast=True, fast_time=signal_time
                )],
            },
            {
                "effectiveTimeUtc": iso(signal_time + 120 * 60_000),
                "status": "COMPLETED",
                "lifecycleResults": [result(
                    "BREAKDOWN", fast=True, fast_time=signal_time
                )],
            },
        ]
        with TemporaryDirectory() as temporary:
            summary = run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                allow_timeline_bridge_fallback=True,
            )
            self.assertEqual(summary["writtenSignalCount"], 0)
            self.assertEqual(summary["writtenV02OutcomeCount"], 1)
            outcome = V02Reversal5mOutcomeStore(
                Path(temporary) / V02_REVERSAL_5M_OUTCOMES_FILENAME
            ).rows()[0]["v02Outcome"]
            self.assertEqual(outcome["status"], "COMPLETE")
            report = json.loads(
                (Path(temporary) / MICRO_COMPARISON_JSON_FILENAME).read_text()
            )
            self.assertEqual(report["coverage"]["v02OnlyCount"], 1)
            self.assertEqual(
                report["outcomeGroups"]["V02_ONLY"]["outcomesByHorizon"]["60m"]["completeCount"],
                1,
            )

    def test_main_5m_provider_requests_5m_and_filters_open_candle(self):
        closed = [EPISODE, "1", "110", "100", "106", "1", EPISODE + 5 * 60_000 - 1]
        still_open = [EPISODE + 5 * 60_000, "1", "110", "100", "106", "1", EPISODE + 10 * 60_000]
        with patch("main.get_json", return_value=[closed, still_open]) as get_json:
            rows = main.get_micro_reversal_5m_klines(
                "TESTUSDT", EPISODE, EPISODE + 10 * 60_000,
                EPISODE + 10 * 60_000,
            )
        self.assertEqual(rows, [closed])
        self.assertEqual(get_json.call_args.args[1], "/fapi/v1/klines")
        self.assertEqual(get_json.call_args.args[2]["interval"], "5m")

    def test_no_bridge_makes_no_provider_call_or_micro_artifact(self):
        with TemporaryDirectory() as temporary:
            calls = []
            run_micro_reversal_research_pass(
                timeline=[{
                    "effectiveTimeUtc": iso(EPISODE), "status": "COMPLETED",
                    "lifecycleResults": [result("DECELERATION")],
                }],
                run_dir=temporary,
                provider=lambda *args: calls.append(args) or [],
            )
            self.assertEqual(calls, [])
            self.assertFalse((Path(temporary) / MICRO_REVERSAL_SIGNALS_FILENAME).exists())

    def test_production_source_is_full_feature_path_not_scanner_timeline(self):
        deceleration_bridge = result("DECELERATION")["microReversalV02"]
        deceleration_bridge["decelerationStarted"] = True
        produced = [
            {
                "analysisTimeMs": EPISODE, "lifecycleId": "LC-I",
                "symbol": "TESTUSDT", "microReversalV02": deceleration_bridge,
            },
            {
                "analysisTimeMs": EPISODE + 15 * 60_000,
                "lifecycleId": "LC-I", "symbol": "TESTUSDT",
                "microReversalV02": result("STALL")["microReversalV02"],
            },
        ]
        with TemporaryDirectory() as temporary:
            Path(temporary, FEATURE_PATH_FILENAME).write_text("source-present\n")

            def provider(_symbol, start, end, _as_of):
                rows = []
                slot = start
                while slot < end:
                    rows.append({
                        "openTimeMs": slot,
                        "closeTimeMs": slot + FIVE_MINUTES_MS - 1,
                        "high": 110.0, "low": 99.0, "close": 100.0,
                    })
                    slot += FIVE_MINUTES_MS
                return rows

            with patch(
                "post_entry_research.micro_integration.run_v02_reversal_producer_for_run",
                return_value=produced,
            ):
                summary = run_micro_reversal_research_pass(
                    timeline=[{
                        "effectiveTimeUtc": iso(EPISODE),
                        "status": "COMPLETED", "lifecycleResults": [],
                    }],
                    run_dir=temporary, provider=provider,
                )
            self.assertEqual(summary["openedWatchCount"], 1)
            signals = MicroReversalSignalStore(
                Path(temporary) / MICRO_REVERSAL_SIGNALS_FILENAME
            ).rows()
            self.assertEqual(len(signals), 1)
            self.assertEqual(signals[0]["lifecycleId"], "LC-I")
            self.assertTrue((Path(temporary) / MICRO_COMPARISON_JSON_FILENAME).exists())
            self.assertTrue((Path(temporary) / MICRO_COMPARISON_CSV_FILENAME).exists())

    def test_repeated_deceleration_level_state_does_not_reregister_episode(self):
        first = result("DECELERATION", deceleration_started=True)
        repeated = result("DECELERATION", deceleration_started=False)
        repeated["microReversalV02"]["analysisPrice"] = 107.0
        repeated["microReversalV02"]["runningPeakPrice"] = 111.0
        repeated["microReversalV02"]["runningPeakReturnPct"] = 11.0
        timeline = [
            {
                "effectiveTimeUtc": iso(EPISODE), "status": "COMPLETED",
                "lifecycleResults": [first],
            },
            {
                "effectiveTimeUtc": iso(EPISODE + 15 * 60_000),
                "status": "COMPLETED", "lifecycleResults": [repeated],
            },
        ]
        with TemporaryDirectory() as temporary:
            first_summary = run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary, provider=lambda *_: (),
                allow_timeline_bridge_fallback=True,
            )
            second_summary = run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary, provider=lambda *_: (),
                allow_timeline_bridge_fallback=True,
            )
            repository = MicroReversalWatchStateStore(
                Path(temporary) / MICRO_REVERSAL_WATCH_STATE_FILENAME
            ).load()
            watch = repository.get(build_watch_id("LC-I", EPISODE))
            self.assertEqual(first_summary["openedWatchCount"], 1)
            self.assertEqual(second_summary["openedWatchCount"], 0)
            self.assertEqual(len(repository.all()), 1)
            self.assertEqual(watch.deceleration_price, 108.0)
            self.assertEqual(watch.running_peak_price_at_activation, 110.0)

    def test_real_replay_call_site_services_deceleration_and_leads_15m(self):
        timeline = [
            {
                "effectiveTimeUtc": iso(EPISODE), "status": "COMPLETED",
                "lifecycleResults": [result("DECELERATION")],
            },
            {
                "effectiveTimeUtc": iso(EPISODE + 15 * 60_000), "status": "COMPLETED",
                "lifecycleResults": [result(
                    "DECELERATION", deceleration_started=False
                )],
            },
            {
                "effectiveTimeUtc": iso(EPISODE + 30 * 60_000), "status": "COMPLETED",
                "lifecycleResults": [result(
                    "STALL", fast=True, fast_time=EPISODE + 15 * 60_000
                )],
            },
        ]
        with TemporaryDirectory() as temporary:
            calls = []

            def provider(_symbol, start, end, _as_of):
                calls.append((start, end))
                return candles(start, end)

            summary = run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary, provider=provider,
                allow_timeline_bridge_fallback=True,
            )
            watch_id = build_watch_id("LC-I", EPISODE)
            signal = MicroReversalSignalStore(
                Path(temporary) / MICRO_REVERSAL_SIGNALS_FILENAME
            ).get(watch_id)
            self.assertGreaterEqual(len(calls), 2)
            self.assertEqual(summary["writtenSignalCount"], 1)
            self.assertEqual(signal["pairingClassification"], MICRO_LEADS_15M)
            self.assertEqual(signal["leadTimeVs15mMinutes"], 10)
            self.assertEqual(signal["v02StateAtTrigger"], "DECELERATION")

    def test_state_at_trigger_uses_last_15m_state_known_at_signal_time(self):
        timeline = [
            {
                "effectiveTimeUtc": iso(EPISODE), "status": "COMPLETED",
                "lifecycleResults": [result("DECELERATION")],
            },
            {
                "effectiveTimeUtc": iso(EPISODE + 15 * 60_000),
                "status": "COMPLETED", "lifecycleResults": [result("STALL")],
            },
        ]
        with TemporaryDirectory() as temporary:
            run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                allow_timeline_bridge_fallback=True,
            )
            signal = MicroReversalSignalStore(
                Path(temporary) / MICRO_REVERSAL_SIGNALS_FILENAME
            ).get(build_watch_id("LC-I", EPISODE))
            self.assertEqual(signal["microSignalTimeMs"], EPISODE + 5 * 60_000)
            self.assertEqual(signal["v02StateAtTrigger"], "DECELERATION")

    def test_recovery_expiration_is_persisted_without_new_5m_row(self):
        with TemporaryDirectory() as temporary:
            run_micro_reversal_research_pass(
                timeline=[{
                    "effectiveTimeUtc": iso(EPISODE), "status": "COMPLETED",
                    "lifecycleResults": [result("DECELERATION")],
                }],
                run_dir=temporary, provider=lambda *_: [],
                allow_timeline_bridge_fallback=True,
            )
            run_micro_reversal_research_pass(
                timeline=[{
                    "effectiveTimeUtc": iso(EPISODE + 15 * 60_000),
                    "status": "COMPLETED",
                    "lifecycleResults": [result("RECOVERY")],
                }],
                run_dir=temporary, provider=lambda *_: [],
                allow_timeline_bridge_fallback=True,
            )
            repository = MicroReversalWatchStateStore(
                Path(temporary) / MICRO_REVERSAL_WATCH_STATE_FILENAME
            ).load()
            state = repository.get(build_watch_id("LC-I", EPISODE))
            self.assertEqual(state.status, EXPIRED)
            self.assertEqual(state.latest_v02_state, "RECOVERY")

    def test_recovery_boundary_does_not_drop_prior_closed_5m_signal(self):
        timeline = [
            {
                "effectiveTimeUtc": iso(EPISODE), "status": "COMPLETED",
                "lifecycleResults": [result("DECELERATION")],
            },
            {
                "effectiveTimeUtc": iso(EPISODE + 15 * 60_000),
                "status": "COMPLETED", "lifecycleResults": [result("RECOVERY")],
            },
        ]
        with TemporaryDirectory() as temporary:
            run_micro_reversal_research_pass(
                timeline=timeline, run_dir=temporary,
                provider=lambda _symbol, start, end, _as_of: [
                    {
                        "openTimeMs": start,
                        "closeTimeMs": start + FIVE_MINUTES_MS - 1,
                        "high": 110.0, "low": 99.0, "close": 100.0,
                    }
                ] if end > start else [],
                allow_timeline_bridge_fallback=True,
            )
            signal = MicroReversalSignalStore(
                Path(temporary) / MICRO_REVERSAL_SIGNALS_FILENAME
            ).get(build_watch_id("LC-I", EPISODE))
            self.assertIsNotNone(signal)
            self.assertEqual(signal["microSignalTimeMs"], EPISODE + FIVE_MINUTES_MS)


if __name__ == "__main__":
    unittest.main()
