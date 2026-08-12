import json
import unittest

from market_structure import MarketStructureConfig, MarketStructureEngine, TimeframeConfig
from market_structure.replay import replay_snapshots

from helpers import candle


class TemporalConsistencyTest(unittest.TestCase):
    def setUp(self):
        tf = TimeframeConfig(
            required_history_bars=10,
            atr_period=2,
            pivot_left=2,
            pivot_right=2,
            fvg_min_width_atr=0.10,
            fvg_rvol_lookback=2,
        )
        self.engine = MarketStructureEngine(MarketStructureConfig(timeframe_15m=tf, timeframe_1h=tf))
        highs = [10, 11, 12, 20, 12, 11, 10, 10, 10, 10]
        self.fifteen = [candle(i, high=h, low=h-4, open_=h-2, close=h-2) for i,h in enumerate(highs)]
        self.hourly = [
            candle(i, interval_ms=3_600_000, high=105+i, low=95+i, open_=100+i, close=100+i)
            for i in range(10)
        ]

    def test_future_pivot_does_not_exist_in_earlier_snapshot(self):
        before = self.fifteen[5].close_time_ms
        after = before + 1
        a = self.engine.analyze(candles_15m=self.fifteen, candles_1h=self.hourly, analysis_time_ms=before).to_dict()
        b = self.engine.analyze(candles_15m=self.fifteen, candles_1h=self.hourly, analysis_time_ms=after).to_dict()
        zones_a = a["timeframes"]["15m"]["supportResistance"]["zones"]
        zones_b = b["timeframes"]["15m"]["supportResistance"]["zones"]
        self.assertEqual(zones_a, [])
        self.assertTrue(zones_b)

    def test_replay_snapshot_matches_direct_analysis(self):
        records = replay_snapshots(engine=self.engine, candles_15m=self.fifteen, candles_1h=self.hourly)
        final = records[-1]
        direct = self.engine.analyze(
            candles_15m=self.fifteen,
            candles_1h=self.hourly,
            analysis_time_ms=final["analysisTimeMs"],
        ).to_dict()
        self.assertEqual(
            json.dumps(final["snapshot"], sort_keys=True),
            json.dumps(direct, sort_keys=True),
        )


if __name__ == "__main__":
    unittest.main()
