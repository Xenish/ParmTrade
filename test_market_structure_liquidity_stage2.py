import copy
import json
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

from market_structure import MarketStructureConfig, MarketStructureEngine, TimeframeConfig
from market_structure.liquidity import replay_liquidity_pools
from market_structure.models import (
    Candle,
    LiquidityEventType,
    LiquidityPoolStatus,
    LiquiditySide,
    Pivot,
    PivotKind,
)
from market_structure_projection import build_market_structure_projection, resolve_entity
from test_market_structure_liquidity_stage1 import causal_series


INTERVAL_15M = 15 * 60_000
INTERVAL_1H = 60 * 60_000


def candle(index, *, open_price, high, low, close, interval=INTERVAL_15M):
    return Candle(
        open_time_ms=index * interval,
        close_time_ms=(index + 1) * interval - 1,
        open=open_price,
        high=high,
        low=low,
        close=close,
        quote_volume=100.0,
    )


def source_pivot(*, side, price=100.0, timeframe="15m", interval=INTERVAL_15M):
    kind = PivotKind.HIGH if side is LiquiditySide.BUY_SIDE else PivotKind.LOW
    return Pivot(
        pivot_id=f"{timeframe}:{kind.value}:source",
        timeframe=timeframe,
        kind=kind,
        price=price,
        pivot_index=1,
        pivot_time_ms=interval,
        confirmed_at_ms=3 * interval,
        confirmation_index=2,
        atr_at_confirmation=2.0,
        confirmation_bar_open_time_ms=2 * interval,
        confirmation_bar_close_time_ms=3 * interval,
    )


def base_bars(*, interval=INTERVAL_15M):
    return [
        candle(0, open_price=99.0, high=100.0, low=98.0, close=99.0, interval=interval),
        candle(1, open_price=99.0, high=101.0, low=98.5, close=100.0, interval=interval),
        candle(2, open_price=100.0, high=100.5, low=99.0, close=100.0, interval=interval),
    ]


