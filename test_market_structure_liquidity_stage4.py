import copy
import json
from pathlib import Path
import unittest

import main
from market_structure import MarketStructureEngine
from market_structure.replay import replay_snapshots
from market_structure.replay_validation import (
    REQUIRED_MANUAL_CASES,
    audit_physical_truncation_no_lookahead,
    audit_replay_determinism,
    build_manual_liquidity_replay_catalog,
    validate_manual_catalog_against_golden,
)
from market_structure_projection import MARKET_STRUCTURE_FULL_HISTORY_SCOPE
from post_entry_research.analysis_lab.liquidity_protocol import (
    MODEL_FEATURE_SETS,
    PRE_REGISTERED_HYPOTHESES,
    TARGET_SPECS,
    assess_model_d_data_readiness,
    build_group_kfold_assignments,
    build_nested_groupkfold_plan,
    protocol_manifest,
    materialize_target,
    validate_liquidity_protocol,
)
from post_entry_research.analysis_lab.liquidity_oof import (
    run_nested_oof_model_comparison,
)
from post_entry_research.analysis_lab.registry import FEATURE_REGISTRY, LABEL_REGISTRY
from post_entry_research.market_structure_snapshot import (
    build_market_structure_raw_record,
)


class LiquidityStage4ReplayValidationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = (
            Path(__file__).resolve().parent
            / "validation_data/KOMAUSDT_2026-07-27_2026-08-10"
        )
        cls.candles_15m = json.loads(
            (cls.base / "KOMAUSDT_binance_futures_15m_raw.json").read_text(encoding="utf-8")
        )
        cls.candles_1h = json.loads(
            (cls.base / "KOMAUSDT_binance_futures_1h_raw.json").read_text(encoding="utf-8")
        )
        cls.golden = json.loads(
            (cls.base / "liquidity_stage4_golden.json").read_text(encoding="utf-8")
        )
        cls.engine = MarketStructureEngine()
        cls.cutoff = 1_786_320_000_000
        cls.catalog = build_manual_liquidity_replay_catalog(
            engine=cls.engine,
            candles_15m=cls.candles_15m,
            candles_1h=cls.candles_1h,
            analysis_time_ms=cls.cutoff,
        )

    def test_rv01_physical_truncation_20_snapshots_three_regimes(self):
        cutoffs = [int(self.candles_15m[index][6]) + 1 for index in range(704, 1313, 32)]
        audit = audit_physical_truncation_no_lookahead(
            engine=self.engine,
            candles_15m=self.candles_15m,
            candles_1h=self.candles_1h,
            cutoffs_ms=cutoffs,
        )
        self.assertEqual(audit["status"], "PASS")
        self.assertEqual(audit["snapshotCount"], 20)
        self.assertEqual(audit["mismatchCount"], 0)
        self.assertEqual(audit["regimes"], ["DOWN", "FLAT", "UP"])
        stored = json.loads((Path(__file__).resolve().parent / "LIQUIDITY_STAGE4_REPLAY_AUDIT.json").read_text())
        self.assertEqual(stored["noLookahead"]["snapshotCount"], audit["snapshotCount"])
        self.assertEqual(
            [(row["analysisTimeMs"], row["semanticHash"]) for row in stored["noLookahead"]["records"]],
            [(row["analysisTimeMs"], row["fullDatasetCutoffHash"]) for row in audit["records"]],
        )

    def test_rv02_replay_is_byte_deterministic(self):
        cutoffs = [int(self.candles_15m[index][6]) + 1 for index in (704, 960, 1280)]
        audit = audit_replay_determinism(
            engine=self.engine,
            candles_15m=self.candles_15m,
            candles_1h=self.candles_1h,
            cutoffs_ms=cutoffs,
            repetitions=3,
        )
        self.assertEqual(audit["status"], "PASS")
        self.assertTrue(all(len(set(row["hashes"])) == 1 for row in audit["records"]))
        stored = json.loads((Path(__file__).resolve().parent / "LIQUIDITY_STAGE4_REPLAY_AUDIT.json").read_text())
        self.assertEqual(
            [(row["analysisTimeMs"], row["hash"]) for row in stored["determinism"]["records"]],
            [(row["analysisTimeMs"], row["hashes"][0]) for row in audit["records"]],
        )

    def test_rv03_temporal_replay_emits_native_liquidity_events(self):
        records = replay_snapshots(
            engine=self.engine,
            candles_15m=self.candles_15m[-192:],
            candles_1h=self.candles_1h[-168:],
            start_time_ms=self.cutoff,
            end_time_ms=self.cutoff,
        )
        self.assertEqual(len(records), 1)
        events = records[0]["events"]
        self.assertTrue(any(item["type"] == "LIQUIDITY_POOL_CREATED" for item in events))
        self.assertTrue(any(item["type"] == "LIQUIDITY_EVENT" for item in events))

    def test_rv04_koma_manual_catalog_has_all_required_cases(self):
        self.assertEqual(self.catalog["status"], "PASS")
        self.assertEqual(
            [item["category"] for item in self.catalog["cases"]],
            list(REQUIRED_MANUAL_CASES),
        )
        for item in self.catalog["cases"]:
            self.assertTrue({
                "time", "timeframe", "poolRange", "event", "sourceCandle",
                "closeRelation",
            }.issubset(item))

    def test_rv05_koma_catalog_matches_golden_event_by_event(self):
        audit = validate_manual_catalog_against_golden(self.catalog, self.golden)
        self.assertEqual(audit["status"], "PASS")
        self.assertTrue(all(audit["categoryMatches"].values()))

    def test_rv06_sr01_false_intrahour_acceptance_reclaims_on_1h_close(self):
        case = next(
            item for item in self.catalog["cases"]
            if item["category"] == "FALSE_INTRAHOUR_SWEEP"
        )
        self.assertEqual(case["timeframe"], "1h")
        self.assertEqual(case["event"], "BUY_SIDE_SWEEP_RECLAIM")
        self.assertEqual(case["intrahourEvidence"]["relation"], "TEMPORARY_CLOSE_ABOVE_POOL")
        self.assertEqual(case["rejectionEvidence"]["relation"], "SUBSEQUENT_CLOSE_BELOW_POOL")
        self.assertEqual(case["closeRelation"], "BELOW_POOL")
        resistance = case["resistanceEvidence"]
        self.assertTrue(
            resistance["activeRole"] == "RESISTANCE"
            or "RESISTANCE" in resistance["directionalState"]
        )
        self.assertLessEqual(resistance["low"], case["poolRange"]["high"])
        self.assertGreaterEqual(resistance["high"], case["poolRange"]["low"])
        self.assertEqual(resistance["evidenceTimeMs"], case["time"])
        self.assertLess(
            case["intrahourEvidence"]["openTimeMs"],
            case["rejectionEvidence"]["openTimeMs"],
        )

    def test_rv07_pool_sr_overlap_and_independence_are_both_observable(self):
        by_category = {item["category"]: item for item in self.catalog["cases"]}
        overlap = by_category["POOL_SR_OVERLAP"]
        independent = by_category["POOL_WITHOUT_SR_OVERLAP"]
        self.assertTrue(overlap["overlapsSupportResistance"])
        self.assertTrue(overlap["overlappingZoneIds"])
        self.assertEqual(overlap["supportResistanceEvidenceTimeMs"], overlap["time"])
        self.assertTrue(overlap["overlappingZones"])
        self.assertFalse(independent["overlapsSupportResistance"])
        self.assertFalse(independent["overlappingZoneIds"])
        self.assertEqual(independent["overlappingZones"], [])
        self.assertEqual(independent["supportResistanceEvidenceTimeMs"], independent["time"])
        self.assertTrue(overlap["poolId"].split(":LP:")[0] in {"15m", "1h"})

    def test_rv08_full_history_compact_and_t240_contract(self):
        shadow = main.build_market_structure_shadow_from_history(
            self.candles_15m, self.candles_1h, self.cutoff,
            float(self.candles_15m[-1][4]),
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        )
        raw = build_market_structure_raw_record(
            symbol="KOMAUSDT", analysis_time_ms=self.cutoff, shadow=shadow,
            config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        self.assertEqual(raw["data"]["historyScope"], MARKET_STRUCTURE_FULL_HISTORY_SCOPE)
        self.assertEqual(raw["data"]["historyCoverageThroughMs"], self.cutoff)
        self.assertNotIn("timeframes", raw["data"])
        self.assertNotIn('"pools"', json.dumps(raw, separators=(",", ":")))
        self.assertEqual(main.POST_ENTRY_CONFIG.horizon_minutes, 240)


class LiquidityStage4StatisticalProtocolTest(unittest.TestCase):
    @staticmethod
    def rows(symbol_count=10, lifecycles_per_symbol=2):
        return [
            {"symbol": f"SYM{symbol:02d}", "lifecycleId": f"SYM{symbol:02d}-L{life}"}
            for symbol in range(symbol_count)
            for life in range(lifecycles_per_symbol)
        ]

    @staticmethod
    def research_rows(symbol_count=10, lifecycles_per_symbol=4):
        def assign(root, dotted_path, value):
            current = root
            parts = dotted_path.split(".")
            for part in parts[:-1]:
                current = current.setdefault(part, {})
            current[parts[-1]] = value

        rows = []
        for symbol in range(symbol_count):
            for life in range(lifecycles_per_symbol):
                index = symbol * lifecycles_per_symbol + life
                row = {
                    "identity": {
                        "symbol": f"SYM{symbol:02d}", "lifecycleId": f"SYM{symbol:02d}-L{life}",
                        "pathSnapshotId": f"SYM{symbol:02d}-L{life}:T0",
                        "analysisTimeMs": index, "minutesSinceEntry": 0,
                    },
                    "feature": {"scannerEligibilityAtTime": {
                        "passesPriceGate": True, "passesAtrPctGate": True,
                        "passesRvolGate": True, "passesNormalizedMoveGate": True,
                    }},
                    "label": {"labelQuality": {
                        "longThresholdHits": "COMPLETE", "shortThresholdHits": "COMPLETE",
                        "remainingTrackedPath": "COMPLETE",
                    }},
                    "sourceQuality": "COMPLETE",
                }
                for position, name in enumerate(MODEL_FEATURE_SETS["MODEL_D"]):
                    item = FEATURE_REGISTRY[name]
                    value = ((index + position) % 3 == 0) if item.value_type == "BOOLEAN" else index + position / 10.0
                    assign(row, item.path, value)
                label_values = {
                    "longThresholdHits.1pct.hit": index % 2 == 0,
                    "longThresholdHits.3pct.hit": index % 4 < 2,
                    "longThresholdHits.3pct.firstHitObservedAtMs": 100 if index % 2 == 0 else 200,
                    "shortThresholdHits.3pct.firstHitObservedAtMs": 200 if index % 2 == 0 else 100,
                    "remainingTrackedPath.remainingLongMaePct": -12.0 if index % 2 == 0 else -1.0,
                }
                for name, value in label_values.items():
                    assign(row, LABEL_REGISTRY[name].path, value)
                rows.append(row)
        return rows

    def test_rv09_model_a_to_d_feature_families_are_strictly_nested(self):
        validate_liquidity_protocol()
        self.assertEqual(len(MODEL_FEATURE_SETS["MODEL_A"]), 4)
        self.assertLess(set(MODEL_FEATURE_SETS["MODEL_A"]), set(MODEL_FEATURE_SETS["MODEL_B"]))
        self.assertLess(set(MODEL_FEATURE_SETS["MODEL_B"]), set(MODEL_FEATURE_SETS["MODEL_C"]))
        self.assertLess(set(MODEL_FEATURE_SETS["MODEL_C"]), set(MODEL_FEATURE_SETS["MODEL_D"]))
        added = set(MODEL_FEATURE_SETS["MODEL_D"]) - set(MODEL_FEATURE_SETS["MODEL_C"])
        self.assertTrue(all(name.startswith("liquidity.") for name in added))
        self.assertTrue({
            "liquidity.buySideReclaim1h", "liquidity.sellSideReclaim1h",
            "liquidity.buySideTaken15m", "liquidity.sellSideTaken15m",
            "liquidity.buySideTaken1h", "liquidity.sellSideTaken1h",
        }.issubset(added))

    def test_rv10_six_targets_are_separate_and_same_bar_tp_sl_is_excluded(self):
        self.assertEqual(set(TARGET_SPECS), {
            "MFE_GE_1", "MFE_GE_3", "TP3_BEFORE_SL3", "SL3_BEFORE_TP3",
            "MAE_LE_NEG_5", "MAE_LE_NEG_10",
        })
        self.assertEqual(TARGET_SPECS["TP3_BEFORE_SL3"]["ambiguityPolicy"], "EXCLUDE_SAME_BAR")
        self.assertEqual(TARGET_SPECS["SL3_BEFORE_TP3"]["ambiguityPolicy"], "EXCLUDE_SAME_BAR")

    def test_rv11_group_kfold_never_splits_symbol_across_train_and_test(self):
        folds = build_group_kfold_assignments(self.rows(), n_splits=5)
        self.assertEqual(len(folds), 5)
        for fold in folds:
            self.assertEqual(fold["symbolOverlapCount"], 0)
            self.assertFalse(set(fold["trainSymbols"]) & set(fold["testSymbols"]))
            test_lifecycles = set(fold["testLifecycleIds"])
            for symbol in fold["testSymbols"]:
                self.assertEqual(sum(value.startswith(symbol + "-") for value in test_lifecycles), 2)

    def test_rv12_nested_folds_separate_selection_from_evaluation(self):
        plan = build_nested_groupkfold_plan(self.rows(), outer_splits=5, inner_splits=4)
        self.assertEqual(plan["groupField"], "symbol")
        for fold in plan["folds"]:
            self.assertEqual(fold["featureSelectionScope"], "INNER_TRAIN_ONLY")
            self.assertEqual(fold["thresholdSelectionScope"], "INNER_TRAIN_ONLY")
            self.assertEqual(fold["modelEvaluationScope"], "OUTER_TEST_ONLY")
            outer_test = set(fold["outerFold"]["testSymbols"])
            self.assertTrue(all(
                not outer_test.intersection(inner["trainSymbols"] + inner["testSymbols"])
                for inner in fold["innerFolds"]
            ))

    def test_rv13_legacy_rows_cannot_claim_model_d_readiness(self):
        rows = [
            {
                "identity": {"symbol": f"SYM{i}", "lifecycleId": f"SYM{i}-L0"},
                "feature": {"marketStructureSummary": {"semantic": {"15m": {}, "1h": {}}}},
            }
            for i in range(5)
        ]
        readiness = assess_model_d_data_readiness(rows)
        self.assertEqual(readiness["status"], "PENDING_DATA")
        self.assertIn("LIQUIDITY_FEATURES_NOT_MATERIALIZED", readiness["reasonCodes"])
        self.assertFalse(readiness["modelDVsModelCAllowed"])
        self.assertFalse(readiness["productionPromotionAllowed"])

    def test_rv13a_liquidity_only_rows_cannot_false_positive_readiness(self):
        rows = []
        for index in range(5):
            row = {
                "identity": {"symbol": f"SYM{index}", "lifecycleId": f"L{index}"},
                "feature": {"marketStructureSummary": {"semantic": {"15m": {"liquidity": {}}, "1h": {"liquidity": {}}}}},
            }
            rows.append(row)
        readiness = assess_model_d_data_readiness(
            rows, minimum_lifecycles=1, minimum_positive_count=0, minimum_negative_count=0,
        )
        self.assertEqual(readiness["status"], "PENDING_DATA")
        self.assertIn("COHORT_PREDICATES_NOT_MATERIALIZED", readiness["reasonCodes"])
        self.assertIn("MODEL_FEATURES_NOT_MATERIALIZED", readiness["reasonCodes"])
        self.assertIn("NESTED_GROUP_FOLDS_NOT_FEASIBLE", readiness["reasonCodes"])

    def test_rv13b_readiness_requires_all_targets_and_same_bar_is_excluded(self):
        rows = self.research_rows()
        readiness = assess_model_d_data_readiness(rows)
        self.assertEqual(readiness["status"], "READY")
        self.assertEqual(readiness["fourFilterCohortLifecycleCount"], 40)
        ambiguous = copy.deepcopy(rows[0])
        ambiguous["label"]["shortThresholdHits"]["3pct"]["firstHitObservedAtMs"] = 100
        self.assertIsNone(materialize_target(ambiguous, "TP3_BEFORE_SL3"))
        del rows[0]["label"]["remainingTrackedPath"]["remainingLongMaePct"]
        blocked = assess_model_d_data_readiness(rows)
        self.assertEqual(blocked["targetSupport"]["MAE_LE_NEG_5"]["usable"], 39)

    def test_rv13c_executable_nested_oof_runner_is_symbol_isolated(self):
        result = run_nested_oof_model_comparison(
            self.research_rows(), targets=("MFE_GE_1",),
        )
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(result["productionPromotionAllowed"])
        models = result["targets"]["MFE_GE_1"]
        self.assertEqual(set(models), set(MODEL_FEATURE_SETS))
        for model in models.values():
            self.assertEqual(len(model["oof"]), 40)
            self.assertTrue(all(fold["symbolOverlapCount"] == 0 for fold in model["folds"]))
            self.assertTrue(all(fold["evaluationScope"] == "OUTER_TEST_ONLY" for fold in model["folds"]))
        self.assertIn("brierImprovementCMinusD", result["modelDVsModelC"]["MFE_GE_1"])

    def test_rv14_protocol_is_preregistered_non_production_and_deterministic(self):
        first, second = protocol_manifest(), protocol_manifest()
        self.assertEqual(first, second)
        stored = json.loads((Path(__file__).resolve().parent / "LIQUIDITY_STAGE4_RESEARCH_PROTOCOL.json").read_text())
        self.assertEqual(
            json.dumps(stored, sort_keys=True, separators=(",", ":")),
            json.dumps(first, sort_keys=True, separators=(",", ":")),
        )
        self.assertEqual(first["acceptance"]["comparison"], "MODEL_D_VS_MODEL_C")
        self.assertEqual(first["acceptance"]["evidence"], "OUT_OF_FOLD_INCREMENTAL_INFORMATION")
        self.assertFalse(first["acceptance"]["inSampleOnlyAccepted"])
        self.assertFalse(first["acceptance"]["automaticProductionPromotion"])
        self.assertEqual([item["hypothesisId"] for item in PRE_REGISTERED_HYPOTHESES], [
            "LIQ-H1", "LIQ-H2", "LIQ-H3", "LIQ-H4",
        ])
        self.assertTrue(all(item["productionRule"] is False for item in PRE_REGISTERED_HYPOTHESES))


if __name__ == "__main__":
    unittest.main()
