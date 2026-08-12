import unittest

from market_structure.config import TimeframeConfig
from market_structure.fvg import detect_fvgs, nearest_bullish_below
from market_structure.models import FVGDirection, FVGStatus

from helpers import candle


class FvgTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(
            required_history_bars=8,
            atr_period=2,
            pivot_left=2,
            pivot_right=2,
            fvg_min_width_atr=0.10,
            fvg_rvol_lookback=2,
        )

    def bullish_base(self):
        return [
            candle(0, high=97, low=94, open_=95, close=96),
            candle(1, high=98, low=95, open_=96, close=97),
            candle(2, high=100, low=97, open_=98, close=99),  # A
            candle(3, high=103, low=99, open_=100, close=102, quote_volume=300),  # B
            candle(4, high=105, low=102, open_=103, close=104),  # C => [100, 102]
        ]

    def test_bullish_fvg_is_created_only_after_c_close(self):
        candles = self.bullish_base()
        before = candles[4].close_time_ms
        after = before + 1
        before_gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=before)
        self.assertFalse(any(g.created_from_c_open_time_ms == candles[4].open_time_ms for g in before_gaps))
        gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=after)
        target = next(g for g in gaps if g.direction is FVGDirection.BULLISH and g.created_from_c_open_time_ms == candles[4].open_time_ms)
        self.assertEqual((target.lower, target.upper), (100, 102))
        self.assertEqual(target.status, FVGStatus.OPEN)
        self.assertEqual(target.available_at_ms, after)

    def test_partial_then_full_mitigation(self):
        candles = self.bullish_base()
        candles.append(candle(5, high=105, low=101, open_=104, close=103))
        gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=candles[-1].close_time_ms + 1)
        target = next(g for g in gaps if g.created_from_c_open_time_ms == candles[4].open_time_ms)
        self.assertEqual(target.status, FVGStatus.PARTIALLY_MITIGATED)
        self.assertAlmostEqual(target.mitigation_pct, 50)
        self.assertEqual(target.first_mitigation_time_ms, candles[5].close_time_ms + 1)

        candles.append(candle(6, high=104, low=99.5, open_=103, close=100.5))
        gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=candles[-1].close_time_ms + 1)
        target = next(g for g in gaps if g.created_from_c_open_time_ms == candles[4].open_time_ms)
        self.assertEqual(target.status, FVGStatus.FULLY_MITIGATED)
        self.assertEqual(target.mitigation_pct, 100)

    def test_close_through_lower_bound_invalidates_bullish_gap(self):
        candles = self.bullish_base()
        candles.append(candle(5, high=104, low=98, open_=103, close=99))
        gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=candles[-1].close_time_ms + 1)
        target = next(g for g in gaps if g.created_from_c_open_time_ms == candles[4].open_time_ms)
        self.assertEqual(target.status, FVGStatus.INVALIDATED)

    def test_bearish_fvg(self):
        candles = [
            candle(0, high=112, low=108, open_=110, close=109),
            candle(1, high=111, low=107, open_=109, close=108),
            candle(2, high=110, low=105, open_=108, close=106),  # A low=105
            candle(3, high=106, low=101, open_=105, close=102),
            candle(4, high=103, low=99, open_=102, close=100),  # C high=103 -> [103,105]
        ]
        gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=candles[-1].close_time_ms + 1)
        target = next(g for g in gaps if g.direction is FVGDirection.BEARISH and g.created_from_c_open_time_ms == candles[4].open_time_ms)
        self.assertEqual((target.lower, target.upper), (103, 105))

    def test_minimum_width_filter(self):
        cfg = TimeframeConfig(required_history_bars=8, atr_period=2, pivot_left=2, pivot_right=2, fvg_min_width_atr=2.0)
        candles = self.bullish_base()
        gaps = detect_fvgs(candles, timeframe="15m", config=cfg, analysis_time_ms=candles[-1].close_time_ms + 1)
        self.assertFalse(any(g.created_from_c_open_time_ms == candles[4].open_time_ms for g in gaps))

    def test_nearest_bullish_below_uses_only_active_gap(self):
        candles = self.bullish_base()
        gaps = detect_fvgs(candles, timeframe="15m", config=self.cfg, analysis_time_ms=candles[-1].close_time_ms + 1)
        self.assertIsNotNone(nearest_bullish_below(gaps, 104))

    def test_future_candle_cannot_mitigate_existing_gap(self):
        candles = self.bullish_base()
        future = candle(5, high=105, low=99, open_=104, close=101)
        all_candles = candles + [future]
        cutoff = candles[-1].close_time_ms + 1
        gaps = detect_fvgs(all_candles, timeframe="15m", config=self.cfg, analysis_time_ms=cutoff)
        target = next(g for g in gaps if g.created_from_c_open_time_ms == candles[4].open_time_ms)
        self.assertEqual(target.status, FVGStatus.OPEN)
        self.assertEqual(target.mitigation_pct, 0)


if __name__ == "__main__":
    unittest.main()
