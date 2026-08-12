from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import post_entry_research
from post_entry_research.micro_reversal import (
    EXPIRED,
    FIVE_MINUTES_MS,
    MICRO_REVERSAL_5M_PATH_FILENAME,
    MICRO_REVERSAL_WATCH_STATE_FILENAME,
    WATCHING,
    WATCH_ALREADY_OPEN,
    WATCH_NOT_DECELERATION,
    WATCH_OPENED,
    Micro5mDataUnavailableError,
    MicroReversal5mArtifactStore,
    MicroReversalDecelerationEvent,
    MicroReversalWatchRepository,
    MicroReversalWatchStateStore,
    build_watch_id,
    process_closed_5m_candles,
    register_15m_deceleration_watch,
    run_micro_reversal_watch_cycle,
)


EPISODE = 1_800_000_000_000


def event(*, episode=EPISODE, peak=110.0, peak_observed_at=None):
    if peak_observed_at is None:
        peak_observed_at = episode
    return MicroReversalDecelerationEvent(
        lifecycle_id="LC-1", symbol="TESTUSDT", episode_time_ms=episode,
        deceleration_price=108.0, original_long_entry_price=100.0,
        running_peak_price_at_activation=peak,
        running_peak_return_pct_at_activation=(peak / 100.0 - 1.0) * 100.0,
        running_peak_observed_at_ms=peak_observed_at,
    )


def candle(slot, *, episode=EPISODE, high=110.0, low=105.0, close=108.0):
    opened = episode + (slot - 1) * FIVE_MINUTES_MS
    low = min(low, close)
    return {
        "openTimeMs": opened, "closeTimeMs": opened + FIVE_MINUTES_MS - 1,
        "high": high, "low": low, "close": close,
    }


