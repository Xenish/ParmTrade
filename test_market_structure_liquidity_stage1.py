import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from market_structure import MarketStructureConfig, MarketStructureEngine, TimeframeConfig
from market_structure.liquidity import detect_liquidity_pools
from market_structure.models import Candle, LiquidityPoolStatus, LiquiditySide, Pivot, PivotKind
from market_structure.pivots import detect_pivots
from market_structure.support_resistance import build_support_resistance_zones


INTERVAL_15M = 15 * 60_000


def pivot(
    name,
    *,
    kind=PivotKind.HIGH,
    price=100.0,
    timeframe="15m",
    confirmed_at_ms=10_000,
    pivot_time_ms=None,
    atr=1.0,
):
    source_time = confirmed_at_ms - 2_000 if pivot_time_ms is None else pivot_time_ms
    return Pivot(
        pivot_id=f"{timeframe}:{name}",
        timeframe=timeframe,
        kind=kind,
        price=price,
        pivot_index=1,
        pivot_time_ms=source_time,
        confirmed_at_ms=confirmed_at_ms,
        confirmation_index=2,
        atr_at_confirmation=atr,
        confirmation_bar_open_time_ms=confirmed_at_ms - 1_000,
        confirmation_bar_close_time_ms=confirmed_at_ms,
    )


def candle(index, *, high, low, close=None, interval=INTERVAL_15M):
    midpoint = (high + low) / 2
    close_price = midpoint if close is None else close
    return Candle(
        open_time_ms=index * interval,
        close_time_ms=(index + 1) * interval - 1,
        open=midpoint,
        high=high,
        low=low,
        close=close_price,
        quote_volume=100.0,
    )


def causal_series():
    highs = [101.0, 102.0, 105.0, 103.0, 102.0, 106.0, 110.0, 105.0]
    lows = [99.0, 98.0, 100.0, 99.0, 97.0, 100.0, 102.0, 99.0]
    return [candle(index, high=high, low=low) for index, (high, low) in enumerate(zip(highs, lows))]


