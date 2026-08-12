import unittest

from market_structure.config import TimeframeConfig
from market_structure.models import PivotKind, ZoneState
from market_structure.support_resistance import (
    build_support_resistance_zones,
    nearest_resistance,
    nearest_support,
)

from helpers import candle, pivot


class SupportResistanceTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(
            required_history_bars=10,
            atr_period=2,
            pivot_left=2,
            pivot_right=2,
            zone_half_width_atr=0.10,
            merge_distance_atr=0.25,
            reaction_min_atr=0.50,
        )

    def test_nearby_same_role_pivots_merge(self):
        candles = [candle(i) for i in range(12)]
        pivots = [
            pivot(kind=PivotKind.HIGH, price=105.0, pivot_index=3, confirmation_index=5),
            pivot(kind=PivotKind.HIGH, price=105.3, pivot_index=6, confirmation_index=8),
        ]
        zones = build_support_resistance_zones(candles, pivots, timeframe="15m", config=self.cfg)
        self.assertEqual(len(zones), 1)
        self.assertEqual(len(zones[0].pivot_ids), 2)

    def test_distant_pivots_remain_separate(self):
        candles = [candle(i) for i in range(12)]
        pivots = [
            pivot(kind=PivotKind.HIGH, price=105.0, pivot_index=3, confirmation_index=5),
            pivot(kind=PivotKind.HIGH, price=107.0, pivot_index=6, confirmation_index=8),
        ]
        zones = build_support_resistance_zones(candles, pivots, timeframe="15m", config=self.cfg)
        self.assertEqual(len(zones), 2)

    def test_resistance_touch_and_rejection_counts(self):
        candles = [candle(i) for i in range(8)]
        candles[6] = candle(6, high=105.1, low=100.0, open_=101, close=101)
        p = pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.touch_count, 1)
        self.assertEqual(zone.wick_rejection_count, 1)
        self.assertEqual(zone.close_rejection_count, 1)
        self.assertEqual(zone.state, ZoneState.ACTIVE_RESISTANCE)

    def test_broken_resistance_can_flip_to_support(self):
        candles = [candle(i) for i in range(8)]
        candles[6] = candle(6, high=107, low=104.9, open_=105.5, close=106)
        candles[7] = candle(7, high=107, low=105.0, open_=106, close=106.5)
        p = pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.state, ZoneState.FLIPPED_TO_SUPPORT)
        self.assertEqual(zone.break_count, 1)
        self.assertEqual(zone.role_flip_count, 1)
        self.assertEqual(zone.active_role, "SUPPORT")

    def test_broken_support_can_flip_to_resistance(self):
        candles = [candle(i) for i in range(8)]
        candles[5] = candle(5, high=95.1, low=94.9, open_=95, close=95)
        candles[6] = candle(6, high=95.1, low=92, open_=94, close=93)
        candles[7] = candle(7, high=95.0, low=92.5, open_=93, close=93.5)
        p = pivot(kind=PivotKind.LOW, price=95, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.state, ZoneState.FLIPPED_TO_RESISTANCE)
        self.assertEqual(zone.break_count, 1)
        self.assertEqual(zone.role_flip_count, 1)
        self.assertEqual(zone.active_role, "RESISTANCE")

    def test_nearest_support_and_resistance_use_current_role(self):
        candles = [candle(i) for i in range(10)]
        pivots = [
            pivot(kind=PivotKind.LOW, price=95, pivot_index=2, confirmation_index=4),
            pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5),
        ]
        zones = build_support_resistance_zones(candles, pivots, timeframe="15m", config=self.cfg)
        self.assertAlmostEqual(nearest_support(zones, 100).center, 95)
        self.assertAlmostEqual(nearest_resistance(zones, 100).center, 105)

    def test_consecutive_overlap_candles_are_one_touch_episode(self):
        candles = [candle(i) for i in range(12)]
        for i in (6, 7, 8):
            candles[i] = candle(i, high=105.1, low=100.0, open_=101, close=101)
        candles[9] = candle(9, high=104.0, low=99.0, open_=101, close=100)
        candles[10] = candle(10, high=103.0, low=97.0, open_=100, close=99)
        # V1.3 resolves first-impulse reaction strength on the first
        # non-extending candle; an in-flight reaction is not counted early.
        candles[11] = candle(11, high=102.0, low=98.0, open_=99, close=100)
        p = pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.touch_count, 1)
        self.assertEqual(zone.wick_rejection_count, 1)
        self.assertEqual(zone.close_rejection_count, 1)
        self.assertEqual(zone.reaction_count, 1)
        self.assertEqual(zone.successful_reaction_count, 1)
        self.assertEqual(zone.pending_reaction_count, 0)

    def test_leave_and_return_creates_second_touch_episode(self):
        candles = [candle(i) for i in range(10)]
        candles[6] = candle(6, high=105.1, low=100.0, open_=101, close=101)
        candles[7] = candle(7, high=104.0, low=100.0, open_=101, close=101)
        candles[8] = candle(8, high=105.1, low=100.0, open_=101, close=101)
        p = pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.touch_count, 2)
        self.assertEqual(zone.wick_rejection_count, 2)
        self.assertEqual(zone.close_rejection_count, 2)

    def test_false_breakout_reclaims_resistance_and_restores_nearest_resistance(self):
        candles = [candle(i) for i in range(8)]
        candles[6] = candle(6, high=107, low=105.0, open_=105.5, close=106.5)
        candles[7] = candle(7, high=104.5, low=102.0, open_=104, close=103.0)
        p = pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.state, ZoneState.RECLAIMED_RESISTANCE)
        self.assertEqual(zone.reclaim_count, 1)
        self.assertEqual(zone.active_role, "RESISTANCE")
        self.assertIs(nearest_resistance([zone], 103), zone)

    def test_false_breakdown_reclaims_support(self):
        candles = [candle(i) for i in range(8)]
        candles[6] = candle(6, high=95.0, low=92.0, open_=94, close=93.0)
        candles[7] = candle(7, high=98.0, low=95.5, open_=96, close=97.0)
        p = pivot(kind=PivotKind.LOW, price=95, pivot_index=3, confirmation_index=5)
        zone = build_support_resistance_zones(candles, [p], timeframe="15m", config=self.cfg)[0]
        self.assertEqual(zone.state, ZoneState.RECLAIMED_SUPPORT)
        self.assertEqual(zone.reclaim_count, 1)
        self.assertEqual(zone.active_role, "SUPPORT")
        self.assertIs(nearest_support([zone], 97), zone)

    def test_flipped_resistance_merges_nearby_low_pivot_by_current_role(self):
        candles = [candle(i, high=107, low=105.5, open_=106, close=106) for i in range(11)]
        candles[6] = candle(6, high=107, low=105.0, open_=105.5, close=106.5)
        candles[7] = candle(7, high=107, low=105.0, open_=106, close=106.5)
        pivots = [
            pivot(kind=PivotKind.HIGH, price=105.0, pivot_index=3, confirmation_index=5),
            pivot(kind=PivotKind.LOW, price=105.1, pivot_index=7, confirmation_index=9),
        ]
        zones = build_support_resistance_zones(candles, pivots, timeframe="15m", config=self.cfg)
        self.assertEqual(len(zones), 1)
        zone = zones[0]
        self.assertEqual(zone.state, ZoneState.FLIPPED_TO_SUPPORT)
        self.assertEqual(len(zone.pivot_ids), 2)
        self.assertEqual([kind.value for kind in zone.pivot_kinds], ["HIGH", "LOW"])
        self.assertEqual(zone.to_dict()["sourcePivotKinds"], ["HIGH", "LOW"])

    def test_flipped_support_merges_nearby_high_pivot_by_current_role(self):
        candles = [candle(i, high=94.5, low=93.0, open_=94, close=94) for i in range(11)]
        candles[6] = candle(6, high=95.0, low=92.0, open_=94, close=93.0)
        candles[7] = candle(7, high=95.0, low=92.5, open_=93, close=93.5)
        pivots = [
            pivot(kind=PivotKind.LOW, price=95.0, pivot_index=3, confirmation_index=5),
            pivot(kind=PivotKind.HIGH, price=94.9, pivot_index=7, confirmation_index=9),
        ]
        zones = build_support_resistance_zones(candles, pivots, timeframe="15m", config=self.cfg)
        self.assertEqual(len(zones), 1)
        zone = zones[0]
        self.assertEqual(zone.state, ZoneState.FLIPPED_TO_RESISTANCE)
        self.assertEqual([kind.value for kind in zone.pivot_kinds], ["LOW", "HIGH"])


if __name__ == "__main__":
    unittest.main()
