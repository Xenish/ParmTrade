import unittest

from market_structure.candles import candle_from_binance_kline, normalize_candles
from market_structure.models import Candle

from helpers import candle


class CandleNormalizationTest(unittest.TestCase):
    def test_binance_adapter_maps_expected_fields(self):
        raw = [0, "10", "12", "9", "11", "0", 899_999, "123", "0", "0", "61.5"]
        item = candle_from_binance_kline(raw)
        self.assertEqual(item.open_time_ms, 0)
        self.assertEqual(item.close_time_ms, 899_999)
        self.assertEqual(item.quote_volume, 123)
        self.assertEqual(item.taker_buy_quote_volume, 61.5)

    def test_unsorted_candles_are_sorted(self):
        result = normalize_candles([candle(2), candle(0), candle(1)])
        self.assertEqual([c.open_time_ms for c in result], [0, 900_000, 1_800_000])

    def test_exact_duplicate_is_collapsed(self):
        item = candle(0)
        self.assertEqual(len(normalize_candles([item, item])), 1)

    def test_conflicting_duplicate_is_rejected(self):
        a = candle(0)
        b = candle(0, high=103)
        with self.assertRaises(ValueError):
            normalize_candles([a, b])

    def test_cutoff_is_strict_close_time_less_than_analysis_time(self):
        a = candle(0)
        b = candle(1)
        result = normalize_candles([a, b], analysis_time_ms=b.close_time_ms)
        self.assertEqual(result, (a,))
        result2 = normalize_candles([a, b], analysis_time_ms=b.close_time_ms + 1)
        self.assertEqual(result2, (a, b))

    def test_invalid_ohlc_is_rejected(self):
        with self.assertRaises(ValueError):
            Candle(0, 10, open=100, high=99, low=98, close=100)

    def test_taker_buy_volume_cannot_exceed_total_quote_volume(self):
        with self.assertRaises(ValueError):
            Candle(0, 10, open=100, high=101, low=99, close=100, quote_volume=10, taker_buy_quote_volume=11)


if __name__ == "__main__":
    unittest.main()
