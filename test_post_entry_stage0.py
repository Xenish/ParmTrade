import copy
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

import candidate_variants
import main as scanner_module
import mfe_path
import tp_sl
from stage0_baseline import (
    STAGE0_BASELINE_FIXTURE,
    STAGE0_BASELINE_VERSION,
    Stage0BaselineMismatch,
    build_stage0_fixture,
    load_stage0_fixture,
    semantic_hash,
    verify_stage0_fixture,
)
import test_main as existing_tests
from test_main import apply_lifecycle_step, outcome_candle


_FROZEN_RESULT_FIELDS = (
    "symbol",
    "signalStatus",
    "score",
    "legacyScore",
    "scores",
    "setupType",
    "positioningScenario",
    "opportunityType",
    "opportunityTags",
    "opportunityReasonCodes",
    "marketPhase",
    "marketPhaseCandidate",
    "signalPrice",
    "analysisPrice",
    "dataQuality",
    "breakoutFreshness",
    "initialBreakoutLevel",
    "latestBreakoutLevel",
    "initialSetupHolding",
    "latestBreakoutAttemptHolding",
    "breakoutAttemptCount",
    "retestCount",
    "marketStructureStatus",
)

# Raw scanner inputs/measurements most exposed to Stage-2 feature-core refactors.
# Values are intentionally frozen directly (not only by a hash) so regression
# failures report an actionable field path and expected/actual values.
_FROZEN_FEATURE_FIELDS = (
    # Identity / temporal alignment
    "signalDirection",
    "signalTimeMs",
    "signalTimeUtc",
    "signalCandleOpenTime",
    "signalCandleCloseTime",
    "signalPrice",
    "analysisPrice",
    "currentPrice",
    # Price / volatility
    "priceChange1hPct",
    "priceChange24hPct",
    "quoteVolume24h",
    "normalizedMove1h",
    "atr14_1h",
    "atrPct1h",
    "smaAtr14_1h",
    "smaAtrPct1h",
    "ema20_1h",
    "ema50_1h",
    "emaDistanceAtr",
    "trend1h",
    # Volume / breakout-volume basis
    "relativeVolume15m",
    "breakoutCandleRvol15m",
    "rvolBasis",
    "rvolCandleOpenTime",
    "breakoutCandleOpenTime",
    # Order flow
    "takerBuyShare15mPct",
    "takerBuyShare1hPct",
    "cvdProxy1hQuote",
    "cvdDeltaRatio1hPct",
    "cvdDirection",
    "takerDeltaDirection",
    # OI / funding
    "openInterestChange1hPct",
    "openInterestWindowMinutes",
    "openInterestCutoffTime",
    "openInterestLatestTimestamp",
    "oiDataAvailable",
    "fundingRatePct",
    "fundingDataAvailable",
    # Spot
    "spotConfirmation",
    "spotRvol15m",
    "spotDataQuality",
    "spotDataAvailable",
    # Breakout raw state
    "breakout",
    "breakoutLevel",
    "breakoutHolding",
    "barsSinceBreakout",
    "breakoutExtensionAtr",
    "initialBreakoutLevel",
    "latestBreakoutLevel",
    "breakoutAttemptCount",
    "retestCount",
    # Quality / alignment
    "dataQuality",
    "timeAlignmentAvailable",
)

_FORBIDDEN_FUTURE_CONTRACT_KEYS = {
    "postEntryFeaturePath",
    "postEntryResearch",
    "futureLabels",
    "remainingLongMfePct",
    "remainingLongMfe",
    "futureLongMaePct",
    "futureLongMae",
    "futureShortMfe4h",
    "futureShortMae4h",
    "futureGiveback",
    "futureGivebackFromRunningPeakPct",
    "minutesUntilPeak",
    "minutesUntilOriginalLongPeak",
}

