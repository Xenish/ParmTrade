import copy
import unittest

from market_structure.config import TimeframeConfig
from market_structure.fvg import classify_raw_imbalance, detect_raw_imbalance_candidates
from market_structure.models import Candle, ImbalanceType
from post_entry_research.structure_interaction import (
    advance_structure_interaction,
    initialize_structure_interaction,
    validate_structure_interaction_snapshot,
)

INTERVAL = 15 * 60_000


def candle(i, o, h, l, c, qv=100.0):
    return Candle(
        open_time_ms=i * INTERVAL,
        close_time_ms=(i + 1) * INTERVAL - 1,
        open=o, high=h, low=l, close=c,
        quote_volume=qv,
    )


def fvg_series(*, pretraded: bool):
    # Pivot low at index 1.  A/B/C formation is indices 4/5/6.  Index 3
    # either wicks into the future 104-105 gap band or stays fully below it.
    wick_high = 104.6 if pretraded else 103.9
    return [
        candle(0, 101.0, 102.0, 100.0, 101.2),
        candle(1, 100.0, 101.0, 98.0, 99.0),
        candle(2, 99.0, 102.0, 99.0, 101.5),
        candle(3, 101.5, wick_high, 101.0, 103.8),
        candle(4, 103.7, 104.0, 103.0, 103.9),  # A
        candle(5, 103.9, 108.0, 103.8, 107.5, qv=250.0),  # B
        candle(6, 107.5, 109.0, 105.0, 108.0, qv=180.0),  # C
    ]


def semantic_zone(zone_id="z", *, low=100.0, high=101.0, distance=0.0):
    return {
        "zoneId": zone_id,
        "state": "ACTIVE_RESISTANCE",
        "activeRole": "RESISTANCE",
        "directionalState": "RESISTANCE",
        "structuralImportance": "KEY_LEVEL",
        "structuralRelevance": "ACTIVE",
        "directionallyRelevant": True,
        "semanticClass": "VALIDATED",
        "priceRelation": "INSIDE" if distance == 0 else "ABOVE",
        "currentPriceContext": "INSIDE_ZONE" if distance == 0 else "CROSSED_ABOVE_UNCONFIRMED",
        "originLow": low,
        "originHigh": high,
        "validatedLow": low,
        "validatedHigh": high,
        "low": low,
        "high": high,
        "center": (low + high) / 2,
        "distancePct": distance,
        "distanceAtr": distance,
        "touchCount": 3,
        "reactionCount": 2,
        "successfulReactionCount": 2,
        "pendingReactionCount": 0,
        "roleFlipCount": 0,
        "ageBars": 10,
        "lastTouchBarsAgo": 1,
    }


def empty_tf():
    return {
        "referenceAtr": 1.0,
        "nearestDirectionalSupport": None,
        "nearestDirectionalResistance": None,
        "directionalSupportDistanceAtr": None,
        "directionalResistanceDistanceAtr": None,
        "insideDirectionalSupport": False,
        "insideDirectionalResistance": False,
        "directionalSupportCount": 0,
        "directionalResistanceCount": 0,
        "historicalKeyLevelCount": 0,
        "relevantKeyLevelCount": 0,
        "crossedUnconfirmedSupportCount": 0,
        "crossedUnconfirmedResistanceCount": 0,
        "crossedUnconfirmedSupports": [],
        "crossedUnconfirmedResistances": [],
        "imbalance": {
            "actionableBullishCount": 0, "actionableBearishCount": 0,
            "nearestBullishFvg": None, "nearestBearishFvg": None,
            "nearestBullishRemainingDistanceAtr": None,
            "nearestBearishRemainingDistanceAtr": None,
            "insideBullishActionableFvg": False,
            "insideBearishActionableFvg": False,
            "liquidityVoidCount": 0, "dormantImbalanceCount": 0,
            "microImbalanceCount": 0,
        },
    }


def row(time_ms, price, *, context="INSIDE", zone_id="z", ref=None):
    tf15 = empty_tf()
    zone = semantic_zone(zone_id, distance=0.0 if context == "INSIDE" else 1.0)
    if context == "INSIDE":
        tf15["nearestDirectionalResistance"] = zone
        tf15["directionalResistanceDistanceAtr"] = 0.0
        tf15["insideDirectionalResistance"] = True
        tf15["directionalResistanceCount"] = 1
    elif context == "CROSSED":
        tf15["crossedUnconfirmedResistanceCount"] = 1
        tf15["crossedUnconfirmedResistances"] = [zone]
        tf15["directionalResistanceCount"] = 1
    elif context == "NEAREST":
        tf15["nearestDirectionalResistance"] = zone
        tf15["directionalResistanceDistanceAtr"] = 1.0
        tf15["directionalResistanceCount"] = 1
    return {
        "sourceDirection": "LONG",
        "analysisTimeMs": time_ms,
        "features": {"analysisPrice": price},
        "marketStructureRef": ref or f"r{time_ms}",
        "marketStructureSummary": {
            "status": "AVAILABLE", "qualityReasons": [], "error": None,
            "summaryVersion": "2.1-semantic", "legacy": {"15m": {}, "1h": {}},
            "semantic": {"15m": tf15, "1h": empty_tf()},
            "15m": {}, "1h": {},
        },
    }