class LiquidityStage2StateMachineTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(
            required_history_bars=3,
            atr_period=1,
            pivot_left=1,
            pivot_right=1,
            fvg_rvol_lookback=1,
        )

    def replay(self, *, side, extra_bars, timeframe="15m", interval=INTERVAL_15M):
        bars = base_bars(interval=interval) + extra_bars
        pools = replay_liquidity_pools(
            bars,
            [source_pivot(side=side, timeframe=timeframe, interval=interval)],
            timeframe=timeframe,
            config=self.cfg,
        )
        self.assertEqual(len(pools), 1)
        return pools[0]

    def test_ls01_wick_above_buy_side_pool_creates_sweep(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            extra_bars=[candle(3, open_price=99.5, high=102.0, low=99.0, close=99.5)],
        )
        self.assertEqual(pool.sweep_count, 1)
        sweep = next(event for event in pool.events if event.event_type is LiquidityEventType.SWEEP)
        self.assertEqual(sweep.semantic_type, "BUY_SIDE_SWEEP")
        self.assertEqual(sweep.close_relation, "BELOW_POOL")

    def test_ls02_wick_below_sell_side_pool_creates_sweep(self):
        pool = self.replay(
            side=LiquiditySide.SELL_SIDE,
            extra_bars=[candle(3, open_price=100.5, high=101.0, low=98.0, close=100.5)],
        )
        self.assertEqual(pool.sweep_count, 1)
        sweep = next(event for event in pool.events if event.event_type is LiquidityEventType.SWEEP)
        self.assertEqual(sweep.semantic_type, "SELL_SIDE_SWEEP")
        self.assertEqual(sweep.close_relation, "ABOVE_POOL")

    def test_ls03_buy_sweep_close_below_reclaims(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            extra_bars=[candle(3, open_price=99.5, high=102.0, low=99.0, close=99.5)],
        )
        self.assertIs(pool.status, LiquidityPoolStatus.RECLAIMED)
        self.assertEqual(pool.reclaim_count, 1)
        self.assertEqual(pool.events[-1].semantic_type, "BUY_SIDE_SWEEP_RECLAIM")

    def test_ls04_sell_sweep_close_above_reclaims(self):
        pool = self.replay(
            side=LiquiditySide.SELL_SIDE,
            extra_bars=[candle(3, open_price=100.5, high=101.0, low=98.0, close=100.5)],
        )
        self.assertIs(pool.status, LiquidityPoolStatus.RECLAIMED)
        self.assertEqual(pool.reclaim_count, 1)
        self.assertEqual(pool.events[-1].semantic_type, "SELL_SIDE_SWEEP_RECLAIM")

    def test_ls05_close_above_buy_pool_is_taken_not_sweep(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            extra_bars=[candle(3, open_price=99.5, high=102.0, low=99.0, close=101.0)],
        )
        self.assertIs(pool.status, LiquidityPoolStatus.TAKEN)
        self.assertEqual((pool.taken_count, pool.sweep_count, pool.reclaim_count), (1, 0, 0))
        self.assertEqual(pool.events[-1].semantic_type, "BUY_SIDE_LIQUIDITY_TAKEN")

    def test_ls06_close_below_sell_pool_is_taken_not_sweep(self):
        pool = self.replay(
            side=LiquiditySide.SELL_SIDE,
            extra_bars=[candle(3, open_price=100.5, high=101.0, low=98.0, close=99.0)],
        )
        self.assertIs(pool.status, LiquidityPoolStatus.TAKEN)
        self.assertEqual((pool.taken_count, pool.sweep_count, pool.reclaim_count), (1, 0, 0))
        self.assertEqual(pool.events[-1].semantic_type, "SELL_SIDE_LIQUIDITY_TAKEN")

    def test_ls07_intrahour_cross_is_unconfirmed_context_not_taken(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            timeframe="1h",
            interval=INTERVAL_1H,
            extra_bars=[
                candle(
                    3,
                    open_price=99.0,
                    high=99.5,
                    low=98.0,
                    close=99.0,
                    interval=INTERVAL_1H,
                )
            ],
        )
        serialized = pool.to_dict(reference_price=101.0, reference_atr=2.0)
        self.assertIsNot(pool.status, LiquidityPoolStatus.TAKEN)
        self.assertEqual(serialized["currentContext"], "ABOVE_POOL_UNCONFIRMED")

    def test_ls08_confirmed_hour_close_beyond_pool_is_taken(self):
        extras = [
            candle(3, open_price=99.0, high=99.5, low=98.0, close=99.0, interval=INTERVAL_1H),
            candle(4, open_price=99.0, high=102.0, low=99.0, close=101.0, interval=INTERVAL_1H),
        ]
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            timeframe="1h",
            interval=INTERVAL_1H,
            extra_bars=extras,
        )
        self.assertIs(pool.status, LiquidityPoolStatus.TAKEN)
        self.assertEqual(pool.taken_at_ms, extras[-1].close_boundary_ms)

    def test_ls09_repeated_sweep_lifecycle(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            extra_bars=[
                candle(3, open_price=99.5, high=102.0, low=99.0, close=99.5),
                candle(4, open_price=99.0, high=99.5, low=98.0, close=99.0),
                candle(5, open_price=99.0, high=101.0, low=98.5, close=99.5),
            ],
        )
        self.assertIs(pool.status, LiquidityPoolStatus.RECLAIMED)
        self.assertEqual((pool.sweep_count, pool.reclaim_count), (2, 2))

    def test_ls10_reclaim_history_is_retained_and_raw_event_is_immutable(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            extra_bars=[
                candle(3, open_price=99.5, high=102.0, low=99.0, close=99.5),
                candle(4, open_price=99.0, high=99.5, low=98.0, close=99.0),
                candle(5, open_price=99.0, high=101.0, low=98.5, close=99.5),
            ],
        )
        reclaims = [event for event in pool.events if event.event_type is LiquidityEventType.RECLAIM]
        self.assertEqual(len(reclaims), 2)
        self.assertLess(reclaims[0].available_at_ms, reclaims[1].available_at_ms)
        with self.assertRaises(FrozenInstanceError):
            reclaims[0].price = 0.0

    def test_ls11_sweep_wick_atr_and_raw_strength_metrics(self):
        pool = self.replay(
            side=LiquiditySide.BUY_SIDE,
            extra_bars=[candle(3, open_price=99.5, high=102.0, low=99.0, close=99.5)],
        )
        sweep = next(event for event in pool.events if event.event_type is LiquidityEventType.SWEEP)
        self.assertAlmostEqual(sweep.wick_extension, 2.0)
        self.assertAlmostEqual(sweep.wick_extension_atr, 2.0 / 3.0)
        self.assertAlmostEqual(sweep.candle_range_atr, 1.0)
        self.assertAlmostEqual(sweep.body_fraction, 0.0)
        self.assertIsNotNone(sweep.close_distance_from_pool_atr)


