from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from post_entry_research.v02_reversal import (
    BREAKDOWN,
    DECELERATION,
    EXPANSION,
    EXPANSION_RECOVERED,
    GIVEBACK,
    REVERSAL_IMPULSE,
    STALL,
    V02_PATH_FILENAME,
    build_v02_reversal_path,
    run_v02_reversal_producer,
)


ENTRY = 1_800_000_000_000
IV = 15 * 60_000


def row(slot, *, high, close, momentum, normalized, oi, rvol, taker=55.0,
        missing=(), entry=False, data_quality=None):
    time_ms = ENTRY + slot * IV
    features = {
        "priceChange1hPct": momentum,
        "normalizedMove1h": normalized,
        "openInterestChange1hPct": oi,
        "relativeVolume15m": rvol,
        "takerBuyShare1hPct": taker,
    }
    for name in missing:
        features[name] = None
    return {
        "pathSnapshotId": f"LC-V02:{time_ms}",
        "lifecycleId": "LC-V02", "symbol": "TESTUSDT",
        "entryTimeMs": ENTRY, "entryPrice": 100.0,
        "analysisTimeMs": time_ms, "isEntrySnapshot": entry,
        "dataQuality": (
            "PARTIAL" if entry else "COMPLETE"
        ) if data_quality is None else data_quality,
        "features": features,
        "latestClosed15mBar": {
            "high": None if entry else high,
            "close": None if entry else close,
        },
    }


def normal_progression():
    return [
        row(0, high=100, close=100, momentum=0, normalized=0, oi=0, rvol=1, entry=True),
        row(1, high=104, close=103.5, momentum=4.0, normalized=2.0, oi=2.0, rvol=2.0),
        row(2, high=104, close=103.0, momentum=3.5, normalized=1.9, oi=2.0, rvol=2.0),
        row(3, high=104, close=101.0, momentum=2.0, normalized=1.6, oi=2.0, rvol=2.0),
        row(4, high=104, close=100.8, momentum=-0.5, normalized=1.3, oi=-0.1, rvol=1.5, taker=49),
        row(5, high=104, close=100.5, momentum=-0.4, normalized=1.2, oi=-0.1, rvol=1.4, taker=49),
    ]