_FROZEN_LIFECYCLE_FIELDS = (
    "signalId",
    "signalPrice",
    "initialSignalStatus",
    "latestSignalStatus",
    "initialScore",
    "latestScore",
    "initialScores",
    "latestScores",
    "scoreExtremes",
    "initialSetupType",
    "latestSetupType",
    "initialOpportunityType",
    "latestOpportunityType",
    "initialMarketPhase",
    "latestMarketPhase",
    "initialBreakoutLevel",
    "latestBreakoutLevel",
    "breakoutAttemptCount",
    "retestCount",
    "lifecycleStatus",
)

_PATH_FIELDS = (
    "mfePct",
    "maePct",
    "timeToMfeMinutes",
    "timeToMaeMinutes",
    "preMfeMaePct",
    "maxGivebackFromMfePctPoints",
    "endReturnPct",
    "mfeRetainedAtEndPct",
    "retentionClass",
    "timeTo1PctMinutes",
    "timeTo2PctMinutes",
    "timeTo3PctMinutes",
    "timeTo5PctMinutes",
)

_TP_SL_FIELDS = (
    "direction",
    "entryPrice",
    "takeProfitPrice",
    "stopLossPrice",
    "rawExitType",
    "resolvedExitType",
    "exitPrice",
    "holdingMinutes",
    "returnPct",
    "ambiguousBothHit",
    "excludedFromStatistics",
    "resultBasis",
    "feesIncluded",
    "slippageIncluded",
    "fundingCostIncluded",
)

_BATCH_FIELDS = (
    "snapshotHitCount",
    "uniqueLifecycleSignalCount",
    "duplicateSnapshotHitsSuppressed",
    "newCount",
    "updatedCount",
    "upgradedCount",
    "downgradedCount",
    "unchangedCount",
    "expiredCount",
    "initialConfirmedCount",
    "latestConfirmedCount",
)



def _feature_contract(result):
    """Freeze Stage-2-sensitive raw scanner values directly."""
    return {
        key: copy.deepcopy(result.get(key))
        for key in _FROZEN_FEATURE_FIELDS
    }


