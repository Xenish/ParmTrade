from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from post_entry_research.micro_fast_giveback import (
    COMPARISON_BASIS_5M,
    MICRO_FAST_GIVEBACK,
    MICRO_LAGS_15M,
    MICRO_LEADS_15M,
    MICRO_ONLY,
    MICRO_REVERSAL_SIGNALS_FILENAME,
    OUTCOME_COMPLETE,
    MicroReversalSignalStore,
    V02FastGivebackEvent,
    build_short_outcome_5m,
    evaluate_signal_outcomes,
    pair_v02_fast_giveback,
    run_micro_fast_giveback_cycle,
)
from post_entry_research.micro_reversal import (
    FIVE_MINUTES_MS,
    MICRO_REVERSAL_5M_PATH_FILENAME,
    MICRO_REVERSAL_WATCH_STATE_FILENAME,
    TRIGGERED,
    Micro5mDataUnavailableError,
    MicroReversal5mArtifactStore,
    MicroReversalDecelerationEvent,
    MicroReversalWatchRepository,
    MicroReversalWatchStateStore,
    build_watch_id,
)


EPISODE = 1_800_000_000_000


def deceleration(*, episode=EPISODE, peak_observed_at=None):
    if peak_observed_at is None:
        peak_observed_at = episode
    return MicroReversalDecelerationEvent(
        "LC-2", "TESTUSDT", episode, 108.0, 100.0, 110.0, 10.0,
        peak_observed_at,
    )


def watch_candle(slot, *, episode=EPISODE, high=110.0, close=109.0, low=105.0):
    opened = episode + (slot - 1) * FIVE_MINUTES_MS
    return {
        "openTimeMs": opened, "closeTimeMs": opened + FIVE_MINUTES_MS - 1,
        "high": high, "low": min(low, close), "close": close,
    }


def trigger_path(*, episode=EPISODE, final_close=106.0):
    return [
        watch_candle(slot, episode=episode, close=final_close if slot == 6 else 109.0)
        for slot in range(1, 7)
    ]


def future_candle(entry_time, slot, *, high, low, close=100.0):
    opened = entry_time + (slot - 1) * FIVE_MINUTES_MS
    return {
        "openTimeMs": opened, "closeTimeMs": opened + FIVE_MINUTES_MS - 1,
        "high": high, "low": low, "close": close,
    }


def outcome_path(entry_time):
    rows = []
    for slot in range(1, 25):
        low = 99.5 if slot == 1 else 98.0 if slot == 2 else 97.0
        if slot == 6: low = 95.0
        if slot == 12: low = 94.0
        if slot == 24: low = 90.0
        high = 101.0 if slot <= 3 else 102.0 if slot <= 6 else 103.0 if slot <= 12 else 105.0
        rows.append(future_candle(entry_time, slot, high=high, low=low))
    return rows


