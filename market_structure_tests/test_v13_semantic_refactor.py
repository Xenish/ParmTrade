from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from market_structure.config import MarketStructureConfig, TimeframeConfig
from market_structure.engine import MarketStructureEngine, _cross_context_event
from market_structure.fvg import (
    _replay_lifecycle,
    actionable_fvgs,
    classify_raw_imbalance,
    detect_fvgs,
    detect_raw_imbalance_candidates,
    liquidity_voids,
    observe_imbalance_candidates,
    update_relevance,
)
from market_structure.models import (
    Candle,
    DirectionalState,
    FVGDirection,
    FVGStatus,
    FairValueGap,
    ImbalanceLifecycleStatus,
    ImbalanceRelevanceStatus,
    ImbalanceType,
    Pivot,
    PivotKind,
    RawImbalanceCandidate,
    ReactionRecord,
    ReactionStatus,
    StructuralImportance,
    StructuralRelevance,
    SupportResistanceZone,
    ZoneSemanticClass,
    ZoneState,
)
from market_structure.support_resistance import (
    _break_zone,
    _leave_touch_episode,
    _merge_pivot,
    _register_touch,
    _try_inactive_transition,
    _update_pending_reaction,
    active_resistances,
    active_supports,
    build_support_resistance_zones,
    contested_levels,
    crossed_unconfirmed_resistances,
    decision_exclusion_reasons,
    decision_resistances,
    decision_supports,
    directional_resistances,
    historical_key_levels,
    key_levels,
    legacy_crossed_unconfirmed_resistances,
    nearest_active_resistance,
    nearest_active_support,
    nearest_directional_resistance,
    nearest_directional_support,
    relevant_key_levels,
    structural_relevance_map,
)


def c15(i: int, *, o: float, h: float, l: float, c: float) -> Candle:
    interval = 15 * 60_000
    return Candle(
        open_time_ms=i * interval,
        close_time_ms=(i + 1) * interval - 1,
        open=o,
        high=h,
        low=l,
        close=c,
    )


def zone_resistance() -> SupportResistanceZone:
    return SupportResistanceZone(
        zone_id="sr",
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
        pivot_ids=["p0"],
        pivot_prices=[100.5],
        pivot_atrs=[2.0],
        pivot_kinds=[PivotKind.HIGH],
        reference_atr=2.0,
    )


def confirmed_reaction(
    role: str,
    *,
    touch_at_ms: int,
    resolved_at_ms: int,
    anchor: float = 100.5,
    extreme: float | None = None,
) -> ReactionRecord:
    if extreme is None:
        extreme = anchor - 2.0 if role == "RESISTANCE" else anchor + 2.0
    record = ReactionRecord(
        role=role,
        status=ReactionStatus.REACTION_CONFIRMED,
        touch_at_ms=touch_at_ms,
        touch_source_bar_open_time_ms=max(0, touch_at_ms - 900_000),
        touch_source_bar_close_time_ms=touch_at_ms,
        atr_at_touch=2.0,
        zone_low_at_touch=100.0,
        zone_high_at_touch=101.0,
        touch_low=100.0,
        touch_high=101.0,
        reaction_anchor_price=anchor,
        reaction_extreme=extreme,
        reaction_atr=1.0,
        reaction_pct=2.0,
        resolved_at_ms=resolved_at_ms,
        resolution_source_bar_open_time_ms=max(0, resolved_at_ms - 900_000),
        resolution_source_bar_close_time_ms=resolved_at_ms,
    )
    return record


def raw_candidate(
    *,
    timeframe: str = "15m",
    width_atr: float = 0.4,
    body_atr: float = 1.2,
    range_atr: float = 1.5,
    aligned: bool = True,
    displacement_atr: float = 1.8,
    rvol: float | None = 1.2,
) -> RawImbalanceCandidate:
    return RawImbalanceCandidate(
        candidate_id=f"{timeframe}:raw",
        timeframe=timeframe,
        direction=FVGDirection.BULLISH,
        lower=100.0,
        upper=101.0,
        created_from_a_open_time_ms=1,
        created_from_b_open_time_ms=2,
        created_from_c_open_time_ms=3,
        available_at_ms=4,
        creation_index=2,
        width_pct=1.0,
        width_atr=width_atr,
        atr_at_creation=2.5,
        middle_candle_body_atr=body_atr,
        middle_candle_range_atr=range_atr,
        middle_candle_rvol=rvol,
        middle_candle_direction_aligned=aligned,
        displacement_atr=displacement_atr,
        gap_to_displacement_ratio=(width_atr / displacement_atr if displacement_atr > 0 else None),
    )


def gap(
    *,
    imbalance_type: ImbalanceType = ImbalanceType.ACTIONABLE_FVG,
    status: FVGStatus = FVGStatus.OPEN,
    direction: FVGDirection = FVGDirection.BULLISH,
) -> FairValueGap:
    return FairValueGap(
        fvg_id="g",
        timeframe="15m",
        direction=direction,
        lower=100.0,
        upper=101.0,
        created_from_a_open_time_ms=1,
        created_from_b_open_time_ms=2,
        created_from_c_open_time_ms=3,
        available_at_ms=4,
        creation_index=0,
        width_pct=1.0,
        width_atr=0.5,
        atr_at_creation=2.0,
        middle_candle_body_atr=1.0,
        middle_candle_range_atr=1.2,
        middle_candle_rvol=1.0,
        middle_candle_direction_aligned=True,
        status=status,
        imbalance_type=imbalance_type,
        displacement_atr=1.5,
        gap_to_displacement_ratio=1 / 3,
    )


def aligned_series(interval_ms: int, count: int, base: float) -> list[Candle]:
    result: list[Candle] = []
    previous = base
    pattern = [0.2, 0.7, -0.1, 0.9, 0.3, 1.1, 0.5, 1.3]
    for i in range(count):
        close = base + pattern[i % len(pattern)] + i * 0.02
        open_ = previous
        high = max(open_, close) + 0.35
        low = min(open_, close) - 0.35
        result.append(
            Candle(
                open_time_ms=i * interval_ms,
                close_time_ms=(i + 1) * interval_ms - 1,
                open=open_,
                high=high,
                low=low,
                close=close,
            )
        )
        previous = close
    return result


