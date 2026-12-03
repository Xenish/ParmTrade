import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import main
from historical_market_data import DAY_MS, INTERVALS_MS, DailyHistoricalCandleCache

START = 20_000 * DAY_MS


def make_candles(interval):
    step = INTERVALS_MS[interval]
    rows = []
    for opened in range(START - 200 * step, START + 3 * DAY_MS, step):
        price = 100 + (opened // step % 1000) / 100
        rows.append([
            opened, str(price), str(price + 1), str(price - 1), str(price + 0.1),
            "10", opened + step - 1, "1000", 100, "5", "500", "0",
        ])
    return rows


class HistoricalMarketDataTest(unittest.TestCase):
    def setUp(self):
        self.rows = {interval: make_candles(interval) for interval in INTERVALS_MS}
        self.fetches = []
        self.cache = DailyHistoricalCandleCache(START + 2 * DAY_MS - 900_000, self.fetch)

    def fetch(self, symbol, interval, start, end):
        self.fetches.append((symbol, interval, start, end))
        return copy.deepcopy([
            row for row in self.rows[interval] if start <= row[0] and row[6] < end
        ])

    def direct_raw(self, interval, limit, cutoff):
        return copy.deepcopy([row for row in self.rows[interval] if row[0] <= cutoff][-limit:])

    def direct_closed(self, interval, limit, cutoff):
        return [row for row in self.direct_raw(interval, limit, cutoff) if row[6] < cutoff]

    def test_two_days_match_every_15m_cutoff_with_four_range_fetches(self):
        for cutoff in range(START, self.cache.max_cutoff_time_ms + 1, 900_000):
            for interval, limit in (("15m", 30), ("1h", 70)):
                with self.subTest(interval=interval, cutoff=cutoff):
                    self.assertEqual(self.cache.get("BTCUSDT", interval, limit, cutoff), self.direct_closed(interval, limit, cutoff))
        self.assertEqual(len(self.fetches), 4)
        self.assertEqual(len(self.cache._series), 2)

    def test_raw_limit_includes_the_forming_bar_before_filtering(self):
        rows = self.cache.get("BTCUSDT", "15m", 30, START)
        self.assertEqual(len(rows), 29)
        self.assertEqual(rows[-1][0], START - 900_000)
        self.assertEqual(self.cache.get("BTCUSDT", "15m", 1, START), [])

    def test_future_prices_cannot_enter_an_earlier_window(self):
        cutoff = START + 12 * 3_600_000
        expected = self.direct_closed("15m", 30, cutoff)
        for row in self.rows["15m"]:
            if row[0] >= cutoff:
                row[1:6] = ["999999", "9999999", "0.001", "999999", "999999"]
        self.assertEqual(self.cache.get("BTCUSDT", "15m", 30, cutoff), expected)

    def test_gap_and_stale_latest_bar_fall_back_to_the_direct_query(self):
        self.rows["15m"] = [row for row in self.rows["15m"] if row[0] != START - 900_000]
        self.assertIsNone(self.cache.get("BTCUSDT", "15m", 30, START))
        self.rows["1h"] = [row for row in self.rows["1h"] if row[0] < START]
        self.assertIsNone(self.cache.get("BTCUSDT", "1h", 70, START))

    def test_short_listing_history_is_not_treated_as_a_complete_window(self):
        self.rows["1h"] = [row for row in self.rows["1h"] if row[0] >= START - 10 * 3_600_000]
        self.assertIsNone(self.cache.get("NEWUSDT", "1h", 70, START))

    def test_prefix_expands_once_for_a_larger_window(self):
        self.cache.get("BTCUSDT", "15m", 30, START)
        self.assertEqual(self.cache.get("BTCUSDT", "15m", 200, START), self.direct_closed("15m", 200, START))
        self.assertEqual(self.cache.get("BTCUSDT", "15m", 30, START), self.direct_closed("15m", 30, START))
        self.assertEqual(len(self.fetches), 2)

    def test_cache_and_returned_candles_are_mutation_isolated(self):
        expected = self.direct_closed("15m", 30, START)
        rows = self.cache.get("BTCUSDT", "15m", 30, START)
        rows[0][4] = "changed"
        target = expected[0][0]
        next(row for row in self.rows["15m"] if row[0] == target)[4] = "changed upstream"
        self.assertEqual(self.cache.get("BTCUSDT", "15m", 30, START), expected)

    def test_concurrent_queries_share_one_range_fetch(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(lambda _: self.cache.get("BTCUSDT", "15m", 30, START), range(16)))
        self.assertEqual(len(self.fetches), 1)
        self.assertTrue(all(value == rows[0] for value in rows))

    def test_range_failure_uses_direct_fallback_for_the_day(self):
        fetch = Mock(side_effect=RuntimeError("range failed"))
        cache = DailyHistoricalCandleCache(START + DAY_MS, fetch)
        self.assertIsNone(cache.get("BTCUSDT", "15m", 30, START))
        self.assertIsNone(cache.get("BTCUSDT", "15m", 30, START + 900_000))
        self.assertEqual(fetch.call_count, 1)

    def test_quota_emergency_and_interrupts_propagate(self):
        for error in (main.QuotaEmergencyError("stop"), KeyboardInterrupt()):
            cache = DailyHistoricalCandleCache(
                START, Mock(side_effect=error), passthrough_exceptions=(main.QuotaEmergencyError,),
            )
            with self.assertRaises(type(error)):
                cache.get("BTCUSDT", "15m", 30, START)

    def test_unsupported_queries_do_not_prefetch(self):
        for interval, limit, cutoff in (("5m", 30, START), ("1h", 1501, START), ("1h", True, START), ("1h", 70, START + 3 * DAY_MS)):
            self.assertIsNone(self.cache.get("BTCUSDT", interval, limit, cutoff))
        self.assertFalse(self.fetches)

    def test_malformed_or_duplicate_ranges_fall_back(self):
        for variant in ("duplicate", "wrong-close", "reverse"):
            with self.subTest(variant=variant):
                data = self.fetch("BTCUSDT", "15m", START - 30 * 900_000, START + 900_000)
                if variant == "duplicate":
                    data.insert(1, data[0])
                elif variant == "wrong-close":
                    data[0][6] += 2
                else:
                    data.reverse()
                cache = DailyHistoricalCandleCache(START, Mock(return_value=data))
                self.assertIsNone(cache.get("BTCUSDT", "15m", 30, START))

    def test_alternate_close_timestamp_convention_preserves_endpoint_filter(self):
        for row in self.rows["15m"]:
            row[6] += 1
        cutoff = START + 12 * 3_600_000
        self.assertEqual(self.cache.get("BTCUSDT", "15m", 30, cutoff), self.direct_closed("15m", 30, cutoff))
        self.assertEqual(len(self.cache.get("BTCUSDT", "15m", 30, cutoff)), 28)

    def test_normal_entry_point_reuses_cached_candles(self):
        with patch.object(main, "ACTIVE_HISTORICAL_CANDLE_CACHE", self.cache), patch.object(
            main, "get_json", side_effect=AssertionError("Unexpected direct query"),
        ):
            result = main.get_futures_klines("BTCUSDT", "15m", 30, START, historical=True)
        self.assertEqual(result, self.direct_closed("15m", 30, START))

    def test_normal_entry_point_falls_back_with_the_original_params(self):
        self.rows["15m"] = [row for row in self.rows["15m"] if row[0] != START - 900_000]
        with patch.object(main, "ACTIVE_HISTORICAL_CANDLE_CACHE", self.cache), patch.object(
            main, "get_json", return_value=self.direct_raw("15m", 30, START),
        ) as direct:
            result = main.get_futures_klines("BTCUSDT", "15m", 30, START, historical=True)
        self.assertEqual(result, self.direct_closed("15m", 30, START))
        self.assertEqual(direct.call_args.args[2], {"symbol": "BTCUSDT", "interval": "15m", "limit": 30, "endTime": START})

    def test_live_queries_bypass_the_historical_cache(self):
        with patch.object(main, "ACTIVE_HISTORICAL_CANDLE_CACHE", self.cache), patch.object(main, "get_json", return_value=[]) as direct:
            self.assertEqual(main.get_futures_klines("BTCUSDT", "15m", 30, START), [])
        self.assertFalse(self.fetches)
        self.assertNotIn("endTime", direct.call_args.args[2])

    def test_range_loader_uses_the_requested_page_size(self):
        rows = self.rows["15m"]
        expected = [row for row in rows if START <= row[0] < START + 4 * 900_000]
        def endpoint(base, path, params):
            return [row for row in expected if params["startTime"] <= row[0] <= params["endTime"]][:params["limit"]]
        with patch.object(main, "get_json", side_effect=endpoint) as request:
            result = main.get_market_structure_candle_range("BTCUSDT", "15m", START, START + 4 * 900_000, page_limit=2)
        self.assertEqual(result, expected)
        self.assertEqual(request.call_count, 2)
        self.assertTrue(all(call.args[2]["limit"] == 2 for call in request.call_args_list))

    def test_batch_restores_the_previous_cache_after_completion_or_abort(self):
        from test_stage20_integration import Stage20BatchIntegrationTest

        class BatchAborted(BaseException):
            pass

        fixture = Stage20BatchIntegrationTest()
        for abort in (False, True):
            with self.subTest(abort=abort), TemporaryDirectory() as directory:
                previous = object()
                seen = []

                def snapshot(context, **kwargs):
                    cache = main.ACTIVE_HISTORICAL_CANDLE_CACHE
                    self.assertIsInstance(cache, DailyHistoricalCandleCache)
                    self.assertEqual(cache.max_cutoff_time_ms, context.effective_time_ms)
                    seen.append(cache)
                    if abort:
                        raise BatchAborted()
                    return fixture._snapshot()

                with patch.object(main, "ACTIVE_HISTORICAL_CANDLE_CACHE", previous), patch.object(
                    main, "run_pre_entry_market_context_artifacts", return_value={},
                ), patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")), redirect_stdout(StringIO()):
                    if abort:
                        with self.assertRaises(BatchAborted):
                            fixture._run_adaptive(directory, points=1, snapshot_side_effect=snapshot)
                    else:
                        code, _ = fixture._run_adaptive(directory, points=1, snapshot_side_effect=snapshot)
                        self.assertEqual(code, 0)
                    self.assertIs(main.ACTIVE_HISTORICAL_CANDLE_CACHE, previous)
                self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