class V02ReversalProducerTest(unittest.TestCase):
    def test_frozen_progression_and_same_snapshot_event_order(self):
        rows = build_v02_reversal_path(normal_progression())
        bridges = [item["microReversalV02"] for item in rows]
        self.assertEqual(bridges[1]["state"], EXPANSION)
        self.assertEqual(
            bridges[3]["stateEvents"], [DECELERATION, STALL, GIVEBACK]
        )
        self.assertEqual(bridges[3]["state"], GIVEBACK)
        self.assertTrue(bridges[3]["fastGiveback"])
        self.assertEqual(bridges[3]["episodeTimeMs"], ENTRY + 3 * IV)
        self.assertEqual(bridges[3]["runningPeakObservedAtMs"], ENTRY + IV)
        self.assertEqual(bridges[4]["state"], GIVEBACK)
        self.assertEqual(
            bridges[5]["stateEvents"], [BREAKDOWN, REVERSAL_IMPULSE]
        )
        self.assertEqual(bridges[5]["state"], REVERSAL_IMPULSE)
        self.assertFalse(bridges[5]["fastBreakdown"])

    def test_recovery_requires_new_peak_and_creates_new_deceleration_episode(self):
        rows = normal_progression()[:4]
        rows.extend([
            row(4, high=105, close=104.5, momentum=2.2, normalized=1.7, oi=2.1, rvol=2.1),
            row(5, high=105, close=104.0, momentum=2.0, normalized=1.6, oi=2.0, rvol=2.0),
            row(6, high=105, close=102.0, momentum=0.0, normalized=1.3, oi=2.0, rvol=2.0),
        ])
        produced = build_v02_reversal_path(rows)
        recovered = produced[4]["microReversalV02"]
        second = produced[6]["microReversalV02"]
        self.assertEqual(recovered["stateEvents"], [EXPANSION_RECOVERED, EXPANSION])
        self.assertEqual(second["stateEvents"], [DECELERATION, STALL, GIVEBACK])
        self.assertNotEqual(recovered["episodeTimeMs"], second["episodeTimeMs"])

    def test_partial_required_input_does_not_advance_state(self):
        rows = normal_progression()[:3]
        rows.append(row(
            3, high=104, close=101, momentum=2.0, normalized=1.6,
            oi=2.0, rvol=2.0, missing=("openInterestChange1hPct",),
        ))
        bridge = build_v02_reversal_path(rows)[-1]["microReversalV02"]
        self.assertEqual(bridge["dataQuality"], "PARTIAL")
        self.assertEqual(bridge["state"], EXPANSION)
        self.assertEqual(bridge["stateEvents"], [])
        self.assertIsNone(bridge["episodeTimeMs"])

    def test_source_partial_with_all_numeric_inputs_stays_partial_and_cannot_transition(self):
        rows = normal_progression()[:3]
        rows.append(row(
            3, high=104, close=101, momentum=2.0, normalized=1.6,
            oi=2.0, rvol=2.0, data_quality="PARTIAL",
        ))
        bridge = build_v02_reversal_path(rows)[-1]["microReversalV02"]
        self.assertEqual(bridge["dataQuality"], "PARTIAL")
        self.assertEqual(bridge["state"], EXPANSION)
        self.assertEqual(bridge["stateEvents"], [])
        self.assertFalse(bridge["fastGiveback"])

    def test_partial_cannot_mutate_peak_or_become_future_delta_reference(self):
        rows = [
            row(0, high=100, close=100, momentum=0, normalized=0, oi=0, rvol=1, entry=True),
            row(1, high=104, close=103.5, momentum=4.0, normalized=2.0, oi=2.0, rvol=2.0),
            row(2, high=110, close=109.0, momentum=8.0, normalized=5.0, oi=5.0,
                rvol=5.0, data_quality="PARTIAL"),
            row(3, high=104, close=103.0, momentum=3.5, normalized=1.9, oi=2.0, rvol=2.0),
            row(4, high=104, close=101.0, momentum=1.5, normalized=1.9, oi=2.0, rvol=2.0),
        ]
        produced = build_v02_reversal_path(rows)
        partial = produced[2]["microReversalV02"]
        future = produced[4]["microReversalV02"]
        self.assertNotIn("momentumDelta30m", future)
        self.assertEqual(partial["runningPeakPrice"], 104.0)
        self.assertEqual(partial["runningPeakObservedAtMs"], ENTRY + IV)
        self.assertIsNone(future["rolling1hMomentumDelta30mPctPoints"])
        self.assertIsNone(future["normalizedMoveDelta30m"])
        self.assertIsNone(future["oiDelta30m"])
        self.assertIsNone(future["rvolDelta30m"])
        self.assertEqual(future["state"], EXPANSION)
        self.assertEqual(future["stateEvents"], [])

    def test_partial_preserves_breakdown_confirmation_count(self):
        rows = normal_progression()[:5]
        rows.extend([
            row(5, high=104, close=100.7, momentum=-0.3, normalized=1.2,
                oi=-0.1, rvol=1.4, taker=49, data_quality="PARTIAL"),
            row(6, high=104, close=100.6, momentum=-0.2, normalized=1.1,
                oi=-0.1, rvol=1.3, taker=49),
        ])
        produced = build_v02_reversal_path(rows)
        self.assertEqual(produced[5]["microReversalV02"]["dataQuality"], "PARTIAL")
        self.assertIn(BREAKDOWN, produced[6]["microReversalV02"]["stateEvents"])

    def test_partial_preserves_breakdown_recovery_count(self):
        rows = normal_progression()[:4]
        rows.extend([
            row(4, high=104, close=101.5, momentum=-1.1, normalized=1.3,
                oi=-0.1, rvol=1.5, taker=55),
            row(5, high=105, close=104.5, momentum=0.5, normalized=1.5,
                oi=0.0, rvol=1.7, taker=55),
            row(6, high=105, close=104.5, momentum=0.5, normalized=1.5,
                oi=0.0, rvol=1.7, taker=55, data_quality="PARTIAL"),
            row(7, high=106, close=105.5, momentum=0.5, normalized=1.6,
                oi=0.0, rvol=1.8, taker=55),
        ])
        produced = build_v02_reversal_path(rows)
        self.assertEqual(produced[6]["microReversalV02"]["state"], BREAKDOWN)
        self.assertEqual(
            produced[7]["microReversalV02"]["stateEvents"],
            [EXPANSION_RECOVERED, EXPANSION],
        )

    def test_15m_giveback_after_stall_plus_15m_is_not_fast(self):
        rows = normal_progression()[:3]
        rows.extend([
            row(3, high=104, close=103.5, momentum=2.0, normalized=1.6, oi=2.0, rvol=2.0),
            row(4, high=104, close=103.0, momentum=1.5, normalized=1.5, oi=1.5, rvol=1.8),
            row(5, high=104, close=101.0, momentum=1.0, normalized=1.4, oi=1.0, rvol=1.7),
        ])
        bridge = build_v02_reversal_path(rows)[-1]["microReversalV02"]
        self.assertEqual(bridge["state"], GIVEBACK)
        self.assertFalse(bridge["fastGiveback"])

    def test_fast_breakdown_skips_persistence_but_keeps_event_order(self):
        rows = normal_progression()[:4]
        rows.append(row(
            4, high=104, close=100.5, momentum=-1.1,
            normalized=1.3, oi=-0.1, rvol=1.5, taker=49,
        ))
        bridge = build_v02_reversal_path(rows)[-1]["microReversalV02"]
        self.assertTrue(bridge["fastBreakdown"])
        self.assertEqual(bridge["stateEvents"], [BREAKDOWN, REVERSAL_IMPULSE])

    def test_fixture_replay_is_deterministic_and_source_is_immutable(self):
        source = Path("fixtures/post_entry_stage4_example_v1/post_entry_feature_path.jsonl")
        before = source.read_bytes()
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / V02_PATH_FILENAME
            first = run_v02_reversal_producer(feature_path=source, output_path=output)
            first_bytes = output.read_bytes()
            second = run_v02_reversal_producer(feature_path=source, output_path=output)
            self.assertEqual(first, second)
            self.assertEqual(first_bytes, output.read_bytes())
        self.assertEqual(before, source.read_bytes())


if __name__ == "__main__":
    unittest.main()
