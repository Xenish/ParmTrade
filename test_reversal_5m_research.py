from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from post_entry_research.micro_reversal import (
    FIVE_MINUTES_MS,
    Micro5mDataUnavailableError,
    TRIGGERED,
    MicroReversalDecelerationEvent,
    MicroReversalWatchRepository,
)
from post_entry_research.reversal_5m_research import (
    REVERSAL_5M_RESEARCH_PATH_FILENAME,
    REVERSAL_5M_RESEARCH_SUMMARY_FILENAME,
    Reversal5mResearchCorruptionError,
    Reversal5mResearchIdentityConflict,
    Reversal5mResearchPathStore,
    build_short_outcome_from_research_path,
    record_reversal_5m_research_path,
)
from post_entry_research.micro_no_stall_counterfactual import _qualifies_no_stall


EPISODE = 1_800_000_000_000


def candles(start, end):
    rows = []
    slot = start
    while slot < end:
        rows.append({
            "openTimeMs": slot,
            "closeTimeMs": slot + FIVE_MINUTES_MS - 1,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        })
        slot += FIVE_MINUTES_MS
    return rows


class Reversal5mResearchPathTest(unittest.TestCase):
    def _repository(self):
        repository = MicroReversalWatchRepository()
        event = MicroReversalDecelerationEvent(
            "LC-RAW", "TESTUSDT", EPISODE, 100.0, 100.0,
            101.0, 1.0, EPISODE,
        )
        repository.register_deceleration(event)
        repository.get(event.watch_id).status = TRIGGERED
        return repository, event.watch_id

    def test_no_stall_predicate_rejects_undefined_relative_giveback(self):
        self.assertFalse(_qualifies_no_stall({
            "givebackPctPoints": 2.0, "givebackFraction": None,
        }))
        self.assertFalse(_qualifies_no_stall({
            "givebackPctPoints": None, "givebackFraction": 0.5,
        }))
        self.assertTrue(_qualifies_no_stall({
            "givebackPctPoints": 1.5, "givebackFraction": 0.35,
        }))

    def test_recorder_continues_240m_after_trigger_and_resume_is_idempotent(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            history = {watch_id: [
                (EPISODE, "DECELERATION"),
                (EPISODE + 15 * 60_000, "STALL"),
                (EPISODE + 30 * 60_000, "GIVEBACK"),
            ]}
            summary = record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 240 * 60_000,
            )
            rows = store.rows_for_watch(watch_id)
            self.assertEqual(summary["writtenRowCount"], 48)
            self.assertEqual(summary["completeEpisodeCount"], 1)
            self.assertEqual(len(rows), 48)
            self.assertEqual(rows[0]["minutesSinceDeceleration"], 5)
            self.assertEqual(rows[-1]["minutesSinceDeceleration"], 240)
            self.assertEqual(rows[0]["v02StateAt5mTime"], "DECELERATION")
            self.assertEqual(rows[3]["v02StateAt5mTime"], "STALL")
            self.assertEqual(rows[6]["v02StateAt5mTime"], "GIVEBACK")
            self.assertEqual(
                {name for name in ("open", "high", "low", "close") if name in rows[-1]},
                {"open", "high", "low", "close"},
            )
            before = store.path.read_bytes()
            resumed = record_reversal_5m_research_path(
                repository=repository, state_history=history,
                store=Reversal5mResearchPathStore(store.path),
                provider=lambda *_: self.fail("complete cache provider çağırmamalı"),
                as_of_time_ms=EPISODE + 240 * 60_000,
            )
            self.assertEqual(resumed["providerRequestCount"], 0)
            self.assertEqual(before, store.path.read_bytes())
            self.assertTrue(
                (Path(temporary) / REVERSAL_5M_RESEARCH_SUMMARY_FILENAME).exists()
            )
            older_as_of = record_reversal_5m_research_path(
                repository=repository, state_history=history,
                store=Reversal5mResearchPathStore(store.path),
                provider=lambda *_: self.fail("older as-of provider çağırmamalı"),
                as_of_time_ms=EPISODE + 120 * 60_000,
            )
            self.assertEqual(older_as_of["providerRequestCount"], 0)
            self.assertEqual(older_as_of["persistedRowCount"], 48)

    def test_arbitrary_entry_outcome_is_rebuilt_from_raw_ohlc(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            record_reversal_5m_research_path(
                repository=repository,
                state_history={watch_id: [(EPISODE, "DECELERATION")]},
                store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 240 * 60_000,
            )
            outcome = build_short_outcome_from_research_path(
                store.rows(), watch_id=watch_id,
                entry_time_ms=EPISODE + 10 * 60_000, entry_price=100.0,
            )
            self.assertEqual(outcome["status"], "COMPLETE")
            self.assertEqual(outcome["horizons"]["60m"]["shortMfePct"], 1.0)
            self.assertEqual(outcome["horizons"]["60m"]["shortMaePct"], -1.0)
            self.assertEqual(outcome["horizons"]["120m"]["observed5mBarCount"], 24)
            with self.assertRaises(ValueError):
                build_short_outcome_from_research_path(
                    store.rows(), watch_id=watch_id,
                    entry_time_ms=EPISODE + 10 * 60_000, entry_price=100.01,
                )

    def test_partial_resume_fills_missing_rows_in_one_pass(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            history = {watch_id: [(EPISODE, "DECELERATION")]}
            first = record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 10 * 60_000,
            )
            self.assertEqual(first["writtenRowCount"], 2)
            resumed = record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 240 * 60_000,
            )
            self.assertEqual(resumed["providerRequestCount"], 1)
            self.assertEqual(resumed["writtenRowCount"], 46)
            self.assertEqual(resumed["duplicateRowCount"], 2)
            self.assertEqual(len(store.rows_for_watch(watch_id)), 48)

    def test_durable_identity_conflict_is_not_downgraded_to_unavailable(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            history = {watch_id: [(EPISODE, "DECELERATION")]}
            record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 5 * 60_000,
            )

            def changed_provider(_symbol, start, end, _as_of):
                rows = candles(start, end)
                rows[0] = {**rows[0], "high": 102.0}
                return rows

            with self.assertRaises(Reversal5mResearchIdentityConflict):
                record_reversal_5m_research_path(
                    repository=repository, state_history=history, store=store,
                    provider=changed_provider,
                    as_of_time_ms=EPISODE + 10 * 60_000,
                )
            self.assertEqual(len(store.rows_for_watch(watch_id)), 1)

    def test_gap_persists_only_safe_prefix_then_resume_completes(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            history = {watch_id: [(EPISODE, "DECELERATION")]}

            def gap_provider(_symbol, start, end, _as_of):
                rows = candles(start, end)
                return rows[:1] + rows[2:]

            partial = record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=gap_provider,
                as_of_time_ms=EPISODE + 20 * 60_000,
            )
            self.assertEqual(partial["unavailableEpisodeCount"], 1)
            self.assertEqual(len(store.rows_for_watch(watch_id)), 1)
            self.assertEqual(
                store.rows_for_watch(watch_id)[0]["minutesSinceDeceleration"], 5
            )

            resumed = record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 20 * 60_000,
            )
            self.assertEqual(resumed["unavailableEpisodeCount"], 0)
            self.assertEqual(resumed["writtenRowCount"], 3)
            self.assertEqual(resumed["duplicateRowCount"], 1)
            self.assertEqual(len(store.rows_for_watch(watch_id)), 4)

    def test_failed_flush_rolls_back_in_memory_batch(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            with patch.object(store, "_flush", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    record_reversal_5m_research_path(
                        repository=repository,
                        state_history={watch_id: [(EPISODE, "DECELERATION")]},
                        store=store,
                        provider=lambda _symbol, start, end, _as_of: candles(start, end),
                        as_of_time_ms=EPISODE + 5 * 60_000,
                    )
            self.assertEqual(store.rows(), ())

    def test_expected_data_unavailable_is_recoverable_but_runtime_error_propagates(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            history = {watch_id: [(EPISODE, "DECELERATION")]}

            unavailable = record_reversal_5m_research_path(
                repository=repository, state_history=history, store=store,
                provider=lambda *_: (_ for _ in ()).throw(
                    Micro5mDataUnavailableError("missing")
                ),
                as_of_time_ms=EPISODE + 5 * 60_000,
            )
            self.assertEqual(unavailable["unavailableEpisodeCount"], 1)
            self.assertEqual(store.rows(), ())

            with self.assertRaisesRegex(RuntimeError, "quota emergency"):
                record_reversal_5m_research_path(
                    repository=repository, state_history=history, store=store,
                    provider=lambda *_: (_ for _ in ()).throw(
                        RuntimeError("quota emergency")
                    ),
                    as_of_time_ms=EPISODE + 5 * 60_000,
                )

    def test_overlapping_watches_cannot_persist_different_market_ohlc(self):
        with TemporaryDirectory() as temporary:
            repository = MicroReversalWatchRepository()
            first = MicroReversalDecelerationEvent(
                "LC-A", "TESTUSDT", EPISODE, 100.0, 100.0,
                101.0, 1.0, EPISODE,
            )
            second = MicroReversalDecelerationEvent(
                "LC-B", "TESTUSDT", EPISODE + FIVE_MINUTES_MS,
                100.0, 100.0, 101.0, 1.0, EPISODE + FIVE_MINUTES_MS,
            )
            repository.register_deceleration(first)
            repository.register_deceleration(second)
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )

            def inconsistent_provider(_symbol, start, end, _as_of):
                rows = candles(start, end)
                if start == second.episode_time_ms:
                    rows = [{**row, "close": 100.5} for row in rows]
                return rows

            with self.assertRaisesRegex(
                Reversal5mResearchIdentityConflict,
                "Aynı market candle farklı OHLC",
            ):
                record_reversal_5m_research_path(
                    repository=repository,
                    state_history={
                        first.watch_id: [(first.episode_time_ms, "DECELERATION")],
                        second.watch_id: [(second.episode_time_ms, "DECELERATION")],
                    },
                    store=store, provider=inconsistent_provider,
                    as_of_time_ms=EPISODE + 240 * 60_000,
                )
            self.assertEqual(store.rows(), ())

    def test_loader_rejects_internal_gap_in_partial_watch_path(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            path = Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            store = Reversal5mResearchPathStore(path)
            record_reversal_5m_research_path(
                repository=repository,
                state_history={watch_id: [(EPISODE, "DECELERATION")]},
                store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 15 * 60_000,
            )
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            path.write_text(
                "\n".join(json.dumps(row) for row in (rows[0], rows[2])) + "\n"
            )
            with self.assertRaisesRegex(
                Reversal5mResearchCorruptionError, "contiguous değil"
            ):
                Reversal5mResearchPathStore(path)

    def test_same_watch_cannot_change_symbol_metadata(self):
        with TemporaryDirectory() as temporary:
            repository, watch_id = self._repository()
            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            record_reversal_5m_research_path(
                repository=repository,
                state_history={watch_id: [(EPISODE, "DECELERATION")]},
                store=store,
                provider=lambda _symbol, start, end, _as_of: candles(start, end),
                as_of_time_ms=EPISODE + 5 * 60_000,
            )
            second = dict(store.rows()[0])
            second.update({
                "symbol": "OTHERUSDT",
                "analysisTimeMs": EPISODE + 10 * 60_000,
                "minutesSinceDeceleration": 10,
            })
            with self.assertRaisesRegex(
                Reversal5mResearchIdentityConflict, "farklı metadata"
            ):
                store.upsert_many([second])

    def test_exact_symbol_episode_window_is_fetched_once_for_multiple_watches(self):
        with TemporaryDirectory() as temporary:
            repository = MicroReversalWatchRepository()
            events = [
                MicroReversalDecelerationEvent(
                    lifecycle, "TESTUSDT", EPISODE, 100.0, 100.0,
                    101.0, 1.0, EPISODE,
                )
                for lifecycle in ("LC-CACHE-A", "LC-CACHE-B")
            ]
            for event in events:
                repository.register_deceleration(event)
            calls = []

            def provider(_symbol, start, end, _as_of):
                calls.append((start, end))
                return candles(start, end)

            store = Reversal5mResearchPathStore(
                Path(temporary) / REVERSAL_5M_RESEARCH_PATH_FILENAME
            )
            summary = record_reversal_5m_research_path(
                repository=repository,
                state_history={
                    event.watch_id: [(EPISODE, "DECELERATION")]
                    for event in events
                },
                store=store, provider=provider,
                as_of_time_ms=EPISODE + 240 * 60_000,
            )
            self.assertEqual(summary["providerRequestCount"], 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(summary["writtenRowCount"], 96)


if __name__ == "__main__":
    unittest.main()
