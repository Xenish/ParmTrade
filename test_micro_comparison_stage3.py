import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from post_entry_research.micro_comparison import (
    MICRO_COMPARISON_CSV_FILENAME,
    MICRO_COMPARISON_JSON_FILENAME,
    V02_ONLY,
    write_micro_reversal_comparison,
)
from post_entry_research.micro_fast_giveback import (
    MICRO_LEADS_15M,
    MICRO_ONLY,
    MICRO_REVERSAL_SIGNALS_FILENAME,
    MicroReversalSignalStore,
    V02FastGivebackEvent,
    build_short_outcome_5m,
    pair_v02_fast_giveback,
    run_micro_fast_giveback_cycle,
)
from post_entry_research.micro_reversal import (
    FIVE_MINUTES_MS,
    MICRO_REVERSAL_5M_PATH_FILENAME,
    MICRO_REVERSAL_WATCH_STATE_FILENAME,
    MicroReversal5mArtifactStore,
    MicroReversalDecelerationEvent,
    MicroReversalWatchStateStore,
    build_watch_id,
)
from post_entry_research.v02_reversal import V02_PATH_FILENAME
from post_entry_research.v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
    run_v02_outcome_cycle,
)


EPISODE = 1_800_000_000_000


def watch_candles(episode):
    return [
        {
            "openTimeMs": episode + (slot - 1) * FIVE_MINUTES_MS,
            "closeTimeMs": episode + slot * FIVE_MINUTES_MS - 1,
            "high": 110.0, "low": 105.0,
            "close": 106.0 if slot == 6 else 109.0,
        }
        for slot in range(1, 7)
    ]


def outcome_candles(entry_time, entry_price, *, low, high):
    return [
        {
            "openTimeMs": entry_time + (slot - 1) * FIVE_MINUTES_MS,
            "closeTimeMs": entry_time + slot * FIVE_MINUTES_MS - 1,
            "high": high, "low": low, "close": entry_price,
        }
        for slot in range(1, 25)
    ]