def raw(ref, zone_id="z", *, crossed=False, role="RESISTANCE"):
    supports = [zone_id] if role == "SUPPORT" else []
    resistances = [zone_id] if role == "RESISTANCE" else []
    return {
        "marketStructureRef": ref,
        "data": {
            "transitionSets": {
                "15m": {
                    "directionalSupportIds": supports,
                    "directionalResistanceIds": resistances,
                    "relevantKeyLevelIds": [zone_id],
                    "crossedUnconfirmedSupportIds": [],
                    "crossedUnconfirmedResistanceIds": [zone_id] if crossed else [],
                    "actionableFvgIds": [], "actionableBullishFvgIds": [],
                    "actionableBearishFvgIds": [], "liquidityVoidIds": [],
                    "dormantImbalanceIds": [],
                },
                "1h": {
                    "directionalSupportIds": [], "directionalResistanceIds": [],
                    "relevantKeyLevelIds": [], "crossedUnconfirmedSupportIds": [],
                    "crossedUnconfirmedResistanceIds": [], "actionableFvgIds": [],
                    "actionableBullishFvgIds": [], "actionableBearishFvgIds": [],
                    "liquidityVoidIds": [], "dormantImbalanceIds": [],
                },
            }
        },
    }


class FvgOriginCleanlinessTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TimeframeConfig(
            required_history_bars=7, atr_period=2, pivot_left=1, pivot_right=1,
            fvg_rvol_lookback=2,
        )

    def candidate(self, bars):
        analysis_time = bars[-1].close_time_ms + 1
        candidates = detect_raw_imbalance_candidates(
            bars, timeframe="15m", config=self.cfg, analysis_time_ms=analysis_time
        )
        a_time = bars[4].open_time_ms
        c_time = bars[6].open_time_ms
        return next(
            item for item in candidates
            if item.created_from_a_open_time_ms == a_time
            and item.created_from_c_open_time_ms == c_time
        )

    def test_pretraded_wick_is_creation_time_evidence_only(self):
        pre = self.candidate(fvg_series(pretraded=True))
        clean = self.candidate(fvg_series(pretraded=False))
        self.assertEqual(pre.origin_cleanliness, "PRETRADED")
        self.assertGreaterEqual(pre.origin_prior_wick_overlap_count, 1)
        self.assertGreater(pre.origin_prior_overlap_pct, 0.0)
        self.assertEqual(clean.origin_cleanliness, "CLEAN")
        self.assertEqual(clean.origin_prior_overlap_count, 0)
        self.assertEqual(clean.origin_prior_overlap_pct, 0.0)
        # Research evidence must not change the semantic classifier yet.
        self.assertEqual(
            classify_raw_imbalance(pre, config=self.cfg),
            classify_raw_imbalance(clean, config=self.cfg),
        )
        self.assertEqual(classify_raw_imbalance(clean, config=self.cfg), ImbalanceType.ACTIONABLE_FVG)

    def test_origin_evidence_is_stable_when_future_bars_are_appended(self):
        bars = fvg_series(pretraded=True)
        at_creation = bars[-1].close_time_ms + 1
        first = self.candidate(bars)
        future = bars + [candle(7, 108.0, 110.0, 107.0, 109.0, qv=150.0)]
        candidates = detect_raw_imbalance_candidates(
            future, timeframe="15m", config=self.cfg,
            analysis_time_ms=future[-1].close_time_ms + 1,
        )
        later = next(item for item in candidates if item.candidate_id == first.candidate_id)
        self.assertEqual(first.to_dict(), later.to_dict())
        self.assertLess(first.available_at_ms, future[-1].close_time_ms + 1)
        self.assertEqual(at_creation, first.available_at_ms)


