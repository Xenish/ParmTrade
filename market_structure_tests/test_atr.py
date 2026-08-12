import unittest

from market_structure.indicators import atr_at_index, atr_sma

from helpers import candle


class AtrTest(unittest.TestCase):
    def test_simple_average_true_range_matches_parmtrade_style(self):
        candles = [
            candle(i, high=101 + i, low=99 + i, open_=100 + i, close=100 + i)
            for i in range(5)
        ]
        self.assertAlmostEqual(atr_sma(candles, 3), 2.0)
        self.assertAlmostEqual(atr_at_index(candles, 4, 3), 2.0)

    def test_atr_requires_period_plus_one_candles(self):
        self.assertIsNone(atr_sma([candle(0), candle(1)], 2))


if __name__ == "__main__":
    unittest.main()
