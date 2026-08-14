"""Regression gates for the additive downside corridor projection."""
from __future__ import annotations

import copy
import unittest

import main
from post_entry_research.collector import (
    _build_feature_row,
    validate_post_entry_feature_record,
)
from post_entry_research.downside_target_aware_structure import (
    DOWNSIDE_SUPPORT_SELECTOR_MAX_DISTANCE_PCT,
    DOWNSIDE_TARGET_LABELS,
    LEGACY_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
    PRE_TARGET_SCOPED_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
    build_downside_target_aware_structure,
    validate_downside_target_aware_structure,
)
from post_entry_research.scheduler import get_due_snapshot_obligations
from test_post_entry_stage4 import ENTRY, observation, repository_with_tracker, thresholds
from test_post_entry_stage4_hardening import timeline_result


def _support(zone_id, low, high, *, timeframe="15m", importance="HIGH"):
    return {
        "zoneId": zone_id,
        "low": low,
        "high": high,
        "validatedLow": low - 0.05,
        "validatedHigh": high + 0.05,
        "state": "RECLAIMED_SUPPORT",
        "activeRole": "SUPPORT",
        "directionalState": "SUPPORT",
        "currentPriceContext": "ROLE_INTACT",
        "structuralImportance": importance,
        "structuralRelevance": "ACTIVE",
        "touchCount": 4,
        "reactionCount": 3,
        "successfulReactionCount": 2,
        "roleFlipCount": 1,
        "firstConfirmedAtMs": ENTRY - 10_000,
        "timeframe": timeframe,
    }


def _bullish_fvg(imbalance_id, lower, upper, remaining_lower, remaining_upper):
    return {
        "imbalanceId": imbalance_id,
        "direction": "BULLISH",
        "lower": lower,
        "upper": upper,
        "remainingLower": remaining_lower,
        "remainingUpper": remaining_upper,
        "widthPct": (upper - lower) / lower * 100.0,
        "widthAtr": upper - lower,
        "lifecycleStatus": "PARTIALLY_MITIGATED",
        "relevanceStatus": "RELEVANT",
        "originCleanliness": "CLEAN",
        "originPriorOverlapPct": 10.0,
    }


def _sell_pool(pool_id, low, high, *, timeframe="15m", status="RECLAIMED"):
    return {
        "liquidityPoolId": pool_id,
        "timeframe": timeframe,
        "side": "SELL_SIDE",
        "low": low,
        "high": high,
        "center": (low + high) / 2.0,
        "status": status,
        "touchCount": 5,
        "sweepCount": 2,
        "reclaimCount": 1,
        "takenCount": 0,
        "lastTouchAtMs": ENTRY - 3_000,
        "lastSweepAtMs": ENTRY - 2_000,
        "lastReclaimAtMs": ENTRY - 1_000,
        "takenAtMs": None,
        "priceRelation": "ABOVE_POOL",
        "currentContext": "ABOVE_POOL",
        # These intentionally reference a different analysis price. The
        # downside projection must discard and recompute them from entry=100.
        "distancePct": 999.0,
        "distanceAtr": 999.0,
    }


def downside_shadow():
    supports15 = [
        _support("S-ENTRY", 99.7, 100.2),
        _support("S-1", 98.8, 99.2),
        _support("S-2", 97.8, 98.2),
    ]
    supports1h = [_support("S-5", 94.8, 95.2, timeframe="1h", importance="KEY")]
    fvgs15 = [
        _bullish_fvg("BF-1", 98.8, 99.5, 98.9, 99.4),
        # Original gap reaches -1%, remaining gap does not. It enters at -2%.
        _bullish_fvg("BF-2", 97.4, 99.5, 97.5, 98.4),
    ]
    fvgs1h = [_bullish_fvg("BF-5", 94.6, 95.4, 94.7, 95.2)]
    pools15 = [
        _sell_pool("L-1", 98.9, 99.3),
        _sell_pool("L-3", 96.8, 97.2, status="SWEPT"),
    ]
    pools1h = [_sell_pool("L-5", 94.7, 95.3, timeframe="1h", status="TAKEN")]

    def timeframe(reference_atr, supports, fvgs, pools):
        return {
            "referenceAtr": reference_atr,
            "supportResistance": {
                "zones": supports,
                "semantic": {
                    "directionalSupports": [item["zoneId"] for item in supports],
                },
            },
            "imbalance": {
                "all": fvgs,
                "actionableFvgs": [item["imbalanceId"] for item in fvgs],
            },
            "liquidity": {
                "pools": pools,
                "sellSidePools": [item["liquidityPoolId"] for item in pools],
            },
        }

    return {
        "marketStructure": {
            "analysisTimeMs": ENTRY,
            "integrationProjection": {"historyCoverageThroughMs": ENTRY},
            "timeframes": {
                "15m": timeframe(1.0, supports15, fvgs15, pools15),
                "1h": timeframe(2.0, supports1h, fvgs1h, pools1h),
            },
        },
        "marketStructureStatus": "AVAILABLE",
        "marketStructureQualityReasons": [],
        "marketStructureError": None,
    }


