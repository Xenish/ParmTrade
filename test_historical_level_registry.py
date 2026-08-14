import copy
import json
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch

import main
from market_structure.role_lifecycle_kernel import RoleLifecycleKernel
from market_structure_research.config import DEFAULT_RESEARCH_CONFIG
from market_structure_research.export import flatten_market_structure_research_row
from market_structure_research.historical_level_registry import (
    HistoricalLevelRegistryCache,
    build_historical_level_registry,
    merge_recent_snapshot_with_historical_registry,
)


HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
BASE = Path(__file__).resolve().parent


def raw_candles(count, *, start_ms=0, interval_ms=HOUR_MS):
    rows = []
    for index in range(count):
        open_time = start_ms + index * interval_ms
        center = 100.0 + (index % 16 - 8) * 0.2
        rows.append([
            open_time,
            str(center),
            str(center + 1.0),
            str(center - 1.0),
            str(center + 0.1),
            "1",
            open_time + interval_ms - 1,
            "1",
            1,
            "1",
            "0.5",
            "0",
        ])
    return rows


def empty_snapshot():
    return {
        "analysisTimeMs": 100 * DAY_MS,
        "timeframes": {
            "15m": {"pivots": [], "supportResistance": {"zones": []}},
            "1h": {"pivots": [], "supportResistance": {"zones": []}},
        },
    }


def registry_payload(zones, *, pivots=(), analysis_time_ms=100 * DAY_MS):
    return {
        "registryVersion": "1.0",
        "status": "AVAILABLE",
        "analysisTimeMs": analysis_time_ms,
        "historyStartMs": analysis_time_ms - 180 * DAY_MS,
        "historyEndMs": analysis_time_ms,
        "historyCandleCount1h": 180 * 24,
        "levelCount1h": len(zones),
        "cacheHit": False,
        "snapshot": {
            "analysisTimeMs": analysis_time_ms,
            "timeframes": {
                "1h": {
                    "pivots": list(pivots),
                    "supportResistance": {"zones": list(zones)},
                },
            },
        },
        "decisionImpact": "SHADOW_ONLY",
        "productionConsumersAllowed": False,
    }


def old_reclaimed_support(now, entry_price=100.0):
    origin = now - 55 * DAY_MS
    transition = now - 2 * DAY_MS
    pivot_id = "1h:HIGH:old-memory"
    return {
        "zoneId": "000-historical-old-memory",
        "timeframe": "1h",
        "pivotIds": [pivot_id],
        "originKind": "HIGH",
        "state": "RECLAIMED_SUPPORT",
        "activeRole": "SUPPORT",
        "directionalState": "CONTESTED",
        "semanticClass": "VALIDATED",
        "structuralImportance": "HIGH",
        "low": entry_price * 0.999,
        "high": entry_price * 1.001,
        "center": entry_price,
        "referenceAtr": entry_price * 0.01,
        "firstConfirmedAtMs": origin,
        "validatedAtMs": origin + HOUR_MS,
        "touchCount": 1,
        "reactionCount": 0,
        "successfulReactionCount": 0,
        "breakCount": 1,
        "reclaimCount": 0,
        "roleFlipCount": 1,
        "lastRoleFlipTimeMs": transition,
        "lastTouchTimeMs": origin + DAY_MS,
        "lastBreakTimeMs": transition,
        "lastReclaimTimeMs": None,
        "structuralEvents": [
            {
                "event": "RESISTANCE_TOUCH_STARTED",
                "confirmedAtMs": origin + DAY_MS,
            },
            {"event": "RESISTANCE_BREAK", "confirmedAtMs": transition},
            {
                "event": "ROLE_FLIPPED_TO_SUPPORT",
                "confirmedAtMs": transition,
            },
        ],
        "reactionHistory": [],
        "currentReaction": None,
        "researchLevelSource": "HISTORICAL_LEVEL_REGISTRY",
        "historicalRegistryVersion": "1.0",
    }


