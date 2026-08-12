import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main
from market_structure_projection import MARKET_STRUCTURE_FULL_HISTORY_SCOPE
from post_entry_research.analysis_lab.registry import FEATURE_REGISTRY
from post_entry_research.deltas import extract_numeric_delta_values
from post_entry_research.market_structure_snapshot import (
    build_market_structure_raw_record,
    build_market_structure_ref,
    build_post_entry_market_structure_summary,
    market_structure_summary_from_raw_record,
    validate_post_entry_market_structure_summary,
)
from post_entry_research.collector import validate_market_structure_raw_record
from post_entry_research.transitions import _timeframe_transition, extract_raw_active_sets


class MarketStructureV134BacktestSemanticsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = Path(__file__).resolve().parent / "validation_data" / "KOMAUSDT_2026-07-27_2026-08-10"
        cls.candles_15m = json.loads(
            (base / "KOMAUSDT_binance_futures_15m_raw.json").read_text(encoding="utf-8")
        )
        cls.candles_1h = json.loads(
            (base / "KOMAUSDT_binance_futures_1h_raw.json").read_text(encoding="utf-8")
        )
        cls.cutoff = 1_786_320_000_000
        cls.reference_price = float(cls.candles_15m[-1][4])

    def shadow(self, scope):
        return main.build_market_structure_shadow_from_history(
            self.candles_15m, self.candles_1h, self.cutoff,
            self.reference_price, history_scope=scope,
        )

    def test_full_history_preserves_v134_structural_memory(self):
        full = self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        rolling = main.build_market_structure_shadow_from_history(
            self.candles_15m, self.candles_1h, self.cutoff, self.reference_price,
        )
        full_tf = full["marketStructure"]["timeframes"]
        rolling_tf = rolling["marketStructure"]["timeframes"]
        self.assertEqual(full["marketStructure"]["integrationProjection"]["historyBars"], {
            "15m": 1344, "1h": 336,
        })
        self.assertEqual(
            full["marketStructure"]["integrationProjection"]["historyScope"],
            MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        self.assertEqual(len(full_tf["15m"]["supportResistance"]["zones"]), 99)
        self.assertEqual(len(full_tf["15m"]["supportResistance"]["historicalKeyLevels"]), 47)
        self.assertEqual(len(full_tf["15m"]["supportResistance"]["relevantKeyLevels"]), 3)
        self.assertEqual(len(full_tf["15m"]["imbalance"]["dormantImbalances"]), 20)
        self.assertEqual(len(full_tf["1h"]["imbalance"]["liquidityVoids"]), 3)
        self.assertGreater(
            len(full_tf["15m"]["supportResistance"]["zones"]),
            len(rolling_tf["15m"]["supportResistance"]["zones"]),
        )

    def test_semantic_v2_summary_matches_directional_and_imbalance_namespaces(self):
        shadow = self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        summary = build_post_entry_market_structure_summary(shadow)
        validate_post_entry_market_structure_summary(summary)
        semantic_15m = summary["semantic"]["15m"]
        raw_15m = shadow["marketStructure"]["timeframes"]["15m"]
        raw_support = raw_15m["supportResistance"]["nearestDirectionalSupport"]
        raw_active_support = raw_15m["supportResistance"]["nearestActiveSupport"]
        self.assertEqual(summary["summaryVersion"], "3.4-semantic-sr-decision")
        self.assertEqual(summary["15m"], summary["legacy"]["15m"])
        self.assertEqual(
            semantic_15m["nearestDirectionalSupport"]["zoneId"], raw_support,
        )
        self.assertEqual(
            semantic_15m["nearestActiveSupport"]["zoneId"], raw_active_support,
        )
        self.assertEqual(
            semantic_15m["activeSupportCount"],
            len(raw_15m["supportResistance"]["activeSupports"]),
        )
        self.assertAlmostEqual(
            semantic_15m["directionalSupportDistanceAtr"],
            next(
                zone["distanceAtr"]
                for zone in raw_15m["supportResistance"]["zones"]
                if zone["zoneId"] == raw_support
            ),
        )
        self.assertEqual(semantic_15m["relevantKeyLevelCount"], 3)
        self.assertEqual(semantic_15m["imbalance"]["dormantImbalanceCount"], 20)
        self.assertIn("structuralImportance", semantic_15m["nearestDirectionalSupport"])
        self.assertIn("validatedLow", semantic_15m["nearestDirectionalSupport"])
        self.assertIn("roleFlipCount", semantic_15m["nearestDirectionalSupport"])

    def test_deltas_and_analysis_registry_use_semantic_paths(self):
        summary = build_post_entry_market_structure_summary(
            self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        )
        row = {"features": {"scores": {}}, "marketStructureSummary": summary}
        values = extract_numeric_delta_values(row)
        self.assertEqual(
            values["supportDistanceAtr15m"],
            summary["semantic"]["15m"]["activeSupportDistanceAtr"],
        )
        self.assertEqual(
            values["directionalSupportDistanceAtr15m"],
            summary["semantic"]["15m"]["directionalSupportDistanceAtr"],
        )
        self.assertEqual(
            FEATURE_REGISTRY["supportDistanceAtr15m"].path,
            "feature.marketStructureSummary.semantic.15m.activeSupportDistanceAtr",
        )
        self.assertEqual(
            FEATURE_REGISTRY["directionalSupportDistanceAtr15m"].path,
            "feature.marketStructureSummary.semantic.15m.directionalSupportDistanceAtr",
        )

    def test_active_and_directional_transitions_are_not_conflated(self):
        previous_summary = build_post_entry_market_structure_summary(
            self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        )
        current_summary = copy.deepcopy(previous_summary)
        active = current_summary["semantic"]["15m"]["nearestActiveSupport"]
        self.assertIsNotNone(active)
        active["state"] = (
            "RECLAIMED_SUPPORT"
            if active["state"] != "RECLAIMED_SUPPORT"
            else "ACTIVE_SUPPORT"
        )
        current_summary["semantic"]["15m"]["insideActiveSupport"] = not bool(
            previous_summary["semantic"]["15m"]["insideActiveSupport"]
        )
        previous = {
            "marketStructureSummary": previous_summary,
            "qualityByFamily": {"marketStructure15m": "COMPLETE"},
        }
        current = {
            "marketStructureSummary": current_summary,
            "qualityByFamily": {"marketStructure15m": "COMPLETE"},
        }
        transition = _timeframe_transition(previous, current, "15m")
        self.assertTrue(transition["nearestSupportState"]["changed"])
        self.assertTrue(transition["insideSupport"]["changed"])
        self.assertFalse(transition["nearestDirectionalSupportState"]["changed"])
        self.assertFalse(transition["insideDirectionalSupport"]["changed"])
        self.assertIn("relevantKeyLevelCount15m", FEATURE_REGISTRY)
        self.assertIn("liquidityVoidCount1h", FEATURE_REGISTRY)

    def test_backtest_history_pagination_is_fixed_range_and_deduplicated(self):
        interval_rows = {
            "15m": [
                [0, "1", "1", "1", "1", "1", 899_999, "1"],
                [900_000, "1", "1", "1", "1", "1", 1_799_999, "1"],
            ],
            "1h": [[0, "1", "1", "1", "1", "1", 3_599_999, "1"]],
        }

        def fake_get_json(_base, _path, params):
            return copy.deepcopy(interval_rows[params["interval"]])

        with patch("main.get_json", side_effect=fake_get_json):
            history = main.get_market_structure_backtest_history(
                "TESTUSDT", 0, 3_600_000
            )
        self.assertEqual(history["historyScope"], MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        self.assertEqual(len(history["15m"]), 2)
        self.assertEqual(len(history["1h"]), 1)

    def test_batch_history_bounds_include_complete_post_entry_horizon(self):
        first = datetime(2026, 8, 8, 20, 45, tzinfo=timezone.utc)
        last = datetime(2026, 8, 8, 21, 0, tzinfo=timezone.utc)
        context = SimpleNamespace(effective_times_utc=(first, last))
        start_ms, end_ms = main.market_structure_batch_history_bounds(context)
        self.assertEqual(
            start_ms,
            int(first.timestamp() * 1000) - 30 * 86_400_000,
        )
        self.assertEqual(
            end_ms,
            int(last.timestamp() * 1000)
            + main.POST_ENTRY_CONFIG.horizon_minutes * 60_000,
        )

    def test_stale_full_history_is_explicitly_partial(self):
        stale = main.build_market_structure_shadow_from_history(
            self.candles_15m[:-1], self.candles_1h,
            self.cutoff, self.reference_price,
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        self.assertEqual(stale["marketStructureStatus"], "PARTIAL")
        self.assertIn(
            "MARKET_STRUCTURE_HISTORY_STALE",
            stale["marketStructureQualityReasons"],
        )
        self.assertLess(
            stale["marketStructure"]["integrationProjection"]["historyCoverageThroughMs"],
            self.cutoff,
        )

    def test_persistent_raw_record_is_compact_and_transition_complete(self):
        shadow = self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        raw_record = build_market_structure_raw_record(
            symbol="KOMAUSDT", analysis_time_ms=self.cutoff,
            shadow=shadow, config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        validate_market_structure_raw_record(raw_record)
        full_bytes = len(json.dumps(
            shadow["marketStructure"], sort_keys=True, separators=(",", ":")
        ).encode())
        compact_bytes = len(json.dumps(
            raw_record, sort_keys=True, separators=(",", ":")
        ).encode())
        self.assertGreater(full_bytes, 3_000_000)
        self.assertLess(compact_bytes, 50_000)
        self.assertLess(compact_bytes * 50, full_bytes)
        self.assertNotIn("timeframes", raw_record["data"])
        self.assertEqual(
            market_structure_summary_from_raw_record(raw_record),
            build_post_entry_market_structure_summary(shadow),
        )
        sets = extract_raw_active_sets(raw_record)
        self.assertTrue(sets["15m"]["activeSupportIds"])
        self.assertTrue(sets["15m"]["directionalSupportIds"])
        self.assertEqual(
            sets["15m"]["activeSupportIds"],
            set(raw_record["data"]["transitionSets"]["15m"]["activeSupportIds"]),
        )
        self.assertEqual(
            sets["15m"]["relevantKeyLevelIds"],
            set(raw_record["data"]["transitionSets"]["15m"]["relevantKeyLevelIds"]),
        )

    def test_ref_binds_engine_projection_and_history_scope(self):
        common = (main.MARKET_STRUCTURE_CONFIG.config_hash(), "KOMAUSDT", self.cutoff)
        rolling = build_market_structure_ref(
            *common, engine_version="1.3.5", projection_version="2.1-shadow",
            history_scope="ROLLING_WINDOW",
        )
        full = build_market_structure_ref(
            *common, engine_version="1.3.5", projection_version="2.1-shadow",
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        self.assertNotEqual(rolling, full)
        self.assertIn(MARKET_STRUCTURE_FULL_HISTORY_SCOPE, full)

    def test_lifecycle_initial_snapshot_does_not_copy_full_v134_state(self):
        shadow = self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        item = {
            "marketStructure": shadow["marketStructure"],
            "marketStructureStatus": shadow["marketStructureStatus"],
            "marketStructureQualityReasons": shadow["marketStructureQualityReasons"],
            "marketStructureError": shadow["marketStructureError"],
        }
        snapshot = main.build_initial_snapshot(item)
        persisted = snapshot["marketStructure"]
        self.assertNotIn("timeframes", persisted)
        self.assertEqual(persisted["artifactProjection"], "POST_ENTRY_RESEARCH_COMPACT_V2")
        self.assertEqual(persisted["summary"]["summaryVersion"], "3.4-semantic-sr-decision")
        # Additive pre-entry H1/H2 fields are persisted with the bounded summary.
        self.assertLess(len(json.dumps(snapshot, separators=(",", ":")).encode()), 52_000)

    def test_entry_snapshot_telemetry_is_complete_and_decision_neutral(self):
        shadow = self.shadow(MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        baseline = build_post_entry_market_structure_summary(shadow)
        enriched = build_post_entry_market_structure_summary(
            shadow, include_telemetry=True,
        )
        validate_post_entry_market_structure_summary(enriched)

        for timeframe in ("15m", "1h"):
            base_semantic = baseline["semantic"][timeframe]
            enriched_semantic = enriched["semantic"][timeframe]
            for selector in (
                "nearestActiveSupport", "nearestActiveResistance",
                "nearestDirectionalSupport", "nearestDirectionalResistance",
            ):
                self.assertEqual(base_semantic[selector], enriched_semantic[selector])

            telemetry = enriched_semantic["telemetry"]
            raw_tf = shadow["marketStructure"]["timeframes"][timeframe]
            self.assertEqual(
                len(telemetry["levels"]),
                len(raw_tf["supportResistance"]["zones"]),
            )
            self.assertEqual(
                len(telemetry["fvgCandidates"]),
                len(raw_tf["imbalance"]["rawCandidates"]),
            )
            self.assertIn("supportCountWithin0_5Pct", telemetry["corridor"])
            self.assertTrue(all(
                "directionalExclusionReasons" in level
                for level in telemetry["levels"]
            ))
            self.assertTrue(all(
                "classificationExclusionReasons" in candidate
                for candidate in telemetry["fvgCandidates"]
            ))

        raw_record = build_market_structure_raw_record(
            symbol="KOMAUSDT", analysis_time_ms=self.cutoff, shadow=shadow,
            config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
            include_telemetry=True,
        )
        validate_market_structure_raw_record(raw_record)
        self.assertTrue(
            raw_record["data"]["projectionVersion"].endswith("+entry-telemetry")
        )
        self.assertTrue(
            raw_record["data"]["summary"]["semantic"]["15m"]
            ["telemetry"]["fvgCandidates"]
        )


if __name__ == "__main__":
    unittest.main()