class Stage1SupportResistanceSemanticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = TimeframeConfig(required_history_bars=3, atr_period=2, reaction_min_atr=0.5)

    def test_sr01_resistance_rejection_has_unambiguous_timestamp(self) -> None:
        zone = zone_resistance()
        bar = c15(2, o=99.7, h=100.5, l=99.2, c=99.6)
        _register_touch(zone, "RESISTANCE", bar, 2, 2.0, self.cfg)
        rejection = next(event for event in zone.structural_events if event.event == "RESISTANCE_REJECTION")
        self.assertEqual(zone.close_rejection_count, 1)
        self.assertEqual(rejection.source_bar_open_time_ms, bar.open_time_ms)
        self.assertEqual(rejection.source_bar_close_time_ms, bar.close_time_ms + 1)
        self.assertEqual(rejection.confirmed_at_ms, bar.close_time_ms + 1)

    def test_sr02_confirmed_break_is_explicit(self) -> None:
        zone = zone_resistance()
        bar = c15(3, o=101.0, h=102.5, l=100.8, c=102.0)
        _break_zone(zone, "RESISTANCE", bar, 3, self.cfg)
        self.assertEqual(zone.state, ZoneState.BROKEN_RESISTANCE)
        self.assertEqual(zone.directional_state, DirectionalState.UNRESOLVED)
        event = zone.structural_events[-1]
        self.assertEqual(event.event, "RESISTANCE_BREAK")
        self.assertEqual(event.confirmed_at_ms, bar.close_time_ms + 1)

    def test_sr03_origin_is_immutable_validated_zone_learns_from_confirmed_reaction(self) -> None:
        zone = zone_resistance()
        origin = (zone.origin_low, zone.origin_high)
        # Rejection wick is deliberately outside the original zone. V1.3 must
        # be able to learn that real reaction anchor instead of clipping it.
        touch = c15(2, o=99.8, h=101.4, l=99.6, c=99.75)
        away = c15(3, o=99.7, h=99.8, l=98.4, c=98.8)
        extend = c15(4, o=98.8, h=99.0, l=97.8, c=98.0)
        stop = c15(5, o=98.0, h=98.5, l=97.9, c=98.3)

        _register_touch(zone, "RESISTANCE", touch, 2, 2.0, self.cfg)
        _leave_touch_episode(zone, "RESISTANCE", away, 2.0, self.cfg)
        _update_pending_reaction(zone, extend, self.cfg)
        _update_pending_reaction(zone, stop, self.cfg)

        self.assertEqual((zone.origin_low, zone.origin_high), origin)
        self.assertEqual(zone.successful_reaction_count, 1)
        self.assertAlmostEqual(zone.reaction_history[-1].reaction_atr, 1.8)
        self.assertAlmostEqual(
            zone.reaction_history[-1].reaction_pct,
            (101.4 - 97.8) / 101.4 * 100,
        )
        self.assertIsNotNone(zone.validated_low)
        self.assertIsNotNone(zone.validated_high)
        self.assertNotEqual((zone.validated_low, zone.validated_high), origin)
        self.assertGreater(zone.validated_low, origin[1])
        self.assertEqual(zone.reaction_anchor_prices, [101.4])
        self.assertEqual(zone.to_dict()["reactionAnchors"][0]["anchorPrice"], 101.4)

        pivot = Pivot(
            pivot_id="p1",
            timeframe="15m",
            kind=PivotKind.HIGH,
            price=100.8,
            pivot_index=6,
            pivot_time_ms=c15(6, o=100, h=101, l=99, c=100).open_time_ms,
            confirmed_at_ms=c15(8, o=100, h=101, l=99, c=100).close_time_ms + 1,
            confirmation_index=8,
            atr_at_confirmation=2.0,
        )
        # Widen merge distance only for this unit test; origin immutability is
        # the property under test, not merge eligibility tuning.
        merge_cfg = TimeframeConfig(required_history_bars=3, atr_period=2, merge_distance_atr=1.0)
        _merge_pivot(zone, pivot, merge_cfg)
        self.assertEqual((zone.origin_low, zone.origin_high), origin)

    def test_sr04_lifetime_flip_counter_does_not_lock_current_directional_state(self) -> None:
        zone = zone_resistance()
        zone.role_flip_count = 9
        # Historical turbulence must not override the explicit current state.
        self.assertEqual(zone.directional_state, DirectionalState.RESISTANCE)
        self.assertIn(zone, directional_resistances([zone]))
        self.assertNotIn(zone, contested_levels([zone]))

        zone.transition_directional_state(
            DirectionalState.CONTESTED, at_ms=10, reason="TEST_POLARITY_WAR"
        )
        self.assertIn(zone, contested_levels([zone]))
        self.assertNotIn(zone, directional_resistances([zone]))

    def test_nearest_active_support_is_not_replaced_by_far_qualified_support(self) -> None:
        near = zone_resistance()
        near.zone_id = "near-active-support"
        near.state = ZoneState.FLIPPED_TO_SUPPORT
        near.low, near.high, near.center = 99.50, 99.80, 99.65
        near.transition_directional_state(
            DirectionalState.CONTESTED, at_ms=10, reason="TEST_UNQUALIFIED_NEAR_SUPPORT"
        )

        far = zone_resistance()
        far.zone_id = "far-directional-support"
        far.state = ZoneState.ACTIVE_SUPPORT
        far.low, far.high, far.center = 94.00, 94.28, 94.14
        far.transition_directional_state(
            DirectionalState.SUPPORT, at_ms=10, reason="TEST_QUALIFIED_FAR_SUPPORT"
        )

        zones = [near, far]
        self.assertEqual(active_supports(zones), zones)
        self.assertIs(nearest_active_support(zones, 100.0), near)
        self.assertIs(nearest_directional_support(zones, 100.0), far)
        self.assertAlmostEqual(
            near.to_dict(reference_price=100.0)["distancePct"], 0.20,
        )

    def test_nearest_active_zone_uses_facing_edge_and_inside_is_zero(self) -> None:
        resistance = zone_resistance()
        resistance.low, resistance.high, resistance.center = 100.50, 100.80, 100.65
        self.assertEqual(active_resistances([resistance]), [resistance])
        self.assertIs(nearest_active_resistance([resistance], 100.0), resistance)
        self.assertIs(nearest_directional_resistance([resistance], 100.0), resistance)
        self.assertAlmostEqual(
            resistance.to_dict(reference_price=100.0)["distancePct"], 0.50,
        )

        containing = zone_resistance()
        containing.zone_id = "containing-resistance"
        containing.low, containing.high, containing.center = 99.50, 100.50, 100.0
        self.assertIs(nearest_active_resistance([resistance, containing], 100.0), containing)
        self.assertEqual(containing.to_dict(reference_price=100.0)["distancePct"], 0.0)

    def test_contested_flip_resolves_to_support_after_confirmed_support_reaction(self) -> None:
        zone = zone_resistance()
        zone.state = ZoneState.FLIPPED_TO_SUPPORT
        zone.role_flip_count = 2
        zone.last_role_flip_time_ms = 10
        zone.transition_directional_state(
            DirectionalState.CONTESTED, at_ms=10, reason="ROLE_FLIPPED_TO_SUPPORT_PENDING_VALIDATION"
        )

        touch = c15(2, o=100.5, h=101.2, l=99.6, c=101.1)
        away = c15(3, o=101.1, h=102.5, l=101.05, c=102.0)
        stop = c15(4, o=102.0, h=102.4, l=101.8, c=102.1)
        _register_touch(zone, "SUPPORT", touch, 2, 2.0, self.cfg)
        _leave_touch_episode(zone, "SUPPORT", away, 2.0, self.cfg)
        _update_pending_reaction(zone, stop, self.cfg)

        self.assertEqual(zone.successful_reaction_count, 1)
        self.assertEqual(zone.directional_state, DirectionalState.SUPPORT)
        self.assertEqual(zone.successful_reactions_since_last_flip, 1)
        self.assertEqual(zone.directional_state_history[-1]["state"], "SUPPORT")

    def test_directional_state_machine_break_flip_validate_path(self) -> None:
        zone = zone_resistance()
        break_bar = c15(2, o=100.8, h=102.0, l=100.7, c=101.6)
        _break_zone(zone, "RESISTANCE", break_bar, 2, self.cfg)
        self.assertEqual(zone.directional_state, DirectionalState.UNRESOLVED)

        flip_bar = c15(3, o=101.4, h=101.8, l=100.5, c=101.2)
        changed = _try_inactive_transition(zone, flip_bar, 3, 2.0, self.cfg)
        self.assertTrue(changed)
        self.assertEqual(zone.state, ZoneState.FLIPPED_TO_SUPPORT)
        self.assertEqual(zone.directional_state, DirectionalState.CONTESTED)

        away = c15(4, o=101.2, h=102.6, l=101.05, c=102.0)
        stop = c15(5, o=102.0, h=102.4, l=101.8, c=102.1)
        _leave_touch_episode(zone, "SUPPORT", away, 2.0, self.cfg)
        _update_pending_reaction(zone, stop, self.cfg)
        self.assertEqual(zone.directional_state, DirectionalState.SUPPORT)
        self.assertGreaterEqual(zone.successful_reactions_since_last_flip, 1)

    def test_key_level_requires_three_independent_evidence_families(self) -> None:
        zone = zone_resistance()

        # Correlated counters from one busy regime are useful context but must
        # not masquerade as independent KEY_LEVEL evidence.
        zone.successful_reaction_count = 8
        zone.wick_rejection_count = 8
        zone.close_rejection_count = 8
        zone.role_flip_count = 4
        self.assertEqual(zone.structural_importance, StructuralImportance.HIGH)
        self.assertFalse(zone.structural_evidence["keyQualification"]["qualified"])
        self.assertEqual(zone.structural_evidence["independentEvidenceFamilyCount"], 0)

        # Two separate same-role successful visits qualify reaction persistence.
        zone.reaction_history.extend([
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000),
            confirmed_reaction("RESISTANCE", touch_at_ms=30_000, resolved_at_ms=40_000),
        ])
        zone.successful_reaction_count = 2
        self.assertTrue(zone.structural_evidence["temporalRevalidation"])
        self.assertEqual(zone.structural_evidence["independentEvidenceFamilyCount"], 1)
        self.assertNotEqual(zone.structural_importance, StructuralImportance.KEY_LEVEL)

        # Independent pivot confluence gives a second family -> HIGH, not KEY.
        zone.pivot_ids.append("p1")
        self.assertEqual(zone.structural_evidence["independentEvidenceFamilyCount"], 2)
        self.assertEqual(zone.structural_importance, StructuralImportance.HIGH)

        # Only an actually confirmed opposite-role reaction qualifies polarity
        # validation. Historical roleFlipCount alone cannot do this.
        zone.reaction_history.append(
            confirmed_reaction("SUPPORT", touch_at_ms=50_000, resolved_at_ms=60_000)
        )
        zone.successful_reaction_count = 3
        evidence = zone.structural_evidence
        self.assertEqual(evidence["independentEvidenceFamilyCount"], 3)
        self.assertTrue(evidence["evidenceFamilies"]["sameRoleRevalidation"]["qualified"])
        self.assertTrue(evidence["evidenceFamilies"]["pivotConfluence"]["qualified"])
        self.assertTrue(evidence["evidenceFamilies"]["crossRoleValidation"]["qualified"])
        self.assertTrue(evidence["keyQualification"]["qualified"])
        self.assertEqual(
            evidence["evidenceIndependenceBasis"],
            "SAME_ROLE_REVISIT_PLUS_PIVOT_CONFLUENCE_PLUS_CROSS_ROLE_VALIDATION",
        )
        payload = zone.to_dict()
        self.assertEqual(
            payload["structuralImportanceModel"],
            "INDEPENDENT_EVIDENCE_FAMILIES_V2",
        )
        self.assertEqual(zone.structural_importance, StructuralImportance.KEY_LEVEL)

    def test_single_touch_observations_are_not_temporal_independence(self) -> None:
        zone = zone_resistance()
        zone.reaction_history.append(
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000)
        )
        zone.successful_reaction_count = 1
        zone.wick_rejection_count = 5
        zone.close_rejection_count = 5
        zone.break_count = 2
        zone.reclaim_count = 2
        zone.role_flip_count = 2
        zone.pivot_ids.append("p1")

        evidence = zone.structural_evidence
        self.assertFalse(evidence["temporalRevalidation"])
        self.assertTrue(evidence["rejectionDiversity"])
        self.assertTrue(evidence["transitionEvidence"])
        # Only pivotConfluence is independently qualified.
        self.assertEqual(evidence["independentEvidenceFamilyCount"], 1)
        self.assertNotEqual(zone.structural_importance, StructuralImportance.KEY_LEVEL)

    def test_sr05_style_contested_level_can_still_be_key(self) -> None:
        zone = zone_resistance()
        zone.transition_directional_state(
            DirectionalState.CONTESTED, at_ms=9_000, reason="TEST_CONTESTED"
        )
        zone.role_flip_count = 3
        zone.pivot_ids.append("p1")
        zone.reaction_history.extend([
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000),
            confirmed_reaction("SUPPORT", touch_at_ms=30_000, resolved_at_ms=40_000),
            confirmed_reaction("RESISTANCE", touch_at_ms=50_000, resolved_at_ms=60_000),
        ])
        zone.successful_reaction_count = 3

        self.assertEqual(zone.directional_state, DirectionalState.CONTESTED)
        self.assertEqual(zone.structural_importance, StructuralImportance.KEY_LEVEL)
        self.assertIn(zone, key_levels([zone]))
        self.assertIn(zone, contested_levels([zone]))

    def test_two_cross_role_reactions_plus_pivots_are_high_not_key(self) -> None:
        zone = zone_resistance()
        zone.pivot_ids.extend(["p1", "p2"])
        zone.reaction_history.extend([
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000),
            confirmed_reaction("SUPPORT", touch_at_ms=40_000, resolved_at_ms=50_000),
        ])
        zone.successful_reaction_count = 2

        evidence = zone.structural_evidence
        self.assertTrue(evidence["evidenceFamilies"]["crossRoleValidation"]["qualified"])
        self.assertFalse(evidence["evidenceFamilies"]["sameRoleRevalidation"]["qualified"])
        self.assertTrue(evidence["evidenceFamilies"]["pivotConfluence"]["qualified"])
        self.assertEqual(evidence["independentEvidenceFamilyCount"], 2)
        self.assertFalse(evidence["keyQualification"]["qualified"])
        self.assertEqual(zone.structural_importance, StructuralImportance.HIGH)

    def test_third_reaction_revalidating_one_role_can_qualify_key(self) -> None:
        zone = zone_resistance()
        zone.pivot_ids.extend(["p1", "p2"])
        zone.reaction_history.extend([
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000),
            confirmed_reaction("SUPPORT", touch_at_ms=40_000, resolved_at_ms=50_000),
            confirmed_reaction("RESISTANCE", touch_at_ms=70_000, resolved_at_ms=80_000),
        ])
        zone.successful_reaction_count = 3

        evidence = zone.structural_evidence
        self.assertEqual(evidence["confirmedReactionRoleCounts"], {"SUPPORT": 1, "RESISTANCE": 2})
        self.assertEqual(evidence["sameRoleRevalidationRoles"], ["RESISTANCE"])
        self.assertTrue(evidence["evidenceFamilies"]["sameRoleRevalidation"]["qualified"])
        self.assertTrue(evidence["evidenceFamilies"]["crossRoleValidation"]["qualified"])
        self.assertTrue(evidence["evidenceFamilies"]["pivotConfluence"]["qualified"])
        self.assertTrue(evidence["keyQualification"]["qualified"])
        self.assertEqual(zone.structural_importance, StructuralImportance.KEY_LEVEL)

    def test_structural_relevance_separates_historical_key_from_current_context(self) -> None:
        historical = zone_resistance()
        historical.zone_id = "historical-key"
        historical.transition_directional_state(
            DirectionalState.CONTESTED, at_ms=5_000, reason="HISTORICAL_CONTEST"
        )
        historical.pivot_ids.extend(["p1", "p2"])
        historical.reaction_history.extend([
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000),
            confirmed_reaction("SUPPORT", touch_at_ms=30_000, resolved_at_ms=40_000),
            confirmed_reaction("RESISTANCE", touch_at_ms=50_000, resolved_at_ms=60_000),
        ])
        historical.successful_reaction_count = 3

        current = zone_resistance()
        current.zone_id = "current-resistance"
        current.low = 109.0
        current.high = 110.0
        current.center = 109.5

        relevance = structural_relevance_map([historical, current], 108.0)
        self.assertEqual(historical.structural_importance, StructuralImportance.KEY_LEVEL)
        self.assertEqual(relevance[historical.zone_id], StructuralRelevance.DORMANT)
        self.assertEqual(relevance[current.zone_id], StructuralRelevance.CONTEXTUAL)
        self.assertIn(historical, historical_key_levels([historical, current]))
        self.assertNotIn(historical, relevant_key_levels([historical, current], relevance))

    def test_active_key_is_in_relevant_key_levels_without_distance_threshold(self) -> None:
        zone = zone_resistance()
        zone.pivot_ids.extend(["p1", "p2"])
        zone.reaction_history.extend([
            confirmed_reaction("RESISTANCE", touch_at_ms=10_000, resolved_at_ms=20_000),
            confirmed_reaction("SUPPORT", touch_at_ms=30_000, resolved_at_ms=40_000),
            confirmed_reaction("RESISTANCE", touch_at_ms=50_000, resolved_at_ms=60_000),
        ])
        zone.successful_reaction_count = 3
        relevance = structural_relevance_map([zone], 100.5)
        self.assertEqual(relevance[zone.zone_id], StructuralRelevance.ACTIVE)
        self.assertIn(zone, relevant_key_levels([zone], relevance))

    def test_pivot_merge_bar_does_not_skip_pending_reaction_resolution(self) -> None:
        candles = [
            c15(0, o=100.0, h=100.4, l=99.6, c=100.0),
            c15(1, o=100.0, h=100.5, l=99.5, c=100.0),
            c15(2, o=100.0, h=100.4, l=99.6, c=100.0),
            # Existing zone touch.
            c15(3, o=99.8, h=100.6, l=99.5, c=99.8),
            # Leaves zone and starts reaction.
            c15(4, o=99.8, h=100.0, l=98.4, c=98.8),
            # Extends first impulse.
            c15(5, o=98.8, h=99.0, l=97.8, c=98.0),
            # First non-extending candle; second pivot is confirmed here.
            c15(6, o=98.0, h=98.5, l=97.9, c=98.3),
            # Would incorrectly inflate the same reaction if index 6 skipped.
            c15(7, o=98.3, h=98.4, l=96.5, c=97.0),
            c15(8, o=97.0, h=97.5, l=96.8, c=97.2),
        ]
        pivots = [
            Pivot(
                pivot_id="p0",
                timeframe="15m",
                kind=PivotKind.HIGH,
                price=100.5,
                pivot_index=0,
                pivot_time_ms=candles[0].open_time_ms,
                confirmed_at_ms=candles[2].close_time_ms + 1,
                confirmation_index=2,
                atr_at_confirmation=2.0,
            ),
            Pivot(
                pivot_id="p1",
                timeframe="15m",
                kind=PivotKind.HIGH,
                price=100.55,
                pivot_index=4,
                pivot_time_ms=candles[4].open_time_ms,
                confirmed_at_ms=candles[6].close_time_ms + 1,
                confirmation_index=6,
                atr_at_confirmation=2.0,
            ),
        ]
        cfg = TimeframeConfig(
            required_history_bars=3,
            atr_period=2,
            merge_distance_atr=1.0,
            reaction_min_atr=0.1,
        )
        zones = build_support_resistance_zones(candles, pivots, timeframe="15m", config=cfg)
        zone = zones[0]
        self.assertEqual(zone.pivot_source_count, 2)
        self.assertGreaterEqual(zone.reaction_count, 1)
        first = zone.reaction_history[0]
        self.assertEqual(first.resolution_source_bar_open_time_ms, candles[6].open_time_ms)
        self.assertAlmostEqual(first.reaction_extreme, 97.8)

    def test_sr05_pending_reaction_does_not_increment_confirmed_counts(self) -> None:
        zone = zone_resistance()
        touch = c15(2, o=99.8, h=100.25, l=99.6, c=99.75)
        away = c15(3, o=99.7, h=99.8, l=98.4, c=98.8)
        stop = c15(4, o=98.8, h=99.1, l=98.5, c=99.0)
        _register_touch(zone, "RESISTANCE", touch, 2, 2.0, self.cfg)
        _leave_touch_episode(zone, "RESISTANCE", away, 2.0, self.cfg)

        self.assertEqual(zone.reaction_count, 0)
        self.assertEqual(zone.successful_reaction_count, 0)
        self.assertEqual(zone.pending_reaction_count, 1)
        self.assertEqual(zone.current_reaction.status, ReactionStatus.REACTION_TRACKING)
        current_payload = zone.to_dict()["currentReaction"]
        self.assertGreater(current_payload["excursionAtr"], 0.0)
        self.assertEqual(
            current_payload["lifecycleHistory"],
            ["TOUCH_STARTED", "REACTION_TRACKING"],
        )

        _update_pending_reaction(zone, stop, self.cfg)
        self.assertEqual(zone.reaction_count, 1)
        self.assertEqual(zone.successful_reaction_count, 1)
        self.assertEqual(zone.pending_reaction_count, 0)
        self.assertEqual(zone.reaction_history[-1].status, ReactionStatus.REACTION_CONFIRMED)

    def test_sr06_validated_refinement_has_no_lookahead(self) -> None:
        zone = zone_resistance()
        touch = c15(2, o=99.8, h=100.25, l=99.6, c=99.75)
        away = c15(3, o=99.7, h=99.8, l=98.4, c=98.8)
        _register_touch(zone, "RESISTANCE", touch, 2, 2.0, self.cfg)
        _leave_touch_episode(zone, "RESISTANCE", away, 2.0, self.cfg)
        self.assertIsNone(zone.validated_low)
        self.assertEqual(zone.reaction_count, 0)

        resolver = c15(4, o=98.8, h=99.0, l=98.5, c=98.9)
        _update_pending_reaction(zone, resolver, self.cfg)
        self.assertIsNotNone(zone.validated_low)
        self.assertEqual(zone.reaction_count, 1)

    def test_sr07_crossed_unconfirmed_role_is_preserved(self) -> None:
        zone = zone_resistance()
        self.assertEqual(crossed_unconfirmed_resistances([zone], 102.0), [zone])
        self.assertEqual(zone.current_price_context(102.0), "CROSSED_ABOVE_UNCONFIRMED")

        source = c15(9, o=101.0, h=102.5, l=100.8, c=102.0)
        event = _cross_context_event(
            zone=zone,
            event="CROSSED_ABOVE_UNCONFIRMED",
            analysis_time_ms=source.close_time_ms + 1,
            reference_price=source.close,
            reference_source_candle=source,
            reference_price_is_external=False,
        )
        self.assertEqual(event["sourceBarOpenTimeMs"], source.open_time_ms)
        self.assertEqual(event["sourceBarCloseTimeMs"], source.close_time_ms + 1)
        self.assertEqual(event["observedAtMs"], source.close_time_ms + 1)
        self.assertIsNone(event["confirmedAtMs"])
        self.assertEqual(event["status"], "UNCONFIRMED")

    def test_semantic_cross_context_excludes_contested_legacy_role(self) -> None:
        zone = zone_resistance()
        zone.transition_directional_state(
            DirectionalState.CONTESTED, at_ms=10, reason="TEST_CONTESTED"
        )
        self.assertEqual(zone.active_role, "RESISTANCE")
        self.assertEqual(crossed_unconfirmed_resistances([zone], 102.0), [])
        self.assertEqual(
            legacy_crossed_unconfirmed_resistances([zone], 102.0), [zone]
        )
        self.assertEqual(zone.current_price_context(102.0), "NO_DIRECTIONAL_BIAS")
        self.assertEqual(
            zone.legacy_current_price_context(102.0), "CROSSED_ABOVE_UNCONFIRMED"
        )

    def test_key_level_population_guard_against_single_reaction_transition_inflation(self) -> None:
        zones = []
        for i in range(20):
            zone = zone_resistance()
            zone.zone_id = f"z{i}"
            zone.successful_reaction_count = 1
            zone.role_flip_count = 1
            zones.append(zone)
        self.assertEqual(len(key_levels(zones)), 0)

    def test_pivot_defaults_remain_two_by_two(self) -> None:
        cfg = TimeframeConfig(required_history_bars=10)
        self.assertEqual(cfg.pivot_left, 2)
        self.assertEqual(cfg.pivot_right, 2)


