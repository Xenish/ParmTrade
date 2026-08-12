from __future__ import annotations

import unittest
import json
from dataclasses import replace

from helpers import candle, pivot
from market_structure.config import TimeframeConfig
from market_structure.fvg import detect_fvgs
from market_structure.engine import MarketStructureEngine
from market_structure.config import MarketStructureConfig
from market_structure.models import FVGDirection, PivotKind
from market_structure.pivots import detect_pivots
from market_structure.support_resistance import build_support_resistance_zones
from market_structure_projection import build_market_structure_projection
from post_entry_research.market_structure_snapshot import (
    build_post_entry_market_structure_persistence,
)


class FormationValidationTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(
            required_history_bars=8,
            atr_period=2,
            pivot_left=2,
            pivot_right=2,
            reaction_min_atr=0.5,
            fvg_min_width_atr=0.1,
            fvg_rvol_lookback=2,
        )

    def test_pivot_carries_strictly_previous_20_bar_context(self):
        candles = [candle(i, high=102, low=98, quote_volume=100) for i in range(25)]
        candles[20] = candle(20, high=110, low=97, open_=100, close=105, quote_volume=500)
        candles[21] = candle(21, high=103, low=98)
        candles[22] = candle(22, high=102, low=98)
        pivots = detect_pivots(
            candles,
            timeframe="15m",
            config=self.cfg,
            analysis_time_ms=candles[-1].close_boundary_ms,
        )
        target = next(item for item in pivots if item.pivot_index == 20 and item.kind is PivotKind.HIGH)
        self.assertEqual(target.previous_20_high, 102)
        self.assertEqual(target.previous_20_low, 98)
        self.assertTrue(target.is_previous_20_extreme)
        self.assertGreater(target.distance_beyond_previous_extreme_atr, 0)
        self.assertEqual(target.range_percentile_20, 100)
        self.assertEqual(target.volume_percentile_20, 100)

    def test_sr_first_20_bar_validation_is_separate_from_lifetime(self):
        candles = [candle(i) for i in range(30)]
        candles[6] = candle(6, high=105.1, low=100, open_=101, close=101)
        candles[7] = candle(7, high=104, low=99, open_=101, close=100)
        candles[8] = candle(8, high=103, low=97, open_=100, close=99)
        candles[9] = candle(9, high=102, low=98, open_=99, close=100)
        source = replace(
            pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5),
            previous_20_high=104,
            previous_20_low=90,
            range_percentile_20=95,
            volume_percentile_20=80,
            is_previous_20_extreme=True,
            distance_beyond_previous_extreme_atr=0.5,
        )
        zone = build_support_resistance_zones(
            candles, [source], timeframe="15m", config=self.cfg
        )[0]
        payload = zone.to_dict()
        self.assertEqual(payload["touchEpisodeCount20"], 1)
        self.assertEqual(payload["reactionCount20"], 1)
        self.assertGreater(payload["maxReactionAtr20"], 0.5)
        self.assertIsNotNone(payload["validatedAtMs"])
        self.assertEqual(payload["validationClass"], "VALIDATED")
        self.assertTrue(payload["pivotIsPrevious20Extreme"])
        self.assertEqual(payload["zoneMergedExtremeRatio"], 1.0)

    def test_unvalidated_sr_becomes_mature_after_20_bars(self):
        candles = [candle(i) for i in range(28)]
        source = pivot(
            kind=PivotKind.HIGH, price=110, pivot_index=3, confirmation_index=5
        )
        zone = build_support_resistance_zones(
            candles, [source], timeframe="15m", config=self.cfg
        )[0]
        self.assertEqual(zone.validation_class, "MATURE")
        self.assertIsNone(zone.validated_at_ms)

    def _bullish_fvg_with_history(self):
        candles = [
            candle(i, high=99, low=95, open_=96, close=97, quote_volume=100)
            for i in range(20)
        ]
        candles.extend([
            candle(20, high=100, low=97, open_=98, close=99, quote_volume=100),
            candle(21, high=106, low=99, open_=100, close=104, quote_volume=500),
            candle(22, high=107, low=102, open_=103, close=105, quote_volume=100),
        ])
        return candles

    def test_fvg_formation_and_reaction_validation(self):
        candles = self._bullish_fvg_with_history()
        candles.append(candle(23, high=105, low=101, open_=104, close=103))
        for index, high in enumerate((106, 107, 108, 109, 110), start=24):
            candles.append(candle(index, high=high, low=103, open_=104, close=105))
        gaps = detect_fvgs(
            candles,
            timeframe="15m",
            config=self.cfg,
            analysis_time_ms=candles[-1].close_boundary_ms,
        )
        target = next(
            item for item in gaps
            if item.direction is FVGDirection.BULLISH
            and item.created_from_c_open_time_ms == candles[22].open_time_ms
        )
        payload = target.to_dict()
        self.assertEqual(payload["bCandlePrevious20High"], 100)
        self.assertTrue(payload["bCandleBreaksPrevious20High"])
        self.assertTrue(payload["bCandleClosesThroughPrevious20High"])
        self.assertEqual(payload["bCandleRangePercentile20"], 100)
        self.assertEqual(payload["bCandleVolumePercentile20"], 100)
        self.assertEqual(payload["barsToFirstTouch"], 1)
        self.assertAlmostEqual(payload["firstTouchMitigationPct"], 50)
        self.assertTrue(payload["reactionThresholdHit"])
        self.assertIsNotNone(payload["reactionAtr5Bars"])
        self.assertEqual(payload["validationClass"], "REACTION_VALIDATED")

    def test_invalidation_bar_is_not_counted_as_reaction(self):
        candles = self._bullish_fvg_with_history()
        candles.append(candle(23, high=115, low=98, open_=104, close=99))
        gaps = detect_fvgs(
            candles,
            timeframe="15m",
            config=self.cfg,
            analysis_time_ms=candles[-1].close_boundary_ms,
        )
        target = next(
            item for item in gaps
            if item.created_from_c_open_time_ms == candles[22].open_time_ms
        )
        self.assertEqual(target.bars_to_invalidation, 1)
        self.assertEqual(target.max_reaction_atr_before_invalidation, 0.0)
        self.assertFalse(target.reaction_threshold_hit)
        self.assertEqual(target.validation_class, "MATURE")
        self.assertIsNone(target.reaction_atr_5_bars)
        self.assertIsNone(target.reaction_atr_10_bars)
        self.assertIsNone(target.reaction_atr_20_bars)

    def test_candle_entirely_beyond_gap_invalidates_without_touch(self):
        candles = self._bullish_fvg_with_history()
        candles.append(candle(23, high=99, low=98, open_=98.5, close=99))
        gaps = detect_fvgs(
            candles, timeframe="15m", config=self.cfg,
            analysis_time_ms=candles[-1].close_boundary_ms,
        )
        target = next(
            item for item in gaps
            if item.created_from_c_open_time_ms == candles[22].open_time_ms
        )
        self.assertEqual(target.status.value, "INVALIDATED")
        self.assertIsNone(target.first_touch_at_ms)
        self.assertIsNone(target.first_touch_mitigation_pct)

    def test_full_mitigation_bar_cannot_intrabar_validate_reaction(self):
        candles = self._bullish_fvg_with_history()
        candles.append(candle(23, high=105, low=101, open_=104, close=103))
        candles.append(candle(24, high=115, low=99.5, open_=103, close=103))
        gaps = detect_fvgs(
            candles, timeframe="15m", config=self.cfg,
            analysis_time_ms=candles[-1].close_boundary_ms,
        )
        target = next(
            item for item in gaps
            if item.created_from_c_open_time_ms == candles[22].open_time_ms
        )
        self.assertEqual(target.status.value, "FULLY_MITIGATED")
        self.assertFalse(target.reaction_threshold_hit)
        self.assertEqual(target.max_reaction_atr_before_invalidation, 0.0)

    def test_sr_first20_keeps_evidence_types_from_same_episode(self):
        candles = [candle(i) for i in range(12)]
        candles[6] = candle(6, high=105.1, low=103.8, open_=104.9, close=104.0)
        candles[7] = candle(7, high=105.1, low=100, open_=101, close=101)
        zone = build_support_resistance_zones(
            candles,
            [pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)],
            timeframe="15m", config=self.cfg,
        )[0]
        self.assertEqual((zone.wick_rejection_count, zone.close_rejection_count), (1, 1))
        self.assertEqual((zone.wick_rejection_count_20, zone.close_rejection_count_20), (1, 1))

    def test_sr_reaction_observed_on_window_boundary_is_retained(self):
        candles = [candle(i) for i in range(30)]
        candles[24] = candle(24, high=105.1, low=100, open_=101, close=101)
        candles[25] = candle(25, high=104, low=99, open_=101, close=100)
        candles[26] = candle(26, high=103, low=97, open_=100, close=99)
        candles[27] = candle(27, high=102, low=98, open_=99, close=100)
        zone = build_support_resistance_zones(
            candles,
            [pivot(kind=PivotKind.HIGH, price=105, pivot_index=3, confirmation_index=5)],
            timeframe="15m", config=self.cfg,
        )[0]
        self.assertEqual(zone.reaction_count_20, 1)
        self.assertGreater(zone.max_reaction_atr_20, self.cfg.reaction_min_atr)
        self.assertEqual(zone.validation_class, "VALIDATED")
        self.assertEqual(zone.validated_at_ms, candles[25].close_boundary_ms)

    def test_terminal_fvg_survives_compact_validation_projection(self):
        candles_15m = self._bullish_fvg_with_history()
        candles_15m.append(candle(23, high=104, low=98, open_=103, close=99))
        candles_15m.extend(candle(i) for i in range(24, 30))
        candles_1h = [candle(i, interval_ms=3_600_000) for i in range(30)]
        config = MarketStructureConfig(
            timeframe_15m=self.cfg,
            timeframe_1h=replace(self.cfg, required_history_bars=8),
        )
        native = MarketStructureEngine(config).analyze(
            candles_15m=candles_15m,
            candles_1h=candles_1h,
            analysis_time_ms=candles_15m[-1].close_boundary_ms,
        ).to_dict()
        projected = build_market_structure_projection(
            native, history_bars_15m=30, history_bars_1h=30,
        )
        target = next(
            item for item in projected["timeframes"]["15m"]["fvg"]["all"]
            if item["createdFromCOpenTimeMs"] == candles_15m[22].open_time_ms
        )
        persisted = build_post_entry_market_structure_persistence({
            "marketStructure": projected,
            "marketStructureStatus": "AVAILABLE",
            "marketStructureQualityReasons": [],
            "marketStructureError": None,
        })
        self.assertIn(target["fvgId"], json.dumps(persisted, sort_keys=True))
        entity = next(
            item for item in persisted["validationEntities"]["15m"]["fvgs"]
            if item["fvgId"] == target["fvgId"]
        )
        self.assertEqual(entity["status"], "INVALIDATED")
        self.assertEqual(entity["barsToInvalidation"], 1)

    def test_future_bars_cannot_mature_or_validate_fvg(self):
        candles = self._bullish_fvg_with_history()
        cutoff = candles[-1].close_boundary_ms
        candles.extend(
            candle(index, high=115, low=98, open_=104, close=99)
            for index in range(23, 48)
        )
        gaps = detect_fvgs(
            candles,
            timeframe="15m",
            config=self.cfg,
            analysis_time_ms=cutoff,
        )
        target = next(
            item for item in gaps
            if item.created_from_c_open_time_ms == candles[22].open_time_ms
        )
        self.assertEqual(target.validation_class, "RAW")
        self.assertIsNone(target.first_touch_at_ms)
        self.assertFalse(target.reaction_threshold_hit)


if __name__ == "__main__":
    unittest.main()