class MicroReversalStage1Test(unittest.TestCase):
    def test_public_api_exports_deceleration_contract(self):
        self.assertIs(
            post_entry_research.MicroReversalDecelerationEvent,
            MicroReversalDecelerationEvent,
        )
        self.assertIs(
            post_entry_research.register_15m_deceleration_watch,
            register_15m_deceleration_watch,
        )

    def stores(self, root):
        root = Path(root)
        return (
            MicroReversalWatchStateStore(root / MICRO_REVERSAL_WATCH_STATE_FILENAME),
            MicroReversal5mArtifactStore(root / MICRO_REVERSAL_5M_PATH_FILENAME),
        )

    def test_watch_opens_at_deceleration_not_stall(self):
        repository = MicroReversalWatchRepository()
        kwargs = dict(
            lifecycle_id="LC-1", symbol="TESTUSDT", episode_time_ms=EPISODE,
            deceleration_price=108.0, original_long_entry_price=100.0,
            running_peak_price_at_activation=110.0,
            running_peak_return_pct_at_activation=10.0,
            running_peak_observed_at_ms=EPISODE,
        )
        self.assertEqual(
            register_15m_deceleration_watch(repository, state_15m="STALL", **kwargs),
            WATCH_NOT_DECELERATION,
        )
        self.assertEqual(repository.all(), ())
        self.assertEqual(
            register_15m_deceleration_watch(
                repository, state_15m="DECELERATION", **kwargs
            ),
            WATCH_OPENED,
        )
        self.assertEqual(repository.all()[0].watch_id, build_watch_id("LC-1", EPISODE))

    def test_micro_stall_requires_30m_age_and_max_half_point_progress(self):
        repository = MicroReversalWatchRepository(); repository.register_deceleration(event())
        rows = process_closed_5m_candles(
            repository.all()[0], [candle(slot) for slot in range(1, 7)],
            as_of_time_ms=EPISODE + 30 * 60_000,
        )
        self.assertFalse(any(row["microStalled"] for row in rows[:-1]))
        final = rows[-1]
        self.assertEqual(final["microPeakAgeMinutes"], 30)
        self.assertAlmostEqual(final["microPeakProgress30mPctPoints"], 0.0)
        self.assertTrue(final["microStalled"])
        self.assertEqual(final["microStallTimeMs"], EPISODE + 30 * 60_000)

    def test_peak_age_starts_from_real_v02_peak_time_not_deceleration(self):
        repository = MicroReversalWatchRepository()
        repository.register_deceleration(event(
            peak_observed_at=EPISODE - 30 * 60_000
        ))
        rows = process_closed_5m_candles(
            repository.all()[0], [candle(1)],
            as_of_time_ms=EPISODE + FIVE_MINUTES_MS,
        )
        self.assertEqual(rows[0]["microPeakAgeMinutes"], 35)
        self.assertTrue(rows[0]["microStalled"])

    def test_more_than_half_point_progress_prevents_micro_stall(self):
        repository = MicroReversalWatchRepository(); repository.register_deceleration(event())
        rows = process_closed_5m_candles(
            repository.all()[0],
            [candle(slot, high=111.0 if slot >= 6 else 110.0) for slot in range(1, 7)],
            as_of_time_ms=EPISODE + 30 * 60_000,
        )
        self.assertFalse(rows[-1]["microStalled"])
        self.assertGreater(rows[-1]["microPeakProgress30mPctPoints"], 0.5)

    def test_new_peak_resets_peak_age(self):
        repository = MicroReversalWatchRepository(); repository.register_deceleration(event())
        rows = process_closed_5m_candles(
            repository.all()[0],
            [candle(slot, high=111.0 if slot >= 2 else 110.0) for slot in range(1, 7)],
            as_of_time_ms=EPISODE + 30 * 60_000,
        )
        self.assertEqual(rows[-1]["microPeakAgeMinutes"], 20)
        self.assertFalse(rows[-1]["microStalled"])

    def test_same_lifecycle_can_open_multiple_episode_watches(self):
        repository = MicroReversalWatchRepository()
        self.assertEqual(repository.register_deceleration(event()), WATCH_OPENED)
        self.assertEqual(repository.register_deceleration(event()), WATCH_ALREADY_OPEN)
        second_time = EPISODE + 60 * 60_000
        self.assertEqual(repository.register_deceleration(event(episode=second_time)), WATCH_OPENED)
        self.assertEqual(len(repository.all()), 2)
        self.assertEqual(repository.get(build_watch_id("LC-1", EPISODE)).status, EXPIRED)
        self.assertEqual(repository.get(build_watch_id("LC-1", second_time)).status, WATCHING)

    def test_no_deceleration_watch_means_no_5m_request(self):
        with TemporaryDirectory() as temporary:
            state_store, artifact_store = self.stores(temporary)
            calls = []
            result = run_micro_reversal_watch_cycle(
                repository=MicroReversalWatchRepository(), state_store=state_store,
                artifact_store=artifact_store, deceleration_events=(),
                provider=lambda *args: calls.append(args) or [],
                as_of_time_ms=EPISODE + 60 * 60_000,
            )
            self.assertEqual(result.provider_request_count, 0)
            self.assertEqual(calls, [])

    def test_provider_unavailable_does_not_fake_state_or_terminate_watch(self):
        with TemporaryDirectory() as temporary:
            state_store, artifact_store = self.stores(temporary)
            repository = MicroReversalWatchRepository()
            result = run_micro_reversal_watch_cycle(
                repository=repository, state_store=state_store,
                artifact_store=artifact_store, deceleration_events=(event(),),
                provider=lambda *_: (_ for _ in ()).throw(
                    Micro5mDataUnavailableError("missing")
                ),
                as_of_time_ms=EPISODE + 30 * 60_000,
            )
            state = repository.all()[0]
            self.assertEqual(result.provider_unavailable_count, 1)
            self.assertEqual(state.status, WATCHING)
            self.assertIsNone(state.last_processed_5m_close_time)
            self.assertEqual(artifact_store.rows(), ())

    def test_resume_and_artifact_identity_are_watch_episode_aware(self):
        with TemporaryDirectory() as temporary:
            state_store, artifact_store = self.stores(temporary)
            repository = MicroReversalWatchRepository()
            first = run_micro_reversal_watch_cycle(
                repository=repository, state_store=state_store,
                artifact_store=artifact_store, deceleration_events=(event(),),
                provider=lambda *_: [candle(slot) for slot in range(1, 7)],
                as_of_time_ms=EPISODE + 30 * 60_000,
            )
            self.assertEqual(first.written_row_count, 6)
            before = (Path(temporary) / MICRO_REVERSAL_5M_PATH_FILENAME).read_bytes()
            loaded = state_store.load()
            second = run_micro_reversal_watch_cycle(
                repository=loaded, state_store=state_store,
                artifact_store=MicroReversal5mArtifactStore(
                    Path(temporary) / MICRO_REVERSAL_5M_PATH_FILENAME
                ),
                deceleration_events=(event(),), provider=lambda *_: [],
                as_of_time_ms=EPISODE + 30 * 60_000,
            )
            self.assertEqual(second.provider_request_count, 0)
            self.assertEqual(
                (Path(temporary) / MICRO_REVERSAL_5M_PATH_FILENAME).read_bytes(), before
            )


if __name__ == "__main__":
    unittest.main()
