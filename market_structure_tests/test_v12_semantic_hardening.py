from __future__ import annotations

import unittest

from market_structure.config import TimeframeConfig
from market_structure.fvg import nearest_bullish_remaining_below
from market_structure.models import (
    Candle,
    DirectionalState,
    FVGDirection,
    FVGStatus,
    StructuralImportance,
    FairValueGap,
    Pivot,
    PivotKind,
    SupportResistanceZone,
    ZoneSemanticClass,
    ZoneState,
)
from market_structure.support_resistance import (
    _merge_pivot,
    _start_reaction,
    _update_pending_reaction,
    crossed_unconfirmed_resistances,
    nearest_directional_resistance,
)


def candle(i: int, *, o: float, h: float, l: float, c: float) -> Candle:
    return Candle(
        open_time_ms=i * 900_000,
        close_time_ms=(i + 1) * 900_000 - 1,
        open=o,
        high=h,
        low=l,
        close=c,
    )


class MarketStructureV12Tests(unittest.TestCase):
    def test_reaction_stops_on_first_non_extending_candle(self) -> None:
        cfg = TimeframeConfig(required_history_bars=10, reaction_min_atr=0.5)
        zone = SupportResistanceZone(
            zone_id="z",
            timeframe="15m",
            origin_kind=PivotKind.HIGH,
            state=ZoneState.ACTIVE_RESISTANCE,
            low=100.0,
            high=101.0,
            center=100.5,
            first_confirmed_at_ms=1,
            last_updated_at_ms=1,
            first_confirmation_index=1,
            last_updated_index=1,
            reference_atr=2.0,
        )
        _start_reaction(zone, "RESISTANCE", candle(2, o=99.5, h=99.8, l=98.0, c=98.5), 2.0)
        _update_pending_reaction(zone, candle(3, o=98.5, h=98.8, l=97.0, c=97.5), cfg)
        # This candle does not make a new low. V1.2 must finish the first impulse here.
        _update_pending_reaction(zone, candle(4, o=97.5, h=98.2, l=97.2, c=98.0), cfg)
        self.assertIsNone(zone._reaction_role)
        self.assertEqual(zone.reaction_count, 1)
        # V1.3.1 measures from the real reaction anchor (zone.high=101 here),
        # not from zone.low=100.  Extreme=97 therefore means 2 ATR.
        self.assertAlmostEqual(zone.max_reaction_atr, 2.0)

        # A much later drift must no longer inflate the same reaction.
        _update_pending_reaction(zone, candle(5, o=98.0, h=98.1, l=90.0, c=91.0), cfg)
        self.assertAlmostEqual(zone.max_reaction_atr, 2.0)

    def test_repeated_role_flip_is_contested_without_forced_key_promotion(self) -> None:
        chop = SupportResistanceZone(
            zone_id="chop",
            timeframe="1h",
            origin_kind=PivotKind.HIGH,
            state=ZoneState.FLIPPED_TO_RESISTANCE,
            low=100.0,
            high=101.0,
            center=100.5,
            first_confirmed_at_ms=1,
            last_updated_at_ms=1,
            first_confirmation_index=1,
            last_updated_index=1,
            reference_atr=2.0,
            role_flip_count=2,
        )
        clean = SupportResistanceZone(
            zone_id="clean",
            timeframe="1h",
            origin_kind=PivotKind.HIGH,
            state=ZoneState.ACTIVE_RESISTANCE,
            low=102.0,
            high=103.0,
            center=102.5,
            first_confirmed_at_ms=1,
            last_updated_at_ms=1,
            first_confirmation_index=1,
            last_updated_index=1,
            reference_atr=2.0,
            close_rejection_count=1,
        )
        self.assertNotEqual(chop.semantic_class, ZoneSemanticClass.CHOP)
        # V1.3.2: roleFlipCount is historical only; it cannot permanently lock
        # the current semantic state. The fixture bootstraps from its current
        # legacy role and therefore remains directional until an actual
        # state-machine transition says otherwise.
        self.assertEqual(chop.directional_state, DirectionalState.RESISTANCE)
        self.assertNotEqual(chop.structural_importance, StructuralImportance.KEY_LEVEL)
        self.assertTrue(chop.directionally_relevant)
        self.assertEqual(clean.semantic_class, ZoneSemanticClass.VALIDATED)
        self.assertIs(nearest_directional_resistance([chop, clean], 99.0), chop)

    def test_crossed_active_resistance_is_exposed_as_unconfirmed_cross(self) -> None:
        zone = SupportResistanceZone(
            zone_id="r",
            timeframe="1h",
            origin_kind=PivotKind.HIGH,
            state=ZoneState.ACTIVE_RESISTANCE,
            low=100.0,
            high=101.0,
            center=100.5,
            first_confirmed_at_ms=1,
            last_updated_at_ms=1,
            first_confirmation_index=1,
            last_updated_index=1,
            reference_atr=2.0,
        )
        self.assertEqual(crossed_unconfirmed_resistances([zone], 102.0), [zone])
        self.assertEqual(zone.current_price_context(102.0), "CROSSED_ABOVE_UNCONFIRMED")

    def test_partial_fvg_uses_only_remaining_unfilled_region(self) -> None:
        gap = FairValueGap(
            fvg_id="g",
            timeframe="15m",
            direction=FVGDirection.BULLISH,
            lower=100.0,
            upper=110.0,
            created_from_a_open_time_ms=1,
            created_from_b_open_time_ms=2,
            created_from_c_open_time_ms=3,
            available_at_ms=4,
            creation_index=3,
            width_pct=10.0,
            width_atr=2.0,
            atr_at_creation=5.0,
            middle_candle_body_atr=1.2,
            middle_candle_range_atr=1.5,
            middle_candle_rvol=2.0,
            middle_candle_direction_aligned=True,
            status=FVGStatus.PARTIALLY_MITIGATED,
            mitigation_pct=80.0,
        )
        self.assertEqual(gap.remaining_bounds, (100.0, 102.0))
        self.assertAlmostEqual(gap.remaining_pct, 20.0)
        self.assertIs(nearest_bullish_remaining_below([gap], 103.0), gap)
        payload = gap.to_dict(reference_price=103.0, reference_atr=5.0)
        self.assertAlmostEqual(payload["remainingDistanceAtr"], 0.2)
        # Legacy/full-gap distance would incorrectly be zero because 103 is inside 100..110.
        self.assertEqual(payload["distanceAtr"], 0.0)

    def test_zone_merge_geometry_is_robust_to_old_extreme(self) -> None:
        cfg = TimeframeConfig(required_history_bars=10, zone_half_width_atr=0.1)
        zone = SupportResistanceZone(
            zone_id="z",
            timeframe="1h",
            origin_kind=PivotKind.HIGH,
            state=ZoneState.ACTIVE_RESISTANCE,
            low=99.8,
            high=100.2,
            center=100.0,
            first_confirmed_at_ms=1,
            last_updated_at_ms=1,
            first_confirmation_index=1,
            last_updated_index=1,
            pivot_ids=["p0", "p1", "p2"],
            pivot_prices=[100.0, 100.1, 100.2],
            pivot_atrs=[2.0, 2.0, 2.0],
            pivot_kinds=[PivotKind.HIGH, PivotKind.HIGH, PivotKind.HIGH],
            reference_atr=2.0,
        )
        p = Pivot(
            pivot_id="p3",
            timeframe="1h",
            kind=PivotKind.HIGH,
            price=100.5,
            pivot_index=10,
            pivot_time_ms=10,
            confirmed_at_ms=11,
            confirmation_index=11,
            atr_at_confirmation=2.0,
        )
        _merge_pivot(zone, p, cfg)
        # V1.1 min/max expansion would preserve the full extreme envelope. V1.2
        # is centered on the cluster and uses median absolute deviation.
        self.assertLess(zone.high - zone.low, 1.0)
        self.assertAlmostEqual(zone.center, 100.15)


if __name__ == "__main__":
    unittest.main()
