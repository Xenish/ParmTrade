import unittest

from market_structure.config import TimeframeConfig
from market_structure.models import PivotKind
from market_structure.pivots import detect_pivots

from helpers import candle


class PivotTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(required_history_bars=7, atr_period=2, pivot_left=2, pivot_right=2)

    def test_pivot_high_is_not_visible_before_right_side_confirmation(self):
        highs = [10, 11, 12, 20, 12, 11, 10]
        candles = [candle(i, high=h, low=h - 4, open_=h - 2, close=h - 2) for i, h in enumerate(highs)]
        confirm_index = 5
        before = candles[confirm_index].close_time_ms
        after = before + 1
        self.assertEqual(detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=before), [])
        pivots = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=after)
        high_pivots = [p for p in pivots if p.kind is PivotKind.HIGH]
        self.assertEqual(len(high_pivots), 1)
        self.assertEqual(high_pivots[0].pivot_index, 3)
        self.assertEqual(high_pivots[0].confirmed_at_ms, after)

    def test_pivot_low_is_detected(self):
        lows = [10, 9, 8, 2, 8, 9, 10]
        candles = [candle(i, high=l + 4, low=l, open_=l + 2, close=l + 2) for i, l in enumerate(lows)]
        analysis = candles[5].close_time_ms + 1
        pivots = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=analysis)
        lows_found = [p for p in pivots if p.kind is PivotKind.LOW]
        self.assertEqual(len(lows_found), 1)
        self.assertEqual(lows_found[0].price, 2)

    def test_pivot_ids_are_deterministic(self):
        highs = [10, 11, 12, 20, 12, 11, 10]
        candles = [candle(i, high=h, low=h - 4, open_=h - 2, close=h - 2) for i, h in enumerate(highs)]
        analysis = candles[5].close_time_ms + 1
        a = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=analysis)
        b = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=analysis)
        self.assertEqual([p.pivot_id for p in a], [p.pivot_id for p in b])

    def test_equal_high_plateau_uses_rightmost_member(self):
        highs = [100, 101, 102, 110, 110, 103, 102, 101]
        candles = [candle(i, high=h, low=h - 4, open_=h - 2, close=h - 2) for i, h in enumerate(highs)]
        analysis = candles[6].close_time_ms + 1
        pivots = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=analysis)
        highs_found = [p for p in pivots if p.kind is PivotKind.HIGH]
        self.assertEqual(len(highs_found), 1)
        self.assertEqual(highs_found[0].price, 110)
        self.assertEqual(highs_found[0].pivot_index, 4)
        self.assertEqual(highs_found[0].confirmation_index, 6)

    def test_equal_low_plateau_uses_rightmost_member(self):
        lows = [100, 99, 98, 90, 90, 97, 98, 99]
        candles = [candle(i, high=l + 4, low=l, open_=l + 2, close=l + 2) for i, l in enumerate(lows)]
        analysis = candles[6].close_time_ms + 1
        pivots = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=analysis)
        lows_found = [p for p in pivots if p.kind is PivotKind.LOW]
        self.assertEqual(len(lows_found), 1)
        self.assertEqual(lows_found[0].price, 90)
        self.assertEqual(lows_found[0].pivot_index, 4)
        self.assertEqual(lows_found[0].confirmation_index, 6)

    def test_equal_high_plateau_is_not_visible_before_confirmation(self):
        highs = [100, 101, 102, 110, 110, 103, 102, 101]
        candles = [candle(i, high=h, low=h - 4, open_=h - 2, close=h - 2) for i, h in enumerate(highs)]
        before = candles[6].close_time_ms
        after = before + 1
        before_pivots = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=before)
        after_pivots = detect_pivots(candles, timeframe="15m", config=self.cfg, analysis_time_ms=after)
        self.assertFalse(any(p.kind is PivotKind.HIGH and p.price == 110 for p in before_pivots))
        self.assertTrue(any(p.kind is PivotKind.HIGH and p.price == 110 for p in after_pivots))


if __name__ == "__main__":
    unittest.main()