class Stage2ImbalanceSemanticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = TimeframeConfig(required_history_bars=3, atr_period=2, fvg_min_width_atr=0.1)

    def test_fvg01_15m_structural_candidate_is_actionable(self) -> None:
        candidate = raw_candidate(timeframe="15m")
        self.assertEqual(
            classify_raw_imbalance(candidate, config=self.cfg),
            ImbalanceType.ACTIONABLE_FVG,
        )

    def test_fvg02_micro_candidate_is_not_decision_facing(self) -> None:
        # A wick-dominated/small-body candidate is deliberately left raw-only
        # instead of being forced through a fitted threshold.
        candidate = raw_candidate(
            timeframe="15m",
            width_atr=0.05,
            body_atr=0.2,
            range_atr=1.4,
            displacement_atr=0.3,
            rvol=0.4,
        )
        self.assertIsNone(classify_raw_imbalance(candidate, config=self.cfg))
        micro = gap(imbalance_type=ImbalanceType.MICRO_IMBALANCE)
        self.assertEqual(actionable_fvgs([micro]), [])

        # MICRO is reserved for structurally contradictory formations.
        misaligned = raw_candidate(timeframe="15m", aligned=False)
        self.assertEqual(
            classify_raw_imbalance(misaligned, config=self.cfg),
            ImbalanceType.MICRO_IMBALANCE,
        )

    def test_raw_detection_retains_gap_below_legacy_width_floor(self) -> None:
        bars = [
            c15(0, o=100.0, h=101.0, l=99.5, c=100.5),
            c15(1, o=100.5, h=105.5, l=100.0, c=105.0),
            # Small mathematical gap: A.high=101.0 < C.low=101.2.
            c15(2, o=105.0, h=106.0, l=101.2, c=105.5),
        ]
        strict_cfg = TimeframeConfig(
            required_history_bars=3,
            atr_period=2,
            fvg_min_width_atr=0.10,
        )
        analysis_time = bars[-1].close_time_ms + 1
        raw = detect_raw_imbalance_candidates(
            bars, timeframe="15m", config=strict_cfg, analysis_time_ms=analysis_time
        )
        legacy = detect_fvgs(
            bars, timeframe="15m", config=strict_cfg, analysis_time_ms=analysis_time
        )
        self.assertEqual(len(raw), 1)
        self.assertLess(raw[0].width_atr, strict_cfg.fvg_min_width_atr)
        self.assertEqual(legacy, [])

    def test_fvg03_valid_1h_candidate_is_liquidity_void(self) -> None:
        candidate = raw_candidate(
            timeframe="1h", width_atr=0.8, body_atr=0.5, range_atr=0.7, displacement_atr=1.5
        )
        self.assertEqual(
            classify_raw_imbalance(candidate, config=self.cfg),
            ImbalanceType.LIQUIDITY_VOID,
        )

    def test_manual_fvg01_1h_is_not_actionable_and_maps_to_liquidity_void(self) -> None:
        candidate = raw_candidate(
            timeframe="1h", width_atr=0.8, body_atr=0.5, range_atr=0.7, displacement_atr=1.5
        )
        classification = classify_raw_imbalance(candidate, config=self.cfg)
        self.assertEqual(classification, ImbalanceType.LIQUIDITY_VOID)
        self.assertNotEqual(classification, ImbalanceType.ACTIONABLE_FVG)

    def test_relevant_1h_liquidity_void_is_not_in_actionable_fvg_view(self) -> None:
        void = gap(imbalance_type=ImbalanceType.LIQUIDITY_VOID)
        void.timeframe = "1h"
        void.relevance_status = ImbalanceRelevanceStatus.RELEVANT
        self.assertEqual(actionable_fvgs([void]), [])
        self.assertEqual(liquidity_voids([void]), [void])

        # Liquidity classification does not bypass the operational relevance
        # gate used by target-aware FVG corridors.
        void.relevance_status = ImbalanceRelevanceStatus.DORMANT
        self.assertEqual(actionable_fvgs([void]), [])
        self.assertEqual(liquidity_voids([void]), [void])

    def test_koma_like_fvg01_macro_gap_maps_to_liquidity_void(self) -> None:
        # Mirrors the reported FVG01 scale: widthAtr ~= 1.48. The semantic
        # decision is based on gap dominance inside the formation displacement,
        # not timeframe alone or a fitted ATR cutoff.
        candidate = raw_candidate(
            timeframe="1h",
            width_atr=1.48,
            body_atr=1.78,
            range_atr=2.20,
            displacement_atr=2.30,
            rvol=1.1,
        )
        self.assertEqual(
            classify_raw_imbalance(candidate, config=self.cfg),
            ImbalanceType.LIQUIDITY_VOID,
        )

    def test_koma_like_fvg05_participation_can_be_actionable(self) -> None:
        candidate = raw_candidate(
            timeframe="15m",
            width_atr=0.95,
            body_atr=1.78,
            range_atr=2.05,
            displacement_atr=2.10,
            rvol=2.16,
        )
        self.assertEqual(
            classify_raw_imbalance(candidate, config=self.cfg),
            ImbalanceType.ACTIONABLE_FVG,
        )

    def test_koma_like_fvg08_low_participation_is_not_automatically_actionable(self) -> None:
        candidate = raw_candidate(
            timeframe="15m",
            width_atr=0.27,
            body_atr=0.38,
            range_atr=0.70,
            displacement_atr=0.80,
            rvol=0.18,
        )
        self.assertIsNone(classify_raw_imbalance(candidate, config=self.cfg))

    def test_manual_fvg02_noise_remains_non_actionable(self) -> None:
        candidate = raw_candidate(timeframe="15m", body_atr=0.2, range_atr=1.4)
        classification = classify_raw_imbalance(candidate, config=self.cfg)
        self.assertIsNone(classification)

    def test_timeframe_alone_does_not_determine_semantic_type(self) -> None:
        compact_1h = raw_candidate(timeframe="1h")
        broad_15m = raw_candidate(
            timeframe="15m", width_atr=0.8, body_atr=0.5, range_atr=0.7, displacement_atr=1.5
        )
        self.assertIsNone(classify_raw_imbalance(compact_1h, config=self.cfg))
        self.assertIsNone(classify_raw_imbalance(broad_15m, config=self.cfg))

    def test_semantic_classification_ignores_legacy_width_floor(self) -> None:
        candidate = raw_candidate(timeframe="15m", width_atr=0.05)
        loose = TimeframeConfig(required_history_bars=3, fvg_min_width_atr=0.01)
        strict = TimeframeConfig(required_history_bars=3, fvg_min_width_atr=0.90)
        self.assertEqual(
            classify_raw_imbalance(candidate, config=loose),
            classify_raw_imbalance(candidate, config=strict),
        )
        self.assertEqual(
            classify_raw_imbalance(candidate, config=strict),
            ImbalanceType.ACTIONABLE_FVG,
        )

    def test_raw_candidate_is_creation_time_immutable_and_followthrough_is_observation(self) -> None:
        bars = [
            c15(0, o=100.0, h=101.0, l=99.5, c=100.5),
            c15(1, o=100.5, h=105.5, l=100.0, c=105.0),
            c15(2, o=105.0, h=106.0, l=101.2, c=105.5),
            c15(3, o=105.5, h=106.4, l=104.8, c=106.0),
        ]
        at_creation = bars[2].close_time_ms + 1
        after_next = bars[3].close_time_ms + 1
        raw_then = detect_raw_imbalance_candidates(
            bars[:3], timeframe="15m", config=self.cfg, analysis_time_ms=at_creation
        )
        raw_later = detect_raw_imbalance_candidates(
            bars, timeframe="15m", config=self.cfg, analysis_time_ms=after_next
        )
        candidate_id = raw_then[0].candidate_id
        later_same = next(item for item in raw_later if item.candidate_id == candidate_id)
        self.assertEqual(raw_then[0].to_dict(), later_same.to_dict())
        self.assertNotIn("followThroughAtr", raw_then[0].to_dict())
        self.assertEqual(
            observe_imbalance_candidates(raw_then, bars[:3], analysis_time_ms=at_creation),
            [],
        )
        observations = observe_imbalance_candidates(
            [later_same], bars, analysis_time_ms=after_next
        )
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0].observed_at_ms, after_next)

    def test_manual_fvg09_open_dormant_can_reactivate(self) -> None:
        item = gap()
        update_relevance([item], reference_price=110.0, reference_atr=2.0, config=self.cfg)
        self.assertEqual(item.lifecycle_status, ImbalanceLifecycleStatus.OPEN)
        self.assertEqual(item.relevance_status, ImbalanceRelevanceStatus.DORMANT)
        update_relevance([item], reference_price=102.0, reference_atr=2.0, config=self.cfg)
        self.assertEqual(item.lifecycle_status, ImbalanceLifecycleStatus.OPEN)
        self.assertEqual(item.relevance_status, ImbalanceRelevanceStatus.RELEVANT)

    def test_fvg04_partial_mitigation_preserves_remaining_geometry(self) -> None:
        item = gap(status=FVGStatus.PARTIALLY_MITIGATED)
        item.mitigation_pct = 40.0
        self.assertEqual(item.lifecycle_status, ImbalanceLifecycleStatus.PARTIALLY_MITIGATED)
        self.assertEqual(item.remaining_bounds, (100.0, 100.6))
        payload = item.to_dict(reference_price=102.0, reference_atr=2.0)
        self.assertEqual(payload["originalLower"], 100.0)
        self.assertEqual(payload["originalUpper"], 101.0)
        self.assertAlmostEqual(payload["remainingDistanceAtr"], 0.7)

    def test_fvg05_full_mitigation_maps_to_mitigated_lifecycle(self) -> None:
        item = gap(status=FVGStatus.FULLY_MITIGATED)
        self.assertEqual(item.lifecycle_status, ImbalanceLifecycleStatus.MITIGATED)
        self.assertIsNone(item.remaining_bounds)

    def test_fvg06_open_far_imbalance_becomes_dormant_not_invalid(self) -> None:
        item = gap()
        update_relevance([item], reference_price=110.0, reference_atr=2.0, config=self.cfg)
        self.assertEqual(item.status, FVGStatus.OPEN)
        self.assertEqual(item.relevance_status, ImbalanceRelevanceStatus.DORMANT)

    def test_fvg07_dormant_can_become_relevant_again(self) -> None:
        item = gap()
        update_relevance([item], reference_price=110.0, reference_atr=2.0, config=self.cfg)
        self.assertEqual(item.relevance_status, ImbalanceRelevanceStatus.DORMANT)
        update_relevance([item], reference_price=103.0, reference_atr=2.0, config=self.cfg)
        self.assertEqual(item.status, FVGStatus.OPEN)
        self.assertEqual(item.relevance_status, ImbalanceRelevanceStatus.RELEVANT)

    def test_fvg08_invalidation_is_lifecycle_not_relevance(self) -> None:
        item = gap()
        bars = [
            c15(0, o=102.0, h=102.5, l=101.5, c=102.0),
            c15(1, o=101.0, h=101.2, l=98.5, c=99.0),
        ]
        _replay_lifecycle([item], bars, analysis_time_ms=bars[-1].close_time_ms + 1)
        self.assertEqual(item.status, FVGStatus.INVALIDATED)
        self.assertEqual(item.lifecycle_status, ImbalanceLifecycleStatus.INVALIDATED)