def _forbidden_contract_paths(value, path="$"):
    """Return future-label/research key paths found anywhere in a live contract."""
    matches = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}"
            if key in _FORBIDDEN_FUTURE_CONTRACT_KEYS:
                matches.append(child)
            matches.extend(_forbidden_contract_paths(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            matches.extend(_forbidden_contract_paths(item, f"{path}[{index}]"))
    return matches


def _event_name(events):
    return events[0]["event"] if events else None


def _build_lifecycle_transition_contract(result, point):
    """Exercise the complete legacy event family on one deterministic lifecycle."""
    state, history = {}, {"signals": []}
    transitions = {}
    timeline = []

    def step(name, offset_seconds, item=None, *, uncertain=False):
        point_time = datetime.fromtimestamp(point.timestamp() + offset_seconds, timezone.utc)
        items = [] if item is None else [copy.deepcopy(item)]
        events = apply_lifecycle_step(
            state,
            history,
            items,
            point_time,
            {result["symbol"]} if uncertain else set(),
            continuity_grace_steps=1,
        )
        event = _event_name(events)
        transitions[name] = event
        timeline.append({
            "effectiveTimeUtc": point_time.isoformat(timespec="seconds"),
            "status": "COMPLETED",
            "matchedResults": items,
            "lifecycleEvents": copy.deepcopy(events),
            "summary": {},
        })
        return items, events

    # Baseline result is CONFIRMED in the deterministic DeferredExpensiveRequests fixture.
    step("new", 0, result)
    step("same", 900, result)

    updated = copy.deepcopy(result)
    updated["score"] = int(result["score"]) + 6
    updated["legacyScore"] = updated["score"]
    step("scoreChanged", 1800, updated)

    downgraded = copy.deepcopy(updated)
    downgraded["signalStatus"] = "WATCH"
    step("confirmedToWatch", 2700, downgraded)

    upgraded = copy.deepcopy(updated)
    upgraded["signalStatus"] = "CONFIRMED"
    step("watchToConfirmed", 3600, upgraded)

    partial = copy.deepcopy(upgraded)
    partial["dataQuality"] = "PARTIAL"
    partial["signalStatus"] = "WATCH"  # must be preserved as previous COMPLETE state
    partial["score"] = max(0, int(upgraded["score"]) - 20)
    partial["legacyScore"] = partial["score"]
    step("partialEvaluation", 4500, partial)

    # continuity_grace_steps=1: first miss is tolerated, second miss expires.
    step("firstMissingWithinGrace", 5400, None)
    step("missingBeyondGrace", 6300, None)

    record = history["signals"][0]
    return {
        "transitions": transitions,
        "eventSequence": [event["event"] for event in record["events"]],
        "finalLifecycleStatus": record["lifecycleStatus"],
        "finalMissingStepCount": record["missingStepCount"],
    }, timeline


def _build_live_contract_views(result, point):
    """Build actual runtime contracts used by the future-leakage guard test."""
    actual_scanner_result = copy.deepcopy(result)

    state, history = {}, {"signals": []}
    lifecycle_items = [copy.deepcopy(result)]
    apply_lifecycle_step(state, history, lifecycle_items, point, set())
    lifecycle_initial_snapshot = copy.deepcopy(history["signals"][0]["initialSnapshot"])

    lifecycle_item = lifecycle_items[0]
    snapshot_outcome = scanner_module.build_snapshot_outcome_record(
        lifecycle_item,
        lifecycle_item["signalTimeMs"],
        lifecycle_id=history["signals"][0]["signalId"],
    )

    variant_timeline = [{
        "effectiveTimeUtc": point.isoformat(timespec="seconds"),
        "status": "COMPLETED",
        "matchedResults": [copy.deepcopy(result)],
        "uncertainSymbols": [],
    }]
    rebuilt = candidate_variants.rebuild_candidate_variant_lifecycles(
        variant_timeline,
        apply_lifecycle_step,
        continuity_grace_steps=1,
    )
    baseline_history = rebuilt["histories"][candidate_variants.BASELINE_VARIANT_ID]
    candidate_variant_snapshot = copy.deepcopy(
        baseline_history["signals"][0]["initialSnapshot"]
    )
    return {
        "scannerMatchedResult": actual_scanner_result,
        "lifecycleInitialSnapshot": lifecycle_initial_snapshot,
        "snapshotOutcome": snapshot_outcome,
        "candidateVariantInitialSnapshot": candidate_variant_snapshot,
    }

def _path_candles(signal_time_ms):
    highs = [104, 105, 106, 107, 106, 108, 107, 109, 108, 110, 106, 105, 104, 103, 102, 102]
    lows = [101, 100, 99, 98, 99, 97, 98, 96, 97, 96, 95, 95, 96, 97, 98, 99]
    closes = [103, 104, 105, 106, 105, 107, 106, 108, 107, 109, 102, 99, 100, 101, 100, 101]
    return [
        outcome_candle(
            signal_time_ms + index * scanner_module.FIFTEEN_MINUTES_MS,
            highs[index], lows[index], closes[index],
        )
        for index in range(16)
    ]


def build_current_stage0_payload():
    helper = existing_tests.DeferredExpensiveRequestsTest()
    helper.setUp()
    try:
        output, _, _, _ = helper.snapshot()
        rejected, _, _, _ = helper.snapshot(atr=3)
        result = copy.deepcopy(output["results"][0])
        lifecycle_transition_contract, _ = _build_lifecycle_transition_contract(
            result, helper.context.effective_time_utc
        )

        state, history = {}, {"signals": []}
        point = helper.context.effective_time_utc
        timeline = []
        first_item = None
        for offset in (0, 900):
            point_time = datetime.fromtimestamp(point.timestamp() + offset, timezone.utc)
            items = [copy.deepcopy(result)]
            events = apply_lifecycle_step(state, history, items, point_time, set())
            if first_item is None:
                first_item = copy.deepcopy(items[0])
            timeline.append({
                "status": "COMPLETED",
                "matchedResults": items,
                "lifecycleEvents": events,
                "summary": {},
            })
        for offset in (1800, 2700):
            point_time = datetime.fromtimestamp(point.timestamp() + offset, timezone.utc)
            events = apply_lifecycle_step(state, history, [], point_time, set())
            timeline.append({
                "status": "COMPLETED",
                "matchedResults": [],
                "lifecycleEvents": events,
                "summary": {},
            })

        record = history["signals"][0]
        candles = _path_candles(record["signalTimeMs"])
        candles_by_due = {
            record["signalTimeMs"] + (index + 1) * scanner_module.FIFTEEN_MINUTES_MS: candle
            for index, candle in enumerate(candles)
        }
        evaluation_cutoff_ms = record["signalTimeMs"] + 16 * scanner_module.FIFTEEN_MINUTES_MS
        scanner_module.evaluate_outcome_fields(
            record,
            candles_by_due,
            evaluation_cutoff_ms,
            "2026-08-05T20:30:00+00:00",
        )

        batch_context = scanner_module.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T17:15:00+00:00",
            "15m",
            "UTC",
            helper.server,
        )
        batch_summary = scanner_module.build_backtest_summary(
            batch_context,
            history,
            timeline,
            0,
            scanner_module.historical_outcome_summary(history["signals"]),
        )

        snapshot = scanner_module.build_snapshot_outcome_record(
            first_item,
            first_item["signalTimeMs"],
            lifecycle_id=record["signalId"],
        )

        variant_result = candidate_variants.evaluate_candidate_variants({
            "priceChange1hPct": 1.75,
            "dataQuality": "COMPLETE",
        })

        path = mfe_path.calculate_excursion_path(
            record["signalPrice"],
            record["signalTimeMs"],
            scanner_module.LONG,
            candles,
        )
        simulation = tp_sl.simulate_tp_sl(
            candles,
            scanner_module.LONG,
            record["signalPrice"],
            104.0,
            100.0,
            240,
            tp_sl.AMBIGUOUS_CONSERVATIVE,
            entry_time_ms=record["signalTimeMs"],
            time_stop_minutes=240,
        )

        return {
            "versions": {
                "schemaVersion": scanner_module.SCHEMA_VERSION,
                "modelVersion": scanner_module.MODEL_VERSION,
                "decisionMode": scanner_module.DECISION_MODE,
                "legacyScoreVersion": scanner_module.LEGACY_SCORE_VERSION,
                "shadowScoreVersion": scanner_module.SHADOW_SCORE_VERSION,
                "opportunityClassificationVersion": scanner_module.OPPORTUNITY_CLASSIFICATION_VERSION,
                "marketPhaseVersion": scanner_module.MARKET_PHASE_VERSION,
                "snapshotOutcomeVersion": scanner_module.SNAPSHOT_OUTCOME_VERSION,
                "tpSlSimulationVersion": tp_sl.TP_SL_SIMULATION_VERSION,
                "candidateVariantEngineVersion": candidate_variants.CANDIDATE_VARIANT_ENGINE_VERSION,
                "candidateVariantConfigHash": candidate_variants.candidate_variant_config_hash(),
                "mfePathVersion": mfe_path.MFE_PATH_VERSION,
                "marketStructureIntegrationVersion": scanner_module.MARKET_STRUCTURE_INTEGRATION_VERSION,
                "marketStructureEngineVersion": scanner_module.MARKET_STRUCTURE_ENGINE_VERSION,
                "marketStructureSchemaVersion": scanner_module.MARKET_STRUCTURE_SCHEMA_VERSION,
                "marketStructureConfigHash": scanner_module.MARKET_STRUCTURE_CONFIG.config_hash(),
                "configHash": scanner_module.build_config_hash(),
            },
            "scanner": {
                "matchedSymbols": [item["symbol"] for item in output["results"]],
                "rejectionReason": next(iter(rejected["rejectionSummary"])),
                "result": {key: copy.deepcopy(result.get(key)) for key in _FROZEN_RESULT_FIELDS},
                "featureContract": _feature_contract(result),
                "scoreDetailsHash": semantic_hash(result["scoreDetails"]),
            },
            "lifecycle": {
                **{key: copy.deepcopy(record.get(key)) for key in _FROZEN_LIFECYCLE_FIELDS},
                "events": [event["event"] for event in record["events"]],
                "opportunityTypeHistory": copy.deepcopy(record.get("opportunityTypeHistory", [])),
                "phaseHistory": copy.deepcopy(record.get("phaseHistory", [])),
                "breakoutAttemptHistory": copy.deepcopy(record.get("breakoutAttemptHistory", [])),
                "transitionContract": lifecycle_transition_contract,
                "outcomeReturns": {
                    name: record["outcomes"][name]["returnPct"]
                    for name in ("15m", "30m", "1h", "2h", "4h")
                },
                "excursions": {
                    name: {
                        "mfePct": record["excursions"][name]["mfePct"],
                        "maePct": record["excursions"][name]["maePct"],
                    }
                    for name in ("1h", "4h")
                },
            },
            "snapshotOutcome": {
                key: copy.deepcopy(snapshot.get(key))
                for key in (
                    "snapshotId",
                    "lifecycleId",
                    "symbol",
                    "effectiveTimeMs",
                    "signalEvent",
                    "marketPhase",
                    "opportunityType",
                    "legacyScore",
                    "scores",
                    "referencePrice",
                    "referencePriceBasis",
                    "outcomeTrackingStatus",
                )
            },
            "candidateVariants": variant_result,
            "mfePath": {key: copy.deepcopy(path.get(key)) for key in _PATH_FIELDS},
            "tpSl": {
                "scenarioIds": [row["scenarioId"] for row in tp_sl.scenario_matrix()],
                "entryModels": list(tp_sl.ENTRY_MODELS),
                "ambiguousPolicies": list(tp_sl.AMBIGUOUS_POLICIES),
                "sample": {key: copy.deepcopy(simulation.get(key)) for key in _TP_SL_FIELDS},
            },
            "batchSummary": {key: copy.deepcopy(batch_summary.get(key)) for key in _BATCH_FIELDS},
        }
    finally:
        helper.tearDown()


class PostEntryStage0BaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = build_current_stage0_payload()
        cls.fixture_path = Path(__file__).resolve().parent / STAGE0_BASELINE_FIXTURE
        cls.fixture = load_stage0_fixture(cls.fixture_path)

    def test_stage0_semantic_fixture_matches_current_behavior(self):
        verification = verify_stage0_fixture(self.payload, self.fixture)
        self.assertTrue(verification["verified"])
        self.assertEqual(verification["fixtureVersion"], STAGE0_BASELINE_VERSION)

    def test_fixture_hash_is_canonical_and_self_consistent(self):
        reordered = {key: self.payload[key] for key in reversed(tuple(self.payload))}
        self.assertEqual(semantic_hash(reordered), semantic_hash(self.payload))
        self.assertEqual(self.fixture["semanticHash"], semantic_hash(self.fixture["payload"]))

    def test_fixture_verification_detects_semantic_decision_change(self):
        changed = copy.deepcopy(self.payload)
        changed["scanner"]["result"]["signalStatus"] = "WATCH"
        with self.assertRaises(Stage0BaselineMismatch):
            verify_stage0_fixture(changed, self.fixture)

    def test_stage0_fixture_covers_all_required_research_primitives(self):
        self.assertEqual(set(self.payload), {
            "versions", "scanner", "lifecycle", "snapshotOutcome",
            "candidateVariants", "mfePath", "tpSl", "batchSummary",
        })
        self.assertEqual(self.payload["lifecycle"]["events"], ["NEW", "UNCHANGED", "EXPIRED"])
        self.assertEqual(
            self.payload["lifecycle"]["transitionContract"]["transitions"],
            {
                "new": "NEW",
                "same": "UNCHANGED",
                "scoreChanged": "UPDATED",
                "confirmedToWatch": "DOWNGRADED",
                "watchToConfirmed": "UPGRADED",
                "partialEvaluation": "UNCHANGED",
                "firstMissingWithinGrace": None,
                "missingBeyondGrace": "EXPIRED",
            },
        )
        self.assertEqual(self.payload["lifecycle"]["outcomeReturns"]["4h"], -0.9803921568627451)
        self.assertEqual(self.payload["lifecycle"]["excursions"]["4h"]["mfePct"], 7.8431372549019605)
        self.assertEqual(self.payload["mfePath"]["retentionClass"], "FULL_REVERSAL")
        self.assertEqual(self.payload["tpSl"]["sample"]["resolvedExitType"], "TAKE_PROFIT")
        self.assertTrue(self.payload["candidateVariants"]["PRICE_1H_MIN_1_5"]["eligible"])
        self.assertFalse(self.payload["candidateVariants"]["PRICE_1H_MIN_2_0"]["eligible"])
        self.assertEqual(
            set(_FROZEN_FEATURE_FIELDS),
            set(self.payload["scanner"]["featureContract"]),
        )
        for field in ("updatedCount", "upgradedCount", "downgradedCount"):
            self.assertIn(field, self.payload["batchSummary"])

    def test_raw_feature_contract_is_frozen_by_direct_values(self):
        changed = copy.deepcopy(self.payload)
        original = changed["scanner"]["featureContract"]["priceChange1hPct"]
        changed["scanner"]["featureContract"]["priceChange1hPct"] = 999.0
        self.assertNotEqual(original, 999.0)
        with self.assertRaises(Stage0BaselineMismatch) as error:
            verify_stage0_fixture(changed, self.fixture)
        self.assertIn(
            "$.scanner.featureContract.priceChange1hPct", str(error.exception)
        )

    def test_feature_contract_values_come_from_actual_scanner_result(self):
        helper = existing_tests.DeferredExpensiveRequestsTest()
        helper.setUp()
        try:
            output, _, _, _ = helper.snapshot()
            actual_result = output["results"][0]
            self.assertEqual(
                _feature_contract(actual_result),
                {
                    field: copy.deepcopy(actual_result.get(field))
                    for field in _FROZEN_FEATURE_FIELDS
                },
            )
        finally:
            helper.tearDown()

    def test_future_fields_are_absent_from_actual_live_feature_contracts(self):
        helper = existing_tests.DeferredExpensiveRequestsTest()
        helper.setUp()
        try:
            output, _, _, _ = helper.snapshot()
            result = copy.deepcopy(output["results"][0])
            views = _build_live_contract_views(
                result, helper.context.effective_time_utc
            )
        finally:
            helper.tearDown()
        for contract_name, contract in views.items():
            matches = _forbidden_contract_paths(contract)
            self.assertEqual(
                matches, [],
                f"{contract_name} future research field sızdırıyor: {matches}",
            )

    def test_future_leakage_guard_is_not_vacuous(self):
        helper = existing_tests.DeferredExpensiveRequestsTest()
        helper.setUp()
        try:
            output, _, _, _ = helper.snapshot()
            actual_result = copy.deepcopy(output["results"][0])
        finally:
            helper.tearDown()
        actual_result["futureLabels"] = {"LEAK": True}
        self.assertEqual(
            _forbidden_contract_paths(actual_result),
            ["$.futureLabels"],
        )

    def test_corrupted_fixture_hash_is_rejected(self):
        corrupted = copy.deepcopy(self.fixture)
        corrupted["semanticHash"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "semanticHash"):
            verify_stage0_fixture(self.payload, corrupted)


if __name__ == "__main__":
    unittest.main()