class LiquidityPoolDetectorStage1Test(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(
            required_history_bars=3,
            atr_period=2,
            pivot_left=1,
            pivot_right=1,
            fvg_rvol_lookback=2,
        )

    def pools(self, sources, timeframe="15m"):
        return detect_liquidity_pools(sources, timeframe=timeframe, config=self.cfg)

    def test_lp01_confirmed_swing_high_creates_buy_side_pool(self):
        source = pivot("high", kind=PivotKind.HIGH, price=101.25)
        pool = self.pools([source])[0]
        self.assertIs(pool.side, LiquiditySide.BUY_SIDE)
        self.assertIs(pool.status, LiquidityPoolStatus.ACTIVE)
        self.assertEqual(pool.source_pivot_ids, [source.pivot_id])
        self.assertEqual(pool.first_available_at_ms, source.confirmed_at_ms)
        self.assertEqual(pool.to_dict()["sweepCount"], 0)

    def test_lp02_confirmed_swing_low_creates_sell_side_pool(self):
        source = pivot("low", kind=PivotKind.LOW, price=98.75)
        pool = self.pools([source])[0]
        self.assertIs(pool.side, LiquiditySide.SELL_SIDE)
        self.assertEqual(pool.low, source.price)
        self.assertEqual(pool.high, source.price)

    def test_lp03_unconfirmed_pivot_does_not_create_pool(self):
        bars = causal_series()
        before_confirmation = bars[2].close_boundary_ms
        pivots = detect_pivots(
            bars,
            timeframe="15m",
            config=self.cfg,
            analysis_time_ms=before_confirmation,
        )
        pools = self.pools(pivots)
        self.assertFalse(any(105.0 in pool.source_prices for pool in pools))

        confirmed = detect_pivots(
            bars,
            timeframe="15m",
            config=self.cfg,
            analysis_time_ms=bars[3].close_boundary_ms,
        )
        self.assertTrue(any(105.0 in pool.source_prices for pool in self.pools(confirmed)))

    def test_lp04_future_candles_do_not_change_past_snapshot(self):
        bars = causal_series()
        cutoff = bars[4].close_boundary_ms
        config = MarketStructureConfig(timeframe_15m=self.cfg, timeframe_1h=self.cfg)
        engine = MarketStructureEngine(config)
        prefix = engine.analyze(
            candles_15m=bars[:5],
            candles_1h=[],
            analysis_time_ms=cutoff,
            reference_price=100.0,
        ).to_dict()
        with_future = engine.analyze(
            candles_15m=bars,
            candles_1h=[],
            analysis_time_ms=cutoff,
            reference_price=100.0,
        ).to_dict()
        self.assertEqual(
            prefix["timeframes"]["15m"]["liquidity"],
            with_future["timeframes"]["15m"]["liquidity"],
        )

    def test_lp05_clustered_highs_merge_and_first_availability_is_immutable(self):
        first = pivot("a", price=100.0, confirmed_at_ms=10_000)
        second = pivot("b", price=100.2, confirmed_at_ms=20_000)
        pools = self.pools([first, second])
        self.assertEqual(len(pools), 1)
        self.assertEqual(pools[0].source_pivot_ids, [first.pivot_id, second.pivot_id])
        self.assertEqual(pools[0].first_available_at_ms, first.confirmed_at_ms)
        self.assertEqual(pools[0].last_updated_at_ms, second.confirmed_at_ms)

    def test_lp06_distant_highs_do_not_merge(self):
        pools = self.pools([pivot("a", price=100.0), pivot("b", price=101.0, confirmed_at_ms=20_000)])
        self.assertEqual(len(pools), 2)

    def test_lp07_geometry_is_robust_and_deterministic(self):
        sources = [
            pivot("a", price=100.0, confirmed_at_ms=10_000, atr=4.0),
            pivot("b", price=100.2, confirmed_at_ms=20_000, atr=4.0),
            pivot("c", price=100.4, confirmed_at_ms=30_000, atr=4.0),
        ]
        first = self.pools(sources)[0]
        second = self.pools(list(reversed(sources)))[0]
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertAlmostEqual(first.center, 100.2)
        self.assertAlmostEqual(first.low, 100.0)
        self.assertAlmostEqual(first.high, 100.4)

    def test_lp08_same_input_produces_same_pool_ids(self):
        sources = [
            pivot("a", price=100.0, confirmed_at_ms=10_000),
            pivot("b", price=100.2, confirmed_at_ms=20_000),
            pivot("c", kind=PivotKind.LOW, price=98.0, confirmed_at_ms=30_000),
        ]
        first = [pool.liquidity_pool_id for pool in self.pools(sources)]
        second = [pool.liquidity_pool_id for pool in self.pools(copy.deepcopy(sources))]
        self.assertEqual(first, second)
        self.assertEqual(len(first), len(set(first)))

    def test_lp09_timeframes_are_isolated(self):
        p15 = pivot("15", timeframe="15m", price=100.0)
        p1h = pivot("1h", timeframe="1h", price=100.1)
        sources = [p15, p1h]
        pools_15m = self.pools(sources, timeframe="15m")
        pools_1h = self.pools(sources, timeframe="1h")
        self.assertEqual(pools_15m[0].source_pivot_ids, [p15.pivot_id])
        self.assertEqual(pools_1h[0].source_pivot_ids, [p1h.pivot_id])

    def test_liquidity_entity_is_not_an_sr_zone_alias(self):
        bars = [
            candle(0, high=101.0, low=99.0),
            candle(1, high=105.0, low=100.0),
            candle(2, high=103.0, low=101.0),
        ]
        source = pivot(
            "high",
            price=105.0,
            confirmed_at_ms=bars[2].close_boundary_ms,
            pivot_time_ms=bars[1].open_time_ms,
            atr=2.0,
        )
        pool = self.pools([source])[0]
        zone = build_support_resistance_zones(
            bars,
            [source],
            timeframe="15m",
            config=self.cfg,
        )[0]
        self.assertNotEqual(pool.liquidity_pool_id, zone.zone_id)
        self.assertEqual((pool.low, pool.high), (105.0, 105.0))
        self.assertLess(zone.low, pool.low)
        self.assertGreater(zone.high, pool.high)
        self.assertNotIn("directionalState", pool.to_dict())


class LiquidityStage1EngineContractTest(unittest.TestCase):
    def setUp(self):
        cfg = TimeframeConfig(
            required_history_bars=3,
            atr_period=2,
            pivot_left=1,
            pivot_right=1,
            fvg_rvol_lookback=2,
        )
        self.engine = MarketStructureEngine(
            MarketStructureConfig(timeframe_15m=cfg, timeframe_1h=cfg)
        )
        self.bars = causal_series()
        self.cutoff = self.bars[-1].close_boundary_ms

    def snapshot(self):
        return self.engine.analyze(
            candles_15m=self.bars,
            candles_1h=[],
            analysis_time_ms=self.cutoff,
            reference_price=100.0,
        ).to_dict()

    def test_stage1_output_and_diagnostics_contract(self):
        output = self.snapshot()
        liquidity = output["timeframes"]["15m"]["liquidity"]
        self.assertTrue(
            {"pools", "buySidePools", "sellSidePools"}.issubset(liquidity)
        )
        self.assertTrue(all(pool["side"] == "BUY_SIDE" for pool in liquidity["buySidePools"]))
        self.assertTrue(all(pool["side"] == "SELL_SIDE" for pool in liquidity["sellSidePools"]))
        diagnostics = output["diagnostics"]["timeframes"]["15m"]
        self.assertEqual(diagnostics["liquidityPoolCount"], len(liquidity["pools"]))
        self.assertEqual(diagnostics["buySideLiquidityPoolCount"], len(liquidity["buySidePools"]))
        self.assertEqual(diagnostics["sellSideLiquidityPoolCount"], len(liquidity["sellSidePools"]))

    def test_lp10_existing_market_structure_families_are_unchanged(self):
        with_liquidity = self.snapshot()
        with patch("market_structure.engine.replay_liquidity_pools", return_value=[]):
            without_liquidity = self.snapshot()

        for timeframe in ("15m", "1h"):
            for key in ("pivots", "supportResistance", "imbalance", "fvg"):
                self.assertEqual(
                    with_liquidity["timeframes"][timeframe][key],
                    without_liquidity["timeframes"][timeframe][key],
                )
            old_diagnostics = copy.deepcopy(with_liquidity["diagnostics"]["timeframes"][timeframe])
            new_diagnostics = copy.deepcopy(without_liquidity["diagnostics"]["timeframes"][timeframe])
            for name in (
                "liquidityPoolCount",
                "buySideLiquidityPoolCount",
                "sellSideLiquidityPoolCount",
                "activeBuySidePoolCount",
                "activeSellSidePoolCount",
                "buySideSweepCount",
                "sellSideSweepCount",
                "buySideReclaimCount",
                "sellSideReclaimCount",
                "takenPoolCount",
            ):
                old_diagnostics.pop(name)
                new_diagnostics.pop(name)
            self.assertEqual(old_diagnostics, new_diagnostics)

    def test_koma_manual_fixture_contains_obvious_clustered_pools(self):
        base = (
            Path(__file__).resolve().parent
            / "validation_data"
            / "KOMAUSDT_2026-07-27_2026-08-10"
        )
        candles_15m = json.loads(
            (base / "KOMAUSDT_binance_futures_15m_raw.json").read_text(encoding="utf-8")
        )[-192:]
        candles_1h = json.loads(
            (base / "KOMAUSDT_binance_futures_1h_raw.json").read_text(encoding="utf-8")
        )[-168:]
        output = MarketStructureEngine().analyze(
            candles_15m=candles_15m,
            candles_1h=candles_1h,
            analysis_time_ms=1_786_320_000_000,
        ).to_dict()
        for timeframe in ("15m", "1h"):
            pools = output["timeframes"][timeframe]["liquidity"]["pools"]
            clustered = [pool for pool in pools if pool["sourcePivotCount"] >= 2]
            self.assertTrue(clustered, timeframe)
            self.assertTrue(any(pool["side"] == "BUY_SIDE" for pool in clustered), timeframe)
            self.assertTrue(any(pool["side"] == "SELL_SIDE" for pool in clustered), timeframe)


if __name__ == "__main__":
    unittest.main()