class MicroComparisonStage3Test(unittest.TestCase):
    def _v02_sidecar_row(
        self, lifecycle_id, episode, *, fast, state_events=("STALL",),
        entry_price=100.0,
    ):
        return {
            "lifecycleId": lifecycle_id, "symbol": "TESTUSDT",
            "analysisTimeMs": episode + 45 * 60_000,
            "microReversalV02": {
                "episodeId": build_watch_id(lifecycle_id, episode),
                "episodeTimeMs": episode, "stateEvents": list(state_events),
                "fastGiveback": fast,
                "fastGivebackTimeMs": episode + 45 * 60_000 if fast else None,
                "fastGivebackEntryPrice": entry_price if fast else None,
            },
        }

    def _signal(self, root, episode):
        state_path = root / MICRO_REVERSAL_WATCH_STATE_FILENAME
        state_store = MicroReversalWatchStateStore(state_path)
        repository = state_store.load()
        path_store = MicroReversal5mArtifactStore(root / MICRO_REVERSAL_5M_PATH_FILENAME)
        signal_store = MicroReversalSignalStore(root / MICRO_REVERSAL_SIGNALS_FILENAME)
        watch_id = build_watch_id("LC-COMP", episode)
        event = MicroReversalDecelerationEvent(
            "LC-COMP", "TESTUSDT", episode, 108.0, 100.0,
            110.0, 10.0, episode,
        )
        run_micro_fast_giveback_cycle(
            repository=repository, state_store=state_store, path_store=path_store,
            signal_store=signal_store, deceleration_events=(event,),
            v02_fast_giveback_events=(),
            v02_state_at_trigger={watch_id: "DECELERATION"},
            provider=lambda *_: watch_candles(episode),
            as_of_time_ms=episode + 30 * 60_000, evaluate_outcomes=False,
        )
        return MicroReversalSignalStore(root / MICRO_REVERSAL_SIGNALS_FILENAME)

    def _artifact(self, root):
        self._signal(root, EPISODE)
        self._signal(root, EPISODE + 60 * 60_000)
        store = MicroReversalSignalStore(root / MICRO_REVERSAL_SIGNALS_FILENAME)
        watch_id = build_watch_id("LC-COMP", EPISODE)
        pair_v02_fast_giveback(store, V02FastGivebackEvent(
            watch_id, "LC-COMP", "TESTUSDT", EPISODE,
            EPISODE + 45 * 60_000, 100.0,
        ))
        row = store.get(watch_id)
        micro_time = row["microSignalTimeMs"]
        v02_time = row["v02SignalTimeMs"]
        row["microOutcome"] = build_short_outcome_5m(
            entry_time_ms=micro_time, entry_price=row["microEntryPrice"],
            raw_candles=outcome_candles(
                micro_time, row["microEntryPrice"], low=100.0, high=107.0
            ),
            as_of_time_ms=micro_time + 120 * 60_000,
        )
        row["v02Outcome"] = build_short_outcome_5m(
            entry_time_ms=v02_time, entry_price=row["v02EntryPrice"],
            raw_candles=outcome_candles(
                v02_time, row["v02EntryPrice"], low=98.0, high=101.0
            ),
            as_of_time_ms=v02_time + 120 * 60_000,
        )
        store.replace_enrichment(row)

    def test_json_and_csv_report_same_cohort_metrics(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._artifact(root)
            report = write_micro_reversal_comparison(root)
            self.assertEqual(report["coverage"]["microSignalCount"], 2)
            self.assertEqual(report["coverage"]["paired15mCount"], 1)
            self.assertEqual(report["coverage"]["classificationCounts"][MICRO_LEADS_15M], 1)
            self.assertEqual(report["coverage"]["classificationCounts"][MICRO_ONLY], 1)
            self.assertEqual(report["timingAndEntry"]["leadTimeVs15mMinutes"]["mean"], 15.0)
            self.assertEqual(report["timingAndEntry"]["shortEntryImprovementPct"]["mean"], 6.0)
            paired = report["outcomesByHorizon"]["15m"]["pairedSameCohort"]
            self.assertEqual(paired["eligiblePairCount"], 1)
            self.assertGreater(
                paired["shortMfeDeltaPctPointsMicroMinusV02"]["mean"], 0.0
            )
            self.assertEqual(
                paired["thresholds"]["mfeAtLeast5Pct"]["microOnlyHitCount"], 1
            )
            disk = json.loads((root / MICRO_COMPARISON_JSON_FILENAME).read_text())
            self.assertEqual(disk, report)
            csv_rows = list(csv.DictReader(io.StringIO(
                (root / MICRO_COMPARISON_CSV_FILENAME).read_text()
            )))
            self.assertEqual(len(csv_rows), 2)
            self.assertIn("micro120mShortMfePct", csv_rows[0])
            self.assertIn("delta120mShortMfePctPointsMicroMinusV02", csv_rows[0])

    def test_report_is_deterministic_and_empty_source_is_valid(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = write_micro_reversal_comparison(root)
            self.assertEqual(report["coverage"]["microSignalCount"], 0)
            before_json = (root / MICRO_COMPARISON_JSON_FILENAME).read_bytes()
            before_csv = (root / MICRO_COMPARISON_CSV_FILENAME).read_bytes()
            write_micro_reversal_comparison(root)
            self.assertEqual(before_json, (root / MICRO_COMPARISON_JSON_FILENAME).read_bytes())
            self.assertEqual(before_csv, (root / MICRO_COMPARISON_CSV_FILENAME).read_bytes())

    def test_full_outer_join_reports_v02_only_and_requested_coverage(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._artifact(root)
            sidecar = [
                self._v02_sidecar_row("LC-COMP", EPISODE, fast=True),
                self._v02_sidecar_row(
                    "LC-V02-ONLY", EPISODE + 120 * 60_000, fast=True,
                    entry_price=99.0,
                ),
                self._v02_sidecar_row(
                    "LC-STALL-ONLY", EPISODE + 180 * 60_000, fast=False,
                ),
            ]
            (root / V02_PATH_FILENAME).write_text(
                "".join(json.dumps(row) + "\n" for row in sidecar)
            )
            v02_events = (
                V02FastGivebackEvent(
                    build_watch_id("LC-COMP", EPISODE), "LC-COMP", "TESTUSDT",
                    EPISODE, EPISODE + 45 * 60_000, 100.0,
                ),
                V02FastGivebackEvent(
                    build_watch_id("LC-V02-ONLY", EPISODE + 120 * 60_000),
                    "LC-V02-ONLY", "TESTUSDT", EPISODE + 120 * 60_000,
                    EPISODE + 165 * 60_000, 99.0,
                ),
            )
            v02_outcome_store = V02Reversal5mOutcomeStore(
                root / V02_REVERSAL_5M_OUTCOMES_FILENAME
            )
            run_v02_outcome_cycle(
                store=v02_outcome_store, events=v02_events,
                provider=lambda _symbol, start, _end, _as_of: outcome_candles(
                    start, 100.0, low=94.0, high=101.0
                ),
                as_of_time_ms=EPISODE + 285 * 60_000,
            )
            report = write_micro_reversal_comparison(root)
            coverage = report["coverage"]
            self.assertEqual(coverage["microSignalCount"], 2)
            self.assertEqual(coverage["v02SignalCount"], 2)
            self.assertEqual(coverage["pairedCount"], 1)
            self.assertEqual(coverage["microOnlyCount"], 1)
            self.assertEqual(coverage["v02OnlyCount"], 1)
            self.assertEqual(coverage["microCoverageOfV02"], 0.5)
            self.assertEqual(coverage["v02CoverageOfMicro"], 0.5)
            self.assertEqual(coverage["classificationCounts"][V02_ONLY], 1)
            self.assertEqual(coverage["uniqueLifecycleCount"], 2)
            self.assertEqual(coverage["uniqueSymbolCount"], 1)
            self.assertEqual(coverage["uniqueTradingDayCount"], 1)
            self.assertEqual(coverage["v02StallEpisodeCount"], 3)
            self.assertEqual(coverage["v02StallLifecycleCount"], 3)
            self.assertEqual(report["leadTimeBuckets"]["15M_EARLY"]["episodeCount"], 1)
            self.assertEqual(report["leadTimeBuckets"][MICRO_ONLY]["episodeCount"], 1)
            self.assertEqual(report["leadTimeBuckets"][V02_ONLY]["episodeCount"], 1)
            self.assertEqual(report["outcomeGroups"]["MICRO_ONLY"]["episodeCount"], 1)
            self.assertEqual(
                report["outcomesByHorizon"]["60m"]["v02AllSignals"]["completeCount"],
                2,
            )
            v02_only_outcomes = report["outcomeGroups"][V02_ONLY]["outcomesByHorizon"]["60m"]
            self.assertEqual(v02_only_outcomes["completeCount"], 1)
            self.assertEqual(
                v02_only_outcomes["thresholds"]["mfeAtLeast5Pct"]["hitCount"], 1
            )
            mae = report["outcomesByHorizon"]["15m"]["microAllSignals"]["shortMaePct"]
            self.assertIsNotNone(mae["p75"])
            self.assertIsNotNone(mae["p90"])
            csv_rows = list(csv.DictReader(io.StringIO(
                (root / MICRO_COMPARISON_CSV_FILENAME).read_text()
            )))
            self.assertEqual(len(csv_rows), 3)
            self.assertEqual(
                sum(row["pairingClassification"] == V02_ONLY for row in csv_rows), 1
            )
            v02_only_csv = next(
                row for row in csv_rows if row["pairingClassification"] == V02_ONLY
            )
            self.assertNotEqual(v02_only_csv["v0260mShortMfePct"], "")


if __name__ == "__main__":
    unittest.main()