class Stage3SystemRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        tf15 = TimeframeConfig(required_history_bars=4, atr_period=2, fvg_rvol_lookback=2)
        tf1h = TimeframeConfig(required_history_bars=4, atr_period=2, fvg_rvol_lookback=2)
        self.engine = MarketStructureEngine(
            MarketStructureConfig(timeframe_15m=tf15, timeframe_1h=tf1h)
        )
        self.candles_15m = aligned_series(15 * 60_000, 20, 100.0)
        self.candles_1h = aligned_series(60 * 60_000, 6, 100.0)
        self.analysis_time_ms = 4 * 60 * 60_000

    def snapshot(self, *, candles_15m=None):
        return self.engine.analyze(
            candles_15m=self.candles_15m if candles_15m is None else candles_15m,
            candles_1h=self.candles_1h,
            analysis_time_ms=self.analysis_time_ms,
        ).to_dict()

    def test_determinism(self) -> None:
        self.assertEqual(self.snapshot(), self.snapshot())

    def test_no_future_leakage_in_market_structure_payload(self) -> None:
        cutoff_bars = [bar for bar in self.candles_15m if bar.close_time_ms < self.analysis_time_ms]
        future = Candle(
            open_time_ms=len(cutoff_bars) * 15 * 60_000,
            close_time_ms=(len(cutoff_bars) + 1) * 15 * 60_000 - 1,
            open=100.0,
            high=500.0,
            low=50.0,
            close=450.0,
        )
        without_future = self.snapshot(candles_15m=cutoff_bars)
        with_future = self.snapshot(candles_15m=cutoff_bars + [future])
        self.assertEqual(without_future["marketStructure"], with_future["marketStructure"])

    def test_15m_1h_cutoff_consistency(self) -> None:
        snap = self.snapshot()
        for timeframe in ("15m", "1h"):
            tf = snap["timeframes"][timeframe]
            for pivot in tf["pivots"]:
                self.assertLessEqual(pivot["confirmedAtMs"], self.analysis_time_ms)
            for zone in tf["supportResistance"]["zones"]:
                for event in zone["structuralEvents"]:
                    self.assertLessEqual(event["confirmedAtMs"], self.analysis_time_ms)
                    self.assertEqual(event["sourceBarCloseTimeMs"], event["confirmedAtMs"])
            for candidate in tf["imbalance"]["rawCandidates"]:
                self.assertLessEqual(candidate["availableAtMs"], self.analysis_time_ms)

    def test_snapshot_serialization_and_unified_schema(self) -> None:
        snap = self.snapshot()
        json.dumps(snap, sort_keys=True)
        self.assertEqual(snap["schemaVersion"], "1.16")
        self.assertEqual(snap["engineVersion"], "1.5.9")
        self.assertIn("marketStructure", snap)
        for timeframe in ("15m", "1h"):
            tf = snap["marketStructure"]["timeframes"][timeframe]
            self.assertIn("supportResistance", tf)
            self.assertIn("imbalance", tf)
            self.assertIn("rawCandidates", tf["imbalance"])
            self.assertIn("rawObservations", tf["imbalance"])
            self.assertIn("semanticAssessments", tf["imbalance"])
            self.assertIn("semanticPolicy", tf["imbalance"])
            self.assertIn("relevancePolicy", tf["imbalance"])
            self.assertIn("actionableFvgs", tf["imbalance"])
            self.assertIn("liquidityVoids", tf["imbalance"])
            self.assertIn("dormantImbalances", tf["imbalance"])
            sr = tf["supportResistance"]
            self.assertIn("historicalKeyLevels", sr)
            self.assertIn("relevantKeyLevels", sr)
            self.assertIn("keyLevelsPolicy", sr)
            self.assertFalse(sr["keyLevelsPolicy"]["decisionFacing"])
            self.assertEqual(
                sr["keyLevelsPolicy"]["selectionBasis"],
                "DIRECTIONAL_FIRST_THEN_STRUCTURAL_ENRICHMENT",
            )
            for zone in sr["zones"]:
                self.assertIn("structuralRelevance", zone)

    def test_contested_active_role_is_not_reported_as_inside_directional_sr(self) -> None:
        zone = zone_resistance()
        zone.state = ZoneState.FLIPPED_TO_SUPPORT
        zone.transition_directional_state(
            DirectionalState.CONTESTED,
            at_ms=zone.first_confirmed_at_ms + 1,
            reason="TEST_ROLE_FLIP_PENDING_VALIDATION",
        )

        with patch(
            "market_structure.engine.build_support_resistance_zones",
            return_value=[zone],
        ):
            snap = self.engine.analyze(
                candles_15m=self.candles_15m,
                candles_1h=self.candles_1h,
                analysis_time_ms=self.analysis_time_ms,
                reference_price=100.5,
            ).to_dict()

        sr = snap["timeframes"]["15m"]["supportResistance"]
        self.assertEqual([item["zoneId"] for item in sr["activeSupports"]], [zone.zone_id])
        self.assertEqual([item["zoneId"] for item in sr["contestedLevels"]], [zone.zone_id])
        self.assertEqual(sr["directionalSupports"], [])
        self.assertTrue(sr["insideSupportZone"])
        self.assertFalse(sr["insideResistanceZone"])
        self.assertFalse(sr["insideDirectionalSupportZone"])
        self.assertFalse(sr["insideDirectionalResistanceZone"])
        self.assertTrue(sr["insideContestedZone"])
        self.assertTrue(sr["legacyInsideSupportZone"])
        self.assertFalse(sr["legacyInsideResistanceZone"])
        self.assertFalse(sr["semantic"]["insideDirectionalSupportZone"])
        self.assertTrue(sr["semantic"]["insideContestedZone"])

    def test_repeated_break_flip_churn_is_additively_depleted(self) -> None:
        zone = zone_resistance()
        zone.state = ZoneState.FLIPPED_TO_SUPPORT
        zone.directional_state = DirectionalState.SUPPORT
        zone.break_count = 3
        zone.role_flip_count = 2

        self.assertEqual(
            decision_exclusion_reasons(zone),
            ["REPEATED_BREAK_ROLE_FLIP_CHURN"],
        )
        self.assertEqual(directional_resistances([zone]), [])
        self.assertEqual(decision_supports([zone]), [])
        self.assertEqual(decision_resistances([zone]), [])

        with patch(
            "market_structure.engine.build_support_resistance_zones",
            return_value=[zone],
        ):
            snap = self.engine.analyze(
                candles_15m=self.candles_15m,
                candles_1h=self.candles_1h,
                analysis_time_ms=self.analysis_time_ms,
                reference_price=100.5,
            ).to_dict()

        sr = snap["timeframes"]["15m"]["supportResistance"]
        self.assertTrue(sr["insideSupportZone"])
        self.assertTrue(sr["insideDirectionalSupportZone"])
        self.assertFalse(sr["insideDecisionSupportZone"])
        self.assertEqual(sr["depletedLevelIds"], [zone.zone_id])
        telemetry = next(
            item for item in sr["decisionExclusions"] if item["zoneId"] == zone.zone_id
        )
        self.assertEqual(telemetry["interactionStatus"], "DEPLETED")
        self.assertEqual(
            telemetry["exclusionReasons"],
            ["REPEATED_BREAK_ROLE_FLIP_CHURN"],
        )

    def test_backward_compatibility_fields_remain(self) -> None:
        snap = self.snapshot()
        self.assertIn("timeframes", snap)
        tf = snap["timeframes"]["15m"]
        self.assertIn("fvg", tf)
        self.assertIn("all", tf["fvg"])
        self.assertIn("nearestResistance", tf["supportResistance"])
        self.assertIn("semantic", tf["supportResistance"])
        self.assertIn("nearestDirectionalResistance", tf["supportResistance"])


if __name__ == "__main__":
    unittest.main()
