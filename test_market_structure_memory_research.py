import copy
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import main
from market_structure.models import Candle
from market_structure.role_lifecycle_kernel import (
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
    GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
    ROLE_LIFECYCLE_KERNEL_VERSION,
    ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
    ROLE_EPISODE_ORIGIN_VERSION,
)
from market_structure_research.cache import HistoricalCandleCache
from market_structure_research.config import (
    DEFAULT_RESEARCH_CONFIG,
    DISABLED_RESEARCH_CONFIG,
    MarketStructureResearchConfig,
)
from market_structure_research.context import (
    _causal_acquisition_view,
    _classification,
    _frozen_hypothesis_eligibility,
    _recent_local_evidence,
    _recent_tp3_obstruction_evidence,
    _recent_target_aware,
    build_market_structure_research_context,
)
from market_structure_research.coverage import (
    DAY_MS,
    build_historical_price_coverage,
    build_observed_history_range,
    build_timeframe_coverage,
)
from market_structure_research.export import (
    MARKET_STRUCTURE_MEMORY_RESEARCH_COLUMNS,
    build_market_structure_memory_research_csv,
    flatten_market_structure_research_row,
)
from market_structure_research.macro import (
    _interaction_evidence,
    build_macro_structure_registry,
)
from market_structure_research.models import StructureCoverageState
from market_structure_research.role_lifecycle import (
    build_level_role_lifecycle,
    build_role_lifecycle_context,
)
from market_structure_research.semantic_manifest import (
    FROZEN_HYPOTHESIS_IDS,
    HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH,
    KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH,
    MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
)
from market_structure_research.version import (
    HISTORICAL_LEVEL_REGISTRY_VERSION,
    KERNEL_DIRECTIONAL_VERSION,
)
from market_structure_research.validation import (
    HYPOTHESIS_VALIDATION_COLUMNS,
    MACRO_VALIDATION_COLUMNS,
    ROLE_VALIDATION_COLUMNS,
    build_pending_market_structure_first_touch_rows,
    build_market_structure_validation,
    validation_csv,
)
from post_entry_research.target_aware_structure import build_target_aware_structure
from post_entry_research.downside_target_aware_structure import (
    DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
)


BASE = Path(__file__).resolve().parent
HOUR_MS = 3_600_000


def candle(index, *, interval_ms=HOUR_MS, high=101.0, low=99.0, close=100.0):
    open_time = index * interval_ms
    return Candle(
        open_time_ms=open_time,
        close_time_ms=open_time + interval_ms - 1,
        open=close,
        high=high,
        low=low,
        close=close,
    )


def zone_fixture(*, now, state="ACTIVE_SUPPORT", active_role="SUPPORT"):
    origin = now - 15 * DAY_MS
    return {
        "zoneId": "15m:S:fixture",
        "timeframe": "15m",
        "originKind": "LOW",
        "state": state,
        "activeRole": active_role,
        "directionalState": active_role or "BROKEN",
        "semanticClass": "VALIDATED",
        "structuralImportance": "HIGH",
        "low": 99.0,
        "high": 100.0,
        "center": 99.5,
        "referenceAtr": 2.0,
        "firstConfirmedAtMs": origin,
        "validatedAtMs": origin + HOUR_MS,
        "touchCount": 0,
        "reactionCount": 0,
        "successfulReactionCount": 0,
        "breakCount": 0,
        "reclaimCount": 0,
        "roleFlipCount": 0,
        "lastRoleFlipTimeMs": None,
        "lastTouchTimeMs": None,
        "lastBreakTimeMs": None,
        "lastReclaimTimeMs": None,
        "structuralEvents": [],
        "reactionHistory": [],
        "currentReaction": None,
    }


class ProductionBaselineRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = BASE / "validation_data" / "KOMAUSDT_2026-07-27_2026-08-10"
        cls.c15 = json.loads(
            (source / "KOMAUSDT_binance_futures_15m_raw.json").read_text()
        )
        cls.c1 = json.loads(
            (source / "KOMAUSDT_binance_futures_1h_raw.json").read_text()
        )
        cls.baseline = json.loads(
            (BASE / "fixtures" / "market_structure_production_baseline_v2.json").read_text()
        )
        cls.replay_golden = json.loads(
            (BASE / "fixtures" / "market_structure_replay_golden_v2.json")
            .read_text()
        )

    @staticmethod
    def decision_row(shadow, cutoff, entry):
        raw = shadow["marketStructure"]["timeframes"]
        target = build_target_aware_structure(shadow, entry_price=entry)
        row = {
            "analysisTimeMs": cutoff,
            "entryPrice": entry,
            "engineVersion": shadow["marketStructure"]["engineVersion"],
            "schemaVersion": shadow["marketStructure"]["schemaVersion"],
            "projectionVersion": shadow["marketStructure"]
            ["integrationProjection"]["version"],
            "timeframes": {},
            "targetAware": {},
        }
        for timeframe in ("15m", "1h"):
            sr = raw[timeframe]["supportResistance"]
            fvg = raw[timeframe]["fvg"]
            imbalance = raw[timeframe]["imbalance"]
            row["timeframes"][timeframe] = {
                "nearestDirectionalSupport": sr["nearestDirectionalSupport"],
                "nearestDirectionalResistance": sr["nearestDirectionalResistance"],
                "directionalSupports": sr["directionalSupports"],
                "directionalResistances": sr["directionalResistances"],
                "bullishActive": fvg["bullishActive"],
                "bearishActive": fvg["bearishActive"],
                "actionableFvgs": imbalance["actionableFvgs"],
            }
        for label, value in target["targets"].items():
            row["targetAware"][label] = {
                "rawObstructionCount": value["rawObstructionCount"],
                "firstOpposingLevel": value["firstOpposingLevel"],
            }
        return row

    def test_six_lifecycle_production_surface_matches_frozen_hashes(self):
        self.assertEqual(
            self.baseline["engineVersion"], main.MARKET_STRUCTURE_ENGINE_VERSION
        )
        self.assertEqual(
            self.baseline["schemaVersion"], main.MARKET_STRUCTURE_SCHEMA_VERSION
        )
        self.assertEqual(
            self.baseline["projectionVersion"],
            main.MARKET_STRUCTURE_PROJECTION_VERSION,
        )
        for expected in self.baseline["rows"]:
            cutoff = expected["analysisTimeMs"]
            c15 = [item for item in self.c15 if int(item[6]) < cutoff]
            c1 = [item for item in self.c1 if int(item[6]) < cutoff]
            shadow = main.build_market_structure_shadow_from_history(
                c15, c1, cutoff, expected["entryPrice"],
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
            row = self.decision_row(shadow, cutoff, expected["entryPrice"])
            digest = hashlib.sha256(json.dumps(
                row, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest()
            self.assertEqual(digest, expected["sha256"])

    def test_twenty_point_short_replay_is_causal_and_production_neutral(self):
        states = {}
        role_classes = {}
        kernel_stages = {}
        role_episode_origins = {}
        production_differences = 0
        future_leakage = 0
        suppressed_level_observations = 0
        macro_reference_observations = 0
        kernel_directional_eligible_observations = 0
        registry_merged_level_observations = 0
        registry_historical_only_level_observations = 0
        nearest_registry_support_observations = 0
        availability_exclusions = {
            "supportUnknown": 0,
            "supportFuture": 0,
            "resistanceUnknown": 0,
            "resistanceFuture": 0,
        }
        for index in range(700, 1200, 25):
            latest = self.c15[index]
            cutoff = int(latest[6]) + 1
            entry = float(latest[4])
            candles_15m = [
                item for item in self.c15 if int(item[6]) < cutoff
            ]
            candles_1h = [
                item for item in self.c1 if int(item[6]) < cutoff
            ]
            enabled = main.build_market_structure_shadow_from_history(
                candles_15m, candles_1h, cutoff, entry,
                macro_candles_1h=candles_1h,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
            disabled = main.build_market_structure_shadow_from_history(
                candles_15m, candles_1h, cutoff, entry,
                research_config=DISABLED_RESEARCH_CONFIG,
            )
            production_differences += (
                enabled["marketStructure"] != disabled["marketStructure"]
            )
            research = enabled["marketStructureResearch"]
            future_leakage += bool(
                research["historyCoverageContext"]["futureLeakageDetected"]
            )
            state = research["structureCoverageState"]
            states[state] = states.get(state, 0) + 1
            role = research["roleLifecycleContext"]
            registry_merge = research["historicalLevelRegistry"].get(
                "merge", {}
            )
            registry_merged_level_observations += int(
                registry_merge.get("mergedLevelCount1h") or 0
            )
            registry_historical_only_level_observations += len(
                registry_merge.get("historicalOnlyZoneIds", [])
            )
            suppressed_level_observations += (
                len(role["suppressedSupports"])
                + len(role["suppressedResistances"])
            )
            nearest = role.get("nearestGeometricSupport")
            nearest_registry_support_observations += bool(
                isinstance(nearest, Mapping)
                and nearest.get("researchLevelSource")
                == "HISTORICAL_LEVEL_REGISTRY"
            )
            support_availability = role["geometricSupportAvailability"]
            resistance_availability = role[
                "geometricResistanceAvailability"
            ]
            availability_exclusions["supportUnknown"] += (
                support_availability["unknownAvailabilityExcludedCount"]
            )
            availability_exclusions["supportFuture"] += (
                support_availability["futureAvailabilityExcludedCount"]
            )
            availability_exclusions["resistanceUnknown"] += (
                resistance_availability["unknownAvailabilityExcludedCount"]
            )
            availability_exclusions["resistanceFuture"] += (
                resistance_availability["futureAvailabilityExcludedCount"]
            )
            for level in role["levels"]:
                role_class = level["roleLifecycleClass"]
                role_classes[role_class] = role_classes.get(role_class, 0) + 1
                kernel_stage = level["roleLifecycleStage"]
                kernel_stages[kernel_stage] = (
                    kernel_stages.get(kernel_stage, 0) + 1
                )
                episode_origin = level["roleEpisodeOrigin"]
                role_episode_origins[episode_origin] = (
                    role_episode_origins.get(episode_origin, 0) + 1
                )
                kernel_directional_eligible_observations += bool(
                    level["kernelDirectionalEligible"]
                )
            macro_reference_observations += research[
                "macroStructureMemory"
            ]["registry"]["referenceCount"]
        actual = {
            "pointCount": 20,
            "productionDifferenceCount": production_differences,
            "futureLeakageCount": future_leakage,
            "coverageStates": dict(sorted(states.items())),
            "suppressedLevelObservationCount": (
                suppressed_level_observations
            ),
            "macroReferenceObservationCount": macro_reference_observations,
            "legacyRoleClasses": dict(sorted(role_classes.items())),
            "kernelLifecycleStages": dict(sorted(kernel_stages.items())),
            "roleEpisodeOrigins": dict(
                sorted(role_episode_origins.items())
            ),
            "kernelDirectionalEligibleObservationCount": (
                kernel_directional_eligible_observations
            ),
            "registryMergedLevelObservationCount": (
                registry_merged_level_observations
            ),
            "registryHistoricalOnlyLevelObservationCount": (
                registry_historical_only_level_observations
            ),
            "nearestRegistrySupportObservationCount": (
                nearest_registry_support_observations
            ),
            "availabilityExclusions": availability_exclusions,
        }
        self.assertEqual(actual, self.replay_golden["expected"])

    def test_feature_flags_on_off_do_not_change_production_outputs(self):
        expected = self.baseline["rows"][2]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        enabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=DEFAULT_RESEARCH_CONFIG
        )
        disabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=DISABLED_RESEARCH_CONFIG
        )
        self.assertIsNotNone(enabled["marketStructureResearch"])
        self.assertNotIn("marketStructureResearch", disabled)
        self.assertEqual(enabled["marketStructure"], disabled["marketStructure"])
        self.assertEqual(
            self.decision_row(enabled, cutoff, entry),
            self.decision_row(disabled, cutoff, entry),
        )
        production = {
            "setupType": "BREAKOUT_NOW",
            "scores": {"legacy": 75},
            "candidateEligibility": {"passesCommonFilters": True},
            "decisionEngineResult": "WATCH",
            "tpSlOutput": {"tp": 1.03, "sl": 0.97},
        }
        with_research = copy.deepcopy(production)
        with_research["marketStructureResearch"] = enabled[
            "marketStructureResearch"
        ]
        self.assertEqual(
            production,
            {key: with_research[key] for key in production},
        )

    def test_partial_legacy_snapshot_retains_positive_but_never_zero(self):
        latest = self.c15[700]
        cutoff = int(latest[6]) + 1
        entry = float(latest[4])
        shadow = main.build_market_structure_shadow_from_history(
            [item for item in self.c15 if int(item[6]) < cutoff],
            [item for item in self.c1 if int(item[6]) < cutoff],
            cutoff,
            entry,
            research_config=DISABLED_RESEARCH_CONFIG,
        )
        partial = copy.deepcopy(shadow)
        partial["marketStructureStatus"] = "PARTIAL"
        target_aware, count, recovered = _recent_tp3_obstruction_evidence(
            partial, entry_price=entry,
        )
        self.assertIsNotNone(target_aware)
        self.assertGreater(count, 0)
        self.assertTrue(recovered)
        evidence = _recent_local_evidence(
            partial,
            recent_raw_obstruction_tp3=count,
            positive_only_from_partial=recovered,
        )
        self.assertEqual(evidence["status"], "POSITIVE_OBSERVED")
        self.assertTrue(evidence["positiveEvidenceUsable"])
        self.assertFalse(evidence["absenceInterpretable"])

    def test_full_candidate_setup_and_scores_are_identical_on_off(self):
        index = 1000
        latest = self.c15[index]
        cutoff = int(latest[6]) + 1
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        hourly = main.calculate_hourly_metrics(c1[-200:])
        self.assertIsNotNone(hourly)
        phase_1 = {
            "status": "CONTINUE",
            "preOiEligible": True,
            "_marketStructureHistory": {
                "15m": c15,
                "1h": c1,
                "research1h": c1,
                "4h": [],
                "listingStartMs": None,
                "researchAcquisitionStartMsByTimeframe": None,
            },
            "context": {
                "closed15m": c15[-30:],
                "latest": latest,
                "latestClose": float(latest[4]),
                "close4CandlesAgo": float(c15[-5][4]),
                "totalVolume1h": sum(float(item[5]) for item in c15[-4:]),
                "takerBuyVolume1h": sum(float(item[10]) for item in c15[-4:]),
                "latestVolume": float(latest[5]),
                "priceChange": 2.0,
                "breakoutLevel": float(latest[4]) - 1.0,
                "breakoutHolding": True,
                "barsSince": 0,
                "freshness": "FRESH_BREAKOUT",
                "breakoutScore": 15,
                "futuresRvol": 3.0,
                "breakoutCandleRvol": 3.0,
                "breakoutCandleOpenTime": int(latest[0]),
                "breakoutSnapshot": {},
                "breakoutObservationWindow": [],
                "hourly": hourly,
                "normalizedMove": 1.5,
            },
        }
        oi_history = [{
            "timestamp": cutoff - (4 - offset) * 900_000,
            "sumOpenInterest": str(100 + offset),
            "sumOpenInterestValue": str(1000 + offset * 10),
        } for offset in range(5)]
        ticker = {
            "symbol": "KOMAUSDT",
            "lastPrice": latest[4],
            "quoteVolume": "20000000",
            "priceChangePercent": "1",
        }
        original_builder = main.build_market_structure_shadow_from_history

        def run(config):
            def configured_builder(*args, **kwargs):
                kwargs["research_config"] = config
                return original_builder(*args, **kwargs)

            with patch("main.get_open_interest_history", return_value=oi_history), patch(
                "main.build_market_structure_shadow_from_history",
                side_effect=configured_builder,
            ):
                return main.analyze_symbol(
                    ticker,
                    0.0,
                    cutoff,
                    "2026-08-07T00:00:00+00:00",
                    set(),
                    funding_data_available=True,
                    spot_universe_available=False,
                    historical=True,
                    phase_1=phase_1,
                )

        enabled = run(DEFAULT_RESEARCH_CONFIG)
        disabled = run(DISABLED_RESEARCH_CONFIG)
        self.assertIn("marketStructureResearch", enabled)
        self.assertNotIn("marketStructureResearch", disabled)
        self.assertEqual(
            {key: value for key, value in enabled.items()
             if key != "marketStructureResearch"},
            disabled,
        )
        self.assertEqual(enabled["setupType"], "BREAKOUT_NOW")
        self.assertEqual(enabled["scores"], disabled["scores"])
        self.assertEqual(enabled["score"], disabled["score"])
        self.assertEqual(
            enabled["candidateEligibilityVersion"],
            disabled["candidateEligibilityVersion"],
        )
        enabled["signalId"] = disabled["signalId"] = "KOMAUSDT-regression"
        enabled_snapshot = main.build_initial_snapshot(enabled)
        disabled_snapshot = main.build_initial_snapshot(disabled)
        enabled_snapshot.pop("marketStructureResearch")
        self.assertEqual(enabled_snapshot, disabled_snapshot)
        self.assertEqual(
            main.rebuild_tp_sl_simulations(
                [enabled], main.TP_SL_UNIVERSE_LIFECYCLE
            ),
            main.rebuild_tp_sl_simulations(
                [disabled], main.TP_SL_UNIVERSE_LIFECYCLE
            ),
        )

    def test_research_is_deterministic_and_future_leakage_is_failure_isolated(self):
        expected = self.baseline["rows"][3]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        first = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=DEFAULT_RESEARCH_CONFIG
        )
        second = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=DEFAULT_RESEARCH_CONFIG
        )
        self.assertEqual(
            json.dumps(first["marketStructureResearch"], sort_keys=True),
            json.dumps(second["marketStructureResearch"], sort_keys=True),
        )

        future = copy.deepcopy(c1[-1])
        future[0] = cutoff
        future[6] = cutoff + HOUR_MS - 1
        isolated = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, macro_candles_1h=c1 + [future],
            research_config=DEFAULT_RESEARCH_CONFIG,
        )
        self.assertEqual(isolated["marketStructureStatus"], "AVAILABLE")
        self.assertEqual(isolated["marketStructure"], first["marketStructure"])
        self.assertEqual(isolated["marketStructureResearch"]["status"], "ERROR")
        self.assertTrue(
            isolated["marketStructureResearch"]["historyCoverageContext"]
            ["futureLeakageDetected"]
        )
        self.assertIsNone(isolated["marketStructureResearch"]["structureCoverageState"])

    def test_research_builds_explicit_zone_timestamps_without_id_parsing(self):
        expected = self.baseline["rows"][3]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        result = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=DEFAULT_RESEARCH_CONFIG
        )
        role_context = result["marketStructureResearch"][
            "roleLifecycleContext"
        ]
        levels = role_context["levels"]
        self.assertTrue(levels)
        self.assertEqual(
            role_context["explicitTimestampCoverage"]["status"],
            "AVAILABLE",
        )
        self.assertEqual(
            role_context["explicitTimestampCoverage"]["completeLevelCount"],
            len(levels),
        )
        self.assertTrue(all(
            item["timestampSource"] == "RESEARCH_SERIALIZED_EXPLICIT_SIDECAR"
            for item in levels
        ))
        self.assertTrue(all(item["explicitTimestampComplete"] for item in levels))
        self.assertTrue(all(
            item["originTimeMs"] <= item["availableAtMs"] <= cutoff
            for item in levels
        ))
        self.assertTrue(all(
            item["currentRoleSinceSource"] != "NONE_INACTIVE_ROLE"
            for item in levels if item["currentRole"] is not None
        ))

    def test_research_registry_kernel_adapter_is_exact_and_policy_stays_native(self):
        expected = self.baseline["rows"][3]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        result = main.build_market_structure_shadow_from_history(
            [item for item in self.c15 if int(item[6]) < cutoff],
            [item for item in self.c1 if int(item[6]) < cutoff],
            cutoff,
            entry,
            research_config=DEFAULT_RESEARCH_CONFIG,
        )
        role_context = result["marketStructureResearch"][
            "roleLifecycleContext"
        ]
        self.assertEqual(
            result["marketStructureResearch"]["metadata"][
                "kernelDirectionalSemanticManifestHash"
            ],
            KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            result["marketStructureResearch"]["metadata"][
                "kernelDirectionalVersion"
            ],
            KERNEL_DIRECTIONAL_VERSION,
        )
        shared = role_context["sharedRoleLifecycleKernel"]
        self.assertGreater(
            sum(
                item["causalStructuralEventCount"]
                for item in shared["levels"]
            ),
            0,
        )
        # Projection intentionally strips event/reaction histories.  The
        # positive causal counts above therefore prove that the shared kernel
        # was evaluated against the native snapshot before projection.
        projected_zones = [
            zone
            for timeframe in ("15m", "1h")
            for zone in result["marketStructure"]["timeframes"][timeframe]
            ["supportResistance"]["zones"]
        ]
        self.assertTrue(projected_zones)
        self.assertTrue(all(
            "structuralEvents" not in zone and "reactionHistory" not in zone
            for zone in projected_zones
        ))

        shared_by_key = {
            (item["timeframe"], item["zoneId"]): item
            for item in shared["levels"]
        }
        adapter_by_key = {
            (item["timeframe"], item["zoneId"]): item
            for item in role_context["levels"]
        }
        self.assertEqual(set(adapter_by_key), set(shared_by_key))
        for key, kernel_level in shared_by_key.items():
            adapter_level = adapter_by_key[key]
            self.assertEqual(adapter_level["roleLifecycleKernel"], kernel_level)
            for field in (
                "roleLifecycleStage", "contestationState",
                "roleResolutionState",
            ):
                self.assertEqual(adapter_level[field], kernel_level[field], field)
            self.assertEqual(
                adapter_level["kernelSupportLifecycleStage"],
                kernel_level["roleLifecycleStage"]
                if kernel_level["currentRole"] == "SUPPORT" else None,
            )
            self.assertEqual(
                adapter_level["kernelRoleResolutionState"],
                kernel_level["roleResolutionState"],
            )
            self.assertEqual(
                adapter_level["kernelContestationState"],
                kernel_level["contestationState"],
            )
        # Historical registry levels intentionally stop at the research
        # envelope.  The existing role-policy OBSERVE surface is evaluated
        # from the unmodified native snapshot, so it must not inherit a
        # registry source marker even when the research selector does.
        policy_selected = result["marketStructureRolePolicy"][
            "selectorTelemetry"
        ].get("selectedSupport")
        if policy_selected is not None:
            self.assertIsNone(policy_selected.get("researchLevelSource"))

    def test_timestamp_sidecar_failure_cannot_change_production_snapshot(self):
        expected = self.baseline["rows"][3]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        disabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry,
            research_config=DISABLED_RESEARCH_CONFIG,
        )
        with patch(
            "main.build_explicit_zone_timestamp_sidecar",
            side_effect=RuntimeError("timestamp collector failed"),
        ):
            enabled = main.build_market_structure_shadow_from_history(
                c15, c1, cutoff, entry,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(enabled["marketStructure"], disabled["marketStructure"])
        self.assertEqual(
            enabled["marketStructureStatus"], disabled["marketStructureStatus"]
        )
        self.assertEqual(enabled["marketStructureResearch"]["status"], "PARTIAL")
        timestamp = enabled["marketStructureResearch"]["metadata"][
            "explicitTimestampCollection"
        ]
        self.assertEqual(timestamp["status"], "ERROR_SHADOW_ONLY")
        self.assertIn("timestamp collector failed", timestamp["error"])
        self.assertGreater(timestamp["coverage"]["incompleteLevelCount"], 0)
        policy = enabled["marketStructureRolePolicy"]
        self.assertTrue(policy["researchDataError"])
        self.assertEqual(policy["selectorOutcome"], "RESEARCH_DATA_ERROR")
        self.assertEqual(policy["desiredDecision"], "OBSERVE_ONLY")
        self.assertEqual(policy["effectiveDecision"], "PASS_THROUGH")
        self.assertIsNone(policy["hypotheticalPolicyStatusCap"])
        self.assertIn("timestamp collector failed", policy["error"])
        # Fallback kernel telemetry may remain inspectable, but its stage is
        # not promoted into an intervention hypothesis.
        if policy["selectedSupport"] is not None:
            self.assertEqual(
                policy["observedRoleLifecycleStage"],
                policy["selectedSupport"]["roleLifecycleStage"],
            )
        self.assertIsNone(policy["roleLifecycleStage"])

    def test_timestamp_collection_is_not_claimed_when_role_research_is_off(self):
        expected = self.baseline["rows"][3]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        history_only = MarketStructureResearchConfig(
            historical_structure_context_enabled=True,
            macro_structure_memory_enabled=False,
            role_lifecycle_research_enabled=False,
            shadow_directional_v2_enabled=False,
        )
        result = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=history_only,
        )["marketStructureResearch"]
        self.assertIsNone(result["roleLifecycleContext"])
        self.assertEqual(
            result["metadata"]["explicitTimestampCollection"]["status"],
            "NOT_REQUESTED",
        )

    def test_shadow_directional_flag_clears_primary_and_alias_payloads(self):
        expected = self.baseline["rows"][3]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        role_without_directional_v2 = MarketStructureResearchConfig(
            historical_structure_context_enabled=False,
            macro_structure_memory_enabled=False,
            role_lifecycle_research_enabled=True,
            shadow_directional_v2_enabled=False,
        )
        role = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry,
            research_config=role_without_directional_v2,
        )["marketStructureResearch"]["roleLifecycleContext"]
        payloads = list(role["levels"])
        for field in (
            "suppressedSupports",
            "suppressedResistances",
            "suppressedDirectionalSupports",
            "suppressedDirectionalResistances",
        ):
            payloads.extend(role[field])
        for field in (
            "nearestGeometricSupport", "nearestGeometricResistance",
        ):
            if role[field] is not None:
                payloads.append(role[field])
        self.assertTrue(payloads)
        self.assertTrue(all(
            item["directionalEligibleShadowV2"] is None
            and item["directionalConfidenceShadow"] is None
            for item in payloads
        ))
        self.assertTrue(all(
            isinstance(item["kernelDirectionalEligible"], bool)
            and item["kernelDirectionalConfidence"] is not None
            for item in payloads
        ))

    def test_extended_fetch_failure_cannot_change_production_snapshot(self):
        expected = self.baseline["rows"][2]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]

        def recent(_symbol, interval, _limit, _cutoff, _historical=False):
            return c15 if interval == "15m" else c1

        with patch("main.get_futures_klines", side_effect=recent), patch(
            "main.get_market_structure_candle_range",
            side_effect=RuntimeError("research range unavailable"),
        ):
            enabled = main.build_market_structure_shadow(
                "KOMAUSDT", cutoff, entry, historical=True,
                listing_start_ms=int(c1[0][0]),
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        disabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry, research_config=DISABLED_RESEARCH_CONFIG
        )
        self.assertEqual(enabled["marketStructure"], disabled["marketStructure"])
        self.assertEqual(enabled["marketStructureStatus"], disabled["marketStructureStatus"])
        self.assertEqual(enabled["marketStructureResearch"]["status"], "PARTIAL")
        self.assertEqual(
            set(enabled["marketStructureResearch"]["historyCoverageContext"]
                ["acquisitionErrorsByTimeframe"]),
            {"15m", "1h", "4h"},
        )

    def test_outer_market_structure_failure_persists_fail_open_policy_event(self):
        with patch(
            "main.get_futures_klines", side_effect=RuntimeError("base fetch failed")
        ):
            result = main.build_market_structure_shadow(
                "TESTUSDT", 1_800_000, 100.0, historical=True,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(result["marketStructureStatus"], "UNAVAILABLE")
        policy = result["marketStructureRolePolicy"]
        self.assertTrue(policy["researchDataError"])
        self.assertEqual(policy["selectorOutcome"], "RESEARCH_DATA_ERROR")
        self.assertEqual(policy["desiredDecision"], "OBSERVE_ONLY")
        self.assertEqual(policy["effectiveDecision"], "PASS_THROUGH")

    def test_live_research_acquires_its_declared_30d_15m_range(self):
        expected = self.baseline["rows"][2]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        calls = []

        def recent(_symbol, interval, _limit, _cutoff, _historical=False):
            return c15 if interval == "15m" else c1

        def extended(_symbol, interval, start, end):
            calls.append((interval, start, end))
            if interval == "15m":
                return [item for item in c15 if int(item[0]) >= start]
            if interval == "1h":
                return [item for item in c1 if int(item[0]) >= start]
            return []

        main.MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE.clear()
        with patch("main.get_futures_klines", side_effect=recent), patch(
            "main.get_market_structure_candle_range", side_effect=extended,
        ):
            enabled = main.build_market_structure_shadow(
                "KOMAUSDT", cutoff, entry, historical=True,
                listing_start_ms=int(c15[0][0]),
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual([item[0] for item in calls], ["15m", "1h", "4h"])
        acquisition = enabled["marketStructureResearch"][
            "historyCoverageContext"
        ]["acquisitionByTimeframe"]["15m"]
        self.assertEqual(acquisition["source"], "EXTENDED_RANGE_CACHE")
        self.assertEqual(
            acquisition["requestedStartMs"],
            max(int(c15[0][0]), cutoff - 30 * DAY_MS),
        )

    def test_unexpected_research_builder_exception_is_shadow_only(self):
        expected = self.baseline["rows"][2]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        disabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry,
            research_config=DISABLED_RESEARCH_CONFIG,
        )
        with patch(
            "main.build_market_structure_research_context",
            side_effect=AttributeError("unexpected research defect"),
        ):
            enabled = main.build_market_structure_shadow_from_history(
                c15, c1, cutoff, entry,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(enabled["marketStructure"], disabled["marketStructure"])
        self.assertEqual(enabled["marketStructureStatus"], "AVAILABLE")
        self.assertEqual(enabled["marketStructureResearch"]["status"], "ERROR")
        self.assertIn(
            "unexpected research defect",
            enabled["marketStructureResearch"]["error"],
        )

    def test_malformed_research_only_history_cannot_break_production(self):
        expected = self.baseline["rows"][2]
        cutoff, entry = expected["analysisTimeMs"], expected["entryPrice"]
        c15 = [item for item in self.c15 if int(item[6]) < cutoff]
        c1 = [item for item in self.c1 if int(item[6]) < cutoff]
        disabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry,
            research_config=DISABLED_RESEARCH_CONFIG,
        )

        class BrokenResearchIterable:
            def __iter__(self):
                raise AttributeError("research iterable defect")

        enabled = main.build_market_structure_shadow_from_history(
            c15, c1, cutoff, entry,
            macro_candles_1h=BrokenResearchIterable(),
            research_config=DEFAULT_RESEARCH_CONFIG,
        )
        self.assertEqual(enabled["marketStructure"], disabled["marketStructure"])
        self.assertEqual(enabled["marketStructureStatus"], "AVAILABLE")
        self.assertEqual(enabled["marketStructureResearch"]["status"], "ERROR")


class CoverageContextTest(unittest.TestCase):
    def test_run_cache_acquisition_is_explicitly_separate_from_causal_slice(self):
        analysis = 10 * HOUR_MS
        result = _causal_acquisition_view(
            {
                "1h": {
                    "requestedStartMs": 0,
                    "requestedEndMs": 20 * HOUR_MS,
                    "actualStartMs": 0,
                    "actualEndMs": 20 * HOUR_MS,
                    "status": "AVAILABLE",
                },
            },
            {"1h": tuple(candle(index) for index in range(10))},
            analysis_time_ms=analysis,
        )["1h"]
        self.assertEqual(result["acquisitionScope"], "RUN_CACHE_RANGE")
        self.assertEqual(result["causalSliceActualEndMs"], analysis)
        self.assertEqual(result["causalSliceBarCount"], 10)
        self.assertTrue(result["acquiredRangeContainsPostAnalysisData"])
        self.assertFalse(result["postAnalysisDataConsumed"])

    def test_partial_recent_engine_cannot_prove_zero_local_obstruction(self):
        self.assertIsNone(_recent_target_aware(
            {
                "marketStructureStatus": "PARTIAL",
                "marketStructure": {"timeframes": {}},
            },
            entry_price=100,
        ))

    def test_recent_positive_survives_incomplete_input_but_zero_does_not(self):
        partial_shadow = {
            "marketStructureStatus": "AVAILABLE",
            "marketStructure": {"diagnostics": {"timeframes": {
                "15m": {
                    "historyRequirementMet": True,
                    "isContiguous": False,
                    "isEpochAligned": True,
                },
                "1h": {
                    "historyRequirementMet": True,
                    "isContiguous": True,
                    "isEpochAligned": True,
                },
            }}},
        }
        positive = _recent_local_evidence(
            partial_shadow, recent_raw_obstruction_tp3=2,
        )
        self.assertEqual(positive["status"], "POSITIVE_OBSERVED")
        self.assertTrue(positive["positiveEvidenceUsable"])
        self.assertFalse(positive["absenceInterpretable"])

        zero = _recent_local_evidence(
            partial_shadow, recent_raw_obstruction_tp3=0,
        )
        self.assertEqual(zero["status"], "UNKNOWN_ENGINE_INPUT_INCOMPLETE")
        self.assertFalse(zero["positiveEvidenceUsable"])
        self.assertFalse(zero["absenceInterpretable"])

        hypotheses = _frozen_hypothesis_eligibility(
            state="MAPPED_LOCAL",
            classification_evidence={
                "classificationUsable": True,
                "recentRawObstructionCountToTP3": 2,
                "recentLocalAbsenceInterpretable": False,
            },
            role_context=None,
        )["hypotheses"]
        self.assertEqual(hypotheses["H-MS1"]["evaluationStatus"], "NOT_ELIGIBLE")

    def test_empty_and_malformed_ranges_cannot_look_complete(self):
        analysis = 10 * HOUR_MS
        empty, _ = build_timeframe_coverage(
            [], timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=2 * HOUR_MS, listing_start_ms=None,
        )
        self.assertEqual(empty.status, "MISSING")
        self.assertEqual(empty.missing_prefix_interval_count, 8)
        self.assertTrue(empty.history_truncated_by_data)

        malformed = Candle(
            open_time_ms=0, close_time_ms=HOUR_MS - 2,
            open=100, high=101, low=99, close=100,
        )
        invalid, _ = build_timeframe_coverage(
            [malformed], timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=0, listing_start_ms=None,
        )
        self.assertEqual(invalid.status, "ERROR")
        self.assertEqual(invalid.interval_duration_error_count, 1)
        self.assertTrue(invalid.data_error_detected)

    def test_naturally_empty_listing_range_is_complete_end_to_end(self):
        analysis = 10 * HOUR_MS
        empty, causal = build_timeframe_coverage(
            [], timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=0, listing_start_ms=analysis,
        )
        self.assertEqual(empty.status, "AVAILABLE")
        self.assertTrue(empty.requested_range_complete)
        self.assertTrue(empty.history_exhaustive_from_listing)
        self.assertEqual(empty.history_coverage_bars, 0)
        self.assertEqual(causal, ())

        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "PARTIAL"},
            native_recent_snapshot={},
            candles_15m=[],
            candles_1h=[],
            candles_4h=[],
            analysis_time_ms=analysis,
            entry_price=100.0,
            listing_start_ms=analysis,
            config=MarketStructureResearchConfig(
                role_lifecycle_research_enabled=False,
                shadow_directional_v2_enabled=False,
            ),
        )
        self.assertEqual(result["historyCoverageContext"]["status"], "AVAILABLE")
        self.assertTrue(
            result["historyCoverageContext"]["historyExhaustiveFromListing"]
        )
        self.assertEqual(result["structureCoverageState"], "LISTING_LIMITED")
        availability = result["macroStructureMemory"]["registry"][
            "evidenceAvailabilityByTimeframe"
        ]
        self.assertEqual(
            availability["1h"]["reason"],
            "NATURALLY_EMPTY_COMPLETE_RANGE",
        )
        self.assertEqual(
            availability["4h"]["reason"],
            "NATURALLY_EMPTY_COMPLETE_RANGE",
        )

    def test_observed_range_excludes_signal_candle(self):
        values = [
            candle(0, high=105),
            candle(1, high=110),
            candle(2, high=999),
        ]
        observed = build_observed_history_range(
            values,
            analysis_time_ms=3 * HOUR_MS,
            known_before_ms=2 * HOUR_MS,
            entry_price=120,
            history_exhaustive_from_listing=True,
        )
        self.assertEqual(observed["observedHistoryHighBeforeSignal"], 110)
        self.assertEqual(observed["observedHistoryBars"], 2)
        self.assertEqual(observed["knownBeforeSignalMs"], 2 * HOUR_MS)

    def test_policy_listing_full_future_and_missing_coverage(self):
        analysis = 10 * HOUR_MS
        values = [candle(index) for index in range(2, 10)]
        policy, _ = build_timeframe_coverage(
            values, timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=0, listing_start_ms=None,
        )
        self.assertFalse(policy.history_truncated_by_policy)
        self.assertFalse(policy.history_policy_boundary_applied)
        self.assertTrue(policy.history_truncated_by_data)
        self.assertEqual(policy.missing_prefix_interval_count, 2)
        self.assertFalse(policy.history_exhaustive_from_listing)

        listing, _ = build_timeframe_coverage(
            values, timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=0, listing_start_ms=2 * HOUR_MS,
        )
        self.assertTrue(listing.history_truncated_by_listing)
        self.assertTrue(listing.listing_boundary_applied)
        self.assertTrue(listing.history_exhaustive_from_listing)

        full, _ = build_timeframe_coverage(
            values, timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=2 * HOUR_MS, listing_start_ms=2 * HOUR_MS,
        )
        self.assertTrue(full.history_exhaustive_from_listing)
        self.assertTrue(full.listing_boundary_applied)

        future, causal = build_timeframe_coverage(
            values + [candle(10)], timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=0, listing_start_ms=None,
        )
        self.assertEqual(future.status, "ERROR")
        self.assertTrue(future.future_leakage_detected)
        self.assertEqual(len(causal), len(values))

        missing, _ = build_timeframe_coverage(
            values[:3] + values[4:], timeframe="1h", analysis_time_ms=analysis,
            requested_start_ms=2 * HOUR_MS, listing_start_ms=2 * HOUR_MS,
        )
        self.assertEqual(missing.status, "PARTIAL")
        self.assertEqual(missing.missing_interval_count, 1)
        self.assertFalse(missing.history_exhaustive_from_listing)

    def test_unaligned_listing_includes_its_first_grid_candle(self):
        analysis = 10 * HOUR_MS
        listing_start = 2 * HOUR_MS + 30 * 60_000
        values = [candle(index) for index in range(2, 10)]
        coverage, causal = build_timeframe_coverage(
            values,
            timeframe="1h",
            analysis_time_ms=analysis,
            requested_start_ms=0,
            listing_start_ms=listing_start,
        )
        self.assertEqual(coverage.history_effective_requested_start_ms, 2 * HOUR_MS)
        self.assertEqual(coverage.history_actual_start_ms, 2 * HOUR_MS)
        self.assertEqual(causal[0].open_time_ms, 2 * HOUR_MS)
        self.assertTrue(coverage.listing_boundary_applied)
        self.assertTrue(coverage.history_exhaustive_from_listing)

    def test_distinct_trading_episodes(self):
        analysis = 200 * DAY_MS
        base_index = (analysis - 40 * DAY_MS) // HOUR_MS
        values = [
            candle(base_index + 0, high=103, low=100, close=101),
            candle(base_index + 1, high=102, low=100, close=101),
            candle(base_index + 2, high=99, low=97, close=98),
            candle(base_index + 3, high=104, low=101, close=102),
        ]
        result = build_historical_price_coverage(
            values, analysis_time_ms=analysis, entry_price=100.0
        )
        bucket = result["targets"]["tp3"]["buckets"]["OLDER_30_60"]
        self.assertEqual(bucket["tradedBarCount"], 3)
        self.assertEqual(bucket["distinctTradingEpisodes"], 2)

    def test_missing_bar_breaks_trading_episode_contiguity(self):
        analysis = 200 * DAY_MS
        base_index = (analysis - 40 * DAY_MS) // HOUR_MS
        values = [
            candle(base_index, high=103, low=100, close=101),
            candle(base_index + 2, high=103, low=100, close=101),
        ]
        result = build_historical_price_coverage(
            values, analysis_time_ms=analysis, entry_price=100.0
        )
        bucket = result["targets"]["tp3"]["buckets"]["OLDER_30_60"]
        self.assertEqual(bucket["tradedBarCount"], 2)
        self.assertEqual(bucket["distinctTradingEpisodes"], 2)

    def test_older_episode_is_not_double_counted_across_bucket_boundary(self):
        analysis = 200 * DAY_MS
        boundary = analysis - 60 * DAY_MS
        values = [
            Candle(
                open_time_ms=boundary - HOUR_MS,
                close_time_ms=boundary - 1,
                open=101, high=103, low=100, close=101,
            ),
            Candle(
                open_time_ms=boundary,
                close_time_ms=boundary + HOUR_MS - 1,
                open=101, high=103, low=100, close=101,
            ),
        ]
        target = build_historical_price_coverage(
            values, analysis_time_ms=analysis, entry_price=100,
        )["targets"]["tp3"]
        self.assertEqual(
            target["buckets"]["OLDER_60_90"]["distinctTradingEpisodes"], 1
        )
        self.assertEqual(
            target["buckets"]["OLDER_30_60"]["distinctTradingEpisodes"], 1
        )
        self.assertEqual(target["olderDistinctTradingEpisodes"], 1)

    def test_policy_window_is_sliced_independently_from_acquired_history(self):
        analysis = 200 * DAY_MS
        values = [candle(index) for index in range(200 * 24)]
        requested = analysis - 180 * DAY_MS
        coverage, causal = build_timeframe_coverage(
            values,
            timeframe="1h",
            analysis_time_ms=analysis,
            requested_start_ms=requested,
            listing_start_ms=0,
        )
        self.assertEqual(coverage.history_requested_start_ms, requested)
        self.assertEqual(coverage.history_actual_start_ms, requested)
        self.assertEqual(len(causal), 180 * 24)
        self.assertTrue(coverage.requested_range_complete)
        self.assertTrue(coverage.history_truncated_by_policy)
        self.assertFalse(coverage.history_exhaustive_from_listing)

        unknown_listing, _ = build_timeframe_coverage(
            values,
            timeframe="1h",
            analysis_time_ms=analysis,
            requested_start_ms=requested,
            listing_start_ms=None,
        )
        self.assertTrue(unknown_listing.history_truncated_by_policy)
        self.assertTrue(unknown_listing.history_policy_boundary_applied)

    def test_missing_tail_marks_requested_range_partial(self):
        analysis = 10 * HOUR_MS
        values = [candle(index) for index in range(2, 9)]
        coverage, _ = build_timeframe_coverage(
            values,
            timeframe="1h",
            analysis_time_ms=analysis,
            requested_start_ms=2 * HOUR_MS,
            listing_start_ms=2 * HOUR_MS,
        )
        self.assertEqual(coverage.status, "PARTIAL")
        self.assertEqual(coverage.missing_suffix_interval_count, 1)
        self.assertFalse(coverage.requested_range_complete)

    def test_edge_of_map_precedes_old_coverage_when_search_is_complete(self):
        coverage = {
            "classificationUsable": True,
            "historyExhaustiveFromListing": False,
            "listingStartMs": None,
            "coverage15m": {"requestedRangeComplete": True},
            "coverage1h": {
                "historyCoverageDays": 180,
                "requestedLookbackDays": 180,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": 200 * DAY_MS,
            },
            "coverage4h": {
                "historyCoverageDays": 180,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": 200 * DAY_MS,
            },
        }
        state, _, evidence = _classification(
            coverage_context=coverage,
            observed={
                "observedHistoryHighBeforeSignal": 102.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": True,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": True}}
            },
            macro_target_context={
                "targets": {"tp3": {"macroResistanceCount": 0}}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "EDGE_OF_KNOWN_HISTORY")
        self.assertTrue(evidence["searchedHistorySufficient"])

    def test_incomplete_signal_tail_censors_edge_and_old_coverage_cohorts(self):
        state, reasons, evidence = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": False,
                "listingStartMs": None,
                "coverage15m": {"requestedRangeComplete": True},
                "coverage1h": {
                    "historyCoverageDays": 180,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
                "coverage4h": {
                    "historyCoverageDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
            },
            observed={
                "observedHistoryHighBeforeSignal": 102.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": True,
                "observedHistoryCompleteThroughSignalStart": False,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": True}}
            },
            macro_target_context={
                "targets": {"tp3": {"macroResistanceCount": 0}}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "HISTORY_CENSORED")
        self.assertIn(
            "OBSERVED_HISTORY_NOT_COMPLETE_THROUGH_SIGNAL_START", reasons
        )
        self.assertFalse(
            evidence["observedHistoryCompleteThroughSignalStart"]
        )

    def test_incomplete_legacy_engine_input_censors_negative_classification(self):
        state, reasons, evidence = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": False,
                "listingStartMs": None,
                "coverage15m": {"requestedRangeComplete": False},
                "coverage1h": {
                    "historyCoverageDays": 180,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
                "coverage4h": {
                    "historyCoverageDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
            },
            observed={
                "observedHistoryHighBeforeSignal": 110.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": False,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {"qualifiedMacroReferenceExists": True}}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
            recent_local_evidence_interpretable=False,
        )
        self.assertEqual(state, "HISTORY_CENSORED")
        self.assertIn(
            "RECENT_LEGACY_ENGINE_INPUT_NOT_INTERPRETABLE", reasons
        )
        self.assertFalse(evidence["recentRequestedRangeComplete"])
        self.assertFalse(evidence["recentLocalEvidenceInterpretable"])
        self.assertFalse(evidence["recentResearch30dRequestedRangeComplete"])

    def test_incomplete_research_30d_does_not_censor_known_local_zero(self):
        state, _, evidence = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": False,
                "listingStartMs": None,
                "coverage15m": {"requestedRangeComplete": False},
                "coverage1h": {
                    "historyCoverageDays": 180,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
                "coverage4h": {
                    "historyCoverageDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
            },
            observed={
                "observedHistoryHighBeforeSignal": 110.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": False,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {"qualifiedMacroReferenceExists": True}}
            },
            recent_raw_obstruction_tp3=0,
            recent_local_evidence_interpretable=True,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS")
        self.assertTrue(evidence["recentLocalEvidenceInterpretable"])
        self.assertFalse(evidence["recentResearch30dRequestedRangeComplete"])

    def test_young_exhaustive_listing_can_be_true_price_discovery(self):
        analysis = 30 * DAY_MS
        coverage = {
            "classificationUsable": True,
            "historyExhaustiveFromListing": True,
            "listingStartMs": 0,
            "coverage15m": {"requestedRangeComplete": True},
            "coverage1h": {
                "historyCoverageDays": 30,
                "requestedLookbackDays": 180,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": analysis,
            },
            "coverage4h": {
                "historyCoverageDays": 30,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": analysis,
            },
        }
        state, _, _ = _classification(
            coverage_context=coverage,
            observed={
                "observedHistoryHighBeforeSignal": 100.0,
                "entryAboveObservedHigh": True,
                "tp3AboveObservedHigh": True,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {"macroResistanceCount": 0}}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "TRUE_PRICE_DISCOVERY")

    def test_young_exhaustive_listing_can_be_edge_of_known_history(self):
        analysis = 30 * DAY_MS
        state, _, evidence = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": True,
                "listingStartMs": 0,
                "coverage15m": {"requestedRangeComplete": True},
                "coverage1h": {
                    "historyCoverageDays": 30,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": analysis,
                },
                "coverage4h": {
                    "historyCoverageDays": 30,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": analysis,
                },
            },
            observed={
                "observedHistoryHighBeforeSignal": 100.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": True,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {"macroResistanceCount": 0}}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "EDGE_OF_KNOWN_HISTORY")
        self.assertTrue(evidence["listingLimited"])

    def test_young_listing_with_positive_macro_evidence_keeps_macro_cohort(self):
        analysis = 30 * DAY_MS
        state, _, evidence = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": True,
                "listingStartMs": 0,
                "coverage15m": {"requestedRangeComplete": True},
                "coverage1h": {
                    "historyCoverageDays": 30,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": analysis,
                },
                "coverage4h": {
                    "historyCoverageDays": 30,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": analysis,
                },
            },
            observed={
                "observedHistoryHighBeforeSignal": 110.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": False,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {
                    "qualifiedMacroReferenceExists": True,
                    "qualifiedMacroResistanceExists": True,
                }}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS")
        self.assertTrue(evidence["listingLimited"])

    def test_frozen_hypotheses_distinguish_false_from_unavailable(self):
        base = {
            "classificationUsable": True,
            "recentRawObstructionCountToTP3": 0,
            "recentRequestedRangeComplete": True,
            "qualifiedMacroReferenceExistsToTP3": False,
            "qualifiedMacroResistanceExistsToTP3": False,
            "olderPriceCoverageExistsToTP3": True,
            "olderPriceCoverageAbsenceInterpretable": True,
            "macroResistanceAbsenceInterpretable": False,
            "macroReferenceAbsenceInterpretable": False,
            "searchedHistorySufficient": False,
        }
        unavailable = _frozen_hypothesis_eligibility(
            state="HISTORY_CENSORED",
            classification_evidence=base,
            role_context=None,
        )["hypotheses"]
        self.assertEqual(unavailable["H-MS1"]["evaluationStatus"], "ELIGIBLE")
        self.assertEqual(unavailable["H-MS2"]["evaluationStatus"], "UNAVAILABLE")
        self.assertEqual(unavailable["H-MS3"]["evaluationStatus"], "UNAVAILABLE")
        self.assertEqual(unavailable["H-MS4"]["evaluationStatus"], "UNAVAILABLE")
        self.assertEqual(unavailable["H-R5"]["evaluationStatus"], "UNAVAILABLE")
        self.assertEqual(unavailable["H-R1"]["evaluationStatus"], "UNAVAILABLE")

        complete = copy.deepcopy(base)
        complete.update({
            "macroResistanceAbsenceInterpretable": True,
            "macroReferenceAbsenceInterpretable": True,
            "searchedHistorySufficient": True,
        })
        eligible = _frozen_hypothesis_eligibility(
            state="OLD_PRICE_COVERAGE_ONLY",
            classification_evidence=complete,
            role_context={"suppressedSupports": []},
        )["hypotheses"]
        self.assertEqual(eligible["H-MS2"]["evaluationStatus"], "NOT_ELIGIBLE")
        self.assertEqual(eligible["H-MS3"]["evaluationStatus"], "ELIGIBLE")
        self.assertEqual(eligible["H-MS4"]["evaluationStatus"], "ELIGIBLE")
        self.assertEqual(eligible["H-R5"]["evaluationStatus"], "NOT_ELIGIBLE")
        self.assertEqual(eligible["H-R1"]["evaluationStatus"], "NOT_ELIGIBLE")

    def test_naturally_empty_pre_signal_history_is_listing_limited(self):
        analysis = DAY_MS
        state, reasons, _ = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": True,
                "listingStartMs": analysis - 15 * 60_000,
                "coverage15m": {"requestedRangeComplete": True},
                "coverage1h": {
                    "historyCoverageDays": 0,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": analysis,
                },
                "coverage4h": {
                    "historyCoverageDays": 0,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": analysis,
                },
            },
            observed={
                "observedHistoryHighBeforeSignal": None,
                "entryAboveObservedHigh": None,
                "tp3AboveObservedHigh": None,
                "observedHistoryCompleteThroughSignalStart": False,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {"qualifiedMacroReferenceExists": False}}
            },
            recent_raw_obstruction_tp3=None,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "LISTING_LIMITED")
        self.assertIn("LISTING_HISTORY_SHORTER_THAN_RESEARCH_MINIMUM", reasons)

    def test_price_discovery_requires_exhaustive_history(self):
        base_coverage = {
            "classificationUsable": True,
            "historyExhaustiveFromListing": True,
            "coverage15m": {"requestedRangeComplete": True},
            "coverage1h": {
                "historyCoverageDays": 200,
                "requestedLookbackDays": 180,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": 200 * DAY_MS,
            },
            "coverage4h": {
                "historyCoverageDays": 200,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": 200 * DAY_MS,
            },
            "listingStartMs": 0,
        }
        observed = {
            "observedHistoryHighBeforeSignal": 100.0,
            "entryAboveObservedHigh": True,
            "tp3AboveObservedHigh": True,
            "observedHistoryCompleteThroughSignalStart": True,
        }
        historical = {"targets": {"tp3": {"hasOlderPriceCoverage": False}}}
        macro = {"targets": {"tp3": {"qualifiedMacroReferenceExists": False}}}
        state, _, _ = _classification(
            coverage_context=base_coverage,
            observed=observed,
            historical_price_coverage=historical,
            macro_target_context=macro,
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, StructureCoverageState.TRUE_PRICE_DISCOVERY.value)
        censored = copy.deepcopy(base_coverage)
        censored["historyExhaustiveFromListing"] = False
        censored["coverage1h"]["historyCoverageDays"] = 30
        censored["coverage1h"]["requestedRangeComplete"] = False
        censored["coverage4h"]["historyCoverageDays"] = 0
        censored["coverage4h"]["requestedRangeComplete"] = False
        state, _, _ = _classification(
            coverage_context=censored,
            observed=observed,
            historical_price_coverage=historical,
            macro_target_context=macro,
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertNotEqual(state, StructureCoverageState.TRUE_PRICE_DISCOVERY.value)

    def test_structure_coverage_cohort_precedence(self):
        coverage = {
            "classificationUsable": True,
            "historyExhaustiveFromListing": False,
            "coverage15m": {"requestedRangeComplete": True},
            "coverage1h": {
                "historyCoverageDays": 180,
                "requestedLookbackDays": 180,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": 200 * DAY_MS,
            },
            "coverage4h": {
                "historyCoverageDays": 180,
                "requestedRangeComplete": True,
                "historyExpectedEndMs": 200 * DAY_MS,
            },
            "listingStartMs": None,
        }
        observed = {
            "observedHistoryHighBeforeSignal": 110.0,
            "entryAboveObservedHigh": False,
            "tp3AboveObservedHigh": False,
            "observedHistoryCompleteThroughSignalStart": True,
        }

        def classify(*, recent=0, macro=False, traded=False):
            return _classification(
                coverage_context=coverage,
                observed=observed,
                historical_price_coverage={
                    "targets": {"tp3": {"hasOlderPriceCoverage": traded}}
                },
                macro_target_context={
                    "targets": {"tp3": {
                        "qualifiedMacroReferenceExists": macro,
                        "qualifiedMacroResistanceExists": macro,
                    }}
                },
                recent_raw_obstruction_tp3=recent,
                historical_min_coverage_days=180,
            )[0]

        self.assertEqual(classify(recent=1), "MAPPED_LOCAL")
        self.assertEqual(
            classify(macro=True, traded=True),
            "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS",
        )
        self.assertEqual(classify(traded=True), "OLD_PRICE_COVERAGE_ONLY")
        self.assertEqual(classify(), "NO_STRUCTURE_IN_SEARCHED_HISTORY")

    def test_any_qualified_macro_reference_prevents_false_extended_void(self):
        state, _, _ = _classification(
            coverage_context={
                "classificationUsable": True,
                "historyExhaustiveFromListing": True,
                "coverage15m": {"requestedRangeComplete": True},
                "coverage1h": {
                    "historyCoverageDays": 200,
                    "requestedLookbackDays": 180,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
                "coverage4h": {
                    "historyCoverageDays": 200,
                    "requestedRangeComplete": True,
                    "historyExpectedEndMs": 200 * DAY_MS,
                },
                "listingStartMs": 0,
            },
            observed={
                "observedHistoryHighBeforeSignal": 110.0,
                "entryAboveObservedHigh": False,
                "tp3AboveObservedHigh": False,
                "observedHistoryCompleteThroughSignalStart": True,
            },
            historical_price_coverage={
                "targets": {"tp3": {"hasOlderPriceCoverage": False}}
            },
            macro_target_context={
                "targets": {"tp3": {
                    "qualifiedMacroReferenceExists": True,
                    "qualifiedMacroSupportExists": True,
                    "qualifiedMacroResistanceExists": False,
                    "macroResistanceCount": 0,
                }}
            },
            recent_raw_obstruction_tp3=0,
            historical_min_coverage_days=180,
        )
        self.assertEqual(state, "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS")

    def test_observed_range_uses_listing_4h_history_plus_recent_1h_tail(self):
        analysis = 200 * DAY_MS
        old_4h = candle(0, interval_ms=4 * HOUR_MS, high=150, low=80, close=100)
        recent_1h = candle(190 * 24, high=120, low=95, close=110)
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=(),
            candles_1h=(recent_1h,),
            macro_candles_1h=(recent_1h,),
            candles_4h=(old_4h,),
            analysis_time_ms=analysis,
            entry_price=130.0,
            listing_start_ms=0,
            requested_start_ms_by_timeframe={
                "15m": analysis - 30 * DAY_MS,
                "1h": analysis - 180 * DAY_MS,
                "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        observed = result["observedHistoryRange"]
        self.assertEqual(observed["observedHistoryHighBeforeSignal"], 150)
        self.assertEqual(observed["observedHistorySourceTimeframe"], "4h_WITH_1h_TAIL")
        registry = result["macroStructureMemory"]["registry"]
        self.assertEqual(registry["references"], [])
        self.assertFalse(
            registry["evidenceAvailabilityByTimeframe"]["1h"]["available"]
        )
        self.assertFalse(
            registry["evidenceAvailabilityByTimeframe"]["4h"]["available"]
        )
        historical_tp3 = result["historicalPriceCoverage"]["targets"]["tp3"]
        self.assertFalse(historical_tp3["absenceInterpretable"])
        macro_tp3 = result["macroStructureMemory"]["targetContext"][
            "targets"
        ]["tp3"]
        self.assertFalse(
            macro_tp3["macroResistanceAbsenceInterpretable"]
        )

    def test_observed_4h_signal_container_is_replaced_by_known_1h_tail(self):
        analysis = 8 * HOUR_MS
        four_hour = (
            candle(0, interval_ms=4 * HOUR_MS, high=110, low=80),
            candle(1, interval_ms=4 * HOUR_MS, high=999, low=80),
        )
        one_hour = tuple(
            candle(index, high=(120 if index < 7 else 998), low=90)
            for index in range(4, 8)
        )
        signal_15m = candle(
            31, interval_ms=15 * 60_000, high=998, low=95
        )
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=(signal_15m,),
            candles_1h=one_hour,
            macro_candles_1h=one_hour,
            candles_4h=four_hour,
            analysis_time_ms=analysis,
            entry_price=130.0,
            listing_start_ms=0,
            requested_start_ms_by_timeframe={
                "15m": 0, "1h": 0, "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        observed = result["observedHistoryRange"]
        self.assertEqual(observed["knownBeforeSignalMs"], signal_15m.open_time_ms)
        self.assertEqual(observed["observedHistoryHighBeforeSignal"], 120)
        self.assertEqual(
            observed["observedHistorySourceTimeframe"], "4h_WITH_1h_TAIL"
        )
        self.assertFalse(
            observed["observedHistoryCompleteThroughSignalStart"]
        )
        self.assertFalse(observed["allTimeHighKnown"])
        self.assertEqual(
            observed["allTimeHighKnownReason"],
            "INCOMPLETE_TO_SIGNAL_START",
        )

    def test_observed_range_stitches_known_15m_tail_before_signal(self):
        analysis = 8 * HOUR_MS
        four_hour = (
            candle(0, interval_ms=4 * HOUR_MS, high=110, low=80),
            candle(1, interval_ms=4 * HOUR_MS, high=999, low=80),
        )
        one_hour = tuple(
            candle(index, high=(120 if index < 7 else 998), low=90)
            for index in range(4, 8)
        )
        fifteen_minute = tuple(
            candle(
                index,
                interval_ms=15 * 60_000,
                high=(140 if index == 30 else (999 if index == 31 else 115)),
                low=95,
            )
            for index in range(28, 32)
        )
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=fifteen_minute,
            candles_1h=one_hour,
            macro_candles_1h=one_hour,
            candles_4h=four_hour,
            analysis_time_ms=analysis,
            entry_price=130.0,
            listing_start_ms=0,
            requested_start_ms_by_timeframe={
                "15m": 0, "1h": 0, "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        observed = result["observedHistoryRange"]
        self.assertEqual(observed["observedHistoryHighBeforeSignal"], 140)
        self.assertEqual(
            observed["observedHistorySourceTimeframe"],
            "4h_WITH_1h_TAIL_WITH_15m_TAIL",
        )
        self.assertTrue(
            observed["observedHistoryCompleteThroughSignalStart"]
        )

    def test_complete_1h_wins_over_same_start_gapped_4h_for_observed_range(self):
        analysis = 16 * HOUR_MS
        fifteen_minute = tuple(
            candle(index, interval_ms=15 * 60_000)
            for index in range(64)
        )
        one_hour = tuple(candle(index) for index in range(16))
        gapped_four_hour = tuple(
            candle(index, interval_ms=4 * HOUR_MS)
            for index in (0, 2, 3)
        )
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=fifteen_minute,
            candles_1h=one_hour,
            macro_candles_1h=one_hour,
            candles_4h=gapped_four_hour,
            analysis_time_ms=analysis,
            entry_price=105.0,
            listing_start_ms=0,
            requested_start_ms_by_timeframe={
                "15m": 0, "1h": 0, "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        observed = result["observedHistoryRange"]
        self.assertEqual(
            observed["observedHistorySourceTimeframe"],
            "1h_WITH_15m_TAIL",
        )
        self.assertTrue(
            observed["observedHistoryCompleteThroughSignalStart"]
        )
        self.assertTrue(observed["allTimeHighKnown"])
        self.assertEqual(
            result["historyCoverageContext"]["coverage4h"]["status"],
            "PARTIAL",
        )

    def test_missing_signal_candle_cannot_move_boundary_to_older_15m_bar(self):
        analysis = 8 * HOUR_MS
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=tuple(
                candle(index, interval_ms=15 * 60_000)
                for index in range(28, 31)
            ),
            candles_1h=tuple(candle(index) for index in range(4, 8)),
            macro_candles_1h=tuple(candle(index) for index in range(4, 8)),
            candles_4h=tuple(
                candle(index, interval_ms=4 * HOUR_MS)
                for index in range(2)
            ),
            analysis_time_ms=analysis,
            entry_price=100.0,
            listing_start_ms=0,
            requested_start_ms_by_timeframe={
                "15m": 7 * HOUR_MS,
                "1h": 4 * HOUR_MS,
                "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        observed = result["observedHistoryRange"]
        self.assertEqual(
            observed["signalCandleOpenMs"], analysis - 15 * 60_000
        )
        self.assertFalse(observed["signalCandleBoundaryKnown"])
        self.assertFalse(
            observed["observedHistoryCompleteThroughSignalStart"]
        )


class MacroRegistryTest(unittest.TestCase):
    @staticmethod
    def shifted_4h_macro_history(start_index=0):
        interval = 4 * HOUR_MS
        values = []
        for relative_index in range(40):
            index = start_index + relative_index
            high, low, close = 101.0, 99.0, 100.0
            if relative_index == 18:
                high, low, close = 110.0, 99.0, 104.0
            if relative_index in {23, 28}:
                high, low, close = 110.0, 105.0, 106.0
            if relative_index in {24, 29}:
                high, low, close = 104.0, 100.0, 101.0
            values.append(candle(
                index, interval_ms=interval, high=high, low=low, close=close
            ))
        return values

    def test_macro_role_flip_requires_post_retest_reaction(self):
        values = [
            candle(0, high=101, low=99, close=100),
            candle(1, high=103, low=100, close=102),
            candle(2, high=103, low=102, close=102),
            candle(3, high=102, low=100, close=102),
            candle(4, high=103, low=102, close=102),
        ]
        retest_only = _interaction_evidence(
            values,
            interval_ms=HOUR_MS,
            low=99,
            high=101,
            origin_role="RESISTANCE",
            first_formed_at_ms=0,
            reference_atr=10,
        )
        self.assertTrue(retest_only["roleFlipRetested"])
        self.assertFalse(retest_only["roleFlip"])
        self.assertIsNone(retest_only["validatedRoleFlipAtMs"])
        self.assertEqual(retest_only["referenceRole"], "RESISTANCE")

        values[4] = candle(4, high=106, low=102, close=105)
        confirmed = _interaction_evidence(
            values,
            interval_ms=HOUR_MS,
            low=99,
            high=101,
            origin_role="RESISTANCE",
            first_formed_at_ms=0,
            reference_atr=10,
        )
        self.assertTrue(confirmed["roleFlip"])
        self.assertEqual(confirmed["referenceRole"], "SUPPORT")
        self.assertEqual(
            confirmed["reactionCountByRole"],
            {"SUPPORT": 1, "RESISTANCE": 0},
        )

    def test_macro_reaction_window_does_not_jump_across_timeframe_gap(self):
        evidence = _interaction_evidence(
            [
                candle(0, high=101, low=99),
                candle(2, high=110, low=102, close=105),
            ],
            interval_ms=HOUR_MS,
            low=99,
            high=101,
            origin_role="SUPPORT",
            first_formed_at_ms=0,
            reference_atr=1,
        )
        self.assertEqual(evidence["reactionCount"], 0)

    def test_macro_confirmation_candle_is_not_post_formation_touch(self):
        formed_at = HOUR_MS
        evidence = _interaction_evidence(
            [
                candle(0, high=101, low=99, close=100),
                candle(1, high=110, low=109, close=109.5),
            ],
            interval_ms=HOUR_MS,
            low=99,
            high=101,
            origin_role="RESISTANCE",
            first_formed_at_ms=formed_at,
            reference_atr=1,
        )
        self.assertEqual(evidence["touchCount"], 0)
        self.assertIsNone(evidence["lastInteractedAtMs"])

    def test_missing_timeframe_bar_breaks_macro_touch_episode(self):
        evidence = _interaction_evidence(
            [
                candle(0, high=101, low=99),
                candle(2, high=101, low=99),
            ],
            interval_ms=HOUR_MS,
            low=99,
            high=101,
            origin_role="RESISTANCE",
            first_formed_at_ms=0,
            reference_atr=1,
        )
        self.assertEqual(evidence["touchCount"], 2)

    def test_confirmed_4h_swing_with_reactions_creates_raw_evidence_reference(self):
        interval = 4 * HOUR_MS
        values = self.shifted_4h_macro_history()
        analysis = 40 * interval
        result = build_macro_structure_registry(
            {"1h": (), "4h": values}, analysis_time_ms=analysis
        )
        swing_highs = [
            item for item in result["references"]
            if "CONFIRMED_4H_SWING_HIGH" in item["macroQualificationReasons"]
        ]
        self.assertTrue(swing_highs)
        reference = max(swing_highs, key=lambda item: item["center"])
        self.assertTrue(reference["evidence"]["reaction"])
        self.assertGreaterEqual(reference["evidence"]["touchCount"], 2)
        self.assertNotIn("score", result)
        self.assertFalse(reference["actionable"])

    def test_unknown_listing_prefix_keeps_positive_macro_evidence_only(self):
        interval = 4 * HOUR_MS
        values = self.shifted_4h_macro_history(start_index=5)
        analysis = 45 * interval
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=(),
            candles_1h=(),
            macro_candles_1h=(),
            candles_4h=values,
            analysis_time_ms=analysis,
            entry_price=105.0,
            listing_start_ms=None,
            requested_start_ms_by_timeframe={
                "15m": analysis - DAY_MS,
                "1h": analysis - DAY_MS,
                "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        coverage = result["historyCoverageContext"]["coverage4h"]
        availability = result["macroStructureMemory"]["registry"][
            "evidenceAvailabilityByTimeframe"
        ]["4h"]
        self.assertFalse(coverage["requestedRangeComplete"])
        self.assertGreater(coverage["missingPrefixIntervalCount"], 0)
        self.assertTrue(availability["positiveEvidenceUsable"])
        self.assertTrue(availability["available"])
        self.assertEqual(
            availability["reason"],
            "PREFIX_INCOMPLETE_POSITIVE_EVIDENCE_ONLY",
        )
        self.assertTrue(
            result["macroStructureMemory"]["registry"]["references"]
        )
        self.assertFalse(
            result["macroStructureMemory"]["targetContext"]
            ["evidenceAvailability"]["absenceInterpretable"]
        )
        historical_tp3 = result["historicalPriceCoverage"]["targets"]["tp3"]
        self.assertIsNone(historical_tp3["hasOlderPriceCoverage"])
        self.assertFalse(historical_tp3["hasOlderPriceCoverageObserved"])
        self.assertIsNone(historical_tp3["olderDistinctTradingEpisodes"])
        self.assertEqual(
            historical_tp3["olderDistinctTradingEpisodesObserved"], 0
        )
        macro_tp3 = result["macroStructureMemory"]["targetContext"][
            "targets"
        ]["tp3"]
        self.assertIsNone(macro_tp3["macroReferenceExists"])
        self.assertFalse(macro_tp3["macroReferenceObserved"])
        self.assertIsNone(macro_tp3["macroResistanceCount"])
        self.assertEqual(macro_tp3["macroResistanceCountObserved"], 0)

        macro_tp5 = result["macroStructureMemory"]["targetContext"][
            "targets"
        ]["tp5"]
        self.assertTrue(macro_tp5["macroReferenceExists"])
        self.assertIsNone(macro_tp5["macroResistanceCount"])
        self.assertGreaterEqual(macro_tp5["macroResistanceCountObserved"], 1)
        self.assertIsNone(macro_tp5["nearestMacroResistance"])
        self.assertIsNotNone(macro_tp5["nearestMacroResistanceObserved"])
        self.assertIsNone(macro_tp5["referenceIds"])
        self.assertTrue(macro_tp5["referenceIdsObserved"])

    def test_incomplete_price_buckets_keep_presence_but_not_exact_counts(self):
        analysis = 200 * DAY_MS
        # Rebuild in chronological order at ages 35d -> 0d, leaving the
        # 35–180d policy prefix unavailable while retaining one positive hit.
        values = []
        for age_hours in range(35 * 24, 0, -1):
            open_time = analysis - age_hours * HOUR_MS
            hit = age_hours == 34 * 24
            values.append(Candle(
                open_time_ms=open_time,
                close_time_ms=open_time + HOUR_MS - 1,
                open=100.0 if hit else 90.0,
                high=104.0 if hit else 91.0,
                low=99.0 if hit else 89.0,
                close=100.0 if hit else 90.0,
            ))
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=(),
            candles_1h=values,
            macro_candles_1h=values,
            candles_4h=(),
            analysis_time_ms=analysis,
            entry_price=100.0,
            requested_start_ms_by_timeframe={
                "15m": analysis - 30 * DAY_MS,
                "1h": analysis - 180 * DAY_MS,
                "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        target = result["historicalPriceCoverage"]["targets"]["tp3"]
        bucket = target["buckets"]["OLDER_30_60"]
        self.assertTrue(bucket["hasTradedInCorridor"])
        self.assertTrue(bucket["hasTradedInCorridorObserved"])
        self.assertFalse(bucket["absenceInterpretable"])
        self.assertIsNone(bucket["tradedBarCount"])
        self.assertGreater(bucket["tradedBarCountObserved"], 0)
        self.assertIsNone(bucket["distinctTradingEpisodes"])
        self.assertEqual(
            bucket["coverageEvidenceStatus"],
            "POSITIVE_OBSERVED_PARTIAL_COUNT",
        )
        self.assertTrue(target["hasOlderPriceCoverage"])
        self.assertIsNone(target["olderTradedBarCount"])
        self.assertGreater(target["olderTradedBarCountObserved"], 0)

    def test_bucket_completeness_is_independent_from_older_missing_prefix(self):
        analysis = 200 * DAY_MS
        values = [
            Candle(
                open_time_ms=analysis - age_hours * HOUR_MS,
                close_time_ms=analysis - age_hours * HOUR_MS + HOUR_MS - 1,
                open=90.0,
                high=91.0,
                low=89.0,
                close=90.0,
            )
            for age_hours in range(60 * 24, 0, -1)
        ]
        result = build_market_structure_research_context(
            recent_shadow={"marketStructureStatus": "UNAVAILABLE"},
            native_recent_snapshot={"timeframes": {}},
            candles_15m=(),
            candles_1h=values,
            macro_candles_1h=values,
            candles_4h=(),
            analysis_time_ms=analysis,
            entry_price=100.0,
            requested_start_ms_by_timeframe={
                "15m": analysis - 30 * DAY_MS,
                "1h": analysis - 180 * DAY_MS,
                "4h": 0,
            },
            config=DEFAULT_RESEARCH_CONFIG,
        )
        target = result["historicalPriceCoverage"]["targets"]["tp3"]
        known_bucket = target["buckets"]["OLDER_30_60"]
        missing_bucket = target["buckets"]["OLDER_60_90"]
        self.assertTrue(known_bucket["searchedRangeComplete"])
        self.assertTrue(known_bucket["absenceInterpretable"])
        self.assertFalse(known_bucket["hasTradedInCorridor"])
        self.assertEqual(known_bucket["tradedBarCount"], 0)
        self.assertFalse(missing_bucket["searchedRangeComplete"])
        self.assertIsNone(missing_bucket["hasTradedInCorridor"])
        # The 30–180d aggregate still cannot claim an exact absence/count.
        self.assertFalse(target["absenceInterpretable"])
        self.assertIsNone(target["hasOlderPriceCoverage"])
        self.assertIsNone(target["olderTradedBarCount"])

    def test_single_non_swing_wick_does_not_create_macro_reference(self):
        interval = 4 * HOUR_MS
        values = [
            candle(
                index,
                interval_ms=interval,
                high=100.0 + index,
                low=98.0 + index,
                close=99.0 + index,
            )
            for index in range(40)
        ]
        result = build_macro_structure_registry(
            {"1h": (), "4h": values}, analysis_time_ms=40 * interval
        )
        self.assertEqual(result["references"], [])


class RoleLifecycleTest(unittest.TestCase):
    NOW = 200 * DAY_MS

    def test_fresh_unproven(self):
        zone = zone_fixture(now=self.NOW)
        zone["firstConfirmedAtMs"] = self.NOW - 45 * 60_000
        zone["validatedAtMs"] = None
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(value["roleLifecycleClass"], "FRESH_UNPROVEN")
        self.assertFalse(value["directionalEligibleShadowV2"])

    def test_failed_reaction_does_not_override_explicit_zero_successes(self):
        zone = zone_fixture(now=self.NOW)
        zone.update({
            "touchCount": 1,
            "reactionCount": 1,
            "successfulReactionCount": 0,
            "reactionHistory": [{
                "role": "SUPPORT",
                "status": "REACTION_FAILED",
                "touchAtMs": self.NOW - HOUR_MS,
                "resolvedAtMs": self.NOW - HOUR_MS // 2,
            }],
        })
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(value["roleLifecycleClass"], "FRESH_UNPROVEN")

    def test_frozen_hypothesis_manifest_matches_runtime_ids(self):
        manifest = json.loads(
            (BASE / "MARKET_STRUCTURE_MEMORY_RESEARCH_V0_HYPOTHESES.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(
            tuple(item["id"] for item in manifest["hypotheses"]),
            FROZEN_HYPOTHESIS_IDS,
        )
        self.assertEqual(
            main.MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
            MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
        )

    def test_legacy_release_a_freeze_manifest_hashes_remain_exact(self):
        freeze = json.loads(
            (BASE / "MARKET_STRUCTURE_RESEARCH_V0_FREEZE_MANIFEST.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(
            freeze["semanticManifestHash"],
            MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
        )
        for relative, expected in freeze["frozenArtifacts"].items():
            actual = hashlib.sha256((BASE / relative).read_bytes()).hexdigest()
            self.assertEqual(actual, expected, relative)

    def test_current_refreeze_manifest_versions_and_hashes_are_exact(self):
        freeze_path = BASE / "MARKET_STRUCTURE_RESEARCH_V1_FREEZE_MANIFEST.json"
        freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
        versions = freeze["versions"]
        semantic_hashes = freeze["semanticManifestHashes"]

        self.assertEqual(
            versions["marketStructureResearchVersion"],
            main.MARKET_STRUCTURE_RESEARCH_VERSION,
        )
        self.assertEqual(
            versions["marketStructureEngineVersion"],
            main.MARKET_STRUCTURE_ENGINE_VERSION,
        )
        self.assertEqual(
            versions["marketStructureSchemaVersion"],
            main.MARKET_STRUCTURE_SCHEMA_VERSION,
        )
        self.assertEqual(
            versions["marketStructureProjectionVersion"],
            main.MARKET_STRUCTURE_PROJECTION_VERSION,
        )
        self.assertEqual(
            versions["roleLifecycleKernelVersion"],
            ROLE_LIFECYCLE_KERNEL_VERSION,
        )
        self.assertEqual(
            versions["roleEpisodeOriginVersion"], ROLE_EPISODE_ORIGIN_VERSION
        )
        self.assertEqual(
            versions["geometricSupportSelectorVersion"],
            GEOMETRIC_SUPPORT_SELECTOR_VERSION,
        )
        self.assertEqual(
            versions["kernelDirectionalVersion"], KERNEL_DIRECTIONAL_VERSION
        )
        self.assertEqual(
            versions["historicalLevelRegistryVersion"],
            HISTORICAL_LEVEL_REGISTRY_VERSION,
        )
        self.assertEqual(
            versions["downsideTargetAwareStructureVersion"],
            DOWNSIDE_TARGET_AWARE_STRUCTURE_VERSION,
        )
        self.assertEqual(
            semantic_hashes["marketStructureResearch"],
            MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            semantic_hashes["roleLifecycleKernel"],
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            semantic_hashes["roleEpisodeOrigin"],
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            semantic_hashes["geometricSupportSelector"],
            GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            semantic_hashes["kernelDirectional"],
            KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            semantic_hashes["historicalLevelRegistry"],
            HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH,
        )
        previous_path = BASE / freeze["supersedesForCurrentResearch"][
            "manifestFile"
        ]
        self.assertEqual(
            hashlib.sha256(previous_path.read_bytes()).hexdigest(),
            freeze["supersedesForCurrentResearch"]["manifestFileSha256"],
        )
        for relative, expected in freeze["frozenArtifacts"].items():
            actual = hashlib.sha256((BASE / relative).read_bytes()).hexdigest()
            self.assertEqual(actual, expected, relative)

    def flipped_zone(self):
        zone = zone_fixture(now=self.NOW, state="FLIPPED_TO_SUPPORT")
        flip_at = self.NOW - 30 * 60_000
        old_touch = zone["firstConfirmedAtMs"] + HOUR_MS
        zone.update({
            "originKind": "HIGH",
            "directionalState": "CONTESTED",
            "touchCount": 20,
            "reactionCount": 15,
            "successfulReactionCount": 15,
            "breakCount": 1,
            "roleFlipCount": 1,
            "lastRoleFlipTimeMs": flip_at,
            "structuralEvents": [
                {"event": "RESISTANCE_TOUCH_STARTED", "confirmedAtMs": old_touch},
                {"event": "ROLE_FLIPPED_TO_SUPPORT", "confirmedAtMs": flip_at},
            ],
            "reactionHistory": [{
                "role": "RESISTANCE", "status": "REACTION_CONFIRMED",
                "resolvedAtMs": old_touch + HOUR_MS,
            }],
        })
        return zone, flip_at

    def test_old_resistance_new_support_unconfirmed(self):
        zone, flip_at = self.flipped_zone()
        zone["structuralEvents"].append({
            "event": "SUPPORT_TOUCH_STARTED", "confirmedAtMs": flip_at
        })
        zone["touchCount"] += 1
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(
            value["roleLifecycleClass"],
            "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
        )
        self.assertEqual(value["touchCountSinceCurrentRole"], 0)
        self.assertTrue(value["directionalEligibleShadowV2"])
        self.assertFalse(value["directionalEligibleLegacy"])

    def test_same_role_reclaim_exposes_frozen_v0_and_kernel_views_separately(self):
        zone = zone_fixture(now=self.NOW, state="RECLAIMED_SUPPORT")
        first_touch = self.NOW - 4 * HOUR_MS
        second_touch = self.NOW - 3 * HOUR_MS
        break_at = self.NOW - 2 * HOUR_MS
        reclaim_at = self.NOW - HOUR_MS
        zone.update({
            "directionalState": "CONTESTED",
            "touchCount": 2,
            "breakCount": 1,
            "reclaimCount": 1,
            "structuralEvents": [
                {
                    "event": "SUPPORT_TOUCH_STARTED",
                    "confirmedAtMs": first_touch,
                },
                {
                    "event": "SUPPORT_TOUCH_STARTED",
                    "confirmedAtMs": second_touch,
                },
                {"event": "SUPPORT_BREAK", "confirmedAtMs": break_at},
                {"event": "SUPPORT_RECLAIM", "confirmedAtMs": reclaim_at},
            ],
        })

        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )

        self.assertFalse(value["directionalEligibleLegacy"])
        self.assertEqual(
            value["directionalRejectReasonLegacy"],
            "DIRECTIONAL_STATE_CONTESTED",
        )
        self.assertEqual(value["roleLifecycleClass"], "HEAVILY_CONTESTED")
        self.assertFalse(value["directionalEligibleShadowV2"])
        self.assertEqual(value["directionalConfidenceShadow"], "LOW")
        self.assertEqual(
            value["kernelSupportLifecycleStage"], "NEW_ROLE_UNCONFIRMED"
        )
        self.assertEqual(
            value["kernelRoleResolutionState"], "PENDING_VALIDATION"
        )
        self.assertEqual(value["kernelContestationState"], "NORMAL")
        self.assertTrue(value["kernelDirectionalEligible"])
        self.assertEqual(value["kernelDirectionalConfidence"], "LOW")
        self.assertEqual(
            value["kernelDirectionalSemanticManifestHash"],
            KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH,
        )

    def test_new_role_retested_and_confirmed(self):
        zone, flip_at = self.flipped_zone()
        zone["structuralEvents"].append({
            "event": "SUPPORT_TOUCH_STARTED", "confirmedAtMs": flip_at + 60_000
        })
        zone["touchCount"] += 1
        retested = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(
            retested["roleLifecycleClass"],
            "HISTORICAL_LEVEL_NEW_ROLE_RETESTED",
        )
        zone["reactionHistory"].append({
            "role": "SUPPORT", "status": "REACTION_CONFIRMED",
            "resolvedAtMs": flip_at + 10 * 60_000,
        })
        zone["reactionCount"] += 1
        zone["successfulReactionCount"] += 1
        confirmed = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(
            confirmed["roleLifecycleClass"],
            "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED",
        )
        self.assertEqual(confirmed["directionalConfidenceShadow"], "HIGH")

    def test_failed_current_role(self):
        zone = zone_fixture(
            now=self.NOW, state="BROKEN_SUPPORT", active_role=None
        )
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(value["roleLifecycleClass"], "FAILED_CURRENT_ROLE")
        self.assertEqual(value["directionalConfidenceShadow"], "NONE")

    def test_break_before_flip_is_historical_interaction_without_old_touch(self):
        zone = zone_fixture(now=self.NOW, state="FLIPPED_TO_SUPPORT")
        flip_at = self.NOW - 30 * 60_000
        break_at = flip_at - HOUR_MS
        zone.update({
            "originKind": "HIGH",
            "directionalState": "CONTESTED",
            "touchCount": 2,
            "roleFlipCount": 1,
            "lastRoleFlipTimeMs": flip_at,
            "structuralEvents": [
                {"event": "RESISTANCE_BREAK", "confirmedAtMs": break_at},
                {"event": "ROLE_FLIPPED_TO_SUPPORT", "confirmedAtMs": flip_at},
            ],
        })
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertEqual(value["historicalTouchCountBeforeCurrentRole"], 0)
        self.assertEqual(value["historicalReactionCountBeforeCurrentRole"], 0)
        self.assertEqual(value["historicalBreakCountBeforeCurrentRole"], 1)
        self.assertTrue(value["historicalInteractionBeforeCurrentRole"])
        self.assertEqual(
            value["roleLifecycleClass"],
            "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
        )

    def test_semantic_availability_is_independent_of_directional_state(self):
        zone = zone_fixture(now=self.NOW)
        zone["directionalState"] = None
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertTrue(value["semanticAvailable"])
        self.assertFalse(value["directionalEligibleLegacy"])
        self.assertIn(
            "DIRECTIONAL_STATE_UNAVAILABLE",
            value["directionalRejectReasonsLegacy"],
        )

    def test_origin_and_availability_are_distinct_and_legacy_reason_is_exact(self):
        zone = zone_fixture(now=self.NOW)
        origin = self.NOW - 2 * HOUR_MS
        available = origin + 30 * 60_000
        zone.update({
            "zoneId": f"15m:S:{origin}",
            "pivotIds": [f"15m:LOW:{origin}"],
            "firstConfirmedAtMs": available,
            "validatedAtMs": available + 60_000,
        })
        value = build_level_role_lifecycle(
            zone,
            analysis_time_ms=self.NOW,
            entry_price=98.0,
            legacy_telemetry={
                "geometricEligible": False,
                "directionalEligible": False,
                "directionalExclusionReasons": ["SUPPORT_ABOVE_REFERENCE_PRICE"],
                "distancePct": 1.0,
            },
            explicit_timestamps={
                "originTimeMs": origin,
                "availableAtMs": available,
                "currentRoleSinceMs": available,
            },
        )
        self.assertEqual(value["originTimeMs"], origin)
        self.assertEqual(value["availableAtMs"], available)
        self.assertEqual(
            value["directionalRejectReasonLegacy"],
            "SUPPORT_ABOVE_REFERENCE_PRICE",
        )

    def test_zone_id_timestamp_is_never_used_as_origin_fallback(self):
        zone = zone_fixture(now=self.NOW)
        zone["zoneId"] = f"15m:S:{self.NOW - DAY_MS}"
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0
        )
        self.assertIsNone(value["originTimeMs"])
        self.assertFalse(value["explicitTimestampComplete"])
        self.assertIsNone(value["zoneAgeHours"])
        self.assertIsNone(value["zoneAgeBucket"])

    def test_transition_touch_is_not_historical_interaction(self):
        zone, flip_at = self.flipped_zone()
        zone["structuralEvents"] = [
            {"event": "ROLE_FLIPPED_TO_SUPPORT", "confirmedAtMs": flip_at},
            {"event": "SUPPORT_TOUCH_STARTED", "confirmedAtMs": flip_at},
        ]
        zone["reactionHistory"] = []
        zone["touchCount"] = 1
        zone["reactionCount"] = 0
        zone["successfulReactionCount"] = 0
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101,
        )
        self.assertFalse(value["historicalInteractionBeforeCurrentRole"])
        self.assertNotIn(
            value["roleLifecycleClass"],
            {
                "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
                "HISTORICAL_LEVEL_NEW_ROLE_RETESTED",
                "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED",
            },
        )

    def test_pre_role_touch_resolving_later_is_not_post_role_reaction(self):
        zone, flip_at = self.flipped_zone()
        zone["reactionHistory"] = [{
            "role": "SUPPORT",
            "status": "REACTION_CONFIRMED",
            "touchAtMs": flip_at - 60_000,
            "resolvedAtMs": flip_at + 60_000,
        }]
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101,
        )
        self.assertEqual(value["reactionCountSinceCurrentRole"], 0)

    def test_last_reaction_timestamp_means_last_confirmed_reaction(self):
        zone = zone_fixture(now=self.NOW)
        confirmed_at = self.NOW - 2 * HOUR_MS
        zone["reactionHistory"] = [
            {
                "role": "SUPPORT", "status": "REACTION_CONFIRMED",
                "resolvedAtMs": confirmed_at,
            },
            {
                "role": "SUPPORT", "status": "REACTION_FAILED",
                "resolvedAtMs": self.NOW - HOUR_MS,
            },
        ]
        value = build_level_role_lifecycle(
            zone, analysis_time_ms=self.NOW, entry_price=101.0,
            explicit_timestamps={
                "originTimeMs": zone["firstConfirmedAtMs"] - HOUR_MS,
                "availableAtMs": zone["firstConfirmedAtMs"],
                "currentRoleSinceMs": zone["firstConfirmedAtMs"],
                "timestampArchitectureVersion": "TEST_EXPLICIT_V1",
            },
        )
        self.assertEqual(value["lastReactionAtMs"], confirmed_at)
        self.assertEqual(
            value["lastReactionTimestampSemantics"],
            "LAST_CONFIRMED_REACTION_RESOLUTION",
        )
        self.assertEqual(value["timestampArchitectureVersion"], "TEST_EXPLICIT_V1")

    def test_nearest_directional_is_selected_across_timeframes(self):
        context = build_role_lifecycle_context(
            {"timeframes": {
                "15m": {"supportResistance": {
                    "zones": [],
                    "nearestDirectionalSupport": {
                        "zoneId": "near-15m", "distancePct": 0.2,
                    },
                }},
                "1h": {"supportResistance": {
                    "zones": [],
                    "nearestDirectionalSupport": {
                        "zoneId": "far-1h", "distancePct": 2.0,
                    },
                }},
            }},
            analysis_time_ms=self.NOW,
            entry_price=100.0,
            suppressed_max_distance_pct=3.0,
        )
        self.assertEqual(
            context["nearestDirectionalSupport"]["zoneId"], "near-15m"
        )
        self.assertEqual(
            context["suppressedDirectionalSupports"],
            context["suppressedSupports"],
        )
        self.assertEqual(
            context["suppressedDirectionalResistances"],
            context["suppressedResistances"],
        )


class CacheExportDeterminismTest(unittest.TestCase):
    def test_manual_smoke_fixture_freezes_real_b_and_c_semantics(self):
        fixture = json.loads(
            (BASE / "fixtures" / "market_structure_manual_smoke_v1.json")
            .read_text(encoding="utf-8")
        )
        examples = {
            item["stage32Case"]: item for item in fixture["examples"]
        }
        old_coverage = examples["B_OLD_PRICE_COVERAGE_ONLY"]
        self.assertEqual(
            old_coverage["structureCoverageState"],
            "OLD_PRICE_COVERAGE_ONLY",
        )
        self.assertEqual(old_coverage["recentRawObstructionToTp3"], 0)
        self.assertTrue(old_coverage["olderPriceCoverageToTp3"])
        self.assertGreater(
            old_coverage["olderDistinctTradingEpisodesToTp3"], 0
        )
        self.assertFalse(
            old_coverage["qualifiedMacroReferenceExistsToTp3"]
        )
        self.assertTrue(
            old_coverage["macroReferenceAbsenceInterpretable"]
        )

        edge = examples["C_EDGE_OF_KNOWN_HISTORY"]
        self.assertEqual(
            edge["structureCoverageState"], "EDGE_OF_KNOWN_HISTORY"
        )
        self.assertEqual(edge["recentRawObstructionToTp3"], 0)
        self.assertLessEqual(
            edge["entryPrice"], edge["observedHistoryHighBeforeSignal"]
        )
        self.assertGreater(
            edge["tp3Price"], edge["observedHistoryHighBeforeSignal"]
        )
        self.assertTrue(edge["historyExhaustiveFromListing"])
        self.assertFalse(edge["futureLeakageDetected"])

    def test_unknown_listing_acquires_longest_4h_range_from_epoch(self):
        calls = []

        def fetch(_symbol, timeframe, start, end):
            calls.append((timeframe, start, end))
            return []

        start = 200 * DAY_MS
        end = 231 * DAY_MS
        main.MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE.clear()
        with patch(
            "main.get_market_structure_candle_range", side_effect=fetch,
        ):
            result = main.get_market_structure_backtest_history(
                "TEST", start, end, listing_start_ms=None,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(
            result["researchAcquisitionStartMsByTimeframe"]["4h"], 0
        )
        self.assertIn(("4h", 0, end), calls)

    def test_unaligned_listing_acquisition_keeps_first_grid_candle(self):
        calls = []

        def fetch(_symbol, timeframe, start, end):
            calls.append((timeframe, start, end))
            return []

        start = 200 * DAY_MS
        end = 231 * DAY_MS
        listing = 225 * DAY_MS + 5 * HOUR_MS + 30 * 60_000
        main.MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE.clear()
        with patch(
            "main.get_market_structure_candle_range", side_effect=fetch,
        ):
            result = main.get_market_structure_backtest_history(
                "TEST", start, end, listing_start_ms=listing,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        starts = result["researchAcquisitionStartMsByTimeframe"]
        self.assertEqual(starts["1h"], listing - listing % HOUR_MS)
        self.assertEqual(starts["4h"], listing - listing % (4 * HOUR_MS))
        self.assertIn(("1h", starts["1h"], end), calls)
        self.assertIn(("4h", starts["4h"], end), calls)

    def test_legacy_resume_cannot_mix_in_new_research_snapshots(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / "legacy-run"
            run_dir.mkdir()
            (run_dir / "run_metadata.json").write_text(
                json.dumps({"modelMetadata": {}}), encoding="utf-8"
            )
            lock_path = Path(temporary) / "batch.lock"
            with patch(
                "main.MARKET_STRUCTURE_RESEARCH_CONFIG",
                DEFAULT_RESEARCH_CONFIG,
            ), patch(
                "main.acquire_batch_lock", return_value=lock_path,
            ), patch("main.release_batch_lock"):
                with self.assertRaisesRegex(
                    ValueError, "storage schema 2.0.*Faz 1.*resume edilemez"
                ):
                    main.run_batch_historical(
                        object(), resume_directory=run_dir,
                    )

    def test_resume_rejects_different_research_semantic_version(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / "old-research-run"
            run_dir.mkdir()
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "runStorage": {"schemaVersion": "2.0"},
                "modelMetadata": {
                    "marketStructureResearchConfigHash": (
                        DEFAULT_RESEARCH_CONFIG.config_hash()
                    ),
                    "marketStructureResearchVersion": "0.4-shadow",
                },
            }), encoding="utf-8")
            with patch(
                "main.MARKET_STRUCTURE_RESEARCH_CONFIG",
                DEFAULT_RESEARCH_CONFIG,
            ), patch(
                "main.acquire_batch_lock",
                return_value=Path(temporary) / "batch.lock",
            ), patch("main.release_batch_lock"):
                with self.assertRaisesRegex(
                    ValueError, "research sürümü.*uyuşmuyor"
                ):
                    main.run_batch_historical(
                        object(), resume_directory=run_dir,
                    )

    def test_resume_rejects_different_research_config_hash(self):
        with TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / "different-research-config-run"
            run_dir.mkdir()
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "runStorage": {"schemaVersion": "2.0"},
                "modelMetadata": {
                    "marketStructureResearchConfigHash": "different-hash",
                    "marketStructureResearchVersion": (
                        main.MARKET_STRUCTURE_RESEARCH_VERSION
                    ),
                    "marketStructureResearchFeatureFlags": {
                        "HISTORICAL_STRUCTURE_CONTEXT_ENABLED": True,
                    },
                },
            }), encoding="utf-8")
            with patch(
                "main.MARKET_STRUCTURE_RESEARCH_CONFIG",
                DEFAULT_RESEARCH_CONFIG,
            ), patch(
                "main.acquire_batch_lock",
                return_value=Path(temporary) / "batch.lock",
            ), patch("main.release_batch_lock"):
                with self.assertRaisesRegex(
                    ValueError, "research config.*uyuşmuyor"
                ):
                    main.run_batch_historical(
                        object(), resume_directory=run_dir,
                    )

    def test_cache_loads_exact_range_once_and_defensively_copies(self):
        cache = HistoricalCandleCache()
        calls = []
        first = cache.get_or_load(
            "TEST", "1h", 0, 10,
            lambda: calls.append(True) or [[1]],
        )
        first[0][0] = 999
        second = cache.get_or_load(
            "TEST", "1h", 0, 10,
            lambda: calls.append(True) or [[2]],
        )
        self.assertEqual(calls, [True])
        self.assertEqual(second, [[1]])

    def test_cache_slices_a_covering_run_range_without_reloading(self):
        cache = HistoricalCandleCache()
        rows = [
            [index * HOUR_MS, "1", "1", "1", "1", "1",
             (index + 1) * HOUR_MS - 1]
            for index in range(10)
        ]
        calls = []
        cache.get_or_load(
            "TEST", "1h", 0, 10 * HOUR_MS,
            lambda: calls.append("full") or rows,
        )
        sliced = cache.get_or_load(
            "TEST", "1h", 3 * HOUR_MS, 7 * HOUR_MS,
            lambda: calls.append("slice") or [],
        )
        self.assertEqual(calls, ["full"])
        self.assertEqual(
            [int(item[0]) for item in sliced],
            [index * HOUR_MS for index in range(3, 7)],
        )

    def test_cache_incremental_loader_fetches_only_uncovered_suffix(self):
        cache = HistoricalCandleCache()
        calls = []

        def loader(start_ms, end_ms):
            calls.append((start_ms, end_ms))
            return [
                [
                    open_time, "1", "1", "1", "1", "1",
                    open_time + HOUR_MS - 1,
                ]
                for open_time in range(start_ms, end_ms, HOUR_MS)
            ]

        first = cache.get_or_load_incremental(
            "TEST", "1h", 0, 3 * HOUR_MS, loader,
        )
        second = cache.get_or_load_incremental(
            "TEST", "1h", 0, 5 * HOUR_MS, loader,
        )
        sliced = cache.get_or_load_incremental(
            "TEST", "1h", HOUR_MS, 4 * HOUR_MS, loader,
        )
        self.assertEqual(calls, [
            (0, 3 * HOUR_MS),
            (3 * HOUR_MS, 5 * HOUR_MS),
        ])
        self.assertEqual(len(first), 3)
        self.assertEqual(len(second), 5)
        self.assertEqual(
            [int(item[0]) for item in sliced],
            [HOUR_MS, 2 * HOUR_MS, 3 * HOUR_MS],
        )

    def test_cache_incremental_suffix_rewinds_to_timeframe_grid(self):
        cache = HistoricalCandleCache()
        calls = []

        def exchange_loader(start_ms, end_ms):
            calls.append((start_ms, end_ms))
            first_open = (
                (start_ms + HOUR_MS - 1) // HOUR_MS * HOUR_MS
            )
            return [
                [
                    open_time, "1", "1", "1", "1", "1",
                    open_time + HOUR_MS - 1,
                ]
                for open_time in range(first_open, end_ms, HOUR_MS)
                if open_time + HOUR_MS <= end_ms
            ]

        cache.get_or_load_incremental(
            "TEST", "1h", 0, 2 * HOUR_MS + 15 * 60_000,
            exchange_loader,
        )
        extended = cache.get_or_load_incremental(
            "TEST", "1h", 0, 3 * HOUR_MS + 15 * 60_000,
            exchange_loader,
        )
        self.assertEqual(calls, [
            (0, 2 * HOUR_MS + 15 * 60_000),
            (2 * HOUR_MS, 3 * HOUR_MS + 15 * 60_000),
        ])
        self.assertEqual(
            [int(item[0]) for item in extended],
            [0, HOUR_MS, 2 * HOUR_MS],
        )

    def test_cache_incremental_skips_suffix_without_completed_bar(self):
        cache = HistoricalCandleCache()
        calls = []
        rows = [
            [
                open_time, "1", "1", "1", "1", "1",
                open_time + HOUR_MS - 1,
            ]
            for open_time in (0, HOUR_MS)
        ]

        cache.get_or_load_incremental(
            "TEST", "1h", 0, 2 * HOUR_MS + 15 * 60_000,
            lambda start, end: calls.append((start, end)) or rows,
        )
        cached = cache.get_or_load_incremental(
            "TEST", "1h", 0, 2 * HOUR_MS + 30 * 60_000,
            lambda start, end: calls.append((start, end)) or [],
        )
        self.assertEqual(calls, [(0, 2 * HOUR_MS + 15 * 60_000)])
        self.assertEqual(len(cached), 2)

    def test_export_is_deterministic_and_has_frozen_columns(self):
        item = {
            "signalId": "S1", "symbol": "TEST", "signalTimeMs": 1,
            "signalPrice": 100.0,
            "marketStructureResearch": {
                "historyCoverageContext": {
                    "coverage1h": {"historyCoverageDays": 180},
                    "coverage4h": {"historyCoverageDays": 365},
                    "historyExhaustiveFromListing": False,
                    "listingStartMs": None,
                },
                "observedHistoryRange": {},
                "historicalPriceCoverage": {"targets": {"tp3": {}}},
                "macroStructureMemory": {"targetContext": {"targets": {"tp3": {}}}},
                "recentStructureContext": {},
                "roleLifecycleContext": {
                    "geometricSupportAvailability": {
                        "unknownAvailabilityExcludedCount": 2,
                        "futureAvailabilityExcludedCount": 3,
                    },
                    "geometricResistanceAvailability": {
                        "unknownAvailabilityExcludedCount": 4,
                        "futureAvailabilityExcludedCount": 5,
                    },
                    "nearestGeometricSupport": {
                        "zoneId": "Z1",
                        "historicalImportance": "HIGH",
                        "currentRole": "SUPPORT",
                        "previousRole": "RESISTANCE",
                        "roleTransitionType": "RESISTANCE_TO_SUPPORT",
                        "historicalInteractionBeforeCurrentRole": True,
                        "roleLifecycleStage": "NEW_ROLE_RETESTED",
                        "roleResolutionState": "PENDING_VALIDATION",
                        "contestationState": "NORMAL",
                        "kernelRoleTransitionType": "SUPPORT_RECLAIM",
                        "roleEpisodeOrigin": "RECLAIM",
                        "roleEpisodeOriginEvidence": (
                            "EXPLICIT_CAUSAL_RECLAIM_EVENT"
                        ),
                        "historicalRoleEpisode": True,
                        "roleEpisodeOriginVersion": ROLE_EPISODE_ORIGIN_VERSION,
                        "roleEpisodeOriginSemanticManifestHash": (
                            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH
                        ),
                        "availabilityTimestampKnown": True,
                        "availableAtAnalysis": True,
                        "availabilityExclusionReason": None,
                        "kernelDirectionalEligible": True,
                        "kernelDirectionalConfidence": "MEDIUM",
                        "kernelSupportLifecycleStage": "NEW_ROLE_RETESTED",
                        "kernelRoleResolutionState": "PENDING_VALIDATION",
                        "kernelContestationState": "NORMAL",
                        "kernelDirectionalSemanticManifestHash": (
                            KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH
                        ),
                    },
                    "suppressedSupports": [{
                        "zoneId": "Z1",
                        "historicalImportance": "HIGH",
                        "roleTransitionType": "RESISTANCE_TO_SUPPORT",
                        "historicalInteractionBeforeCurrentRole": True,
                        "distancePct": 0.4,
                    }],
                },
                "structureCoverageState": "HISTORY_CENSORED",
            },
        }
        first = build_market_structure_memory_research_csv([item])
        second = build_market_structure_memory_research_csv([copy.deepcopy(item)])
        self.assertEqual(first, second)
        self.assertEqual(
            first.splitlines()[0], ",".join(MARKET_STRUCTURE_MEMORY_RESEARCH_COLUMNS)
        )
        self.assertEqual(flatten_market_structure_research_row(item)["signalId"], "S1")
        self.assertEqual(
            flatten_market_structure_research_row(item)["historyCoverageDays"],
            365,
        )
        flattened = flatten_market_structure_research_row(item)
        self.assertTrue(
            flattened["nearestGeometricSupportLegacySuppressed"]
        )
        self.assertEqual(
            flattened["nearestGeometricSupportHistoricalImportance"], "HIGH"
        )
        self.assertEqual(
            flattened["nearestGeometricSupportRoleTransitionType"],
            "RESISTANCE_TO_SUPPORT",
        )
        self.assertTrue(
            flattened["hR5SuppressedHistoricalRToSSupportExists"]
        )
        self.assertTrue(flattened["kernelDirectionalEligible"])
        self.assertEqual(
            flattened["roleLifecycleStage"], "NEW_ROLE_RETESTED"
        )
        self.assertEqual(
            flattened["roleResolutionState"], "PENDING_VALIDATION"
        )
        self.assertEqual(flattened["contestationState"], "NORMAL")
        self.assertEqual(
            flattened["kernelRoleTransitionType"], "SUPPORT_RECLAIM"
        )
        self.assertEqual(flattened["roleEpisodeOrigin"], "RECLAIM")
        self.assertTrue(flattened["historicalRoleEpisode"])
        self.assertEqual(
            flattened["roleEpisodeOriginSemanticManifestHash"],
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
        )
        self.assertTrue(
            flattened["nearestGeometricSupportAvailabilityTimestampKnown"]
        )
        self.assertTrue(
            flattened["nearestGeometricSupportAvailableAtAnalysis"]
        )
        self.assertEqual(
            flattened["unknownAvailabilityExcludedSupportCount"], 2
        )
        self.assertEqual(
            flattened["futureAvailabilityExcludedSupportCount"], 3
        )
        self.assertEqual(
            flattened["unknownAvailabilityExcludedResistanceCount"], 4
        )
        self.assertEqual(
            flattened["futureAvailabilityExcludedResistanceCount"], 5
        )
        self.assertEqual(
            flattened["kernelDirectionalConfidence"], "MEDIUM"
        )
        self.assertEqual(
            flattened["kernelSupportLifecycleStage"], "NEW_ROLE_RETESTED"
        )
        self.assertEqual(
            flattened["kernelRoleResolutionState"], "PENDING_VALIDATION"
        )
        self.assertEqual(flattened["kernelContestationState"], "NORMAL")
        self.assertEqual(
            flattened["kernelDirectionalSemanticManifestHash"],
            KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            flattened["hR5SuppressedHistoricalRToSSupportCount"], 1
        )
        self.assertEqual(
            flattened["hR5NearestSuppressedHistoricalRToSDistancePct"], 0.4
        )

    def test_flat_export_keeps_incomplete_absence_unknown(self):
        item = {
            "signalId": "S1",
            "marketStructureResearch": {
                "historyCoverageContext": {},
                "observedHistoryRange": {},
                "historicalPriceCoverage": {"targets": {"tp3": {
                    "hasOlderPriceCoverage": False,
                    "olderDistinctTradingEpisodes": 0,
                    "absenceInterpretable": False,
                    "coverageEvidenceStatus": "UNKNOWN_INCOMPLETE_RANGE",
                }}},
                "macroStructureMemory": {"targetContext": {"targets": {
                    "tp3": {
                        "qualifiedMacroReferenceExists": False,
                        "macroReferenceAbsenceInterpretable": False,
                        "macroReferenceEvidenceStatus": "UNKNOWN_INCOMPLETE_RANGE",
                        "macroSupportExists": False,
                        "macroSupportAbsenceInterpretable": False,
                        "macroSupportEvidenceStatus": "UNKNOWN_INCOMPLETE_RANGE",
                        "macroResistanceExists": False,
                        "macroResistanceCount": 0,
                        "macroResistanceAbsenceInterpretable": False,
                        "macroResistanceEvidenceStatus": "UNKNOWN_INCOMPLETE_RANGE",
                    },
                }}},
                "recentStructureContext": {},
                "roleLifecycleContext": None,
                "frozenHypothesisEligibility": {"hypotheses": {
                    "H-R5": {
                        "evaluationStatus": "UNAVAILABLE", "eligible": None,
                    },
                }},
            },
        }
        row = flatten_market_structure_research_row(item)
        self.assertIsNone(row["olderPriceCoverageTp3"])
        self.assertFalse(row["olderPriceCoverageObservedTp3"])
        self.assertIsNone(row["olderTradingEpisodeCountTp3"])
        self.assertEqual(row["olderTradingEpisodeCountObservedTp3"], 0)
        self.assertIsNone(row["qualifiedMacroReferenceExistsTp3"])
        self.assertFalse(row["qualifiedMacroReferenceObservedTp3"])
        self.assertIsNone(row["macroSupportExistsTp3"])
        self.assertIsNone(row["macroResistanceExistsTp3"])
        self.assertIsNone(row["macroResistanceCountTp3"])
        self.assertEqual(row["macroResistanceCountObservedTp3"], 0)
        self.assertIsNone(row["hR5SuppressedHistoricalRToSSupportExists"])
        self.assertIsNone(row["hR5SuppressedHistoricalRToSSupportCount"])

    def test_batch_export_is_created_only_when_shadow_rows_exist(self):
        item = {
            "signalId": "S1",
            "symbol": "TEST",
            "marketStructureResearch": {
                "historyCoverageContext": {},
                "observedHistoryRange": {},
                "historicalPriceCoverage": {},
                "macroStructureMemory": {},
                "roleLifecycleContext": {},
            },
        }
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            self.assertIsNone(
                main.write_market_structure_memory_research_artifact(
                    directory,
                    [{"effectiveTimeUtc": "2026-01-01T00:00:00+00:00",
                      "matchedResults": []}],
                )
            )
            path = main.write_market_structure_memory_research_artifact(
                directory,
                [{"effectiveTimeUtc": "2026-01-01T00:00:00+00:00",
                  "matchedResults": [item]}],
            )
            self.assertEqual(path.name, "market_structure_memory_research.csv")
            self.assertIn("signalId,symbol", path.read_text(encoding="utf-8"))

            lifecycle_item = copy.deepcopy(item)
            lifecycle_item["signalId"] = "LIFECYCLE-ID"
            path = main.write_market_structure_memory_research_artifact(
                directory,
                [{"effectiveTimeUtc": "2026-01-01T00:00:00+00:00",
                  "matchedResults": [item],
                  "lifecycleResults": [lifecycle_item]}],
            )
            self.assertIn("LIFECYCLE-ID", path.read_text(encoding="utf-8"))

            later_item = copy.deepcopy(lifecycle_item)
            later_item["signalTimeMs"] = 999
            later_item["signalPrice"] = 999
            path = main.write_market_structure_memory_research_artifact(
                directory,
                [
                    {"effectiveTimeUtc": "2026-01-01T00:00:00+00:00",
                     "lifecycleResults": [lifecycle_item]},
                    {"effectiveTimeUtc": "2026-01-01T00:15:00+00:00",
                     "lifecycleResults": [later_item]},
                ],
            )
            exported_lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(exported_lines), 2)
            self.assertNotIn(",999,999,", exported_lines[1])

            path = main.write_market_structure_memory_research_artifact(
                directory,
                [{"effectiveTimeUtc": "2026-01-01T00:15:00+00:00",
                  "lifecycleResults": [later_item]}],
                lifecycle_history={"signals": [{
                    "signalId": "CANONICAL-ID",
                    "symbol": "TEST",
                    "signalTimeMs": 123,
                    "signalPrice": 100.0,
                    "initialSnapshot": {
                        "marketStructureResearch": copy.deepcopy(
                            item["marketStructureResearch"]
                        ),
                    },
                }]},
            )
            canonical = path.read_text(encoding="utf-8").splitlines()[1]
            self.assertIn("CANONICAL-ID,TEST,123,100.0", canonical)
            self.assertNotIn("LIFECYCLE-ID", canonical)

    def test_backtest_history_loads_extended_1h_and_listing_to_4h_once(self):
        rows = {
            "15m": [[0, "1", "1", "1", "1", "1", 899_999, "1"]],
            "1h": [[0, "1", "1", "1", "1", "1", 3_599_999, "1"]],
            "4h": [[0, "1", "1", "1", "1", "1", 14_399_999, "1"]],
        }
        calls = []

        def fetch(_base, _path, params):
            calls.append(params["interval"])
            return copy.deepcopy(rows[params["interval"]])

        main.MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE.clear()
        with patch("main.get_json", side_effect=fetch):
            first = main.get_market_structure_backtest_history(
                "TEST", 0, 14_400_000, listing_start_ms=0,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
            second = main.get_market_structure_backtest_history(
                "TEST", 0, 14_400_000, listing_start_ms=0,
                research_config=DEFAULT_RESEARCH_CONFIG,
            )
        self.assertEqual(first["research1h"], second["research1h"])
        self.assertEqual(first["research15m"], second["research15m"])
        self.assertEqual(first["4h"], rows["4h"])
        acquisition = first["researchAcquisitionByTimeframe"]
        self.assertEqual(acquisition["1h"]["requestedStartMs"], 0)
        self.assertEqual(acquisition["1h"]["requestedEndMs"], 14_400_000)
        self.assertEqual(acquisition["1h"]["source"], "EXTENDED_RANGE_CACHE")
        self.assertEqual(acquisition["4h"]["status"], "AVAILABLE")
        self.assertEqual(calls.count("1h"), 3)
        self.assertEqual(calls.count("4h"), 1)
        # Two immutable production acquisitions plus one cached extended 15m
        # research acquisition shared by both calls.
        self.assertEqual(calls.count("15m"), 3)

    def test_stage36_validation_tables_use_explicit_denominators(self):
        def record(signal_id, state, role_class, mfe, mae):
            hypotheses = {
                "H-MS1": {
                    "evaluationStatus": (
                        "ELIGIBLE" if state == "MAPPED_LOCAL" else "NOT_ELIGIBLE"
                    ),
                },
                "H-MS2": {
                    "evaluationStatus": (
                        "ELIGIBLE"
                        if state == "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS"
                        else "NOT_ELIGIBLE"
                    ),
                },
            }
            return {
                "signalId": signal_id,
                "symbol": "TEST",
                "signalTimeMs": int(signal_id[1:]),
                "initialSnapshot": {"marketStructureResearch": {
                    "structureCoverageState": state,
                    "roleLifecycleContext": {
                        "nearestGeometricSupport": {
                            "roleLifecycleClass": role_class,
                        },
                    },
                    "frozenHypothesisEligibility": {
                        "hypotheses": hypotheses,
                    },
                }},
                "excursions": {"4h": {
                    "status": "EVALUATED", "mfePct": mfe, "maePct": mae,
                }},
            }

        history = {"signals": [
            record("S1", "MAPPED_LOCAL", "FRESH_UNPROVEN", 3.5, -1),
            record(
                "S2", "MAPPED_LOCAL", "FRESH_UNPROVEN", 0.5, -6,
            ),
            record(
                "S3", "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS",
                "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED", 2, -2,
            ),
        ]}
        first_touch = [
            {"variantId": "PARETO_BASELINE_V1", "symbol": "TEST",
             "signalTimeMs": 1, "status": "TP3_BEFORE_SL3"},
            {"variantId": "PARETO_BASELINE_V1", "symbol": "TEST",
             "signalTimeMs": 2, "status": "SL3_BEFORE_TP3"},
            {"variantId": "PARETO_BALANCED_V1", "symbol": "TEST",
             "signalTimeMs": 3, "status": "TP3_BEFORE_SL3"},
        ]
        result = build_market_structure_validation(
            history, first_touch_results=first_touch,
        )
        self.assertEqual(result["researchLifecycleN"], 3)
        self.assertEqual(
            result["validationPopulation"]["macroCohortAssignedN"], 3
        )
        self.assertEqual(
            result["validationPopulation"]["roleCohortAssignedN"], 3
        )
        self.assertEqual(
            result["downsideDefinition"]["status"],
            "UNAVAILABLE_DEFINITION_NOT_FROZEN",
        )
        local = result["macroRows"][0]
        self.assertEqual(local["N"], 2)
        self.assertEqual(local["firstTouchEvaluatedN"], 2)
        self.assertEqual(local["tp3RatePct"], 50)
        self.assertEqual(local["sl3RatePct"], 50)
        self.assertEqual(local["mfeAtLeast3RatePct"], 50)
        self.assertIsNone(local["downsideRatePct"])
        fresh = result["roleRows"][0]
        self.assertEqual(fresh["maeAtMostMinus5RatePct"], 50)
        self.assertEqual(fresh["tpDecisiveRatePct"], 50)
        self.assertEqual(fresh["tpDecisiveEvaluatedN"], 2)
        h_ms1 = result["hypothesisRows"][0]
        self.assertEqual(h_ms1["hypothesisId"], "H-MS1")
        self.assertEqual(h_ms1["N"], 2)
        self.assertEqual(h_ms1["eligibilityEvaluatedN"], 3)
        self.assertEqual(h_ms1["eligibilityUnavailableN"], 0)
        self.assertEqual(h_ms1["tp3RatePct"], 50)
        h_ms2 = result["hypothesisRows"][1]
        self.assertEqual(h_ms2["N"], 1)
        self.assertEqual(h_ms2["firstTouchEvaluatedN"], 0)
        self.assertEqual(
            validation_csv(result["macroRows"], MACRO_VALIDATION_COLUMNS)
            .splitlines()[0],
            ",".join(MACRO_VALIDATION_COLUMNS),
        )
        self.assertEqual(
            validation_csv(result["roleRows"], ROLE_VALIDATION_COLUMNS)
            .splitlines()[0],
            ",".join(ROLE_VALIDATION_COLUMNS),
        )
        self.assertEqual(
            validation_csv(
                result["hypothesisRows"], HYPOTHESIS_VALIDATION_COLUMNS,
            ).splitlines()[0],
            ",".join(HYPOTHESIS_VALIDATION_COLUMNS),
        )

    def test_stage36_first_touch_rows_do_not_depend_on_pareto_flags(self):
        rows = build_pending_market_structure_first_touch_rows({"signals": [{
            "signalId": "S1", "symbol": "TEST", "signalTimeMs": 1000,
            "signalPrice": 100.0,
        }]})
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0]["variantId"], "MARKET_STRUCTURE_RESEARCH_BASELINE"
        )
        self.assertEqual(rows[0]["tpPrice"], 103.0)
        self.assertEqual(rows[0]["slPrice"], 97.0)

    def test_stage36_ambiguous_path_is_available_but_not_rate_eligible(self):
        history = {"signals": [{
            "signalId": "S1",
            "symbol": "TEST",
            "signalTimeMs": 1,
            "initialSnapshot": {"marketStructureResearch": {
                "structureCoverageState": "MAPPED_LOCAL",
                "roleLifecycleContext": {},
            }},
            "excursions": {},
        }]}
        result = build_market_structure_validation(
            history,
            first_touch_results=[{
                "variantId": "MARKET_STRUCTURE_RESEARCH_BASELINE",
                "symbol": "TEST",
                "signalTimeMs": 1,
                "status": "SAME_CANDLE_AMBIGUOUS",
            }],
        )
        self.assertEqual(result["firstTouchSourceStatus"], "AVAILABLE")
        self.assertEqual(result["firstTouchRateEligibleN"], 0)
        self.assertEqual(result["firstTouchSameCandleAmbiguousN"], 1)
        self.assertEqual(result["macroRows"][0]["firstTouchEvaluatedN"], 0)

    def test_stage36_artifact_writer_is_shadow_only_and_deterministic(self):
        history = {"signals": [{
            "signalId": "S1", "symbol": "TEST", "signalTimeMs": 1,
            "initialSnapshot": {"marketStructureResearch": {
                "structureCoverageState": "HISTORY_CENSORED",
                "roleLifecycleContext": {},
            }},
            "excursions": {"4h": {"status": "PENDING"}},
        }]}
        with TemporaryDirectory() as temporary:
            paths = main.write_market_structure_validation_artifacts(
                Path(temporary), history,
            )
            self.assertEqual(paths["researchLifecycleN"], 1)
            self.assertTrue(paths["json"].exists())
            self.assertTrue(paths["macroCsv"].exists())
            self.assertTrue(paths["roleCsv"].exists())
            self.assertTrue(paths["hypothesisCsv"].exists())
            payload = json.loads(paths["json"].read_text(encoding="utf-8"))
            self.assertEqual(
                payload["downsideDefinition"]["status"],
                "UNAVAILABLE_DEFINITION_NOT_FROZEN",
            )
            self.assertEqual(
                payload["validationPopulation"]["macroCohortUnassignedN"], 1
            )
            self.assertEqual(
                payload["validationPopulation"]["macroUnassignedStateCounts"],
                {"HISTORY_CENSORED": 1},
            )
            self.assertEqual(
                payload["validationPopulation"]["roleCohortUnassignedN"], 1
            )

    def test_role_only_flag_does_not_load_extended_macro_history(self):
        rows = {
            "15m": [[0, "1", "1", "1", "1", "1", 899_999, "1"]],
            "1h": [[0, "1", "1", "1", "1", "1", 3_599_999, "1"]],
        }
        calls = []

        def fetch(_base, _path, params):
            calls.append(params["interval"])
            return copy.deepcopy(rows[params["interval"]])

        role_only = MarketStructureResearchConfig(
            historical_structure_context_enabled=False,
            macro_structure_memory_enabled=False,
            role_lifecycle_research_enabled=True,
            shadow_directional_v2_enabled=True,
            historical_level_registry_enabled=False,
        )
        with patch("main.get_json", side_effect=fetch):
            result = main.get_market_structure_backtest_history(
                "TEST", 0, 14_400_000, listing_start_ms=0,
                research_config=role_only,
            )
        self.assertEqual(calls, ["15m", "1h"])
        self.assertEqual(result["4h"], [])


if __name__ == "__main__":
    unittest.main()