class HistoricalLevelRegistryTest(unittest.TestCase):
    def test_registry_only_acquisition_fetches_extended_1h_not_15m_or_4h(self):
        calls = []

        def fetch(_symbol, timeframe, start_ms, end_ms):
            calls.append((timeframe, start_ms, end_ms))
            return []

        registry_only = replace(
            DEFAULT_RESEARCH_CONFIG,
            historical_structure_context_enabled=False,
            macro_structure_memory_enabled=False,
            role_lifecycle_research_enabled=False,
            shadow_directional_v2_enabled=False,
            historical_level_registry_enabled=True,
        )
        main.MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE.clear()
        with patch(
            "main.get_market_structure_candle_range", side_effect=fetch
        ):
            result = main.get_market_structure_backtest_history(
                "TEST",
                200 * DAY_MS,
                231 * DAY_MS,
                research_config=registry_only,
            )
        self.assertEqual([item[0] for item in calls], ["15m", "1h", "1h"])
        self.assertEqual(
            set(result["researchAcquisitionByTimeframe"]), {"1h"}
        )

    def test_builder_is_strictly_point_in_time_and_rejects_internal_gaps(self):
        candles = raw_candles(72)
        analysis_time_ms = candles[48][6] + 1
        result = build_historical_level_registry(
            candles, analysis_time_ms=analysis_time_ms
        )
        self.assertEqual(result["historyCandleCount1h"], 49)
        self.assertLessEqual(result["historyEndMs"], analysis_time_ms)

        gapped = candles[:20] + candles[21:49]
        with self.assertRaisesRegex(ValueError, "contiguous"):
            build_historical_level_registry(
                gapped, analysis_time_ms=analysis_time_ms
            )

    def test_cache_reuses_only_the_same_completed_candle_prefix(self):
        cache = HistoricalLevelRegistryCache(max_entries=2)
        candles = raw_candles(48)
        first = cache.get_or_build(
            candles, analysis_time_ms=49 * HOUR_MS
        )
        second = cache.get_or_build(
            candles, analysis_time_ms=49 * HOUR_MS + 15 * 60_000
        )
        self.assertFalse(first["cacheHit"])
        self.assertTrue(second["cacheHit"])
        self.assertEqual(
            first["candleFingerprint"], second["candleFingerprint"]
        )
        self.assertEqual(second["analysisTimeMs"], 49 * HOUR_MS + 15 * 60_000)

    def test_merge_deduplicates_exact_id_and_shared_pivot_registry_first(self):
        native = empty_snapshot()
        native["timeframes"]["1h"]["supportResistance"]["zones"] = [
            {"zoneId": "exact", "pivotIds": ["p1"]},
            {"zoneId": "recent-shared", "pivotIds": ["p2"]},
            {"zoneId": "recent-only", "pivotIds": ["p3"]},
        ]
        historical = registry_payload([
            {"zoneId": "exact", "pivotIds": ["p1"]},
            {"zoneId": "old-shared", "pivotIds": ["p2"]},
            {"zoneId": "old-only", "pivotIds": ["p0"]},
        ])
        original = copy.deepcopy(native)
        merged, audit = merge_recent_snapshot_with_historical_registry(
            native, historical
        )
        identifiers = {
            item["zoneId"]
            for item in merged["timeframes"]["1h"]["supportResistance"]["zones"]
        }
        self.assertEqual(
            identifiers, {"exact", "old-shared", "old-only", "recent-only"}
        )
        self.assertEqual(native, original)
        self.assertEqual(audit["exactIdDedupZoneIds"], ["exact"])
        self.assertEqual(
            audit["sharedPivotDedupRecentZoneIds"], ["recent-shared"]
        )

    def test_55_day_reclaimed_support_reaches_kernel_when_native_cannot_see_it(self):
        now = 100 * DAY_MS
        zone = old_reclaimed_support(now)
        merged, audit = merge_recent_snapshot_with_historical_registry(
            empty_snapshot(), registry_payload([zone], analysis_time_ms=now)
        )
        kernel = RoleLifecycleKernel.evaluate_snapshot(
            merged, analysis_time_ms=now, entry_price=100.0
        )
        selected = kernel["selector"]["selectedSupport"]
        self.assertEqual(selected["zoneId"], zone["zoneId"])
        self.assertEqual(selected["roleLifecycleStage"], "NEW_ROLE_UNCONFIRMED")
        self.assertEqual(selected["roleEpisodeOrigin"], "ROLE_FLIP")
        self.assertTrue(selected["historicalRoleEpisode"])
        self.assertTrue(selected["availabilityTimestampKnown"])
        self.assertTrue(selected["availableAtAnalysis"])
        self.assertEqual(
            selected["researchLevelSource"], "HISTORICAL_LEVEL_REGISTRY"
        )
        self.assertEqual(audit["historicalOnlyZoneIds"], [zone["zoneId"]])

    def test_main_keeps_native_contract_stable_and_exports_registry_source(self):
        source = BASE / "validation_data" / "KOMAUSDT_2026-07-27_2026-08-10"
        candles_15m = json.loads(
            (source / "KOMAUSDT_binance_futures_15m_raw.json").read_text()
        )
        candles_1h = json.loads(
            (source / "KOMAUSDT_binance_futures_1h_raw.json").read_text()
        )
        cutoff = min(candles_15m[-1][6], candles_1h[-1][6]) + 1
        candles_15m = [item for item in candles_15m if item[6] < cutoff]
        candles_1h = [item for item in candles_1h if item[6] < cutoff]
        entry = float(candles_15m[-1][4])
        zone = old_reclaimed_support(cutoff, entry)
        pivot = {
            "pivotId": zone["pivotIds"][0],
            "pivotTimeMs": cutoff - 56 * DAY_MS,
        }
        registry = registry_payload(
            [zone], pivots=[pivot], analysis_time_ms=cutoff
        )
        without_registry = replace(
            DEFAULT_RESEARCH_CONFIG,
            historical_level_registry_enabled=False,
        )
        baseline = main.build_market_structure_shadow_from_history(
            candles_15m, candles_1h, cutoff, entry,
            research_config=without_registry,
        )
        with patch.object(
            main.HISTORICAL_LEVEL_REGISTRY_CACHE,
            "get_or_build",
            return_value=copy.deepcopy(registry),
        ):
            observed = main.build_market_structure_shadow_from_history(
                candles_15m, candles_1h, cutoff, entry,
                macro_candles_1h=candles_1h,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(observed["marketStructure"], baseline["marketStructure"])
        self.assertEqual(
            observed["marketStructureRolePolicy"],
            baseline["marketStructureRolePolicy"],
        )
        research = observed["marketStructureResearch"]
        self.assertEqual(
            research["historicalLevelRegistry"]["coverageClassification"],
            "FULL_POLICY_LOOKBACK",
        )
        self.assertTrue(
            research["historicalLevelRegistry"]["absenceInterpretable"]
        )
        levels = research["roleLifecycleContext"]["levels"]
        old = next(item for item in levels if item["zoneId"] == zone["zoneId"])
        self.assertEqual(old["roleLifecycleStage"], "NEW_ROLE_UNCONFIRMED")
        self.assertEqual(old["researchLevelSource"], "HISTORICAL_LEVEL_REGISTRY")
        row = flatten_market_structure_research_row({
            "signalId": "S",
            "symbol": "TEST",
            "signalTimeMs": cutoff,
            "signalPrice": entry,
            "marketStructureResearch": research,
        })
        self.assertEqual(
            row["nearestGeometricSupportLevelSource"],
            "HISTORICAL_LEVEL_REGISTRY",
        )

    def test_registry_failure_is_partial_research_and_native_fail_open(self):
        source = BASE / "validation_data" / "KOMAUSDT_2026-07-27_2026-08-10"
        candles_15m = json.loads(
            (source / "KOMAUSDT_binance_futures_15m_raw.json").read_text()
        )
        candles_1h = json.loads(
            (source / "KOMAUSDT_binance_futures_1h_raw.json").read_text()
        )
        cutoff = min(candles_15m[-1][6], candles_1h[-1][6]) + 1
        candles_15m = [item for item in candles_15m if item[6] < cutoff]
        candles_1h = [item for item in candles_1h if item[6] < cutoff]
        entry = float(candles_15m[-1][4])
        without_registry = replace(
            DEFAULT_RESEARCH_CONFIG,
            historical_level_registry_enabled=False,
        )
        baseline = main.build_market_structure_shadow_from_history(
            candles_15m, candles_1h, cutoff, entry,
            research_config=without_registry,
        )
        with patch.object(
            main.HISTORICAL_LEVEL_REGISTRY_CACHE,
            "get_or_build",
            side_effect=RuntimeError("registry defect"),
        ):
            observed = main.build_market_structure_shadow_from_history(
                candles_15m, candles_1h, cutoff, entry,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(observed["marketStructure"], baseline["marketStructure"])
        self.assertEqual(
            observed["marketStructureRolePolicy"],
            baseline["marketStructureRolePolicy"],
        )
        research = observed["marketStructureResearch"]
        self.assertEqual(research["status"], "PARTIAL")
        self.assertEqual(
            research["historicalLevelRegistry"]["status"],
            "ERROR_NATIVE_FALLBACK",
        )
        self.assertIn(
            "registry defect", research["historicalLevelRegistry"]["error"]
        )


if __name__ == "__main__":
    unittest.main()
