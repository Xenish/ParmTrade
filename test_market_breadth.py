import json
import tempfile
import unittest
from pathlib import Path

from market_breadth import (
    FIFTEEN_MINUTES_MS, build_hypothesis_summary, build_market_context_summary,
    build_market_panel, build_market_timeline, candidate_cross_section_features,
    candidate_panel_acceleration_features, contract_windows_from_registry,
    eligible_contracts, enrich_candidates, momentum_features_from_observation_window,
    enrich_lifecycle_pre_entry_context, fetch_symbol_history, symbol_point_metrics,
    update_historical_universe_registry,
)


def candle(open_time, close, quote_volume):
    return [open_time, "0", "0", "0", str(close), "0",
            open_time + FIFTEEN_MINUTES_MS - 1, str(quote_volume), 0, "0", "0", "0"]


class MarketBreadthTests(unittest.TestCase):
    class FakeReader:
        def __init__(self, klines):
            self.klines = klines
            self.calls = []

        def get(self, path, params=None, *, base_url=None):
            params = dict(params or {})
            self.calls.append((path, params, base_url))
            if path != "/fapi/v1/klines":
                return []
            rows = [
                row for row in self.klines
                if params["startTime"] <= int(row[0]) <= params["endTime"]
            ]
            return rows[:params["limit"]]

    def test_contract_filter_matches_scanner_historical_policy(self):
        info = {"symbols": [
            {"symbol": "ACTIVEUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "marginAsset": "USDT", "onboardDate": 10, "deliveryDate": 0},
            {"symbol": "DELISTEDUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "marginAsset": "USDT", "onboardDate": 10, "deliveryDate": 50},
            {"symbol": "LATERUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "marginAsset": "USDT", "onboardDate": 110, "deliveryDate": 0},
        ]}
        self.assertEqual(set(eligible_contracts(info, 60, 100)), {"ACTIVEUSDT"})

    def test_point_metrics_use_closed_data_and_scanner_aligned_windows(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 100 + i) for i in range(31)]
        oi = [
            {"timestamp": point - (4 - i) * FIFTEEN_MINUTES_MS,
             "sumOpenInterest": str(100 + i)}
            for i in range(5)
        ]
        metric = symbol_point_metrics(klines, oi, [point])[point]
        self.assertAlmostEqual(metric["return15mPct"], (129 / 128 - 1) * 100)
        self.assertAlmostEqual(metric["return1hPct"], (129 / 125 - 1) * 100)
        self.assertAlmostEqual(metric["rvol15m"], 129 / (sum(range(109, 129)) / 20))
        self.assertAlmostEqual(metric["oiChange1hPct"], 4.0)

    def test_pre_signal_price_character_uses_exact_closed_candle_windows(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(31)]
        for row in klines:
            row[3] = str(float(row[4]) - 0.5)
        # Newest-to-oldest recent lows become 97, 95, 96; the preceding five
        # are all at or above 100. The most recent occurrence of 95 is T-15.
        for offset, low in enumerate((97, 95, 96, 100, 101, 102, 103, 104), 1):
            klines[30 - offset][3] = str(low)
        metric = symbol_point_metrics(klines, [], [point])[point]
        self.assertAlmostEqual(metric["priceChange15mPct"], (129 / 128 - 1) * 100)
        self.assertAlmostEqual(metric["priceChange30mPct"], (129 / 127 - 1) * 100)
        self.assertAlmostEqual(metric["priceChange45mPct"], (129 / 126 - 1) * 100)
        self.assertAlmostEqual(metric["maxAbs15mMove2hPct"], (122 / 121 - 1) * 100)
        self.assertEqual(metric["recentLowPrice45m"], 95)
        self.assertEqual(metric["priorLow75m"], 100)
        self.assertTrue(metric["recentNewLow45m"])
        self.assertAlmostEqual(metric["recoveryFromRecentLowPct"], (129 / 95 - 1) * 100)
        self.assertEqual(metric["minutesSinceRecentLow"], 15)
        self.assertTrue(metric["priorLowReclaimed"])
        self.assertEqual(metric["preSignalPriceCharacterQuality"], "COMPLETE")

    def test_taker_share_1h_matches_scanner_weighted_quote_volume_formula(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(31)]
        for row, quote, buy in zip(
            klines[-5:-1], (100, 200, 300, 400), (40, 80, 180, 300)
        ):
            row[7] = str(quote)
            row[10] = str(buy)
        metric = symbol_point_metrics(klines, [], [point])[point]
        self.assertAlmostEqual(metric["takerBuyShare1hPct"], 600 / 1000 * 100)
        self.assertAlmostEqual(metric["takerBuyShare15mPct"], 300 / 400 * 100)

    def test_timeline_acceleration_and_candidate_excess(self):
        points = [100 * FIFTEEN_MINUTES_MS, 101 * FIFTEEN_MINUTES_MS,
                  102 * FIFTEEN_MINUTES_MS]
        rising = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(103)]
        falling = [candle(i * FIFTEEN_MINUTES_MS, 300 - i, 200_000) for i in range(103)]
        timeline = build_market_timeline({"BTCUSDT": (rising, []), "ETHUSDT": (falling, [])}, points)
        self.assertEqual(timeline[2]["breadthAcceleration30mPctPoints"], 0.0)
        candidates = enrich_candidates([{
            "signalTimeMs": points[2], "candidatePriceChange1hPct": 3.0,
            "mfe1Hit": True, "mfe4hPct": 2.0,
        }], timeline)
        self.assertAlmostEqual(
            candidates[0]["candidateExcessReturn1hPctPoints"],
            3.0 - timeline[2]["medianPriceChange1hPct"],
        )

    def test_panel_has_two_pre_candidate_universes_and_raw_inputs(self):
        point = 100 * FIFTEEN_MINUTES_MS
        liquid = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(101)]
        illiquid = [candle(i * FIFTEEN_MINUTES_MS, 200 - i, 10_000) for i in range(101)]
        liquid[-2][10] = "120000"
        panel = build_market_panel({"AUSDT": (liquid, []), "BUSDT": (illiquid, [])}, [point])
        by_symbol = {row["symbol"]: row for row in panel}
        self.assertTrue(by_symbol["AUSDT"]["activeUniverseEligible"])
        self.assertTrue(by_symbol["AUSDT"]["liquidUniverseEligible"])
        self.assertFalse(by_symbol["BUSDT"]["liquidUniverseEligible"])
        self.assertEqual(by_symbol["AUSDT"]["takerBuyQuote15m"], 120_000)
        self.assertEqual(by_symbol["AUSDT"]["takerSellQuote15m"], 80_000)
        context = build_market_context_summary(panel)[0]
        self.assertEqual(context["activeUniverse"]["symbolCount"], 2)
        self.assertEqual(context["liquidUniverse"]["symbolCount"], 1)

    def test_common_universe_breadth_delta_excludes_membership_change(self):
        points = [100 * FIFTEEN_MINUTES_MS, 102 * FIFTEEN_MINUTES_MS]
        rising = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(103)]
        falling = [candle(i * FIFTEEN_MINUTES_MS, 300 - i, 200_000) for i in range(103)]
        windows = {
            "AUSDT": (0, None),
            "BUSDT": (points[1], None),
        }
        panel = build_market_panel({"AUSDT": (rising, []), "BUSDT": (falling, [])}, points, windows)
        context = build_market_context_summary(panel)[1]
        self.assertEqual(context["breadthPositive1hDelta30m"], -50.0)
        self.assertEqual(context["breadthPositive1hDelta30mCommonUniverse"], 0.0)
        self.assertEqual(context["breadthCommonUniverseN"], 1)

    def test_cross_section_is_built_from_all_liquid_rows(self):
        point = 1_000
        panel = []
        for symbol, ret, rvol, oi in (("A", 3, 4, 5), ("B", 2, 3, 4), ("C", 1, 2, None)):
            panel.append({"effectiveTimeMs": point, "symbol": symbol,
                          "liquidUniverseEligible": True, "return1hPct": ret,
                          "rvol15m": rvol, "oiChange1hPct": oi})
        result = candidate_cross_section_features({"signalTimeMs": point, "symbol": "B"}, panel)
        self.assertEqual(result["crossSectionN"], 3)
        self.assertEqual(result["return1hRank"], 2)
        self.assertEqual(result["oiChange1hPctCrossSectionValidN"], 2)
        self.assertAlmostEqual(result["excessReturn1h"], 0.0)

    def test_momentum_uses_only_candles_closed_before_signal(self):
        signal = 10 * FIFTEEN_MINUTES_MS
        observations = [
            {"closeTime": signal - (4 - i) * FIFTEEN_MINUTES_MS - 1, "close": 100 + i}
            for i in range(5)
        ]
        observations.append({"closeTime": signal + FIFTEEN_MINUTES_MS - 1, "close": 999})
        result = momentum_features_from_observation_window(observations, signal)
        self.assertEqual(result["momentumDataQuality"], "COMPLETE")
        self.assertAlmostEqual(result["R0_15"], (104 / 103 - 1) * 100)
        self.assertAlmostEqual(
            result["acceleration30"],
            (104 / 102 - 1) * 100 - (102 / 100 - 1) * 100,
        )

    def test_momentum_rejects_missing_internal_candle(self):
        signal = 10 * FIFTEEN_MINUTES_MS
        observations = [
            {"closeTime": signal - offset * FIFTEEN_MINUTES_MS - 1,
             "close": 100 + offset}
            for offset in (5, 4, 3, 1, 0)
        ]
        result = momentum_features_from_observation_window(observations, signal)
        self.assertEqual(result["momentumDataQuality"], "UNAVAILABLE")
        self.assertIsNone(result["acceleration30"])

    def test_point_metrics_do_not_carry_stale_price_or_oi_to_cutoff(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [
            candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000)
            for i in range(29)
        ]
        oi = [
            {"timestamp": point - offset * FIFTEEN_MINUTES_MS,
             "sumOpenInterest": str(200 - offset)}
            for offset in range(1, 7)
        ]
        metric = symbol_point_metrics(klines, oi, [point])[point]
        self.assertEqual(metric["priceDataQuality"], "PARTIAL")
        self.assertEqual(metric["oiDataQuality"], "PARTIAL")
        self.assertIsNone(metric["close"])
        self.assertIsNone(metric["openInterest"])
        self.assertIsNone(metric["openInterestTimestampMs"])

    def test_fetch_paginates_and_cache_is_bound_to_requested_range(self):
        step = FIFTEEN_MINUTES_MS
        klines = [candle(i * step, 100 + i, 200_000) for i in range(701)]
        start = 101 * step
        end = 701 * step
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            first_reader = self.FakeReader(klines)
            _, rows, _, error = fetch_symbol_history(
                first_reader, cache, "TESTUSDT", start, end, fetch_oi=False
            )
            self.assertIsNone(error)
            self.assertEqual(len(rows), 701)
            self.assertEqual(len(first_reader.calls), 2)

            cached_reader = self.FakeReader([])
            _, cached_rows, _, cached_error = fetch_symbol_history(
                cached_reader, cache, "TESTUSDT", start, end, fetch_oi=False
            )
            self.assertIsNone(cached_error)
            self.assertEqual(len(cached_rows), 701)
            self.assertEqual(cached_reader.calls, [])

            changed_reader = self.FakeReader(klines + [candle(701 * step, 801, 200_000)])
            _, changed_rows, _, changed_error = fetch_symbol_history(
                changed_reader, cache, "TESTUSDT", start, end + step, fetch_oi=False
            )
            self.assertIsNone(changed_error)
            self.assertEqual(len(changed_rows), 702)
            self.assertGreater(len(changed_reader.calls), 0)
            with __import__("gzip").open(cache / "TESTUSDT.json.gz", "rt") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["metadata"]["requestedEndMs"], end + step)

    def test_registry_merge_retains_absent_delisted_contract(self):
        existing = [{"symbol": "OLDUSDT", "onboardDate": 10, "deliveryDate": 50,
                     "contractType": "PERPETUAL", "status": "SETTLING"}]
        current = {"symbols": [{"symbol": "NEWUSDT", "onboardDate": 60,
                                 "deliveryDate": 0, "contractType": "PERPETUAL",
                                 "quoteAsset": "USDT", "marginAsset": "USDT",
                                 "status": "TRADING"}]}
        registry = update_historical_universe_registry(current, existing)
        self.assertEqual({row["symbol"] for row in registry}, {"OLDUSDT", "NEWUSDT"})
        self.assertEqual(set(contract_windows_from_registry(registry, 20, 40)), {"OLDUSDT"})

    def test_registry_preserves_relisted_contracts_and_status_observations(self):
        existing = [{
            "symbol": "RELISTUSDT", "onboardDate": 10, "deliveryDate": 20,
            "contractType": "PERPETUAL", "status": "SETTLING",
        }]
        current = {"symbols": [{
            "symbol": "RELISTUSDT", "onboardDate": 30, "deliveryDate": 0,
            "contractType": "PERPETUAL", "quoteAsset": "USDT",
            "marginAsset": "USDT", "status": "TRADING",
        }]}
        registry = update_historical_universe_registry(
            current, existing, observed_at_ms=100
        )
        self.assertEqual(len(registry), 2)
        self.assertEqual(
            contract_windows_from_registry(registry, 0, 100)["RELISTUSDT"],
            [(10, 20), (30, None)],
        )
        self.assertEqual(registry[1]["statusIntervals"][0]["fromMs"], 100)

    def test_cross_section_overall_valid_count_is_field_intersection(self):
        point = 1_000
        panel = [
            {"effectiveTimeMs": point, "symbol": "A", "liquidUniverseEligible": True,
             "return1hPct": 1, "rvol15m": None, "oiChange1hPct": 1},
            {"effectiveTimeMs": point, "symbol": "B", "liquidUniverseEligible": True,
             "return1hPct": 1, "rvol15m": 1, "oiChange1hPct": None},
            {"effectiveTimeMs": point, "symbol": "C", "liquidUniverseEligible": True,
             "return1hPct": None, "rvol15m": 1, "oiChange1hPct": 1},
        ]
        result = candidate_cross_section_features(
            {"signalTimeMs": point, "symbol": "A"}, panel
        )
        self.assertEqual(result["crossSectionValidN"], 0)
        self.assertEqual(result["crossSectionCoveragePct"], 0.0)

    def test_candidate_temporal_context_adds_oi_and_spot_validation_fields(self):
        point = 10 * FIFTEEN_MINUTES_MS
        panel = [
            {
                "effectiveTimeMs": point - FIFTEEN_MINUTES_MS,
                "symbol": "AUSDT", "oiChange15mPct": 1.25,
                "openInterest": 101.25,
                "oiChange1hPct": 2.0, "rvol15m": 3.0,
                "takerBuyShare15mPct": 49.0, "takerBuyShare1hPct": 49.0,
                "spotFuturesRvolSpread": -0.5,
            },
            {
                "effectiveTimeMs": point - 2 * FIFTEEN_MINUTES_MS,
                "symbol": "AUSDT", "oiChange15mPct": 0.25,
                "openInterest": 100.0,
                "oiChange1hPct": 1.0, "rvol15m": 2.5,
                "takerBuyShare15mPct": 55.0, "takerBuyShare1hPct": 55.0,
                "return1hPct": 8.0,
            },
            {
                "effectiveTimeMs": point, "symbol": "AUSDT",
                "oiChange15mPct": -0.75, "spotDataAvailable": True,
                "openInterest": 100.490625,
                "oiChange1hPct": 3.0, "rvol15m": 4.0,
                "takerBuyShare15mPct": 40.0, "takerBuyShare1hPct": 50.0,
                "return1hPct": 6.0,
                "spotRvol15m": 2.0, "spotReturn15mPct": 1.0,
                "spotReturn30mPct": 2.0, "spotReturn1hPct": 3.0,
                "recentLowPrice45m": 90.0, "spotFuturesRvolSpread": 0.25,
            },
        ]
        result = candidate_panel_acceleration_features(
            {"signalTimeMs": point, "symbol": "AUSDT", "signalPrice": 100.0,
             "atr14_1h": 5.0}, panel
        )
        self.assertAlmostEqual(result["absOiReturn15m"], 0.75)
        self.assertEqual(result["oiDirection"], "CONTRACTION")
        self.assertTrue(result["spotDataAvailable"])
        self.assertEqual(result["spotFuturesRvolSpread"], 0.25)
        self.assertEqual(result["spotFuturesRvolSpreadDelta15"], 0.75)
        self.assertEqual(result["spotConfirmation"], "SPOT_CONFIRMING")
        self.assertEqual(result["momentum1h30mAgo"], 8.0)
        self.assertEqual(result["momentumDelta30m"], -2.0)
        self.assertEqual(result["oiDelta15m"], 1.0)
        self.assertEqual(result["oiDelta30m"], 2.0)
        self.assertEqual(result["rvolDelta15m"], 1.0)
        self.assertEqual(result["rvolDelta30m"], 1.5)
        self.assertEqual(result["takerBuyShareDelta15m"], 1.0)
        self.assertEqual(result["takerBuyShareDelta30m"], -5.0)
        self.assertEqual(result["spotToFuturesRvolRatio"], 0.5)
        self.assertEqual(result["spotPriceChange1hPct"], 3.0)
        self.assertEqual(result["recoveryFromRecentLowAtr"], 2.0)
        self.assertEqual(result["stopDistancePct"], 3.0)
        self.assertAlmostEqual(result["stopDistanceAtr"], 0.6)
        self.assertEqual(result["stopReferenceType"], "FIXED_SIGNAL_PRICE_PCT_SL3")

        enriched = enrich_candidates(
            [{"signalTimeMs": point, "symbol": "AUSDT", "signalPrice": 100.0}],
            [{
                "effectiveTimeMs": point, "medianRvol15m": 2.5,
                "marketRvolUniverseCount": 10, "marketRvolValidCount": 8,
            }],
            panel,
        )[0]
        context = enriched["preEntryContext"]
        self.assertEqual(context["oiNow"], 100.490625)
        self.assertAlmostEqual(context["oiReturn15m"], -0.75)
        self.assertEqual(context["spotRvol15mNow"], 2.0)
        self.assertEqual(context["futuresRvol15mNow"], 4.0)
        self.assertEqual(context["spotContextState"], "SPOT_CONFIRMING")
        self.assertEqual(context["marketMedianRvol15m"], 2.5)
        self.assertEqual(context["marketUniverseCount"], 10)
        self.assertEqual(context["marketRvolValidCount"], 8)
        self.assertEqual(context["marketRvolCoveragePct"], 80.0)

        panel[2]["oiChange15mPct"] = 0.5
        panel[2]["openInterest"] = 102.0
        panel[2]["spotFuturesRvolSpread"] = -0.5
        result = candidate_panel_acceleration_features(
            {"signalTimeMs": point, "symbol": "AUSDT"}, panel
        )
        self.assertEqual(result["oiDirection"], "EXPANSION")
        self.assertEqual(result["spotFuturesRvolSpreadDelta15"], 0.0)
        self.assertEqual(result["spotConfirmation"], "SPOT_NOT_CONFIRMING")

    def test_pre_entry_oi_return_requires_exact_lag_level(self):
        point = 10 * FIFTEEN_MINUTES_MS
        panel = [{
            "effectiveTimeMs": point,
            "symbol": "AUSDT",
            "openInterest": 100.0,
            "oiChange15mPct": 2.0,
        }]
        enriched = enrich_candidates(
            [{"signalTimeMs": point, "symbol": "AUSDT"}],
            [{"effectiveTimeMs": point}],
            panel,
        )[0]
        context = enriched["preEntryContext"]
        self.assertEqual(context["oiNow"], 100.0)
        self.assertIsNone(context["oi15mAgo"])
        self.assertIsNone(context["oiReturn15m"])
        self.assertIsNone(context["absOiReturn15m"])
        self.assertIsNone(context["oiDirection"])
        self.assertIsNone(context["oiAcceleration15"])

    def test_pre_entry_context_binds_to_lifecycle_snapshot(self):
        lifecycle = {"signals": [{
            "signalId": "S1", "initialSnapshot": {"relativeVolume15m": 2.0},
        }]}
        candidates = [{
            "variantLifecycleId": "S1",
            "preEntryContext": {
                "preEntryContextVersion": "1.0",
                "absOiReturn15m": 1.2,
                "spotContextState": "SPOT_UNKNOWN",
            },
        }]
        enriched, count = enrich_lifecycle_pre_entry_context(lifecycle, candidates)
        snapshot = enriched["signals"][0]["initialSnapshot"]
        self.assertEqual(count, 1)
        self.assertEqual(snapshot["absOiReturn15m"], 1.2)
        self.assertEqual(snapshot["preEntryContext"]["spotContextState"], "SPOT_UNKNOWN")
        self.assertNotIn("preEntryContext", lifecycle["signals"][0]["initialSnapshot"])

    def test_missing_spot_is_unknown_and_does_not_drop_candidate(self):
        point = 10 * FIFTEEN_MINUTES_MS
        panel = [
            {
                "effectiveTimeMs": point - FIFTEEN_MINUTES_MS,
                "symbol": "AUSDT", "openInterest": 100.0,
            },
            {
                "effectiveTimeMs": point, "symbol": "AUSDT",
                "openInterest": 100.0, "oiChange15mPct": 0.0,
                "spotDataAvailable": False, "spotFuturesRvolSpread": None,
            },
        ]
        candidates = enrich_candidates(
            [{"signalTimeMs": point, "symbol": "AUSDT"}], [], panel
        )
        self.assertEqual(len(candidates), 1)
        self.assertFalse(candidates[0]["spotDataAvailable"])
        self.assertEqual(candidates[0]["spotConfirmation"], "SPOT_UNKNOWN")
        self.assertEqual(candidates[0]["absOiReturn15m"], 0.0)
        self.assertEqual(candidates[0]["oiDirection"], "FLAT")

    def test_hypothesis_groups_use_strict_acceleration_sign(self):
        records = []
        for acceleration, hit in [(2, True), (1, True), (-1, False), (-2, True), (0, False)]:
            records.append({
                "breadthAcceleration30mPctPoints": acceleration,
                "breadthRegime": "EXPANDING" if acceleration > 0 else "CONTRACTING" if acceleration < 0 else "FLAT",
                "candidateExcessReturn1hPctPoints": 2 + acceleration,
                "mfe1Hit": hit, "mfe4hPct": 2.0 if hit else 0.5,
            })
        summary = build_hypothesis_summary(records)
        self.assertEqual(summary["byBreadthRegime"]["EXPANDING"]["mfe1HitRatePct"], 100.0)
        self.assertEqual(summary["byBreadthRegime"]["CONTRACTING"]["mfe1HitRatePct"], 50.0)
        self.assertEqual(
            summary["expandingVsContractingTwoProportionTest"]["hitRateDifferencePctPoints"],
            50.0,
        )


if __name__ == "__main__":
    unittest.main()
