import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from post_entry_research.micro_fast_giveback import (
    OUTCOME_COMPLETE,
    OUTCOME_DATA_UNAVAILABLE,
    V02FastGivebackEvent,
)
from post_entry_research.micro_reversal import (
    FIVE_MINUTES_MS,
    Micro5mDataUnavailableError,
    build_watch_id,
)
from post_entry_research.v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
    run_v02_outcome_cycle,
)


EPISODE = 1_800_000_000_000


def event():
    return V02FastGivebackEvent(
        build_watch_id("LC-V02", EPISODE), "LC-V02", "TESTUSDT",
        EPISODE, EPISODE + 15 * 60_000, 100.0,
    )


def outcome_candles(start, end):
    rows = []
    slot = start
    while slot < end:
        rows.append({
            "openTimeMs": slot,
            "closeTimeMs": slot + FIVE_MINUTES_MS - 1,
            "high": 102.0, "low": 94.0, "close": 99.0,
        })
        slot += FIVE_MINUTES_MS
    return rows


class V02Reversal5mOutcomeTest(unittest.TestCase):
    def test_all_v02_events_receive_existing_5m_outcome_and_resume_is_idempotent(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / V02_REVERSAL_5M_OUTCOMES_FILENAME
            store = V02Reversal5mOutcomeStore(path)
            calls = []

            def provider(_symbol, start, end, _as_of):
                calls.append((start, end))
                return outcome_candles(start, end)

            written, updated = run_v02_outcome_cycle(
                store=store, events=(event(),), provider=provider,
                as_of_time_ms=event().signal_time_ms + 120 * 60_000,
            )
            self.assertEqual((written, updated), (1, 1))
            row = store.get(event().watch_id)
            self.assertEqual(row["v02Outcome"]["status"], OUTCOME_COMPLETE)
            horizon = row["v02Outcome"]["horizons"]["60m"]
            self.assertEqual(horizon["shortMfePct"], 6.0)
            self.assertEqual(horizon["shortMaePct"], -2.0)
            self.assertTrue(horizon["mfeAtLeast5Pct"])
            before = path.read_bytes()
            written, updated = run_v02_outcome_cycle(
                store=V02Reversal5mOutcomeStore(path), events=(event(),),
                provider=lambda *_: self.fail("complete resume provider çağırmamalı"),
                as_of_time_ms=event().signal_time_ms + 180 * 60_000,
            )
            self.assertEqual((written, updated), (0, 0))
            self.assertEqual(before, path.read_bytes())
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(path.read_text().splitlines()), 1)

    def test_provider_data_unavailable_does_not_escape_cycle(self):
        with TemporaryDirectory() as temporary:
            store = V02Reversal5mOutcomeStore(
                Path(temporary) / V02_REVERSAL_5M_OUTCOMES_FILENAME
            )
            run_v02_outcome_cycle(
                store=store, events=(event(),),
                provider=lambda *_: (_ for _ in ()).throw(
                    Micro5mDataUnavailableError("temporary")
                ),
                as_of_time_ms=event().signal_time_ms + 120 * 60_000,
            )
            self.assertEqual(
                store.get(event().watch_id)["v02Outcome"]["status"],
                OUTCOME_DATA_UNAVAILABLE,
            )
            json.loads(store.path.read_text().splitlines()[0])


if __name__ == "__main__":
    unittest.main()
