import json
import unittest

from market_structure import MarketStructureConfig, MarketStructureEngine, TimeframeConfig

from helpers import candle


class EngineTest(unittest.TestCase):
    def setUp(self):
        tf = TimeframeConfig(
            required_history_bars=8,
            atr_period=2,
            pivot_left=2,
            pivot_right=2,
            fvg_min_width_atr=0.10,
            fvg_rvol_lookback=2,
        )
        self.engine = MarketStructureEngine(MarketStructureConfig(timeframe_15m=tf, timeframe_1h=tf))

    def data(self):
        fifteen = [
            candle(0, high=97, low=94, open_=95, close=96),
            candle(1, high=98, low=95, open_=96, close=97),
            candle(2, high=100, low=97, open_=98, close=99),
            candle(3, high=103, low=99, open_=100, close=102, quote_volume=300),
            candle(4, high=105, low=102, open_=103, close=104),
            candle(5, high=106, low=103, open_=104, close=105),
            candle(6, high=107, low=104, open_=105, close=106),
            candle(7, high=108, low=105, open_=106, close=107),
        ]
        hourly = [
            candle(i, interval_ms=3_600_000, high=102+i, low=98+i, open_=100+i, close=100+i)
            for i in range(8)
        ]
        return fifteen, hourly

    def test_engine_output_contract(self):
        fifteen, hourly = self.data()
        snapshot = self.engine.analyze(
            candles_15m=fifteen,
            candles_1h=hourly,
            analysis_time_ms=fifteen[-1].close_time_ms + 1,
        ).to_dict()
        self.assertEqual(snapshot["schemaVersion"], "1.15")
        self.assertEqual(snapshot["engineVersion"], "1.5.8")
        self.assertIn("15m", snapshot["timeframes"])
        self.assertEqual(snapshot["marketStructure"]["timeframes"], snapshot["timeframes"])
        self.assertIn("supportResistance", snapshot["timeframes"]["15m"])
        support_resistance = snapshot["timeframes"]["15m"]["supportResistance"]
        self.assertIn("activeSupports", support_resistance)
        self.assertIn("activeResistances", support_resistance)
        self.assertIn("nearestActiveSupport", support_resistance)
        self.assertIn("nearestActiveResistance", support_resistance)
        self.assertIn("nearestDirectionalSupport", support_resistance)
        self.assertIn("imbalance", snapshot["timeframes"]["15m"])
        self.assertIn("fvg", snapshot["timeframes"]["15m"])

    def test_same_input_is_byte_deterministic_after_sorted_json(self):
        fifteen, hourly = self.data()
        kwargs = dict(candles_15m=fifteen, candles_1h=hourly, analysis_time_ms=fifteen[-1].close_time_ms + 1)
        a = json.dumps(self.engine.analyze(**kwargs).to_dict(), sort_keys=True, separators=(",", ":"))
        b = json.dumps(self.engine.analyze(**kwargs).to_dict(), sort_keys=True, separators=(",", ":"))
        self.assertEqual(a, b)

    def test_non_contiguous_timeframe_is_rejected(self):
        fifteen, hourly = self.data()
        broken = fifteen[:3] + fifteen[4:]
        with self.assertRaises(ValueError):
            self.engine.analyze(
                candles_15m=broken,
                candles_1h=hourly,
                analysis_time_ms=fifteen[-1].close_time_ms + 1,
            )

    def test_future_candle_is_ignored_by_engine(self):
        fifteen, hourly = self.data()
        cutoff = fifteen[5].close_time_ms + 1
        with_future = fifteen + [candle(99, high=999, low=900, open_=950, close=960)]
        a = self.engine.analyze(candles_15m=fifteen, candles_1h=hourly, analysis_time_ms=cutoff).to_dict()
        b = self.engine.analyze(candles_15m=with_future, candles_1h=hourly, analysis_time_ms=cutoff).to_dict()
        self.assertEqual(a["timeframes"], b["timeframes"])

    def test_shifted_15m_epoch_alignment_is_rejected(self):
        fifteen, hourly = self.data()
        shifted = [
            type(c)(
                open_time_ms=c.open_time_ms + 300_000,
                close_time_ms=c.close_time_ms + 300_000,
                open=c.open, high=c.high, low=c.low, close=c.close,
                quote_volume=c.quote_volume, taker_buy_quote_volume=c.taker_buy_quote_volume,
            )
            for c in fifteen
        ]
        with self.assertRaises(ValueError):
            self.engine.analyze(
                candles_15m=shifted,
                candles_1h=hourly,
                analysis_time_ms=shifted[-1].close_time_ms + 1,
            )

    def test_shifted_1h_epoch_alignment_is_rejected(self):
        fifteen, hourly = self.data()
        shifted = [
            type(c)(
                open_time_ms=c.open_time_ms + 300_000,
                close_time_ms=c.close_time_ms + 300_000,
                open=c.open, high=c.high, low=c.low, close=c.close,
                quote_volume=c.quote_volume, taker_buy_quote_volume=c.taker_buy_quote_volume,
            )
            for c in hourly
        ]
        with self.assertRaises(ValueError):
            self.engine.analyze(
                candles_15m=fifteen,
                candles_1h=shifted,
                analysis_time_ms=max(fifteen[-1].close_time_ms, shifted[-1].close_time_ms) + 1,
            )


if __name__ == "__main__":
    unittest.main()