class DownsideTargetAwareContractTest(unittest.TestCase):
    def setUp(self):
        self.value = build_downside_target_aware_structure(
            downside_shadow(), entry_price=100.0, direction="LONG"
        )

    def test_all_three_raw_families_are_persisted_per_corridor(self):
        self.assertEqual(tuple(self.value["targets"]), DOWNSIDE_TARGET_LABELS)
        expected = {
            "minus1pct": (["S-ENTRY", "S-1"], ["BF-1"], ["L-1"]),
            "minus2pct": (["S-ENTRY", "S-1", "S-2"], ["BF-1", "BF-2"], ["L-1"]),
            "minus3pct": (["S-ENTRY", "S-1", "S-2"], ["BF-1", "BF-2"], ["L-1", "L-3"]),
            "minus5pct": (["S-ENTRY", "S-1", "S-2", "S-5"], ["BF-1", "BF-2", "BF-5"], ["L-1", "L-3", "L-5"]),
        }
        for label, (support_ids, fvg_ids, pool_ids) in expected.items():
            target = self.value["targets"][label]
            with self.subTest(target=label):
                self.assertEqual(
                    [item["zoneId"] for item in target["support"]["levels"]],
                    support_ids,
                )
                self.assertEqual(
                    [item["imbalanceId"] for item in target["bullishFvg"]["levels"]],
                    fvg_ids,
                )
                self.assertEqual(
                    [item["liquidityPoolId"] for item in target["sellSideLiquidity"]["levels"]],
                    pool_ids,
                )
                self.assertEqual(
                    target["rawDownsideStructureCount"],
                    len(support_ids) + len(fvg_ids) + len(pool_ids),
                )
                self.assertEqual(target["firstDownsideLevel"]["type"], "SUPPORT")
                self.assertEqual(target["firstDownsideLevel"]["id"], "S-ENTRY")
                self.assertEqual(target["firstDownsideLevel"]["distancePct"], 0.0)
                self.assertEqual(
                    target["firstDownsideLevel"]["state"], "RECLAIMED_SUPPORT"
                )

    def test_remaining_gap_controls_membership_and_pool_distance_uses_entry(self):
        minus1 = self.value["targets"]["minus1pct"]
        minus2 = self.value["targets"]["minus2pct"]
        self.assertNotIn(
            "BF-2", [item["imbalanceId"] for item in minus1["bullishFvg"]["levels"]]
        )
        self.assertIn(
            "BF-2", [item["imbalanceId"] for item in minus2["bullishFvg"]["levels"]]
        )
        pool = minus1["sellSideLiquidity"]["levels"][0]
        self.assertAlmostEqual(pool["distancePct"], 0.7)
        self.assertAlmostEqual(pool["distanceAtr"], 0.7)
        self.assertEqual(pool["lastReclaimAtMs"], ENTRY - 1_000)

    def test_nearest_selector_stays_at_three_while_corridor_reaches_target(self):
        target = self.value["targets"]["minus5pct"]
        self.assertEqual(target["support"]["count15m"], 3)
        self.assertEqual(target["support"]["count1h"], 1)
        self.assertNotIn(
            "S-5", self.value["supportSelector"]["candidateZoneIdsInOrder"]
        )
        self.assertEqual(
            self.value["supportSelector"]["maxDistancePct"],
            DOWNSIDE_SUPPORT_SELECTOR_MAX_DISTANCE_PCT,
        )
        self.assertEqual(
            target["supportCorridorSelector"]["maxDistancePct"], 5.0
        )
        self.assertEqual(
            target["supportCorridorSelector"]["candidateZoneIdsInOrder"],
            ["S-ENTRY", "S-1", "S-2", "S-5"],
        )
        self.assertEqual(
            [
                self.value["targets"][label]["supportCorridorSelector"]
                ["maxDistancePct"]
                for label in DOWNSIDE_TARGET_LABELS
            ],
            [1.0, 2.0, 3.0, 5.0],
        )
        taken = next(
            item for item in target["sellSideLiquidity"]["levels"]
            if item["liquidityPoolId"] == "L-5"
        )
        self.assertEqual(taken["status"], "TAKEN")

    def test_liquidity_first_does_not_mislabel_context_as_structural_relevance(self):
        shadow = downside_shadow()
        for timeframe in ("15m", "1h"):
            sr = shadow["marketStructure"]["timeframes"][timeframe][
                "supportResistance"
            ]
            for zone in sr["zones"]:
                zone["activeRole"] = "RESISTANCE"
                zone["state"] = "ACTIVE_RESISTANCE"
            shadow["marketStructure"]["timeframes"][timeframe]["imbalance"][
                "actionableFvgs"
            ] = []
        projected = build_downside_target_aware_structure(
            shadow, entry_price=100.0, direction="LONG"
        )
        first = projected["targets"]["minus1pct"]["firstDownsideLevel"]
        self.assertEqual(first["type"], "SELL_SIDE_LIQUIDITY")
        self.assertEqual(first["state"], "RECLAIMED")
        self.assertIsNone(first["structuralRelevance"])

    def test_canonical_selector_ignores_legacy_list_and_keeps_pending_roles(self):
        shadow = downside_shadow()
        sr = shadow["marketStructure"]["timeframes"]["15m"][
            "supportResistance"
        ]
        sr["semantic"]["directionalSupports"] = []
        sr["zones"][0]["directionalState"] = "CONTESTED"
        sr["zones"][1]["directionalState"] = "UNRESOLVED"

        projected = build_downside_target_aware_structure(
            shadow, entry_price=100.0, direction="LONG"
        )

        self.assertEqual(
            projected["supportSelector"]["candidateZoneIdsInOrder"],
            ["S-ENTRY", "S-1", "S-2"],
        )
        self.assertEqual(
            [
                item["zoneId"]
                for item in projected["targets"]["minus1pct"]["support"]["levels"]
            ],
            ["S-ENTRY", "S-1"],
        )

    def test_future_support_is_excluded_by_selector_availability(self):
        shadow = downside_shadow()
        sr = shadow["marketStructure"]["timeframes"]["15m"][
            "supportResistance"
        ]
        sr["zones"][0]["firstConfirmedAtMs"] = ENTRY + 1

        projected = build_downside_target_aware_structure(
            shadow, entry_price=100.0, direction="LONG"
        )

        self.assertNotIn(
            "S-ENTRY", projected["supportSelector"]["candidateZoneIdsInOrder"]
        )
        self.assertEqual(
            [
                item["zoneId"]
                for item in projected["targets"]["minus1pct"]["support"]["levels"]
            ],
            ["S-1"],
        )

    def test_legacy_one_point_zero_record_remains_readable(self):
        legacy = copy.deepcopy(self.value)
        legacy["version"] = LEGACY_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION
        legacy.pop("supportSelector")
        for target in legacy["targets"].values():
            target.pop("supportCorridorSelector")
        validate_downside_target_aware_structure(
            legacy, entry_price=100.0, direction="LONG"
        )

    def test_one_point_one_global_selector_record_remains_readable(self):
        previous = copy.deepcopy(self.value)
        previous["version"] = (
            PRE_TARGET_SCOPED_DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION
        )
        for target in previous["targets"].values():
            target.pop("supportCorridorSelector")
        minus5 = previous["targets"]["minus5pct"]
        minus5["support"]["levels"] = [
            item for item in minus5["support"]["levels"]
            if item["zoneId"] != "S-5"
        ]
        minus5["support"]["count1h"] -= 1
        minus5["support"]["totalCount"] -= 1
        minus5["rawDownsideStructureCount"] -= 1
        validate_downside_target_aware_structure(
            previous, entry_price=100.0, direction="LONG"
        )

    def test_validator_rejects_count_geometry_first_and_cross_target_tampering(self):
        mutations = []
        wrong_count = copy.deepcopy(self.value)
        wrong_count["targets"]["minus3pct"]["rawDownsideStructureCount"] += 1
        mutations.append(wrong_count)

        wrong_geometry = copy.deepcopy(self.value)
        wrong_geometry["targets"]["minus1pct"]["bullishFvg"]["levels"][0][
            "remainingUpper"
        ] = 98.0
        mutations.append(wrong_geometry)

        wrong_first = copy.deepcopy(self.value)
        wrong_first["targets"]["minus1pct"]["firstDownsideLevel"]["id"] = "L-1"
        mutations.append(wrong_first)

        lost_level = copy.deepcopy(self.value)
        family = lost_level["targets"]["minus2pct"]["support"]
        family["levels"] = [
            item for item in family["levels"] if item["zoneId"] != "S-1"
        ]
        family["count15m"] -= 1
        family["totalCount"] -= 1
        lost_level["targets"]["minus2pct"]["rawDownsideStructureCount"] -= 1
        mutations.append(lost_level)

        wrong_selector = copy.deepcopy(self.value)
        wrong_selector["supportSelector"]["candidateZoneIdsInOrder"] = ["S-2"]
        mutations.append(wrong_selector)

        wrong_selected = copy.deepcopy(self.value)
        wrong_selected["supportSelector"]["selectedSupportId"] = "S-2"
        mutations.append(wrong_selected)

        wrong_corridor = copy.deepcopy(self.value)
        wrong_corridor["targets"]["minus5pct"]["supportCorridorSelector"][
            "candidateZoneIdsInOrder"
        ].remove("S-5")
        mutations.append(wrong_corridor)

        for mutated in mutations:
            with self.subTest(), self.assertRaises((TypeError, ValueError)):
                validate_downside_target_aware_structure(
                    mutated, entry_price=100.0, direction="LONG"
                )


