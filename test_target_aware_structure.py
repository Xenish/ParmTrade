"""Regression gates for entry-relative MarketStructure corridor persistence."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

import main
from market_structure_projection import (
    MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
    resolve_entity_list,
)
from post_entry_research.acquisition import PostEntryMarketDataProvider
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.collector import (
    FEATURE_PATH_FILENAME,
    OBSERVATION_TIMELINE_REUSE,
    PostEntryGroupWorkItem,
    _build_feature_row,
    fetch_post_entry_group,
    project_timeline_result_to_observation,
    run_post_entry_collection_pass,
    validate_post_entry_feature_record,
)
from post_entry_research.scheduler import get_due_snapshot_obligations
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.target_aware_structure import (
    LEGACY_TARGET_AWARE_STRUCTURE_VERSION,
    TARGET_LABELS,
    build_target_aware_structure,
    validate_target_aware_structure,
)
from test_post_entry_stage4 import ENTRY, observation, repository_with_tracker, thresholds
from test_post_entry_stage4_hardening import available_ms_shadow, timeline_result


def _zone(zone_id, low, high, *, importance="MEDIUM", state="ACTIVE"):
    return {
        "zoneId": zone_id,
        "low": low,
        "high": high,
        "validatedLow": low,
        "validatedHigh": high,
        "state": state,
        "directionalState": "RESISTANCE",
        "currentPriceContext": "ABOVE_PRICE",
        "structuralImportance": importance,
        "structuralRelevance": "RELEVANT",
        "touchCount": 1,
        "reactionCount": 1,
        "successfulReactionCount": 1,
        "roleFlipCount": 0,
    }


def _fvg(imbalance_id, lower, upper, remaining_lower, remaining_upper, *, direction="BEARISH"):
    return {
        "imbalanceId": imbalance_id,
        "direction": direction,
        "lower": lower,
        "upper": upper,
        "remainingLower": remaining_lower,
        "remainingUpper": remaining_upper,
        "widthPct": (upper - lower) / lower * 100.0,
        "widthAtr": upper - lower,
        "lifecycleStatus": "ACTIVE",
        "relevanceStatus": "ACTIONABLE",
        "originCleanliness": "CLEAN",
        "originPriorOverlapPct": 0.0,
    }


def synthetic_shadow():
    zones15 = [
        _zone("R-ENTRY", 99.7, 100.2, importance="HIGH"),
        _zone("R-1", 100.8, 101.2, importance="KEY"),
    ]
    zones1h = [
        _zone("R-2", 101.5, 102.0, importance="MEDIUM"),
        _zone("R-5", 104.0, 105.0, importance="LOW"),
    ]
    fvgs15 = [
        _fvg("F-1", 100.4, 100.9, 100.6, 100.9),
        _fvg("F-BULL", 100.1, 100.5, 100.1, 100.5, direction="BULLISH"),
    ]
    # Original geometry intersects +1%, but remaining geometry starts at +1.5%.
    # This must not be treated as a +1% obstruction.
    fvgs1h = [
        _fvg("F-2", 100.2, 101.8, 101.5, 101.8),
        _fvg("F-5", 104.5, 105.1, 104.5, 105.1),
    ]

    def timeframe(reference_atr, zones, fvgs):
        return {
            "referenceAtr": reference_atr,
            "supportResistance": {
                "zones": zones,
                "semantic": {
                    "directionalResistances": [item["zoneId"] for item in zones],
                },
            },
            "imbalance": {
                "all": fvgs,
                "actionableFvgs": [item["imbalanceId"] for item in fvgs],
            },
        }

    timeframe15 = timeframe(1.0, zones15, fvgs15)
    timeframe1h = timeframe(2.0, zones1h, fvgs1h)
    # HTF macro gaps retain their FVG membership while also being exposed
    # independently through the liquidity-void research view.
    timeframe1h["imbalance"]["liquidityVoids"] = ["F-2", "F-5"]
    return {
        "marketStructure": {
            "analysisTimeMs": ENTRY,
            "integrationProjection": {
                "historyCoverageThroughMs": ENTRY,
            },
            "timeframes": {
                "15m": timeframe15,
                "1h": timeframe1h,
            },
        },
        "marketStructureStatus": "AVAILABLE",
        "marketStructureQualityReasons": [],
        "marketStructureError": None,
    }


class TargetAwareCorridorContractTest(unittest.TestCase):
    def setUp(self):
        self.value = build_target_aware_structure(
            synthetic_shadow(), entry_price=100.0, direction="LONG"
        )

    def test_all_corridor_entities_counts_and_first_level_are_persisted(self):
        self.assertEqual(tuple(self.value["targets"]), TARGET_LABELS)
        expected = {
            "1pct": (["R-ENTRY", "R-1"], ["F-1"]),
            "2pct": (["R-ENTRY", "R-1", "R-2"], ["F-1", "F-2"]),
            "3pct": (["R-ENTRY", "R-1", "R-2"], ["F-1", "F-2"]),
            "5pct": (["R-ENTRY", "R-1", "R-2", "R-5"], ["F-1", "F-2", "F-5"]),
        }
        for label, (zone_ids, fvg_ids) in expected.items():
            target = self.value["targets"][label]
            with self.subTest(target=label):
                self.assertEqual(
                    [item["zoneId"] for item in target["resistance"]["levels"]],
                    zone_ids,
                )
                self.assertEqual(
                    [item["imbalanceId"] for item in target["bearishFvg"]["levels"]],
                    fvg_ids,
                )
                self.assertEqual(
                    target["rawObstructionCount"], len(zone_ids) + len(fvg_ids)
                )
                self.assertEqual(target["firstOpposingLevel"]["levelId"], "R-ENTRY")
                self.assertEqual(target["firstOpposingLevel"]["distancePct"], 0.0)

        expected_liquidity = {
            "1pct": [], "2pct": ["F-2"], "3pct": ["F-2"],
            "5pct": ["F-2", "F-5"],
        }
        for label, identifiers in expected_liquidity.items():
            family = self.value["targets"][label]["bearishLiquidityVoid"]
            self.assertEqual(
                [item["imbalanceId"] for item in family["levels"]], identifiers
            )
            self.assertEqual(family["count15m"], 0)
            self.assertEqual(family["count1h"], len(identifiers))

        # Overlapping FVG/liquidity views describe one physical obstruction.
        self.assertEqual(self.value["targets"]["2pct"]["rawObstructionCount"], 5)

        # Research policy remains downstream: no strongest/clustered choice is baked in.
        encoded = json.dumps(self.value, sort_keys=True)
        self.assertNotIn("strongest", encoded.lower())
        self.assertNotIn("clustered", encoded.lower())

    def test_remaining_fvg_geometry_controls_inclusion(self):
        one = self.value["targets"]["1pct"]["bearishFvg"]["levels"]
        two = self.value["targets"]["2pct"]["bearishFvg"]["levels"]
        self.assertNotIn("F-2", [item["imbalanceId"] for item in one])
        self.assertIn("F-2", [item["imbalanceId"] for item in two])

    def test_same_raw_state_is_projected_per_lifecycle_entry(self):
        later_entry = build_target_aware_structure(
            synthetic_shadow(), entry_price=100.75, direction="LONG"
        )
        self.assertNotEqual(
            self.value["targets"]["1pct"]["rawObstructionCount"],
            later_entry["targets"]["1pct"]["rawObstructionCount"],
        )
        self.assertEqual(later_entry["entryPrice"], 100.75)

    def test_partial_or_stale_market_structure_does_not_claim_complete_corridor(self):
        partial = synthetic_shadow()
        partial["marketStructureStatus"] = "PARTIAL"
        partial["marketStructureQualityReasons"] = ["MARKET_STRUCTURE_HISTORY_STALE"]
        self.assertIsNone(
            build_target_aware_structure(partial, entry_price=100.0)
        )

    def test_legacy_target_projection_remains_readable(self):
        legacy = copy.deepcopy(self.value)
        legacy["version"] = LEGACY_TARGET_AWARE_STRUCTURE_VERSION
        for target in legacy["targets"].values():
            target.pop("bearishLiquidityVoid")
        validate_target_aware_structure(
            legacy, entry_price=100.0, direction="LONG"
        )

    def test_builder_rejects_hidden_future_source_evidence(self):
        future_fvg = synthetic_shadow()
        future_fvg["marketStructure"]["timeframes"]["15m"]["imbalance"][
            "all"
        ][0]["availableAtMs"] = ENTRY + 1

        future_zone = synthetic_shadow()
        future_zone["marketStructure"]["timeframes"]["15m"][
            "supportResistance"
        ]["zones"][0]["lastUpdatedAtMs"] = ENTRY + 1

        future_coverage = synthetic_shadow()
        future_coverage["marketStructure"]["integrationProjection"][
            "historyCoverageThroughMs"
        ] = ENTRY + 1

        for mutated in (future_fvg, future_zone, future_coverage):
            with self.subTest(), self.assertRaises((TypeError, ValueError)):
                build_target_aware_structure(mutated, entry_price=100.0)

    def test_builder_and_feature_boundary_reject_future_alias_timestamps(self):
        for alias in ("confirmedAt", "firstSeenAt", "sourceBarCloseTime"):
            mutated = synthetic_shadow()
            mutated["marketStructure"]["timeframes"]["15m"][
                "supportResistance"
            ]["zones"][0][alias] = ENTRY + 1
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                build_target_aware_structure(mutated, entry_price=100.0)

        # Keep this canary independent from the native engine's current ability
        # to discover a zone in a particular synthetic price series.  The
        # boundary under test is the hidden timestamp alias, so use the stable
        # corridor fixture that is guaranteed to contain a zone.
        shadow = synthetic_shadow()
        zone = shadow["marketStructure"]["timeframes"]["15m"][
            "supportResistance"
        ]["zones"][0]
        zone["confirmedAt"] = ENTRY + 1
        obligation = get_due_snapshot_obligations(
            repository_with_tracker(), ENTRY
        )[0]
        with self.assertRaises(ValueError):
            _build_feature_row(
                obligation,
                observation("TESTUSDT", ENTRY, market_structure=shadow),
                observation_source="POINT_IN_TIME_FETCH",
                thresholds=thresholds(),
            )

    def test_validator_rejects_count_corridor_first_and_identity_tampering(self):
        mutations = []

        wrong_count = copy.deepcopy(self.value)
        wrong_count["targets"]["1pct"]["resistance"]["totalCount"] += 1
        mutations.append(wrong_count)

        outside = copy.deepcopy(self.value)
        outside["targets"]["1pct"]["resistance"]["levels"][0]["low"] = 102.0
        mutations.append(outside)

        wrong_first = copy.deepcopy(self.value)
        wrong_first["targets"]["1pct"]["firstOpposingLevel"]["levelId"] = "R-1"
        mutations.append(wrong_first)

        wrong_distance = copy.deepcopy(self.value)
        wrong_distance["targets"]["1pct"]["bearishFvg"]["levels"][0][
            "remainingDistancePct"
        ] += 0.01
        mutations.append(wrong_distance)

        for mutated in mutations:
            with self.subTest(), self.assertRaises((TypeError, ValueError)):
                validate_target_aware_structure(
                    mutated, entry_price=100.0, direction="LONG"
                )

        with self.assertRaises(ValueError):
            validate_target_aware_structure(
                self.value, entry_price=100.01, direction="LONG"
            )

    def test_validator_rejects_cross_target_loss_and_entity_drift(self):
        non_monotonic = copy.deepcopy(self.value)
        family = non_monotonic["targets"]["2pct"]["resistance"]
        family["levels"] = [
            item for item in family["levels"] if item["zoneId"] != "R-1"
        ]
        family["count15m"] -= 1
        family["totalCount"] -= 1
        non_monotonic["targets"]["2pct"]["rawObstructionCount"] -= 1

        drift = copy.deepcopy(self.value)
        level = next(
            item
            for item in drift["targets"]["2pct"]["resistance"]["levels"]
            if item["zoneId"] == "R-1"
        )
        level["low"] = 100.9
        level["distancePct"] = (100.9 - 100.0) / 100.0 * 100.0

        remaining_outside_original = copy.deepcopy(self.value)
        fvg = remaining_outside_original["targets"]["2pct"]["bearishFvg"][
            "levels"
        ][0]
        fvg["remainingUpper"] = fvg["upper"] + 0.01

        for mutated in (non_monotonic, drift, remaining_outside_original):
            with self.subTest(), self.assertRaises((TypeError, ValueError)):
                validate_target_aware_structure(
                    mutated, entry_price=100.0, direction="LONG"
                )


class TargetAwarePersistenceIntegrationTest(unittest.TestCase):
    def test_feature_guard_accepts_only_causal_target_fvg_remaining_fields(self):
        repository = repository_with_tracker()
        obligation = get_due_snapshot_obligations(repository, ENTRY)[0]
        row, _ = _build_feature_row(
            obligation,
            observation(
                "TESTUSDT", ENTRY, market_structure=available_ms_shadow()
            ),
            observation_source="POINT_IN_TIME_FETCH",
            thresholds=thresholds(),
        )
        # Force a corridor containing partially unfilled FVG geometry.  Before
        # this regression fix, the generic future-label guard rejected these
        # four causal fields solely because their names start with ``remaining``.
        row["features"]["targetAwareStructure"] = build_target_aware_structure(
            synthetic_shadow(), entry_price=100.0, direction="LONG"
        )
        validate_post_entry_feature_record(row)

        leaked = copy.deepcopy(row)
        leaked["features"]["scoreDetails"] = {"remainingLongMfePct": 1.0}
        with self.assertRaisesRegex(ValueError, "Future/result field"):
            validate_post_entry_feature_record(leaked)

    def test_point_fetch_feature_row_is_lifecycle_scoped_and_raw_stays_shared(self):
        repository = repository_with_tracker()
        obligation = get_due_snapshot_obligations(repository, ENTRY)[0]
        row, raw = _build_feature_row(
            obligation,
            observation(
                "TESTUSDT", ENTRY, market_structure=available_ms_shadow()
            ),
            observation_source="POINT_IN_TIME_FETCH",
            thresholds=thresholds(),
        )
        self.assertIn("targetAwareStructure", row["features"])
        validate_post_entry_feature_record(row)
        self.assertIsNotNone(raw)
        self.assertNotIn("targetAwareStructure", raw["data"])
        self.assertNotIn("timeframes", raw["data"])

        # Frozen pre-feature artifacts remain readable because the field is additive.
        legacy = copy.deepcopy(row)
        legacy["features"].pop("targetAwareStructure")
        validate_post_entry_feature_record(legacy)

    def test_t0_timeline_reuse_keeps_projection_after_full_state_is_compacted(self):
        item = timeline_result()
        item.update(available_ms_shadow())
        item["signalDirection"] = "LONG"
        item["signalPrice"] = 100.0

        persisted = main.build_persistent_historical_result(item)
        self.assertIn("targetAwareStructure", persisted)
        self.assertNotIn("timeframes", persisted["marketStructure"])
        validate_target_aware_structure(
            persisted["targetAwareStructure"], entry_price=100.0, direction="LONG"
        )

        projected = project_timeline_result_to_observation(
            persisted,
            analysis_time_ms=ENTRY,
            market_structure_config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        self.assertEqual(
            projected["derived"]["targetAwareStructure"],
            persisted["targetAwareStructure"],
        )

    def test_persistence_can_bind_continuation_to_original_lifecycle_entry(self):
        item = timeline_result()
        item.update(available_ms_shadow())
        item["signalDirection"] = "LONG"
        item["signalPrice"] = 110.0
        persisted = main.build_persistent_historical_result(
            item, entry_price=100.0
        )
        self.assertEqual(persisted["signalPrice"], 110.0)
        self.assertEqual(persisted["targetAwareStructure"]["entryPrice"], 100.0)

    def test_mismatched_timeline_entry_forces_safe_point_in_time_recomputation(self):
        repository = repository_with_tracker()
        obligation = get_due_snapshot_obligations(repository, ENTRY)[0]
        item = timeline_result()
        item.update(available_ms_shadow())
        item["signalDirection"] = "LONG"
        item["signalPrice"] = 110.0
        persisted = main.build_persistent_historical_result(item)
        self.assertEqual(persisted["targetAwareStructure"]["entryPrice"], 110.0)

        calls = []
        provider = PostEntryMarketDataProvider(
            lambda symbol, analysis_time: calls.append((symbol, analysis_time))
            or observation(
                symbol, analysis_time, market_structure=available_ms_shadow()
            )
        )
        work = PostEntryGroupWorkItem(
            sequence_index=0,
            symbol="TESTUSDT",
            analysis_time_ms=ENTRY,
            obligations=(obligation,),
            remaining_obligations=(obligation,),
            existing_rows=(),
            timeline_result=persisted,
        )
        fetched = fetch_post_entry_group(
            work, provider=provider, thresholds=thresholds()
        )
        self.assertEqual(calls, [("TESTUSDT", ENTRY)])
        self.assertEqual(fetched.observation_source, OBSERVATION_TIMELINE_REUSE)
        self.assertIn(
            "TIMELINE_TARGET_ENTRY_RECOMPUTED_FROM_POINT_IN_TIME",
            fetched.observation["qualityReasons"],
        )
        row, _ = _build_feature_row(
            obligation,
            fetched.observation,
            observation_source=fetched.observation_source,
            thresholds=thresholds(),
        )
        self.assertEqual(row["features"]["targetAwareStructure"]["entryPrice"], 100.0)

    def test_mismatch_fallback_completes_transaction_and_updates_counters(self):
        repository = repository_with_tracker()
        item = timeline_result()
        item.update(available_ms_shadow())
        item["signalDirection"] = "LONG"
        item["signalPrice"] = 110.0
        persisted = main.build_persistent_historical_result(item)
        timeline = [{
            "effectiveTimeUtc": "2027-01-15T08:00:00+00:00",
            "effectiveTimeMs": ENTRY,
            "status": "COMPLETED",
            "matchedResults": [persisted],
        }]
        calls = []
        provider = PostEntryMarketDataProvider(
            lambda symbol, analysis_time: calls.append((symbol, analysis_time))
            or observation(
                symbol, analysis_time, market_structure=available_ms_shadow()
            )
        )
        with tempfile.TemporaryDirectory() as temporary:
            state_store = PostEntryTrackerStateStore(
                Path(temporary) / "post_entry_tracker_state.json"
            )
            state_store.save(repository)
            summary = run_post_entry_collection_pass(
                repository=repository,
                state_store=state_store,
                timeline=timeline,
                provider=provider,
                run_dir=temporary,
                scan_end_ms=ENTRY,
                collection_as_of_ms=ENTRY,
                thresholds=thresholds(),
                request_counts={},
            )
            row = json.loads(
                (Path(temporary) / FEATURE_PATH_FILENAME).read_text().splitlines()[0]
            )
        self.assertEqual(calls, [("TESTUSDT", ENTRY)])
        self.assertEqual(summary["timelineReuseCount"], 1)
        self.assertEqual(summary["timelineEnrichmentFetchCount"], 1)
        self.assertEqual(row["features"]["targetAwareStructure"]["entryPrice"], 100.0)

    def test_overlapping_lifecycles_share_fetch_but_keep_distinct_corridors(self):
        repository = repository_with_tracker()
        repository.register_plan(build_lifecycle_plan(
            "L2", "TESTUSDT", "LONG", ENTRY, 110.0,
            DEFAULT_POST_ENTRY_CONFIG,
        ))
        item = timeline_result()
        item.update(available_ms_shadow())
        item["signalDirection"] = "LONG"
        item["signalPrice"] = 100.0
        persisted = main.build_persistent_historical_result(item)
        timeline = [{
            "effectiveTimeUtc": "2027-01-15T08:00:00+00:00",
            "effectiveTimeMs": ENTRY,
            "status": "COMPLETED",
            "matchedResults": [persisted],
        }]
        calls = []
        provider = PostEntryMarketDataProvider(
            lambda symbol, analysis_time: calls.append((symbol, analysis_time))
            or observation(
                symbol, analysis_time, market_structure=available_ms_shadow()
            )
        )
        with tempfile.TemporaryDirectory() as temporary:
            state_store = PostEntryTrackerStateStore(
                Path(temporary) / "post_entry_tracker_state.json"
            )
            state_store.save(repository)
            run_post_entry_collection_pass(
                repository=repository,
                state_store=state_store,
                timeline=timeline,
                provider=provider,
                run_dir=temporary,
                scan_end_ms=ENTRY,
                collection_as_of_ms=ENTRY,
                thresholds=thresholds(),
                request_counts={},
            )
            rows = [
                json.loads(line)
                for line in (
                    Path(temporary) / FEATURE_PATH_FILENAME
                ).read_text().splitlines()
            ]
        self.assertEqual(calls, [("TESTUSDT", ENTRY)])
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {
                row["features"]["targetAwareStructure"]["entryPrice"]
                for row in rows
            },
            {100.0, 110.0},
        )

    def test_real_engine_state_projection_is_deterministic_and_bounded(self):
        shadow = available_ms_shadow()
        first = build_target_aware_structure(shadow, entry_price=100.0)
        second = build_target_aware_structure(shadow, entry_price=100.0)
        self.assertEqual(first, second)
        validate_target_aware_structure(first, entry_price=100.0, direction="LONG")
        self.assertLess(len(json.dumps(first, sort_keys=True)), 250_000)

    def test_koma_full_history_matches_independent_corridor_oracle(self):
        base = (
            Path(__file__).resolve().parent
            / "validation_data"
            / "KOMAUSDT_2026-07-27_2026-08-10"
        )
        candles15 = json.loads(
            (base / "KOMAUSDT_binance_futures_15m_raw.json").read_text()
        )
        candles1h = json.loads(
            (base / "KOMAUSDT_binance_futures_1h_raw.json").read_text()
        )
        entry = float(candles15[-1][4])
        shadow = main.build_market_structure_shadow_from_history(
            candles15,
            candles1h,
            1_786_320_000_000,
            entry,
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        projected = build_target_aware_structure(shadow, entry_price=entry)
        raw = shadow["marketStructure"]

        for label, pct in (("1pct", 1), ("2pct", 2), ("3pct", 3), ("5pct", 5)):
            ceiling = entry * (1 + pct / 100.0)
            expected_resistance = set()
            expected_fvg = set()
            for timeframe, tf in raw["timeframes"].items():
                sr = tf["supportResistance"]
                selector = (sr.get("semantic") or {}).get(
                    "directionalResistances", sr.get("directionalResistances")
                )
                for zone in resolve_entity_list(
                    sr, selector, all_key="zones", id_key="zoneId"
                ):
                    if zone["high"] > entry and zone["low"] <= ceiling:
                        expected_resistance.add((timeframe, zone["zoneId"]))
                imbalance = tf["imbalance"]
                for fvg in resolve_entity_list(
                    imbalance,
                    imbalance["actionableFvgs"],
                    all_key="all",
                    id_key="imbalanceId",
                ):
                    if (
                        fvg["direction"] == "BEARISH"
                        and fvg["remainingUpper"] > entry
                        and fvg["remainingLower"] <= ceiling
                    ):
                        expected_fvg.add((timeframe, fvg["imbalanceId"]))

            target = projected["targets"][label]
            actual_resistance = {
                (item["timeframe"], item["zoneId"])
                for item in target["resistance"]["levels"]
            }
            actual_fvg = {
                (item["timeframe"], item["imbalanceId"])
                for item in target["bearishFvg"]["levels"]
            }
            self.assertEqual(actual_resistance, expected_resistance)
            self.assertEqual(actual_fvg, expected_fvg)
            self.assertEqual(
                target["rawObstructionCount"],
                len(expected_resistance) + len(expected_fvg),
            )

    def test_real_koma_htf_gap_has_disjoint_fvg_and_liquidity_membership(self):
        base = (
            Path(__file__).resolve().parent
            / "validation_data"
            / "KOMAUSDT_2026-07-27_2026-08-10"
        )
        all15 = json.loads(
            (base / "KOMAUSDT_binance_futures_15m_raw.json").read_text()
        )
        all1h = json.loads(
            (base / "KOMAUSDT_binance_futures_1h_raw.json").read_text()
        )
        analysis_time_ms = 1_786_298_400_000
        candles15 = [row for row in all15 if int(row[6]) < analysis_time_ms]
        candles1h = [row for row in all1h if int(row[6]) < analysis_time_ms]
        entry = float(candles15[-1][4])
        shadow = main.build_market_structure_shadow_from_history(
            candles15,
            candles1h,
            analysis_time_ms,
            entry,
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        imbalance = shadow["marketStructure"]["timeframes"]["1h"]["imbalance"]
        overlap = set(imbalance["actionableFvgs"]) & set(
            imbalance["liquidityVoids"]
        )
        self.assertEqual(overlap, set())

        projected = build_target_aware_structure(shadow, entry_price=entry)
        for target in projected["targets"].values():
            fvg_ids = {
                item["imbalanceId"]
                for item in target["bearishFvg"]["levels"]
                if item["timeframe"] == "1h"
            }
            liquidity_ids = {
                item["imbalanceId"]
                for item in target["bearishLiquidityVoid"]["levels"]
                if item["timeframe"] == "1h"
            }
            self.assertEqual(fvg_ids & liquidity_ids, overlap)
            unique_imbalances = {
                (item["timeframe"], item["imbalanceId"])
                for family in ("bearishFvg", "bearishLiquidityVoid")
                for item in target[family]["levels"]
            }
            self.assertEqual(
                target["rawObstructionCount"],
                target["resistance"]["totalCount"] + len(unique_imbalances),
            )


if __name__ == "__main__":
    unittest.main()
