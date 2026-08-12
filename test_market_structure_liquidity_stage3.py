import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

import main
from market_structure_projection import MARKET_STRUCTURE_FULL_HISTORY_SCOPE
from post_entry_research.analysis_lab.registry import FEATURE_REGISTRY
from post_entry_research.collector import validate_market_structure_raw_record
from post_entry_research.deltas import build_delta_window, extract_numeric_delta_values
from post_entry_research.market_structure_snapshot import (
    LEGACY_POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
    build_market_structure_raw_record,
    build_market_structure_ref,
    build_post_entry_market_structure_summary,
    validate_post_entry_market_structure_summary,
)
from post_entry_research.transitions import build_transitions, extract_raw_active_sets


class LiquidityStage3IntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = (
            Path(__file__).resolve().parent
            / "validation_data/KOMAUSDT_2026-07-27_2026-08-10"
        )
        cls.candles_15m = json.loads(
            (base / "KOMAUSDT_binance_futures_15m_raw.json").read_text(encoding="utf-8")
        )
        cls.candles_1h = json.loads(
            (base / "KOMAUSDT_binance_futures_1h_raw.json").read_text(encoding="utf-8")
        )
        cls.cutoff = 1_786_320_000_000
        cls.shadow = main.build_market_structure_shadow_from_history(
            cls.candles_15m,
            cls.candles_1h,
            cls.cutoff,
            float(cls.candles_15m[-1][4]),
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        cls.summary = build_post_entry_market_structure_summary(cls.shadow)
        cls.raw = build_market_structure_raw_record(
            symbol="KOMAUSDT",
            analysis_time_ms=cls.cutoff,
            shadow=cls.shadow,
            config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )

    def test_int_liq_01_engine_output_namespace(self):
        for timeframe in ("15m", "1h"):
            tf = self.shadow["marketStructure"]["timeframes"][timeframe]
            self.assertIn("liquidity", tf)
            self.assertIn("pools", tf["liquidity"])
            self.assertIn("recentEvents", tf["liquidity"])
            self.assertNotEqual(tf["liquidity"], tf["supportResistance"])

    def test_int_liq_02_compact_persistence(self):
        validate_market_structure_raw_record(self.raw)
        liquidity = self.raw["data"]["summary"]["semantic"]["15m"]["liquidity"]
        self.assertEqual(
            set(liquidity["nearestBuySideLiquidity"]),
            {
                "poolId", "side", "low", "high", "distanceAtr", "status",
                "touchCount", "sweepCount", "reclaimCount",
            },
        )
        self.assertEqual(
            set(liquidity["latestBuySideSweepReclaim"]),
            {
                "eventId", "poolId", "eventType", "side", "eventTimeMs",
                "wickExtensionAtr", "closeRelation",
            },
        )
        self.assertEqual(
            liquidity["latestBuySideSweepReclaim"]["eventType"], "SWEEP_RECLAIM"
        )

    def test_int_liq_03_no_full_pool_history_persisted(self):
        encoded = json.dumps(self.raw, sort_keys=True, separators=(",", ":"))
        self.assertNotIn('"pools"', encoded)
        self.assertNotIn('"recentEvents"', encoded)
        self.assertNotIn('"sourcePivotIds"', encoded)
        self.assertNotIn('"events"', encoded)

    def test_int_liq_04_projection_size_bounded(self):
        full_bytes = len(json.dumps(
            self.shadow["marketStructure"], sort_keys=True, separators=(",", ":")
        ).encode())
        compact_bytes = len(json.dumps(
            self.raw, sort_keys=True, separators=(",", ":")
        ).encode())
        self.assertGreater(full_bytes, 4_000_000)
        self.assertLess(compact_bytes, 50_000)
        self.assertLess(compact_bytes * 100, full_bytes)

    def test_int_liq_05_analysis_lab_feature_registry(self):
        required = {
            "liquidity.buySideDistanceAtr15m",
            "liquidity.sellSideDistanceAtr15m",
            "liquidity.buySideDistanceAtr1h",
            "liquidity.sellSideDistanceAtr1h",
            "liquidity.buySideSweep15m",
            "liquidity.sellSideSweep1h",
            "liquidity.buySideReclaim15m",
            "liquidity.sellSideReclaim1h",
            "liquidity.barsSinceBuySideSweep15m",
            "liquidity.barsSinceSellSideSweep1h",
            "liquidity.buySideSweepCountDelta",
            "liquidity.sellSideReclaimCountDelta",
        }
        self.assertTrue(required.issubset(FEATURE_REGISTRY))
        self.assertTrue(all(
            FEATURE_REGISTRY[name].family == "MARKET_STRUCTURE_LIQUIDITY"
            for name in required
        ))

    def test_int_liq_06_numeric_delta_extraction(self):
        previous_summary = copy.deepcopy(self.summary)
        current_summary = copy.deepcopy(self.summary)
        previous_liquidity = previous_summary["semantic"]["15m"]["liquidity"]
        current_liquidity = current_summary["semantic"]["15m"]["liquidity"]
        previous_liquidity["buySideLiquidityDistanceAtr"] = 1.25
        current_liquidity["buySideLiquidityDistanceAtr"] = 0.75
        previous_liquidity["buySideSweepCount"] = 3
        current_liquidity["buySideSweepCount"] = 5
        previous = {"features": {"scores": {}}, "marketStructureSummary": previous_summary}
        current = {"features": {"scores": {}}, "marketStructureSummary": current_summary}
        values = extract_numeric_delta_values(current)
        self.assertEqual(values["buySideLiquidityDistanceAtr15m"], 0.75)
        delta = build_delta_window(current, previous)
        self.assertEqual(delta["buySideLiquidityDistanceAtr15m"], -0.5)
        self.assertEqual(delta["buySideSweepCount15m"], 2.0)

    def test_int_liq_07_transition_extraction(self):
        previous_summary = copy.deepcopy(self.summary)
        current_summary = copy.deepcopy(self.summary)
        prev_liq = previous_summary["semantic"]["15m"]["liquidity"]
        curr_liq = current_summary["semantic"]["15m"]["liquidity"]
        prev_liq["buySideLiquidityDistanceAtr"] = 1.5
        curr_liq["buySideLiquidityDistanceAtr"] = 0.8
        curr_liq["latestBuySideSweep"]["eventId"] += ":new"
        curr_liq["latestBuySideSweepReclaim"]["eventId"] += ":new"

        def row(snapshot_id, summary):
            return {
                "pathSnapshotId": snapshot_id,
                "marketStructureRef": None,
                "features": {
                    "trend1h": "BULLISH", "setupType": "BREAKOUT",
                    "opportunityType": "CONTINUATION",
                },
                "scannerEligibilityAtTime": {
                    "passesPriceGate": True, "passesAtrPctGate": True,
                    "passesRvolGate": True, "passesNormalizedMoveGate": True,
                    "oiWindowUsable": True, "passesCommonFilters": True,
                },
                "marketStructureSummary": summary,
                "qualityByFamily": {
                    "marketStructure15m": "COMPLETE",
                    "marketStructure1h": "COMPLETE",
                },
            }

        transition = build_transitions(
            row("current", current_summary), row("previous", previous_summary), raw_by_ref={}
        )["marketStructure"]["15m"]
        self.assertTrue(transition["liquidityPoolApproached"])
        self.assertTrue(transition["buySideSweep"])
        self.assertTrue(transition["buySideReclaim"])
        self.assertEqual(
            transition["liquidityEvents"],
            ["LIQUIDITY_POOL_APPROACHED", "BUY_SIDE_SWEEP", "BUY_SIDE_RECLAIM"],
        )

    def test_int_liq_08_lifecycle_initial_snapshot(self):
        item = {
            "marketStructure": self.shadow["marketStructure"],
            "marketStructureStatus": self.shadow["marketStructureStatus"],
            "marketStructureQualityReasons": self.shadow["marketStructureQualityReasons"],
            "marketStructureError": self.shadow["marketStructureError"],
        }
        snapshot = main.build_initial_snapshot(item)
        persisted = snapshot["marketStructure"]
        self.assertIn("liquidity", persisted["summary"]["semantic"]["15m"])
        self.assertNotIn("timeframes", persisted)
        self.assertLessEqual(
            persisted["summary"]["semantic"]["15m"]["liquidity"]
            ["latestBuySideSweep"]["eventTimeMs"],
            self.cutoff,
        )

    def test_int_liq_09_post_entry_t240_history_bound(self):
        first = datetime(2026, 8, 8, 20, 45, tzinfo=timezone.utc)
        last = datetime(2026, 8, 8, 21, 0, tzinfo=timezone.utc)
        context = SimpleNamespace(effective_times_utc=(first, last))
        _start, end = main.market_structure_batch_history_bounds(context)
        self.assertEqual(
            end,
            int(last.timestamp() * 1000) + 240 * 60_000,
        )

    def test_int_liq_10_stale_history_guard(self):
        stale_shadow = main.build_market_structure_shadow_from_history(
            self.candles_15m[:-1], self.candles_1h, self.cutoff,
            float(self.candles_15m[-1][4]),
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        stale = build_market_structure_raw_record(
            symbol="KOMAUSDT", analysis_time_ms=self.cutoff,
            shadow=stale_shadow, config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        with self.assertRaisesRegex(ValueError, "historyCoverageThroughMs"):
            validate_market_structure_raw_record(stale)

    def test_int_liq_11_ref_binds_schema_version(self):
        common = {
            "engine_version": "1.5.0",
            "projection_version": "2.1-shadow",
            "history_scope": MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        }
        old = build_market_structure_ref(
            "cfg", "KOMAUSDT", self.cutoff, schema_version="1.8", **common
        )
        new = build_market_structure_ref(
            "cfg", "KOMAUSDT", self.cutoff, schema_version="1.10", **common
        )
        self.assertNotEqual(old, new)
        self.assertIn(":1.10:", new)
        self.assertIn(":1.14:", self.raw["marketStructureRef"])

    def test_int_liq_11b_previous_liquidity_summary_remains_readable(self):
        summary = copy.deepcopy(self.raw["data"]["summary"])
        summary["summaryVersion"] = "3.0-semantic-liquidity"
        active_fields = {
            "nearestActiveSupport", "nearestActiveResistance",
            "activeSupportDistanceAtr", "activeResistanceDistanceAtr",
            "insideActiveSupport", "insideActiveResistance",
            "activeSupportCount", "activeResistanceCount",
        }
        for timeframe in ("15m", "1h"):
            for field in active_fields:
                del summary["semantic"][timeframe][field]
        validate_post_entry_market_structure_summary(summary)

    def test_int_liq_11c_previous_active_summary_remains_readable(self):
        summary = copy.deepcopy(self.raw["data"]["summary"])
        summary["summaryVersion"] = "3.1-semantic-active-nearest"
        validate_post_entry_market_structure_summary(summary)

    def test_int_liq_boundary_rounding_preserves_directional_relation(self):
        summary = copy.deepcopy(self.raw["data"]["summary"])
        semantic = summary["semantic"]["15m"]
        support = semantic["nearestDirectionalSupport"]
        support["distanceAtr"] = 2e-14
        support["distancePct"] = 2e-14
        support["priceRelation"] = "ABOVE"
        semantic["directionalSupportDistanceAtr"] = 2e-14
        semantic["insideDirectionalSupport"] = True
        validate_post_entry_market_structure_summary(summary)

    def test_int_liq_11c_previous_active_raw_remains_readable(self):
        raw = copy.deepcopy(self.raw)
        raw["data"]["summary"]["summaryVersion"] = "3.1-semantic-active-nearest"
        for timeframe in ("15m", "1h"):
            del raw["data"]["transitionSets"][timeframe]["activeSupportIds"]
            del raw["data"]["transitionSets"][timeframe]["activeResistanceIds"]
        raw["marketStructureRef"] = build_market_structure_ref(
            raw["configHash"], raw["symbol"], raw["analysisTimeMs"],
            engine_version=raw["engineVersion"],
            schema_version=raw["schemaVersion"],
            projection_version=raw["data"]["projectionVersion"],
            history_scope=raw["data"]["historyScope"],
        )
        validate_market_structure_raw_record(raw)

    def test_int_liq_11d_active_selector_integrity_mutations_are_rejected(self):
        def negative_distance(summary):
            summary["nearestActiveSupport"]["distanceAtr"] = -1.0
            summary["activeSupportDistanceAtr"] = -1.0
            summary["insideActiveSupport"] = False

        mutations = {
            "distance": lambda s: s.__setitem__("activeSupportDistanceAtr", 123.0),
            "inside": lambda s: s.__setitem__("insideActiveSupport", not s["insideActiveSupport"]),
            "count": lambda s: s.__setitem__("activeSupportCount", 0),
            "roleSwap": lambda s: s.__setitem__(
                "nearestActiveSupport", copy.deepcopy(s["nearestActiveResistance"])
            ),
            "negativeDistance": negative_distance,
            "nullPriceRelation": lambda s: s["nearestActiveSupport"].__setitem__(
                "priceRelation", None
            ),
            "relationDistanceMismatch": lambda s: s["nearestDirectionalSupport"].__setitem__(
                "priceRelation", "INSIDE"
            ),
            "negativeDistancePct": lambda s: s["nearestDirectionalSupport"].__setitem__(
                "distancePct", -1.0
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                raw = copy.deepcopy(self.raw)
                mutate(raw["data"]["summary"]["semantic"]["15m"])
                with self.assertRaises(ValueError):
                    validate_market_structure_raw_record(raw)

    def test_int_liq_11e_raw_summary_and_transition_sets_are_bound(self):
        def remove_nearest(raw, selector_field, id_field):
            zone_id = raw["data"]["summary"]["semantic"]["15m"][selector_field]["zoneId"]
            raw["data"]["transitionSets"]["15m"][id_field].remove(zone_id)

        def replace_active_ids(raw):
            identifiers = raw["data"]["transitionSets"]["15m"]["activeSupportIds"]
            raw["data"]["transitionSets"]["15m"]["activeSupportIds"] = [
                f"fake:{index:03d}" for index in range(len(identifiers))
            ]

        mutations = {
            "activeCountMismatch": lambda r: r["data"]["summary"]["semantic"]["15m"].__setitem__(
                "activeSupportCount",
                r["data"]["summary"]["semantic"]["15m"]["activeSupportCount"] + 1,
            ),
            "activeNearestMissing": lambda r: remove_nearest(
                r, "nearestActiveSupport", "activeSupportIds"
            ),
            "directionalNearestMissing": lambda r: remove_nearest(
                r, "nearestDirectionalSupport", "directionalSupportIds"
            ),
            "fakeActiveIds": replace_active_ids,
            "actionableUnionMismatch": lambda r: r["data"]["transitionSets"]["15m"].__setitem__(
                "actionableFvgIds", []
            ),
            "nearestBullishFvgMissing": lambda r: r["data"]["summary"]["semantic"]["15m"]["imbalance"]["nearestBullishFvg"].__setitem__(
                "imbalanceId", "fake:fvg"
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                raw = copy.deepcopy(self.raw)
                mutate(raw)
                with self.assertRaises(ValueError):
                    validate_market_structure_raw_record(raw)

    def test_int_liq_11f_explicit_empty_active_sets_do_not_fallback(self):
        raw = copy.deepcopy(self.raw)
        for timeframe in ("15m", "1h"):
            raw["data"]["transitionSets"][timeframe]["activeSupportIds"] = []
            raw["data"]["transitionSets"][timeframe]["activeResistanceIds"] = []
        extracted = extract_raw_active_sets(raw)
        self.assertEqual(extracted["15m"]["activeSupportIds"], set())
        self.assertEqual(extracted["15m"]["activeResistanceIds"], set())
        self.assertTrue(extracted["15m"]["directionalSupportIds"])

    def test_int_liq_11g_imbalance_and_liquidity_integrity_mutations_are_rejected(self):
        def imbalance(raw):
            return raw["data"]["summary"]["semantic"]["15m"]["imbalance"]

        def liquidity(raw):
            return raw["data"]["summary"]["semantic"]["15m"]["liquidity"]

        mutations = {
            "wrongDirection": lambda r: imbalance(r)["nearestBullishFvg"].__setitem__(
                "direction", "BEARISH"
            ),
            "summaryDistanceMismatch": lambda r: imbalance(r).__setitem__(
                "nearestBullishRemainingDistanceAtr", 999.0
            ),
            "insideMismatch": lambda r: imbalance(r).__setitem__(
                "insideBullishActionableFvg",
                not imbalance(r)["insideBullishActionableFvg"],
            ),
            "negativeRemainingDistance": lambda r: imbalance(r)["nearestBullishFvg"].__setitem__(
                "remainingDistanceAtr", -1.0
            ),
            "liquidityDistanceMismatch": lambda r: liquidity(r).__setitem__(
                "buySideLiquidityDistanceAtr", 999.0
            ),
            "liquidityEventSideMismatch": lambda r: liquidity(r)["latestBuySideSweep"].__setitem__(
                "side", "SELL_SIDE"
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                raw = copy.deepcopy(self.raw)
                mutate(raw)
                with self.assertRaises(ValueError):
                    validate_market_structure_raw_record(raw)

    def test_int_liq_11h_explicit_null_active_selector_is_preserved(self):
        shadow = copy.deepcopy(self.shadow)
        sr = shadow["marketStructure"]["timeframes"]["15m"]["supportResistance"]
        self.assertIsNotNone(sr["nearestSupport"])
        sr["nearestActiveSupport"] = None
        sr["semantic"]["nearestActiveSupport"] = None
        summary = build_post_entry_market_structure_summary(shadow)
        self.assertIsNone(summary["semantic"]["15m"]["nearestActiveSupport"])
        self.assertIsNone(summary["semantic"]["15m"]["activeSupportDistanceAtr"])

    def test_int_liq_11i_cross_version_deltas_and_set_diffs_do_not_mix_basis(self):
        current_summary = copy.deepcopy(self.raw["data"]["summary"])
        previous_summary = copy.deepcopy(current_summary)
        previous_summary["summaryVersion"] = "3.0-semantic-liquidity"
        for timeframe in ("15m", "1h"):
            for field in (
                "nearestActiveSupport", "nearestActiveResistance",
                "activeSupportDistanceAtr", "activeResistanceDistanceAtr",
                "insideActiveSupport", "insideActiveResistance",
                "activeSupportCount", "activeResistanceCount",
            ):
                del previous_summary["semantic"][timeframe][field]
        row = lambda summary: {
            "features": {"scores": {}}, "marketStructureSummary": summary,
        }
        delta = build_delta_window(row(current_summary), row(previous_summary))
        self.assertIsNone(delta["supportDistanceAtr15m"])
        self.assertIsNone(delta["resistanceDistanceAtr1h"])
        self.assertEqual(delta["directionalSupportDistanceAtr15m"], 0.0)

        previous_raw = copy.deepcopy(self.raw)
        previous_raw["engineVersion"] = previous_raw["data"]["engineVersion"] = "1.5.2"
        previous_raw["schemaVersion"] = previous_raw["data"]["schemaVersion"] = "1.10"
        previous_raw["data"]["summary"]["summaryVersion"] = "3.1-semantic-active-nearest"
        for timeframe in ("15m", "1h"):
            del previous_raw["data"]["transitionSets"][timeframe]["activeSupportIds"]
            del previous_raw["data"]["transitionSets"][timeframe]["activeResistanceIds"]
        previous_raw["marketStructureRef"] = build_market_structure_ref(
            previous_raw["configHash"], previous_raw["symbol"], previous_raw["analysisTimeMs"],
            engine_version=previous_raw["engineVersion"],
            schema_version=previous_raw["schemaVersion"],
            projection_version=previous_raw["data"]["projectionVersion"],
            history_scope=previous_raw["data"]["historyScope"],
        )
        validate_market_structure_raw_record(previous_raw)
        self.assertNotEqual(previous_raw["marketStructureRef"], self.raw["marketStructureRef"])

        def transition_row(snapshot_id, raw, summary):
            return {
                "pathSnapshotId": snapshot_id,
                "marketStructureRef": raw["marketStructureRef"],
                "features": {
                    "trend1h": "BULLISH", "setupType": "BREAKOUT",
                    "opportunityType": "CONTINUATION",
                },
                "scannerEligibilityAtTime": {
                    "passesPriceGate": True, "passesAtrPctGate": True,
                    "passesRvolGate": True, "passesNormalizedMoveGate": True,
                    "oiWindowUsable": True, "passesCommonFilters": True,
                },
                "marketStructureSummary": summary,
                "qualityByFamily": {
                    "marketStructure15m": "COMPLETE", "marketStructure1h": "COMPLETE",
                },
            }

        previous_row = transition_row(
            "previous", previous_raw, previous_raw["data"]["summary"]
        )
        current_row = transition_row("current", self.raw, current_summary)
        transition = build_transitions(
            current_row, previous_row,
            raw_by_ref={
                previous_raw["marketStructureRef"]: previous_raw,
                self.raw["marketStructureRef"]: self.raw,
            },
        )
        for timeframe in ("15m", "1h"):
            self.assertEqual(
                transition["rawSetDiff"][timeframe]["zones"],
                {"added": [], "removed": [], "persisted": sorted(
                    set(self.raw["data"]["transitionSets"][timeframe]["directionalSupportIds"])
                    | set(self.raw["data"]["transitionSets"][timeframe]["directionalResistanceIds"])
                )},
            )

    def test_int_liq_12_schema_compatibility(self):
        legacy = copy.deepcopy(self.raw)
        legacy["data"]["artifactProjection"] = LEGACY_POST_ENTRY_MARKET_STRUCTURE_PROJECTION
        summary = legacy["data"]["summary"]
        summary["summaryVersion"] = "2.1-semantic"
        active_fields = {
            "nearestActiveSupport", "nearestActiveResistance",
            "activeSupportDistanceAtr", "activeResistanceDistanceAtr",
            "insideActiveSupport", "insideActiveResistance",
            "activeSupportCount", "activeResistanceCount",
        }
        for timeframe in ("15m", "1h"):
            del summary["semantic"][timeframe]["liquidity"]
            for field in active_fields:
                del summary["semantic"][timeframe][field]
            del legacy["data"]["transitionSets"][timeframe]["activeSupportIds"]
            del legacy["data"]["transitionSets"][timeframe]["activeResistanceIds"]
        legacy["marketStructureRef"] = build_market_structure_ref(
            legacy["configHash"], legacy["symbol"], legacy["analysisTimeMs"],
            engine_version=legacy["engineVersion"],
            projection_version=legacy["data"]["projectionVersion"],
            history_scope=legacy["data"]["historyScope"],
        )
        validate_post_entry_market_structure_summary(summary)
        validate_market_structure_raw_record(legacy)


if __name__ == "__main__":
    unittest.main()