class DownsideTargetAwarePersistenceTest(unittest.TestCase):
    def test_feature_row_persists_downside_without_changing_raw_artifact(self):
        obligation = get_due_snapshot_obligations(repository_with_tracker(), ENTRY)[0]
        row, raw = _build_feature_row(
            obligation,
            observation("TESTUSDT", ENTRY, market_structure=downside_shadow()),
            observation_source="POINT_IN_TIME_FETCH",
            thresholds=thresholds(),
        )
        self.assertIn("targetAwareStructure", row["features"])
        self.assertIn("downsideTargetAwareStructure", row["features"])
        validate_post_entry_feature_record(row)
        self.assertNotIn("downsideTargetAwareStructure", raw["data"])

        legacy = copy.deepcopy(row)
        legacy["features"].pop("downsideTargetAwareStructure")
        validate_post_entry_feature_record(legacy)

    def test_history_persistence_binds_both_corridors_to_lifecycle_entry(self):
        item = timeline_result()
        item.update(downside_shadow())
        item["signalDirection"] = "LONG"
        item["signalPrice"] = 110.0
        persisted = main.build_persistent_historical_result(item, entry_price=100.0)
        self.assertEqual(persisted["targetAwareStructure"]["entryPrice"], 100.0)
        self.assertEqual(
            persisted["downsideTargetAwareStructure"]["entryPrice"], 100.0
        )
        self.assertNotIn("timeframes", persisted["marketStructure"])

    def test_partial_state_does_not_claim_complete_downside_corridor(self):
        shadow = downside_shadow()
        shadow["marketStructureStatus"] = "PARTIAL"
        self.assertIsNone(
            build_downside_target_aware_structure(shadow, entry_price=100.0)
        )


if __name__ == "__main__":
    unittest.main()