class StructureInteractionTest(unittest.TestCase):
    def test_additive_entry_aliases_and_event_minutes(self):
        entry = row(0, 99.0, context="NEAREST", ref="r0")
        accepted = row(INTERVAL, 102.0, context="NEAREST", ref="r1")
        raw_by_ref = {"r0": raw("r0"), "r1": raw("r1", role="SUPPORT")}
        states, t0 = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        initial = t0["timeframes"]["15m"]
        self.assertEqual(initial["entryBarrierZoneId"], initial["zoneId"])
        self.assertEqual(initial["entryBarrierRole"], "RESISTANCE")
        self.assertEqual(initial["interactionState"], initial["state"])
        self.assertIsNone(initial["acceptedAtT15"])

        t15 = advance_structure_interaction(states, accepted, raw_by_ref=raw_by_ref)
        item = t15["timeframes"]["15m"]
        self.assertTrue(item["acceptedAtT15"])
        self.assertEqual(item["timeToAcceptanceMinutes"], 15)
        self.assertEqual(item["timeToTestMinutes"], 15)

    def test_persistence_and_transition_trajectory_are_causal(self):
        entry = row(0, 100.5, context="INSIDE", ref="r0")
        raw_by_ref = {
            "r0": raw("r0"), "r1": raw("r1", role="SUPPORT"),
            "r2": raw("r2", role="SUPPORT"), "r3": raw("r3"),
        }
        states, _ = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        t15 = advance_structure_interaction(
            states, row(INTERVAL, 102.0, context="NEAREST", ref="r1"), raw_by_ref=raw_by_ref
        )
        self.assertIsNone(t15["timeframes"]["15m"]["persistentAcceptance30"])
        t30 = advance_structure_interaction(
            states, row(2 * INTERVAL, 102.0, context="NEAREST", ref="r2"), raw_by_ref=raw_by_ref
        )
        item30 = t30["timeframes"]["15m"]
        self.assertTrue(item30["persistentAcceptance30"])
        self.assertEqual(item30["structureInteractionTrajectory"], "ACCEPTED_PERSISTENT")
        t45 = advance_structure_interaction(
            states, row(3 * INTERVAL, 99.0, context="NEAREST", ref="r3"), raw_by_ref=raw_by_ref
        )
        item45 = t45["timeframes"]["15m"]
        self.assertTrue(item45["acceptanceFailed"])
        self.assertEqual(item45["structureInteractionTrajectory"], "ACCEPTED_THEN_FAILED")
        self.assertEqual(item45["timeToFailedBreakMinutes"], 45)

    def test_persistence_through_t60_requires_all_exact_checkpoints(self):
        entry = row(0, 100.5, context="INSIDE", ref="r0")
        raw_by_ref = {"r0": raw("r0")}
        for index in range(1, 5):
            raw_by_ref[f"r{index}"] = raw(f"r{index}", role="SUPPORT")
        states, _ = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        latest = None
        for index in range(1, 5):
            latest = advance_structure_interaction(
                states,
                row(index * INTERVAL, 102.0, context="NEAREST", ref=f"r{index}"),
                raw_by_ref=raw_by_ref,
            )
        item = latest["timeframes"]["15m"]
        self.assertTrue(item["acceptedAtT15"])
        self.assertTrue(item["acceptedAtT30"])
        self.assertTrue(item["acceptedAtT60"])
        self.assertTrue(item["persistentAcceptance60"])

    def test_rejection_recovery_and_crossed_timestamp(self):
        entry = row(0, 100.5, context="INSIDE", ref="r0")
        raw_by_ref = {"r0": raw("r0"), "r1": raw("r1"), "r2": raw("r2", role="SUPPORT")}
        states, _ = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        rejected = advance_structure_interaction(
            states, row(INTERVAL, 99.0, context="NEAREST", ref="r1"), raw_by_ref=raw_by_ref
        )
        self.assertTrue(rejected["timeframes"]["15m"]["rejectedAtT15"])
        recovered = advance_structure_interaction(
            states, row(2 * INTERVAL, 102.0, context="NEAREST", ref="r2"), raw_by_ref=raw_by_ref
        )
        item = recovered["timeframes"]["15m"]
        self.assertTrue(item["rejectionRecovered"])
        self.assertEqual(item["structureInteractionTrajectory"], "REJECTED_THEN_RECOVERED")

        crossed_entry = row(0, 102.0, context="CROSSED", ref="r0")
        crossed_states, crossed = initialize_structure_interaction(
            crossed_entry, raw_by_ref={"r0": raw("r0", crossed=True)}
        )
        del crossed_states
        self.assertEqual(crossed["timeframes"]["15m"]["firstCrossedUnconfirmedAtMs"], 0)

    def test_legacy_structure_interaction_payload_remains_valid(self):
        entry = row(0, 100.5, context="INSIDE", ref="r0")
        _states, current = initialize_structure_interaction(entry, raw_by_ref={"r0": raw("r0")})
        legacy = copy.deepcopy(current)
        legacy["version"] = "1.0-research"
        added = {
            "entryBarrierZoneId", "entryBarrierRole", "entryBarrierLow", "entryBarrierHigh",
            "entryBarrierValidatedLow", "entryBarrierValidatedHigh",
            "entryBarrierStructuralImportance", "entryBarrierStructuralRelevance",
            "entryBarrierDirectionalState", "entryBarrierDistancePct", "entryBarrierDistanceAtr",
            "interactionState", "firstCrossedUnconfirmedAtMs", "timeToTestMinutes",
            "timeToAcceptanceMinutes", "timeToRejectionMinutes", "timeToFailedBreakMinutes",
            "acceptedAtT15", "acceptedAtT30", "acceptedAtT60", "rejectedAtT15",
            "rejectedAtT30", "rejectedAtT60", "persistentAcceptance30",
            "persistentAcceptance60", "persistentRejection30", "persistentRejection60",
            "acceptanceFailed", "rejectionRecovered", "structureInteractionTrajectory",
        }
        for item in legacy["timeframes"].values():
            for field in added:
                item.pop(field)
        validate_structure_interaction_snapshot(legacy, analysis_time_ms=0)

    def test_inside_key_resistance_then_close_below_is_rejection(self):
        entry = row(0, 100.5, context="INSIDE", ref="r0")
        next_row = row(INTERVAL, 99.0, context="NEAREST", ref="r1")
        raw_by_ref = {"r0": raw("r0"), "r1": raw("r1")}
        states, t0 = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        self.assertEqual(t0["timeframes"]["15m"]["state"], "TESTING")
        t15 = advance_structure_interaction(states, next_row, raw_by_ref=raw_by_ref)
        self.assertEqual(t15["timeframes"]["15m"]["state"], "REJECTED_BELOW")
        self.assertTrue(t15["timeframes"]["15m"]["everRejectedBelow"])
        self.assertEqual(t15["timeframes"]["15m"]["zoneId"], "z")

    def test_inside_resistance_then_close_above_is_acceptance(self):
        entry = row(0, 100.5, context="INSIDE", ref="r0")
        next_row = row(INTERVAL, 102.0, context="NEAREST", ref="r1")
        raw_by_ref = {"r0": raw("r0"), "r1": raw("r1", role="SUPPORT")}
        states, _ = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        t15 = advance_structure_interaction(states, next_row, raw_by_ref=raw_by_ref)
        item = t15["timeframes"]["15m"]
        self.assertEqual(item["state"], "ACCEPTED_ABOVE")
        self.assertTrue(item["everAcceptedAbove"])
        self.assertEqual(item["currentZoneRole"], "SUPPORT")

    def test_crossed_unconfirmed_then_close_below_is_failed_break(self):
        entry = row(0, 102.0, context="CROSSED", ref="r0")
        next_row = row(INTERVAL, 99.0, context="NEAREST", ref="r1")
        raw_by_ref = {"r0": raw("r0", crossed=True), "r1": raw("r1")}
        states, t0 = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        self.assertEqual(t0["timeframes"]["15m"]["state"], "CROSSED_UNCONFIRMED")
        t15 = advance_structure_interaction(states, next_row, raw_by_ref=raw_by_ref)
        self.assertEqual(t15["timeframes"]["15m"]["state"], "FAILED_BREAK")
        self.assertTrue(t15["timeframes"]["15m"]["everFailedBreak"])

    def test_legacy_semantic_count_without_crossed_zone_identity_is_unavailable(self):
        entry = row(0, 102.0, context="CROSSED", ref="r0")
        tf = entry["marketStructureSummary"]["semantic"]["15m"]
        tf.pop("crossedUnconfirmedResistances")
        tf.pop("crossedUnconfirmedSupports")
        raw_by_ref = {"r0": raw("r0", crossed=True)}
        _states, t0 = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        item = t0["timeframes"]["15m"]
        self.assertFalse(item["available"])
        self.assertEqual(item["state"], "UNAVAILABLE")
        self.assertEqual(item["missingReason"], "CROSSED_RESISTANCE_IDENTITIES_UNAVAILABLE")

    def test_anchor_zone_is_not_reselected_when_nearest_changes(self):
        entry = row(0, 99.0, context="NEAREST", zone_id="entry-zone", ref="r0")
        later = row(INTERVAL, 102.0, context="INSIDE", zone_id="new-nearest", ref="r1")
        raw_by_ref = {
            "r0": raw("r0", zone_id="entry-zone"),
            "r1": raw("r1", zone_id="new-nearest"),
        }
        states, t0 = initialize_structure_interaction(entry, raw_by_ref=raw_by_ref)
        self.assertEqual(t0["timeframes"]["15m"]["zoneId"], "entry-zone")
        t15 = advance_structure_interaction(states, later, raw_by_ref=raw_by_ref)
        self.assertEqual(t15["timeframes"]["15m"]["zoneId"], "entry-zone")
        self.assertEqual(t15["timeframes"]["15m"]["state"], "ACCEPTED_ABOVE")


if __name__ == "__main__":
    unittest.main()