class LiquidityStage2EngineContractTest(unittest.TestCase):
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

    def snapshot(self, bars=None, cutoff=None):
        return self.engine.analyze(
            candles_15m=self.bars if bars is None else bars,
            candles_1h=[],
            analysis_time_ms=self.cutoff if cutoff is None else cutoff,
            reference_price=100.0,
        ).to_dict()

    def test_ls12_future_candle_event_leakage_is_zero(self):
        cutoff = self.bars[4].close_boundary_ms
        prefix = self.snapshot(bars=self.bars[:5], cutoff=cutoff)
        future = self.snapshot(bars=self.bars, cutoff=cutoff)
        self.assertEqual(
            prefix["timeframes"]["15m"]["liquidity"],
            future["timeframes"]["15m"]["liquidity"],
        )

    def test_ls13_same_snapshot_is_deterministic(self):
        self.assertEqual(self.snapshot(), self.snapshot())

    def test_ls14_and_ls15_no_sr_or_fvg_imbalance_regression(self):
        with_liquidity = self.snapshot()
        with patch("market_structure.engine.replay_liquidity_pools", return_value=[]):
            without_liquidity = self.snapshot()
        for timeframe in ("15m", "1h"):
            for key in ("supportResistance", "imbalance", "fvg"):
                self.assertEqual(
                    with_liquidity["timeframes"][timeframe][key],
                    without_liquidity["timeframes"][timeframe][key],
                )

    def test_stage2_output_diagnostics_and_projection_references(self):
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
        native = MarketStructureEngine().analyze(
            candles_15m=candles_15m,
            candles_1h=candles_1h,
            analysis_time_ms=1_786_320_000_000,
        ).to_dict()
        projected = build_market_structure_projection(
            native,
            history_bars_15m=192,
            history_bars_1h=168,
        )
        for timeframe in ("15m", "1h"):
            liquidity = native["timeframes"][timeframe]["liquidity"]
            expected = {
                "recentEvents",
                "nearestBuySideLiquidity",
                "nearestSellSideLiquidity",
                "latestBuySideSweep",
                "latestSellSideSweep",
                "latestBuySideSweepReclaim",
                "latestSellSideSweepReclaim",
            }
            self.assertTrue(expected.issubset(liquidity))
            diagnostics = native["diagnostics"]["timeframes"][timeframe]
            self.assertEqual(
                diagnostics["takenPoolCount"],
                sum(pool["status"] == "TAKEN" for pool in liquidity["pools"]),
            )
            compact = projected["timeframes"][timeframe]["liquidity"]
            self.assertTrue(all("events" not in pool for pool in compact["pools"]))
            for field in (
                "latestBuySideSweep",
                "latestSellSideSweep",
                "latestBuySideSweepReclaim",
                "latestSellSideSweepReclaim",
            ):
                if compact[field] is not None:
                    resolved = resolve_entity(
                        compact,
                        compact[field],
                        all_key="recentEvents",
                        id_key="eventId",
                    )
                    self.assertEqual(resolved["eventId"], compact[field])


if __name__ == "__main__":
    unittest.main()