class MicroFastGivebackStage2Test(unittest.TestCase):
    def stores(self, root):
        root = Path(root)
        return (
            MicroReversalWatchStateStore(root / MICRO_REVERSAL_WATCH_STATE_FILENAME),
            MicroReversal5mArtifactStore(root / MICRO_REVERSAL_5M_PATH_FILENAME),
            MicroReversalSignalStore(root / MICRO_REVERSAL_SIGNALS_FILENAME),
        )

    def run_cycle(
        self, root, *, episode=EPISODE, candles=None, comparators=(),
        peak_observed_at=None, as_of_time_ms=None,
    ):
        state_store, path_store, signal_store = self.stores(root)
        repository = state_store.load()
        watch_id = build_watch_id("LC-2", episode)
        result = run_micro_fast_giveback_cycle(
            repository=repository, state_store=state_store, path_store=path_store,
            signal_store=signal_store, deceleration_events=(deceleration(
                episode=episode, peak_observed_at=peak_observed_at
            ),),
            v02_fast_giveback_events=comparators,
            v02_state_at_trigger={watch_id: "DECELERATION"},
            provider=lambda *_: candles or trigger_path(episode=episode),
            as_of_time_ms=(
                episode + 30 * 60_000
                if as_of_time_ms is None else as_of_time_ms
            ),
            evaluate_outcomes=False,
        )
        return result, repository, path_store, signal_store

    def test_first_snapshot_where_stall_and_existing_giveback_coexist_triggers(self):
        with TemporaryDirectory() as temporary:
            candles = [watch_candle(slot, close=100.0) for slot in range(1, 7)]
            _, _, path_store, signal_store = self.run_cycle(
                temporary, candles=candles
            )
            rows = path_store.rows()
            self.assertFalse(rows[0]["microStalled"])
            self.assertEqual(rows[-1]["status"], TRIGGERED)
            self.assertEqual(signal_store.rows()[0]["microSignalTimeMs"], EPISODE + 30 * 60_000)

    def test_first_micro_stalled_giveback_snapshot_triggers_at_close(self):
        with TemporaryDirectory() as temporary:
            result, repository, path_store, signal_store = self.run_cycle(temporary)
            self.assertEqual(result.written_signal_count, 1)
            signal = signal_store.rows()[0]
            self.assertEqual(signal["signalType"], MICRO_FAST_GIVEBACK)
            self.assertEqual(signal["microEntryPrice"], 106.0)
            self.assertEqual(signal["minutesAfterActivation"], 30)
            self.assertEqual(signal["microStallTimeMs"], EPISODE + 30 * 60_000)
            self.assertEqual(repository.all()[0].status, TRIGGERED)
            self.assertEqual(path_store.rows()[-1]["status"], TRIGGERED)
            self.assertEqual(signal["pairingClassification"], MICRO_ONLY)

    def test_fast_giveback_can_trigger_exactly_15m_after_micro_stall(self):
        with TemporaryDirectory() as temporary:
            candles = [
                watch_candle(slot, close=106.0 if slot == 4 else 109.0)
                for slot in range(1, 5)
            ]
            _, _, _, signal_store = self.run_cycle(
                temporary, candles=candles,
                peak_observed_at=EPISODE - 30 * 60_000,
                as_of_time_ms=EPISODE + 20 * 60_000,
            )
            signal = signal_store.rows()[0]
            self.assertEqual(signal["microStallTimeMs"], EPISODE + 5 * 60_000)
            self.assertEqual(signal["microSignalTimeMs"], EPISODE + 20 * 60_000)

    def test_late_giveback_after_15m_window_cannot_trigger(self):
        with TemporaryDirectory() as temporary:
            candles = [
                watch_candle(slot, close=106.0 if slot == 5 else 109.0)
                for slot in range(1, 6)
            ]
            _, repository, path_store, signal_store = self.run_cycle(
                temporary, candles=candles,
                peak_observed_at=EPISODE - 30 * 60_000,
                as_of_time_ms=EPISODE + 25 * 60_000,
            )
            self.assertEqual(signal_store.rows(), ())
            self.assertEqual(repository.all()[0].status, "EXPIRED")
            self.assertEqual(len(path_store.rows()), 4)
            self.assertEqual(path_store.rows()[-1]["analysisTimeMs"], EPISODE + 20 * 60_000)

    def test_peak_progress_over_half_point_blocks_trigger(self):
        with TemporaryDirectory() as temporary:
            candles = [
                watch_candle(slot, high=111.0 if slot == 6 else 110.0,
                             close=106.0 if slot == 6 else 109.0)
                for slot in range(1, 7)
            ]
            _, _, path_store, signal_store = self.run_cycle(
                temporary, candles=candles
            )
            self.assertFalse(path_store.rows()[-1]["microStalled"])
            self.assertEqual(signal_store.rows(), ())

    def test_comparator_before_micro_is_diagnostic_not_crash(self):
        with TemporaryDirectory() as temporary:
            _, _, _, store = self.run_cycle(temporary)
            watch_id = build_watch_id("LC-2", EPISODE)
            result = pair_v02_fast_giveback(store, V02FastGivebackEvent(
                watch_id, "LC-2", "TESTUSDT", EPISODE,
                EPISODE + 15 * 60_000, 100.0,
            ))
            self.assertEqual(result, "UPDATED")
            row = store.get(watch_id)
            self.assertEqual(row["pairingClassification"], MICRO_LAGS_15M)
            self.assertEqual(row["leadTimeVs15mMinutes"], -15)
            self.assertAlmostEqual(row["shortEntryImprovementPct"], 6.0)

    def test_micro_leads_pairing_uses_signed_positive_lead(self):
        with TemporaryDirectory() as temporary:
            _, _, _, store = self.run_cycle(temporary)
            watch_id = build_watch_id("LC-2", EPISODE)
            pair_v02_fast_giveback(store, V02FastGivebackEvent(
                watch_id, "LC-2", "TESTUSDT", EPISODE,
                EPISODE + 45 * 60_000, 100.0,
            ))
            row = store.get(watch_id)
            self.assertEqual(row["pairingClassification"], MICRO_LEADS_15M)
            self.assertEqual(row["leadTimeVs15mMinutes"], 15)

    def test_two_episodes_same_lifecycle_keep_distinct_signals_and_pairing(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, _, _, first_store = self.run_cycle(root)
            second_episode = EPISODE + 60 * 60_000
            _, _, _, second_store = self.run_cycle(root, episode=second_episode)
            self.assertEqual(len(second_store.rows()), 2)
            first_id = build_watch_id("LC-2", EPISODE)
            second_id = build_watch_id("LC-2", second_episode)
            pair_v02_fast_giveback(second_store, V02FastGivebackEvent(
                second_id, "LC-2", "TESTUSDT", second_episode,
                second_episode + 45 * 60_000, 101.0,
            ))
            self.assertEqual(second_store.get(first_id)["pairingClassification"], MICRO_ONLY)
            self.assertEqual(second_store.get(second_id)["pairingClassification"], MICRO_LEADS_15M)

    def test_directional_short_outcomes_and_threshold_times(self):
        entry_time = EPISODE + 30 * 60_000
        outcome = build_short_outcome_5m(
            entry_time_ms=entry_time, entry_price=100.0,
            raw_candles=outcome_path(entry_time),
            as_of_time_ms=entry_time + 120 * 60_000,
        )
        self.assertEqual(outcome["status"], OUTCOME_COMPLETE)
        self.assertAlmostEqual(outcome["horizons"]["15m"]["shortMfePct"], 3.0)
        self.assertAlmostEqual(outcome["horizons"]["15m"]["shortMaePct"], -1.0)
        self.assertAlmostEqual(outcome["horizons"]["120m"]["shortMfePct"], 10.0)
        self.assertAlmostEqual(outcome["horizons"]["120m"]["shortMaePct"], -5.0)
        self.assertTrue(outcome["horizons"]["120m"]["mfeAtLeast5Pct"])
        self.assertEqual(outcome["timeToShort1PctMinutes"], 10)
        self.assertEqual(outcome["timeToShort2PctMinutes"], 10)
        self.assertEqual(outcome["timeToShort3PctMinutes"], 15)
        self.assertEqual(outcome["timeToShortMfeMinutes"], 120)

    def test_outcome_provider_unavailable_is_captured(self):
        with TemporaryDirectory() as temporary:
            _, _, _, store = self.run_cycle(temporary)
            # This must not escape evaluate_signal_outcomes().
            updated = evaluate_signal_outcomes(
                store=store,
                provider=lambda *_: (_ for _ in ()).throw(
                    Micro5mDataUnavailableError("temporary")
                ),
                as_of_time_ms=EPISODE + 150 * 60_000,
            )
            self.assertEqual(updated, 1)
            self.assertEqual(store.rows()[0]["microOutcome"]["status"], "DATA_UNAVAILABLE")

    def test_resume_does_not_duplicate_episode_signal(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_cycle(root)
            signal_path = root / MICRO_REVERSAL_SIGNALS_FILENAME
            before = signal_path.read_bytes()
            result, _, _, store = self.run_cycle(root)
            self.assertEqual(result.written_signal_count, 0)
            self.assertEqual(len(store.rows()), 1)
            self.assertEqual(signal_path.read_bytes(), before)

    def test_comparison_basis_and_15m_artifact_are_preserved(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            protected = root / "post_entry_feature_path.jsonl"
            frozen = b'{"version":"V0.2"}\n'; protected.write_bytes(frozen)
            _, _, _, store = self.run_cycle(root)
            self.assertEqual(store.rows()[0]["comparisonBasis"], COMPARISON_BASIS_5M)
            self.assertEqual(protected.read_bytes(), frozen)


if __name__ == "__main__":
    unittest.main()
