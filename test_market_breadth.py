import copy
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import market_breadth
from genesis import (
    GENESIS_OUTPUT_FIELDS,
    GENESIS_REQUIRED_FEATURES,
    classify_genesis,
)
from long_entry_policy import evaluate_prod4

from market_breadth import (
    FRESH_RECOVERY_SHADOW_FIELDS,
    FIFTEEN_MINUTES_MS, build_hypothesis_summary, build_market_context_summary,
    build_fresh_recovery_shadow, build_genesis_shadow, build_market_panel,
    build_market_timeline,
    candidate_cross_section_features,
    candidate_panel_acceleration_features, contract_windows_from_registry,
    eligible_contracts, enrich_candidates, momentum_features_from_observation_window,
    enrich_lifecycle_pre_entry_context, fetch_symbol_history,
    fresh_recovery_manifest_fields, genesis_manifest_fields, run_analysis,
    symbol_point_metrics, latest_market_context_at_or_before,
    load_scanner_point_summaries, market_context_row_id,
    validate_canonical_market_context_rows, BinanceReader,
    update_historical_universe_registry,
)


def candle(open_time, close, quote_volume):
    return [open_time, "0", "0", "0", str(close), "0",
            open_time + FIFTEEN_MINUTES_MS - 1, str(quote_volume), 0, "0", "0", "0"]


class MarketBreadthTests(unittest.TestCase):
    class FakeReader:
        def __init__(self, klines):
            self.klines = klines
            self.calls = []

        def get(self, path, params=None, *, base_url=None):
            params = dict(params or {})
            self.calls.append((path, params, base_url))
            if path != "/fapi/v1/klines":
                return []
            rows = [
                row for row in self.klines
                if params["startTime"] <= int(row[0]) <= params["endTime"]
            ]
            return rows[:params["limit"]]

    @staticmethod
    def fresh_candles(point, *, lows=None):
        lows = lows or [10.0, 9.9, 9.8, 9.7, 9.6, 9.4, 9.5, 9.6]
        closes = [10.5, 10.4, 10.3, 10.2, 10.1, 9.5, 9.7, 9.8]
        return [{
            "openTime": point - (len(lows) - index) * FIFTEEN_MINUTES_MS,
            "closeTime": point - (len(lows) - index - 1) * FIFTEEN_MINUTES_MS - 1,
            "low": low,
            "close": closes[index],
        } for index, low in enumerate(lows)]

    @staticmethod
    def complete_genesis_candidate(signal_id="S1", *, flagged=False):
        point = 10 * FIFTEEN_MINUTES_MS
        return {
            "variantLifecycleId": signal_id,
            "signalTimeMs": point,
            "symbol": f"{signal_id}USDT",
            "candidateReturn1h": 3.5,
            "rvolDelta30m": 1.0,
            "oiDelta30m": 1.0,
            "takerBuyShareDelta30m": 1.0,
            "recent30Return": 3.0,
            "prior30Return": 1.5,
            "nonOverlapping30mAccelerationPctPoints": 1.5,
            "recoveryFromRecentLowPct": 4.0,
            "rolling1hMomentumDelta30mPctPoints": -0.5,
            "signalPrice": 9.8,
            "atr14_1h": 1.0,
            market_breadth._FRESH_RECOVERY_CANDLES_KEY: (
                MarketBreadthTests.fresh_candles(point)
            ),
            "prod4Evaluation": {
                "fourFilterFlag": flagged,
                "desiredDecision": "REJECT" if flagged else "PASS",
            },
            "longEligibility": {
                "desiredDecision": "REJECT" if flagged else "PASS",
            },
        }

    def enrich_genesis_candidates(self, candidates):
        point = 10 * FIFTEEN_MINUTES_MS
        return enrich_candidates(candidates, [{
            "effectiveTimeMs": point,
            "medianRvol15m": 1.5,
            "marketRvolUniverseCount": 10,
            "marketRvolValidCount": 10,
        }])

    def test_every_candidate_has_complete_shadow_or_explicit_partial_reason(self):
        complete = self.complete_genesis_candidate()
        partial = {
            "variantLifecycleId": "PARTIAL",
            "signalTimeMs": complete["signalTimeMs"],
            "symbol": "PARTIALUSDT",
        }
        enriched = self.enrich_genesis_candidates([complete, partial])
        self.assertEqual(len(enriched), 2)
        self.assertEqual(enriched[0]["genesisDataQuality"], "COMPLETE")
        self.assertIsNotNone(enriched[0]["genesisState"])
        self.assertEqual(enriched[1]["genesisDataQuality"], "PARTIAL")
        self.assertIsNone(enriched[1]["genesisState"])
        self.assertTrue(enriched[1]["genesisMissingFeatures"])
        self.assertIn(
            "PARTIAL_REQUIRED_FEATURES_MISSING",
            enriched[1]["genesisReasonCodes"],
        )
        for row in enriched:
            self.assertTrue(set(GENESIS_OUTPUT_FIELDS).issubset(row))
            self.assertIn("rolling1hMomentumDelta30mPctPoints", row)
            self.assertIn("nonOverlapping30mAccelerationPctPoints", row)
            self.assertLessEqual(row["featureCutoffTimeMs"], row["signalTimeMs"])
            self.assertEqual(row["decisionTimeMs"], row["signalTimeMs"])

    def test_prod4_flagged_and_pass_candidates_both_receive_genesis(self):
        flagged = self.complete_genesis_candidate("FLAGGED", flagged=True)
        passed = self.complete_genesis_candidate("PASSED", flagged=False)
        decision_contracts = [
            copy.deepcopy(flagged["prod4Evaluation"]),
            copy.deepcopy(passed["prod4Evaluation"]),
            copy.deepcopy(flagged["longEligibility"]),
            copy.deepcopy(passed["longEligibility"]),
        ]
        enriched = self.enrich_genesis_candidates([flagged, passed])
        self.assertEqual([row["genesisDataQuality"] for row in enriched], [
            "COMPLETE", "COMPLETE",
        ])
        self.assertEqual(enriched[0]["prod4Evaluation"]["desiredDecision"], "REJECT")
        self.assertEqual(enriched[1]["prod4Evaluation"]["desiredDecision"], "PASS")
        self.assertIsNotNone(enriched[0]["genesisState"])
        self.assertIsNotNone(enriched[1]["genesisState"])
        self.assertEqual(enriched[0]["prod4Evaluation"], decision_contracts[0])
        self.assertEqual(enriched[1]["prod4Evaluation"], decision_contracts[1])
        self.assertEqual(enriched[0]["longEligibility"], decision_contracts[2])
        self.assertEqual(enriched[1]["longEligibility"], decision_contracts[3])

    def test_genesis_classifier_receives_only_frozen_causal_projection(self):
        candidate = self.complete_genesis_candidate()
        candidate.update({
            "mfe4hPct": 999.0,
            "mfe1Hit": True,
            "mae4hPct": -999.0,
            "tpHit": True,
            "slHit": False,
            "futureReturn": 999.0,
        })
        with patch(
            "market_breadth.classify_genesis", wraps=classify_genesis
        ) as classifier:
            enriched = self.enrich_genesis_candidates([candidate])[0]
        classifier.assert_called_once()
        classifier_input = classifier.call_args.args[0]
        self.assertEqual(tuple(classifier_input), GENESIS_REQUIRED_FEATURES)
        self.assertEqual(set(classifier_input), set(GENESIS_REQUIRED_FEATURES))
        self.assertNotIn("mfe4hPct", classifier_input)
        self.assertNotIn("mae4hPct", classifier_input)
        self.assertNotIn("futureReturn", classifier_input)
        self.assertEqual(enriched["genesisDataQuality"], "COMPLETE")

    def test_genesis_shadow_rejects_future_feature_cutoff(self):
        candidate = self.complete_genesis_candidate()
        candidate["featureCutoffTimeMs"] = candidate["signalTimeMs"] + 1
        candidate["decisionTimeMs"] = candidate["signalTimeMs"]
        with self.assertRaisesRegex(ValueError, "cutoff"):
            build_genesis_shadow(candidate)

    def test_manifest_genesis_counts_are_complete_and_deterministic(self):
        complete = self.complete_genesis_candidate()
        partial = {
            "variantLifecycleId": "PARTIAL",
            "signalTimeMs": complete["signalTimeMs"],
            "symbol": "PARTIALUSDT",
        }
        candidates = self.enrich_genesis_candidates([complete, partial])
        fields = genesis_manifest_fields(candidates)
        self.assertEqual(fields["genesisClassifierVersion"], "GENESIS_V1")
        self.assertEqual(fields["genesisCompleteCount"], 1)
        self.assertEqual(fields["genesisPartialCount"], 1)
        self.assertEqual(fields["genesisUnclassifiedCount"], 1)
        self.assertEqual(sum(fields["genesisStateCounts"].values()), 1)
        self.assertEqual(
            list(fields["genesisStateCounts"]),
            sorted(fields["genesisStateCounts"]),
        )

    def test_every_candidate_has_fresh_shadow_or_explicit_unavailable_reason(self):
        complete = self.complete_genesis_candidate()
        missing = self.complete_genesis_candidate("MISSING")
        missing[market_breadth._FRESH_RECOVERY_CANDLES_KEY] = []
        enriched = self.enrich_genesis_candidates([complete, missing])
        self.assertEqual(enriched[0]["freshRecoveryDataQuality"], "COMPLETE")
        self.assertIsInstance(enriched[0]["freshGeometry"], bool)
        self.assertEqual(enriched[1]["freshRecoveryDataQuality"], "UNAVAILABLE")
        self.assertIsNone(enriched[1]["freshGeometry"])
        self.assertEqual(
            enriched[1]["freshRecoveryMissingReason"],
            "INSUFFICIENT_CANDLE_HISTORY",
        )
        for row in enriched:
            self.assertTrue(set(FRESH_RECOVERY_SHADOW_FIELDS).issubset(row))
            self.assertNotIn(market_breadth._FRESH_RECOVERY_CANDLES_KEY, row)
            self.assertLessEqual(row["featureCutoffTimeMs"], row["decisionTimeMs"])
            self.assertLessEqual(row["decisionTimeMs"], row["signalTimeMs"])

    def test_prod4_flagged_and_pass_candidates_both_receive_fresh_shadow(self):
        flagged = self.complete_genesis_candidate("FLAGGED", flagged=True)
        passed = self.complete_genesis_candidate("PASSED", flagged=False)
        before = [(copy.deepcopy(row["prod4Evaluation"]),
                   copy.deepcopy(row["longEligibility"]))
                  for row in (flagged, passed)]
        enriched = self.enrich_genesis_candidates([flagged, passed])
        self.assertEqual(
            [row["freshRecoveryDataQuality"] for row in enriched],
            ["COMPLETE", "COMPLETE"],
        )
        self.assertEqual(enriched[0]["prod4Evaluation"], before[0][0])
        self.assertEqual(enriched[1]["prod4Evaluation"], before[1][0])
        self.assertEqual(enriched[0]["longEligibility"], before[0][1])
        self.assertEqual(enriched[1]["longEligibility"], before[1][1])

    def test_complete_fresh_observation_can_have_geometry_false(self):
        candidate = self.complete_genesis_candidate()
        candidate["signalPrice"] = 10.2
        enriched = self.enrich_genesis_candidates([candidate])[0]
        self.assertTrue(enriched["searchFresh_pattern"])
        self.assertEqual(enriched["freshRecoveryDataQuality"], "COMPLETE")
        self.assertFalse(enriched["freshGeometry"])
        self.assertIsNone(enriched["freshRecoveryMissingReason"])

    def test_missing_fresh_pivot_is_unavailable_and_geometry_null(self):
        candidate = self.complete_genesis_candidate()
        point = candidate["signalTimeMs"]
        candidate[market_breadth._FRESH_RECOVERY_CANDLES_KEY] = self.fresh_candles(
            point, lows=[10.0, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3]
        )
        enriched = self.enrich_genesis_candidates([candidate])[0]
        self.assertFalse(enriched["searchFresh_pattern"])
        self.assertIsNone(enriched["searchFresh_idx"])
        self.assertIsNone(enriched["freshGeometry"])
        self.assertEqual(enriched["freshRecoveryDataQuality"], "UNAVAILABLE")
        self.assertEqual(
            enriched["freshRecoveryMissingReason"],
            "SEARCH_FRESH_PIVOT_NOT_FOUND",
        )

    def test_fresh_classifier_receives_only_causal_frozen_candle_projection(self):
        candidate = self.complete_genesis_candidate()
        point = candidate["signalTimeMs"]
        for candle_row in candidate[market_breadth._FRESH_RECOVERY_CANDLES_KEY]:
            candle_row.update({"mfe4hPct": 999.0, "outcome": "WIN"})
        candidate.update({"mfe4hPct": 999.0, "mae4hPct": -999.0, "tpHit": True})
        future_candle = {
            "openTime": point,
            "closeTime": point + FIFTEEN_MINUTES_MS - 1,
            "low": 1.0,
            "close": 1.0,
            "outcome": "FUTURE",
        }
        baseline = self.enrich_genesis_candidates([copy.deepcopy(candidate)])[0]
        candidate[market_breadth._FRESH_RECOVERY_CANDLES_KEY].append(future_candle)
        with patch(
            "market_breadth.reconstruct_fresh_structural_recovery",
            wraps=market_breadth.reconstruct_fresh_structural_recovery,
        ) as classifier:
            with_future = self.enrich_genesis_candidates([candidate])[0]
        classifier.assert_called_once()
        classifier_candles = classifier.call_args.args[0]
        self.assertTrue(classifier_candles)
        self.assertTrue(all(
            set(row) == {"openTime", "closeTime", "low", "close"}
            and row["closeTime"] < point
            for row in classifier_candles
        ))
        for field in FRESH_RECOVERY_SHADOW_FIELDS:
            self.assertEqual(with_future[field], baseline[field])

    def test_fresh_shadow_enforces_cutoff_decision_signal_order(self):
        candidate = self.complete_genesis_candidate()
        point = candidate["signalTimeMs"]
        candidate.update({"featureCutoffTimeMs": point + 1, "decisionTimeMs": point})
        with self.assertRaisesRegex(ValueError, "cutoff"):
            build_fresh_recovery_shadow(candidate)
        candidate.update({"featureCutoffTimeMs": point, "decisionTimeMs": point + 1})
        with self.assertRaisesRegex(ValueError, "decision time"):
            build_fresh_recovery_shadow(candidate)

    def test_manifest_fresh_counts_cover_baseline_population(self):
        complete_true = self.complete_genesis_candidate("TRUE")
        complete_false = self.complete_genesis_candidate("FALSE")
        complete_false["signalPrice"] = 10.2
        unavailable = self.complete_genesis_candidate("NULL")
        unavailable[market_breadth._FRESH_RECOVERY_CANDLES_KEY] = []
        candidates = self.enrich_genesis_candidates([
            complete_true, complete_false, unavailable,
        ])
        fields = fresh_recovery_manifest_fields(candidates)
        self.assertEqual(fields["freshRecoveryVersion"], "FRESH_SR_V1")
        self.assertEqual(fields["freshRecoveryCompleteCount"], 2)
        self.assertEqual(fields["freshRecoveryUnavailableCount"], 1)
        self.assertEqual(fields["freshGeometryTrueCount"], 1)
        self.assertEqual(fields["freshGeometryFalseCount"], 1)
        self.assertEqual(fields["freshGeometryNullCount"], 1)
        self.assertEqual(
            fields["freshRecoveryCompleteCount"]
            + fields["freshRecoveryUnavailableCount"],
            len(candidates),
        )

    def test_fresh_shadow_on_off_has_no_production_decision_difference(self):
        candidate = self.complete_genesis_candidate("ISOLATION", flagged=True)
        timeline = [{
            "effectiveTimeMs": candidate["signalTimeMs"],
            "medianRvol15m": 1.5,
            "marketRvolUniverseCount": 10,
            "marketRvolValidCount": 10,
        }]
        enabled = enrich_candidates([copy.deepcopy(candidate)], timeline)[0]
        disabled = enrich_candidates(
            [copy.deepcopy(candidate)], timeline,
            fresh_recovery_shadow_enabled=False,
        )[0]
        production_fields = ("prod4Evaluation", "longEligibility")
        self.assertEqual(
            {field: enabled[field] for field in production_fields},
            {field: disabled[field] for field in production_fields},
        )
        self.assertIn("freshRecoveryVersion", enabled)
        self.assertNotIn("freshRecoveryVersion", disabled)

    def test_baseline_loader_preserves_prod4_sidecars_for_join_free_export(self):
        candidate = self.complete_genesis_candidate("LOADED", flagged=True)
        with tempfile.TemporaryDirectory() as temporary:
            lifecycle_path = Path(temporary) / "lifecycle_history.json"
            lifecycle_path.write_text(json.dumps({"signals": [{
                "signalId": candidate["variantLifecycleId"],
                "symbol": candidate["symbol"],
                "signalTimeMs": candidate["signalTimeMs"],
                "signalPrice": candidate["signalPrice"],
                "initialSnapshot": {
                    "atr14_1h": candidate["atr14_1h"],
                    "breakoutObservationWindow": candidate[
                        market_breadth._FRESH_RECOVERY_CANDLES_KEY
                    ],
                    "prod4FeatureContext": {"contract": "frozen"},
                    "prod4Evaluation": candidate["prod4Evaluation"],
                    "longEligibility": candidate["longEligibility"],
                },
            }]}))
            loaded = market_breadth.load_baseline_candidates(
                Path(temporary), lifecycle_path
            )[0]
        self.assertEqual(loaded["prod4Evaluation"], candidate["prod4Evaluation"])
        self.assertEqual(loaded["longEligibility"], candidate["longEligibility"])
        self.assertEqual(loaded["prod4FeatureContext"], {"contract": "frozen"})
        self.assertEqual(
            loaded[market_breadth._FRESH_RECOVERY_CANDLES_KEY],
            candidate[market_breadth._FRESH_RECOVERY_CANDLES_KEY],
        )

    def test_fresh_shadow_full_block_a_population_parity_and_flagged_coverage(self):
        fixture_root = Path(__file__).parent / "fixtures"
        causal_payload = json.loads((
            fixture_root / "fresh_sr_v1" / "fresh_sr_v1_blockA_causal_220.json"
        ).read_text())
        prod_payload = json.loads((
            fixture_root / "prod4_historical_preentry_v1.json"
        ).read_text())
        prod_rows = {}
        for values in prod_payload["rows"]:
            features = dict(zip(prod_payload["columnOrder"], values))
            if features["blockId"] != "A":
                continue
            features["rolling1hMomentumDelta30mPctPoints"] = (
                features["momentum1hNowPct"]
                - features["momentum1h30mAgoPct"]
            )
            prod_rows[features["lifecycleId"]] = features

        candidates = []
        expected_production = {}
        for source in causal_payload["rows"]:
            evaluation = evaluate_prod4(prod_rows[source["lifecycleId"]])
            expected_production[source["lifecycleId"]] = copy.deepcopy(evaluation)
            candidates.append({
                "variantLifecycleId": source["lifecycleId"],
                "symbol": source["symbol"],
                "signalTimeMs": source["signalTimeMs"],
                "signalPrice": source["signalPrice"],
                "atr14_1h": source["atr14_1h"],
                market_breadth._FRESH_RECOVERY_CANDLES_KEY: source["candles15m"],
                "prod4Evaluation": evaluation,
                "longEligibility": {
                    "desiredDecision": (
                        "REJECT" if evaluation["fourFilterFlag"] else "PASS"
                    ),
                },
            })
        timeline = [
            {"effectiveTimeMs": point}
            for point in sorted({row["signalTimeMs"] for row in candidates})
        ]
        enriched = enrich_candidates(candidates, timeline)

        with (
            fixture_root / "fresh_sr_v1" / "fresh_sr_v1_blockA_golden_220.csv"
        ).open(newline="") as handle:
            golden = {row["lifecycleId"]: row for row in csv.DictReader(handle)}
        self.assertEqual(len(enriched), 220)
        flagged_count = 0
        combinations = set()
        float_fields = (
            "searchFresh_age", "searchFresh_low", "searchFresh_recoveryPct",
            "searchFresh_depthAtr", "searchFresh_recoveryFraction",
            "searchFresh_prePeak",
        )
        for row in enriched:
            lifecycle_id = row["variantLifecycleId"]
            expected = golden[lifecycle_id]
            expected_pattern = expected["searchFresh_pattern"] == "True"
            expected_index = (
                None if expected["searchFresh_idx"] == ""
                else int(float(expected["searchFresh_idx"]))
            )
            self.assertEqual(row["searchFresh_pattern"], expected_pattern)
            self.assertEqual(row["searchFresh_idx"], expected_index)
            self.assertEqual(row["prod4Evaluation"], expected_production[lifecycle_id])
            flagged = row["prod4Evaluation"]["fourFilterFlag"]
            flagged_count += int(flagged)
            combinations.add((flagged, row["freshGeometry"]))
            for field in float_fields:
                expected_value = expected[field]
                if expected_value == "":
                    self.assertIsNone(row[field])
                else:
                    self.assertAlmostEqual(
                        row[field], float(expected_value), delta=1e-12
                    )
            expected_prior_low = expected["searchFresh_priorlow"]
            if expected_prior_low == "":
                self.assertIsNone(row["searchFresh_priorLow"])
                self.assertEqual(row["freshRecoveryDataQuality"], "UNAVAILABLE")
                self.assertIsNotNone(row["freshRecoveryMissingReason"])
                self.assertIsNone(row["freshGeometry"])
            else:
                self.assertAlmostEqual(
                    row["searchFresh_priorLow"],
                    float(expected_prior_low),
                    delta=1e-12,
                )
                self.assertEqual(row["freshRecoveryDataQuality"], "COMPLETE")
                expected_geometry = (
                    expected_pattern
                    and float(expected["searchFresh_age"]) <= 120.0
                    and float(expected["searchFresh_recoveryPct"]) <= 6.0
                )
                self.assertIs(row["freshGeometry"], expected_geometry)
            self.assertLessEqual(row["featureCutoffTimeMs"], row["decisionTimeMs"])
            self.assertLessEqual(row["decisionTimeMs"], row["signalTimeMs"])
        self.assertEqual(flagged_count, 36)
        self.assertTrue({
            (False, False), (False, True), (True, False), (True, True),
        }.issubset(combinations))

    def test_candidate_genesis_fields_persist_flat_to_jsonl_and_csv(self):
        candidate = self.enrich_genesis_candidates([
            self.complete_genesis_candidate()
        ])[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            jsonl_path = root / "candidate_context_features.jsonl"
            csv_path = root / "candidate_context_features.csv"
            market_breadth._write_jsonl(jsonl_path, [candidate])
            market_breadth._write_csv(csv_path, [candidate])
            jsonl_row = json.loads(jsonl_path.read_text().splitlines()[0])
            csv_header = csv_path.read_text().splitlines()[0].split(",")
        for field in (
            *GENESIS_OUTPUT_FIELDS,
            "rolling1hMomentumDelta30mPctPoints",
            "nonOverlapping30mAccelerationPctPoints",
            *FRESH_RECOVERY_SHADOW_FIELDS,
        ):
            self.assertIn(field, jsonl_row)
            self.assertIn(field, csv_header)

    def test_run_analysis_persists_manifest_flat_rows_and_nested_shadow(self):
        candidate = self.enrich_genesis_candidates([
            self.complete_genesis_candidate()
        ])[0]

        class CatalogOnlyReader:
            def __init__(self):
                self.calls = []

            def get(self, path, params=None, *, base_url=None):
                self.calls.append((path, base_url))
                return {"symbols": []}

        reader = CatalogOnlyReader()
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": "1970-01-01T02:30:00+00:00",
                "effectiveToUtc": "1970-01-01T02:30:00+00:00",
                "stepMinutes": 15,
                "pointCount": 1,
                "datasetId": "GENESIS_TEST",
                "datasetRole": "DEVELOPMENT",
            }))
            (run_dir / "timeline.jsonl").write_text(json.dumps({
                "effectiveTimeUtc": "1970-01-01T02:30:00+00:00",
                "summary": {
                    "activeSymbols": 0,
                    "volumeCandidateSymbols": 0,
                    "phase1PassedSymbols": 0,
                },
            }) + "\n", encoding="utf-8")
            (run_dir / "lifecycle_history.json").write_text(json.dumps({
                "signals": [{
                    "signalId": "S1",
                    "signalTimeMs": candidate["signalTimeMs"],
                    "initialSnapshot": {"score": 77},
                }],
            }))
            with patch("market_breadth.BinanceReader", return_value=reader), patch(
                "market_breadth.load_baseline_candidates",
                return_value=[self.complete_genesis_candidate()],
            ), patch(
                "market_breadth.enrich_candidates", return_value=[candidate]
            ):
                result = run_analysis(
                    run_dir, workers=1, enable_pre_entry_binding=True
                )

            output_dir = run_dir / "research_market_context"
            manifest = json.loads((output_dir / "manifest.json").read_text())
            flat = json.loads(
                (output_dir / "candidate_context_features.jsonl")
                .read_text().splitlines()[0]
            )
            lifecycle = json.loads(
                (output_dir / "lifecycle_history_pre_entry_context.json").read_text()
            )

        self.assertEqual(result["manifest"], manifest)
        self.assertEqual(manifest["genesisClassifierVersion"], "GENESIS_V1")
        self.assertEqual(manifest["genesisCompleteCount"], 1)
        self.assertEqual(manifest["genesisPartialCount"], 0)
        self.assertEqual(manifest["genesisUnclassifiedCount"], 0)
        self.assertEqual(sum(manifest["genesisStateCounts"].values()), 1)
        self.assertEqual(manifest["baselineMomentumEventCount"], 1)
        self.assertEqual(manifest["freshRecoveryVersion"], "FRESH_SR_V1")
        self.assertEqual(manifest["freshRecoveryCompleteCount"], 1)
        self.assertEqual(manifest["freshRecoveryUnavailableCount"], 0)
        self.assertEqual(manifest["freshGeometryTrueCount"], 1)
        self.assertEqual(manifest["freshGeometryFalseCount"], 0)
        self.assertEqual(manifest["freshGeometryNullCount"], 0)
        self.assertTrue(set(GENESIS_OUTPUT_FIELDS).issubset(flat))
        shadow = lifecycle["signals"][0]["initialSnapshot"]["genesisShadow"]
        self.assertEqual(shadow["genesisState"], flat["genesisState"])
        self.assertLessEqual(shadow["featureCutoffTimeMs"], candidate["signalTimeMs"])
        self.assertEqual(shadow["decisionTimeMs"], candidate["signalTimeMs"])
        fresh_shadow = lifecycle["signals"][0]["initialSnapshot"][
            "freshStructuralRecoveryShadow"
        ]
        self.assertEqual(fresh_shadow["freshRecoveryVersion"], "FRESH_SR_V1")
        self.assertEqual(fresh_shadow["freshGeometry"], flat["freshGeometry"])
        self.assertEqual(
            fresh_shadow["searchFresh_priorLow"], flat["searchFresh_priorLow"]
        )
        self.assertLessEqual(
            fresh_shadow["featureCutoffTimeMs"], candidate["signalTimeMs"]
        )
        self.assertEqual(
            [path for path, _base_url in reader.calls],
            ["/fapi/v1/exchangeInfo", "/api/v3/exchangeInfo"],
        )

    def test_contract_filter_matches_scanner_historical_policy(self):
        info = {"symbols": [
            {"symbol": "ACTIVEUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "marginAsset": "USDT", "onboardDate": 10, "deliveryDate": 0},
            {"symbol": "DELISTEDUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "marginAsset": "USDT", "onboardDate": 10, "deliveryDate": 50},
            {"symbol": "LATERUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
             "marginAsset": "USDT", "onboardDate": 110, "deliveryDate": 0},
        ]}
        self.assertEqual(set(eligible_contracts(info, 60, 100)), {"ACTIVEUSDT"})

    def test_point_metrics_use_closed_data_and_scanner_aligned_windows(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 100 + i) for i in range(31)]
        oi = [
            {"timestamp": point - (4 - i) * FIFTEEN_MINUTES_MS,
             "sumOpenInterest": str(100 + i)}
            for i in range(5)
        ]
        metric = symbol_point_metrics(klines, oi, [point])[point]
        self.assertAlmostEqual(metric["return15mPct"], (129 / 128 - 1) * 100)
        self.assertAlmostEqual(metric["return1hPct"], (129 / 125 - 1) * 100)
        self.assertAlmostEqual(metric["rvol15m"], 129 / (sum(range(109, 129)) / 20))
        self.assertAlmostEqual(metric["oiChange1hPct"], 4.0)

    def test_pre_signal_price_character_uses_exact_closed_candle_windows(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(31)]
        for row in klines:
            row[3] = str(float(row[4]) - 0.5)
        # Newest-to-oldest recent lows become 97, 95, 96; the preceding five
        # are all at or above 100. The most recent occurrence of 95 is T-15.
        for offset, low in enumerate((97, 95, 96, 100, 101, 102, 103, 104), 1):
            klines[30 - offset][3] = str(low)
        metric = symbol_point_metrics(klines, [], [point])[point]
        self.assertAlmostEqual(metric["priceChange15mPct"], (129 / 128 - 1) * 100)
        self.assertAlmostEqual(metric["priceChange30mPct"], (129 / 127 - 1) * 100)
        self.assertAlmostEqual(metric["priceChange45mPct"], (129 / 126 - 1) * 100)
        self.assertAlmostEqual(metric["maxAbs15mMove2hPct"], (122 / 121 - 1) * 100)
        self.assertEqual(metric["recentLowPrice45m"], 95)
        self.assertEqual(metric["priorLow75m"], 100)
        self.assertTrue(metric["recentNewLow45m"])
        self.assertAlmostEqual(metric["recoveryFromRecentLowPct"], (129 / 95 - 1) * 100)
        self.assertEqual(metric["minutesSinceRecentLow"], 15)
        self.assertTrue(metric["priorLowReclaimed"])
        self.assertEqual(metric["preSignalPriceCharacterQuality"], "COMPLETE")

    def test_taker_share_1h_matches_scanner_weighted_quote_volume_formula(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(31)]
        for row, quote, buy in zip(
            klines[-5:-1], (100, 200, 300, 400), (40, 80, 180, 300)
        ):
            row[7] = str(quote)
            row[10] = str(buy)
        metric = symbol_point_metrics(klines, [], [point])[point]
        self.assertAlmostEqual(metric["takerBuyShare1hPct"], 600 / 1000 * 100)
        self.assertAlmostEqual(metric["takerBuyShare15mPct"], 300 / 400 * 100)

    def test_timeline_acceleration_and_candidate_excess(self):
        points = [100 * FIFTEEN_MINUTES_MS, 101 * FIFTEEN_MINUTES_MS,
                  102 * FIFTEEN_MINUTES_MS]
        rising = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(103)]
        falling = [candle(i * FIFTEEN_MINUTES_MS, 300 - i, 200_000) for i in range(103)]
        timeline = build_market_timeline({"BTCUSDT": (rising, []), "ETHUSDT": (falling, [])}, points)
        self.assertEqual(timeline[2]["breadthAcceleration30mPctPoints"], 0.0)
        candidates = enrich_candidates([{
            "signalTimeMs": points[2], "candidatePriceChange1hPct": 3.0,
            "mfe1Hit": True, "mfe4hPct": 2.0,
        }], timeline)
        self.assertAlmostEqual(
            candidates[0]["candidateExcessReturn1hPctPoints"],
            3.0 - timeline[2]["medianPriceChange1hPct"],
        )

    def test_panel_has_two_pre_candidate_universes_and_raw_inputs(self):
        point = 100 * FIFTEEN_MINUTES_MS
        liquid = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(101)]
        illiquid = [candle(i * FIFTEEN_MINUTES_MS, 200 - i, 10_000) for i in range(101)]
        liquid[-2][10] = "120000"
        panel = build_market_panel({"AUSDT": (liquid, []), "BUSDT": (illiquid, [])}, [point])
        by_symbol = {row["symbol"]: row for row in panel}
        self.assertTrue(by_symbol["AUSDT"]["activeUniverseEligible"])
        self.assertTrue(by_symbol["AUSDT"]["liquidUniverseEligible"])
        self.assertFalse(by_symbol["BUSDT"]["liquidUniverseEligible"])
        self.assertEqual(by_symbol["AUSDT"]["takerBuyQuote15m"], 120_000)
        self.assertEqual(by_symbol["AUSDT"]["takerSellQuote15m"], 80_000)
        context = build_market_context_summary(panel)[0]
        self.assertEqual(context["activeUniverse"]["symbolCount"], 2)
        self.assertEqual(context["liquidUniverse"]["symbolCount"], 1)

    def test_common_universe_breadth_delta_excludes_membership_change(self):
        points = [100 * FIFTEEN_MINUTES_MS, 102 * FIFTEEN_MINUTES_MS]
        rising = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(103)]
        falling = [candle(i * FIFTEEN_MINUTES_MS, 300 - i, 200_000) for i in range(103)]
        windows = {
            "AUSDT": (0, None),
            "BUSDT": (points[1], None),
        }
        panel = build_market_panel({"AUSDT": (rising, []), "BUSDT": (falling, [])}, points, windows)
        context = build_market_context_summary(panel)[1]
        self.assertEqual(context["breadthPositive1hDelta30m"], -50.0)
        self.assertEqual(context["breadthPositive1hDelta30mCommonUniverse"], 0.0)
        self.assertEqual(context["breadthCommonUniverseN"], 1)

    def test_cross_section_is_built_from_all_liquid_rows(self):
        point = 1_000
        panel = []
        for symbol, ret, rvol, oi in (("A", 3, 4, 5), ("B", 2, 3, 4), ("C", 1, 2, None)):
            panel.append({"effectiveTimeMs": point, "symbol": symbol,
                          "liquidUniverseEligible": True, "return1hPct": ret,
                          "rvol15m": rvol, "oiChange1hPct": oi})
        result = candidate_cross_section_features({"signalTimeMs": point, "symbol": "B"}, panel)
        self.assertEqual(result["crossSectionN"], 3)
        self.assertEqual(result["return1hRank"], 2)
        self.assertEqual(result["oiChange1hPctCrossSectionValidN"], 2)
        self.assertAlmostEqual(result["excessReturn1h"], 0.0)

    def test_momentum_uses_only_candles_closed_before_signal(self):
        signal = 10 * FIFTEEN_MINUTES_MS
        observations = [
            {"closeTime": signal - (4 - i) * FIFTEEN_MINUTES_MS - 1, "close": 100 + i}
            for i in range(5)
        ]
        observations.append({"closeTime": signal + FIFTEEN_MINUTES_MS - 1, "close": 999})
        result = momentum_features_from_observation_window(observations, signal)
        self.assertEqual(result["momentumDataQuality"], "COMPLETE")
        self.assertAlmostEqual(result["R0_15"], (104 / 103 - 1) * 100)
        self.assertAlmostEqual(
            result["acceleration30"],
            (104 / 102 - 1) * 100 - (102 / 100 - 1) * 100,
        )
        self.assertEqual(
            result["acceleration30"],
            result["nonOverlapping30mAccelerationPctPoints"],
        )

    def test_momentum_rejects_missing_internal_candle(self):
        signal = 10 * FIFTEEN_MINUTES_MS
        observations = [
            {"closeTime": signal - offset * FIFTEEN_MINUTES_MS - 1,
             "close": 100 + offset}
            for offset in (5, 4, 3, 1, 0)
        ]
        result = momentum_features_from_observation_window(observations, signal)
        self.assertEqual(result["momentumDataQuality"], "UNAVAILABLE")
        self.assertIsNone(result["acceleration30"])
        self.assertIsNone(result["nonOverlapping30mAccelerationPctPoints"])
        self.assertEqual(
            result["acceleration30"],
            result["nonOverlapping30mAccelerationPctPoints"],
        )

    def test_point_metrics_do_not_carry_stale_price_or_oi_to_cutoff(self):
        point = 30 * FIFTEEN_MINUTES_MS
        klines = [
            candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000)
            for i in range(29)
        ]
        oi = [
            {"timestamp": point - offset * FIFTEEN_MINUTES_MS,
             "sumOpenInterest": str(200 - offset)}
            for offset in range(1, 7)
        ]
        metric = symbol_point_metrics(klines, oi, [point])[point]
        self.assertEqual(metric["priceDataQuality"], "PARTIAL")
        self.assertEqual(metric["oiDataQuality"], "PARTIAL")
        self.assertIsNone(metric["close"])
        self.assertIsNone(metric["openInterest"])
        self.assertIsNone(metric["openInterestTimestampMs"])

    def test_fetch_paginates_and_cache_is_bound_to_requested_range(self):
        step = FIFTEEN_MINUTES_MS
        klines = [candle(i * step, 100 + i, 200_000) for i in range(701)]
        start = 101 * step
        end = 701 * step
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            first_reader = self.FakeReader(klines)
            _, rows, _, error = fetch_symbol_history(
                first_reader, cache, "TESTUSDT", start, end, fetch_oi=False
            )
            self.assertIsNone(error)
            self.assertEqual(len(rows), 701)
            self.assertEqual(len(first_reader.calls), 2)

            cached_reader = self.FakeReader([])
            _, cached_rows, _, cached_error = fetch_symbol_history(
                cached_reader, cache, "TESTUSDT", start, end, fetch_oi=False
            )
            self.assertIsNone(cached_error)
            self.assertEqual(len(cached_rows), 701)
            self.assertEqual(cached_reader.calls, [])

            changed_reader = self.FakeReader(klines + [candle(701 * step, 801, 200_000)])
            _, changed_rows, _, changed_error = fetch_symbol_history(
                changed_reader, cache, "TESTUSDT", start, end + step, fetch_oi=False
            )
            self.assertIsNone(changed_error)
            self.assertEqual(len(changed_rows), 702)
            self.assertGreater(len(changed_reader.calls), 0)
            with __import__("gzip").open(cache / "TESTUSDT.json.gz", "rt") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["metadata"]["requestedEndMs"], end + step)

    def test_registry_merge_retains_absent_delisted_contract(self):
        existing = [{"symbol": "OLDUSDT", "onboardDate": 10, "deliveryDate": 50,
                     "contractType": "PERPETUAL", "status": "SETTLING"}]
        current = {"symbols": [{"symbol": "NEWUSDT", "onboardDate": 60,
                                 "deliveryDate": 0, "contractType": "PERPETUAL",
                                 "quoteAsset": "USDT", "marginAsset": "USDT",
                                 "status": "TRADING"}]}
        registry = update_historical_universe_registry(current, existing)
        self.assertEqual({row["symbol"] for row in registry}, {"OLDUSDT", "NEWUSDT"})
        self.assertEqual(set(contract_windows_from_registry(registry, 20, 40)), {"OLDUSDT"})

    def test_registry_preserves_relisted_contracts_and_status_observations(self):
        existing = [{
            "symbol": "RELISTUSDT", "onboardDate": 10, "deliveryDate": 20,
            "contractType": "PERPETUAL", "status": "SETTLING",
        }]
        current = {"symbols": [{
            "symbol": "RELISTUSDT", "onboardDate": 30, "deliveryDate": 0,
            "contractType": "PERPETUAL", "quoteAsset": "USDT",
            "marginAsset": "USDT", "status": "TRADING",
        }]}
        registry = update_historical_universe_registry(
            current, existing, observed_at_ms=100
        )
        self.assertEqual(len(registry), 2)
        self.assertEqual(
            contract_windows_from_registry(registry, 0, 100)["RELISTUSDT"],
            [(10, 20), (30, None)],
        )
        self.assertEqual(registry[1]["statusIntervals"][0]["fromMs"], 100)

    def test_cross_section_overall_valid_count_is_field_intersection(self):
        point = 1_000
        panel = [
            {"effectiveTimeMs": point, "symbol": "A", "liquidUniverseEligible": True,
             "return1hPct": 1, "rvol15m": None, "oiChange1hPct": 1},
            {"effectiveTimeMs": point, "symbol": "B", "liquidUniverseEligible": True,
             "return1hPct": 1, "rvol15m": 1, "oiChange1hPct": None},
            {"effectiveTimeMs": point, "symbol": "C", "liquidUniverseEligible": True,
             "return1hPct": None, "rvol15m": 1, "oiChange1hPct": 1},
        ]
        result = candidate_cross_section_features(
            {"signalTimeMs": point, "symbol": "A"}, panel
        )
        self.assertEqual(result["crossSectionValidN"], 0)
        self.assertEqual(result["crossSectionCoveragePct"], 0.0)

    def test_candidate_temporal_context_adds_oi_and_spot_validation_fields(self):
        point = 10 * FIFTEEN_MINUTES_MS
        panel = [
            {
                "effectiveTimeMs": point - FIFTEEN_MINUTES_MS,
                "symbol": "AUSDT", "oiChange15mPct": 1.25,
                "openInterest": 101.25,
                "oiChange1hPct": 2.0, "rvol15m": 3.0,
                "takerBuyShare15mPct": 49.0, "takerBuyShare1hPct": 49.0,
                "spotFuturesRvolSpread": -0.5,
            },
            {
                "effectiveTimeMs": point - 2 * FIFTEEN_MINUTES_MS,
                "symbol": "AUSDT", "oiChange15mPct": 0.25,
                "openInterest": 100.0,
                "oiChange1hPct": 1.0, "rvol15m": 2.5,
                "takerBuyShare15mPct": 55.0, "takerBuyShare1hPct": 55.0,
                "return1hPct": 8.0,
            },
            {
                "effectiveTimeMs": point, "symbol": "AUSDT",
                "oiChange15mPct": -0.75, "spotDataAvailable": True,
                "openInterest": 100.490625,
                "oiChange1hPct": 3.0, "rvol15m": 4.0,
                "takerBuyShare15mPct": 40.0, "takerBuyShare1hPct": 50.0,
                "return1hPct": 6.0,
                "spotRvol15m": 2.0, "spotReturn15mPct": 1.0,
                "spotReturn30mPct": 2.0, "spotReturn1hPct": 3.0,
                "recentLowPrice45m": 90.0, "spotFuturesRvolSpread": 0.25,
            },
        ]
        result = candidate_panel_acceleration_features(
            {"signalTimeMs": point, "symbol": "AUSDT", "signalPrice": 100.0,
             "atr14_1h": 5.0}, panel
        )
        self.assertNotIn("momentumDelta30m", result)
        self.assertAlmostEqual(result["absOiReturn15m"], 0.75)
        self.assertEqual(result["oiDirection"], "CONTRACTION")
        self.assertTrue(result["spotDataAvailable"])
        self.assertEqual(result["spotFuturesRvolSpread"], 0.25)
        self.assertEqual(result["spotFuturesRvolSpreadDelta15"], 0.75)
        self.assertEqual(result["spotConfirmation"], "SPOT_CONFIRMING")
        self.assertEqual(result["momentum1h30mAgo"], 8.0)
        self.assertEqual(result["rolling1hMomentumDelta30mPctPoints"], -2.0)
        self.assertEqual(result["oiDelta15m"], 1.0)
        self.assertEqual(result["oiDelta30m"], 2.0)
        self.assertEqual(result["rvolDelta15m"], 1.0)
        self.assertEqual(result["rvolDelta30m"], 1.5)
        self.assertEqual(result["takerBuyShareDelta15m"], 1.0)
        self.assertEqual(result["takerBuyShareDelta30m"], -5.0)
        self.assertEqual(result["spotToFuturesRvolRatio"], 0.5)
        self.assertEqual(result["spotPriceChange1hPct"], 3.0)
        self.assertEqual(result["recoveryFromRecentLowAtr"], 2.0)
        self.assertEqual(result["stopDistancePct"], 3.0)
        self.assertAlmostEqual(result["stopDistanceAtr"], 0.6)
        self.assertEqual(result["stopReferenceType"], "FIXED_SIGNAL_PRICE_PCT_SL3")

        enriched = enrich_candidates(
            [{"signalTimeMs": point, "symbol": "AUSDT", "signalPrice": 100.0}],
            [{
                "effectiveTimeMs": point, "medianRvol15m": 2.5,
                "marketRvolUniverseCount": 10, "marketRvolValidCount": 8,
            }],
            panel,
        )[0]
        context = enriched["preEntryContext"]
        self.assertEqual(context["oiNow"], 100.490625)
        self.assertAlmostEqual(context["oiReturn15m"], -0.75)
        self.assertEqual(context["spotRvol15mNow"], 2.0)
        self.assertEqual(context["futuresRvol15mNow"], 4.0)
        self.assertEqual(context["spotContextState"], "SPOT_CONFIRMING")
        self.assertEqual(context["marketMedianRvol15m"], 2.5)
        self.assertEqual(context["marketUniverseCount"], 10)
        self.assertEqual(context["marketRvolValidCount"], 8)
        self.assertEqual(context["marketRvolCoveragePct"], 80.0)

        panel[2]["oiChange15mPct"] = 0.5
        panel[2]["openInterest"] = 102.0
        panel[2]["spotFuturesRvolSpread"] = -0.5
        result = candidate_panel_acceleration_features(
            {"signalTimeMs": point, "symbol": "AUSDT"}, panel
        )
        self.assertEqual(result["oiDirection"], "EXPANSION")
        self.assertEqual(result["spotFuturesRvolSpreadDelta15"], 0.0)
        self.assertEqual(result["spotConfirmation"], "SPOT_NOT_CONFIRMING")

    def test_pre_entry_oi_return_requires_exact_lag_level(self):
        point = 10 * FIFTEEN_MINUTES_MS
        panel = [{
            "effectiveTimeMs": point,
            "symbol": "AUSDT",
            "openInterest": 100.0,
            "oiChange15mPct": 2.0,
        }]
        enriched = enrich_candidates(
            [{"signalTimeMs": point, "symbol": "AUSDT"}],
            [{"effectiveTimeMs": point}],
            panel,
        )[0]
        context = enriched["preEntryContext"]
        self.assertEqual(context["oiNow"], 100.0)
        self.assertIsNone(context["oi15mAgo"])
        self.assertIsNone(context["oiReturn15m"])
        self.assertIsNone(context["absOiReturn15m"])
        self.assertIsNone(context["oiDirection"])
        self.assertIsNone(context["oiAcceleration15"])

    def test_pre_entry_context_binds_to_lifecycle_snapshot(self):
        lifecycle = {"signals": [{
            "signalId": "S1",
            "signalTimeMs": 10 * FIFTEEN_MINUTES_MS,
            "initialSnapshot": {"relativeVolume15m": 2.0},
        }]}
        candidates = self.enrich_genesis_candidates([
            self.complete_genesis_candidate("S1")
        ])
        candidates[0]["preEntryContext"].update({
            "absOiReturn15m": 1.2,
            "spotContextState": "SPOT_UNKNOWN",
        })
        enriched, count = enrich_lifecycle_pre_entry_context(lifecycle, candidates)
        snapshot = enriched["signals"][0]["initialSnapshot"]
        self.assertEqual(count, 1)
        self.assertEqual(snapshot["absOiReturn15m"], 1.2)
        self.assertEqual(snapshot["preEntryContext"]["spotContextState"], "SPOT_UNKNOWN")
        shadow = snapshot["genesisShadow"]
        self.assertEqual(shadow["genesisClassifierVersion"], "GENESIS_V1")
        self.assertEqual(shadow["genesisDataQuality"], "COMPLETE")
        self.assertIsNotNone(shadow["genesisState"])
        self.assertEqual(shadow["acceleration30"], 1.5)
        self.assertEqual(
            shadow["acceleration30"],
            shadow["nonOverlapping30mAccelerationPctPoints"],
        )
        self.assertLessEqual(
            shadow["featureCutoffTimeMs"],
            lifecycle["signals"][0]["signalTimeMs"],
        )
        self.assertEqual(shadow["decisionTimeMs"], candidates[0]["signalTimeMs"])
        fresh_shadow = snapshot["freshStructuralRecoveryShadow"]
        self.assertEqual(fresh_shadow["freshRecoveryVersion"], "FRESH_SR_V1")
        self.assertEqual(fresh_shadow["freshRecoveryDataQuality"], "COMPLETE")
        self.assertTrue(fresh_shadow["freshGeometry"])
        self.assertIn("searchFresh_priorLow", fresh_shadow)
        self.assertNotIn("searchFresh_priorlow", fresh_shadow)
        self.assertNotIn("preEntryContext", lifecycle["signals"][0]["initialSnapshot"])
        self.assertNotIn("genesisShadow", lifecycle["signals"][0]["initialSnapshot"])
        self.assertNotIn(
            "freshStructuralRecoveryShadow",
            lifecycle["signals"][0]["initialSnapshot"],
        )

    def test_missing_spot_is_unknown_and_does_not_drop_candidate(self):
        point = 10 * FIFTEEN_MINUTES_MS
        panel = [
            {
                "effectiveTimeMs": point - FIFTEEN_MINUTES_MS,
                "symbol": "AUSDT", "openInterest": 100.0,
            },
            {
                "effectiveTimeMs": point, "symbol": "AUSDT",
                "openInterest": 100.0, "oiChange15mPct": 0.0,
                "spotDataAvailable": False, "spotFuturesRvolSpread": None,
            },
        ]
        candidates = enrich_candidates(
            [{"signalTimeMs": point, "symbol": "AUSDT"}], [], panel
        )
        self.assertEqual(len(candidates), 1)
        self.assertFalse(candidates[0]["spotDataAvailable"])
        self.assertEqual(candidates[0]["spotConfirmation"], "SPOT_UNKNOWN")
        self.assertEqual(candidates[0]["absOiReturn15m"], 0.0)
        self.assertEqual(candidates[0]["oiDirection"], "FLAT")

    def test_hypothesis_groups_use_strict_acceleration_sign(self):
        records = []
        for acceleration, hit in [(2, True), (1, True), (-1, False), (-2, True), (0, False)]:
            records.append({
                "breadthAcceleration30mPctPoints": acceleration,
                "breadthRegime": "EXPANDING" if acceleration > 0 else "CONTRACTING" if acceleration < 0 else "FLAT",
                "candidateExcessReturn1hPctPoints": 2 + acceleration,
                "mfe1Hit": hit, "mfe4hPct": 2.0 if hit else 0.5,
            })
        summary = build_hypothesis_summary(records)
        self.assertEqual(summary["byBreadthRegime"]["EXPANDING"]["mfe1HitRatePct"], 100.0)
        self.assertEqual(summary["byBreadthRegime"]["CONTRACTING"]["mfe1HitRatePct"], 50.0)
        self.assertEqual(
            summary["expandingVsContractingTwoProportionTest"]["hitRateDifferencePctPoints"],
            50.0,
        )


if __name__ == "__main__":
    unittest.main()


class CanonicalMarketContextPhase2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(
            (Path(__file__).parent / "fixtures" / "canonical_market_context_v1.json")
            .read_text(encoding="utf-8")
        )

    def build_context(self, scanner=None):
        scanner = scanner if scanner is not None else {
            int(key): value
            for key, value in self.fixture["scannerSummaries"].items()
        }
        return build_market_context_summary(
            copy.deepcopy(self.fixture["rows"]),
            dataset_id=self.fixture["datasetId"],
            scanner_point_summaries=scanner,
        )

    def test_a1_exact_scanner_funnel_and_crowding(self):
        row = self.build_context()[-1]
        self.assertEqual(row["activeSymbols"], 3)
        self.assertEqual(row["volumeCandidateSymbols"], 2)
        self.assertEqual(row["phase1PassedSymbols"], 1)
        self.assertAlmostEqual(row["candidateCrowdingRatePct"], 100 / 3)
        self.assertEqual(row["qualityByFamily"]["scannerCounts"], "COMPLETE")

    def test_a1_missing_scanner_count_is_null_unavailable_without_zero_imputation(self):
        scanner = {
            int(key): dict(value)
            for key, value in self.fixture["scannerSummaries"].items()
        }
        scanner[3600000].pop("phase1PassedSymbols")
        row = self.build_context(scanner)[-1]
        self.assertIsNone(row["phase1PassedSymbols"])
        self.assertIsNone(row["candidateCrowdingRatePct"])
        self.assertEqual(row["qualityByFamily"]["scannerCounts"], "UNAVAILABLE")

    def test_a1_invalid_scanner_funnel_rejects(self):
        scanner = {
            int(key): dict(value)
            for key, value in self.fixture["scannerSummaries"].items()
        }
        scanner[3600000].update({
            "activeSymbols": 3,
            "volumeCandidateSymbols": 1,
            "phase1PassedSymbols": 2,
        })
        with self.assertRaisesRegex(RuntimeError, "Scanner funnel invariant"):
            self.build_context(scanner)

    def test_a1_negative_scanner_count_rejects_instead_of_becoming_missing(self):
        scanner = {
            int(key): dict(value)
            for key, value in self.fixture["scannerSummaries"].items()
        }
        scanner[3600000]["phase1PassedSymbols"] = -1
        with self.assertRaisesRegex(RuntimeError, "Scanner funnel invariant"):
            self.build_context(scanner)

    def test_a1_zero_active_universe_has_null_crowding_not_zero(self):
        panel = [
            row for row in copy.deepcopy(self.fixture["rows"])
            if row["effectiveTimeMs"] != 3600000
        ]
        scanner = {
            int(key): dict(value)
            for key, value in self.fixture["scannerSummaries"].items()
            if int(key) != 3600000
        }
        # Build an isolated empty-universe point through the scanner-count primitive.
        counts = market_breadth._scanner_counts({
            "activeSymbols": 0, "volumeCandidateSymbols": 0, "phase1PassedSymbols": 0
        })
        self.assertIsNone(counts["candidateCrowdingRatePct"])
        self.assertIn("SCANNER_ACTIVE_UNIVERSE_EMPTY", counts["qualityReasons"])

    def test_a2_latest_known_lookup_never_selects_future(self):
        context = self.build_context()
        decision = 3600000 + 7 * 60_000
        latest = latest_market_context_at_or_before(decision, context)
        self.assertEqual(latest["analysisTimeMs"], 3600000)
        self.assertEqual(latest["marketContextSourceAnalysisTimeMs"], 3600000)
        self.assertEqual(latest["marketContextAgeMinutes"], 7.0)
        before_first = latest_market_context_at_or_before(1799999, context)
        self.assertIsNone(before_first)

    def test_a2_latest_known_lookup_requires_dataset_on_mixed_pool(self):
        context = self.build_context()
        other = copy.deepcopy(context[-1])
        other["datasetId"] = "OTHER_DATASET"
        other["marketContextRowId"] = market_context_row_id(
            "OTHER_DATASET", other["analysisTimeMs"]
        )
        pooled = context + [other]
        with self.assertRaisesRegex(RuntimeError, "requires explicit dataset_id"):
            latest_market_context_at_or_before(3600000, pooled)
        selected = latest_market_context_at_or_before(
            3600000, pooled, dataset_id=self.fixture["datasetId"]
        )
        self.assertEqual(selected["datasetId"], self.fixture["datasetId"])

    def test_m2_latest_lookup_rejects_malformed_canonical_pool_before_selection(self):
        context = self.build_context()
        malformed_cases = []

        missing_dataset = copy.deepcopy(context)
        missing_dataset[0]["datasetId"] = None
        malformed_cases.append(missing_dataset)

        missing_time = copy.deepcopy(context)
        missing_time[0].pop("analysisTimeMs")
        malformed_cases.append(missing_time)

        invalid_id = copy.deepcopy(context)
        invalid_id[0]["marketContextRowId"] = "not-the-deterministic-id"
        malformed_cases.append(invalid_id)

        malformed_other_dataset = copy.deepcopy(context)
        bad = copy.deepcopy(context[-1])
        bad["datasetId"] = "OTHER_DATASET"
        bad["marketContextRowId"] = "invalid"
        malformed_other_dataset.append(bad)
        malformed_cases.append(malformed_other_dataset)

        for rows in malformed_cases:
            with self.subTest(case=rows[0].get("datasetId")):
                with self.assertRaises(RuntimeError):
                    latest_market_context_at_or_before(
                        3600000,
                        rows,
                        dataset_id=self.fixture["datasetId"],
                    )

    def test_m2_explicit_dataset_selection_returns_only_validated_causal_row(self):
        context = self.build_context()
        other = copy.deepcopy(context[-1])
        other["datasetId"] = "OTHER_DATASET"
        other["marketContextRowId"] = market_context_row_id(
            "OTHER_DATASET", other["analysisTimeMs"]
        )
        pooled = context + [other]
        selected = latest_market_context_at_or_before(
            3600000 + 5 * 60_000,
            pooled,
            dataset_id=self.fixture["datasetId"],
        )
        self.assertEqual(selected["datasetId"], self.fixture["datasetId"])
        self.assertEqual(selected["analysisTimeMs"], 3600000)
        self.assertEqual(selected["marketContextAgeMinutes"], 5.0)

    def test_a3_row_identity_is_deterministic_and_unique(self):
        context = self.build_context()
        row = context[-1]
        self.assertEqual(
            row["marketContextRowId"],
            market_context_row_id(self.fixture["datasetId"], row["analysisTimeMs"]),
        )
        validate_canonical_market_context_rows(context)
        duplicate = context + [copy.deepcopy(context[-1])]
        with self.assertRaisesRegex(RuntimeError, "Duplicate canonical market-context identity"):
            validate_canonical_market_context_rows(duplicate)

    def test_phase2_numeric_fixture_locks_benchmark_breadth_dispersion_and_acceleration(self):
        row = self.build_context()[-1]
        self.assertEqual(row["featureCutoffTimeMs"], 3600000)
        self.assertEqual(row["btc"]["return15mPct"], 1.0)
        self.assertEqual(row["btc"]["return1hPct"], 2.0)
        self.assertEqual(row["btc"]["rvol15m"], 3.0)
        self.assertEqual(row["eth"]["return15mPct"], 0.8)
        self.assertEqual(row["eth"]["return1hPct"], 1.2)
        self.assertEqual(row["eth"]["rvol15m"], 4.0)
        self.assertAlmostEqual(row["breadthPositive1hDelta15m"], 100 / 3)
        self.assertAlmostEqual(row["breadthPositive1hDelta30m"], 200 / 3)
        self.assertAlmostEqual(row["breadthAbove1PctDelta15m"], 100 / 3)
        self.assertAlmostEqual(row["breadthAbove1PctDelta30m"], 200 / 3)
        self.assertEqual(row["liquidUniverse"]["medianRvol15m"], 3.5)
        self.assertEqual(row["marketMedianRvol15mDelta30m"], 1.5)
        self.assertEqual(row["activeUniverse"]["rvol15mValidN"], 3)
        self.assertEqual(row["activeUniverse"]["oiChange1hValidN"], 2)
        self.assertAlmostEqual(row["activeUniverse"]["rvol15mIQR"], 1.0)
        self.assertAlmostEqual(row["activeUniverse"]["oiChange1hIQR"], 0.2)

    def test_m3_active_oi_partial_propagates_to_root_and_quality_report(self):
        context = self.build_context()
        row = context[-1]
        self.assertEqual(row["activeUniverse"]["symbolCount"], 3)
        self.assertEqual(row["activeUniverse"]["oiChange1hValidN"], 2)
        self.assertEqual(row["qualityByFamily"]["activeUniverseOi"], "PARTIAL")
        self.assertEqual(row["dataQuality"], "PARTIAL")
        report = market_breadth.build_data_quality_report(
            copy.deepcopy(self.fixture["rows"]),
            context,
            [],
            {
                "failedSymbols": {},
                "auxiliaryFailures": {},
                "marketContextRequestCount": 0,
                "cacheHitCount": 0,
                "cacheMissCount": 0,
            },
        )
        self.assertEqual(report["status"], "PARTIAL")
        self.assertGreaterEqual(report["contextPartialRowCount"], 1)

    def test_n1_missing_or_partial_benchmark_has_explicit_reason(self):
        rows = copy.deepcopy(self.fixture["rows"])
        for source in rows:
            if source["effectiveTimeMs"] == 3600000 and source["symbol"] == "BTCUSDT":
                source["rvol15m"] = None
        partial = build_market_context_summary(
            rows,
            dataset_id=self.fixture["datasetId"],
            scanner_point_summaries={
                int(key): value for key, value in self.fixture["scannerSummaries"].items()
            },
        )[-1]
        self.assertEqual(partial["btc"]["quality"], "PARTIAL")
        self.assertIn("BTC_CONTEXT_PARTIAL", partial["btc"]["qualityReasons"])
        self.assertIn("BTC_CONTEXT_PARTIAL", partial["qualityReasons"])

        rows = [
            source for source in copy.deepcopy(self.fixture["rows"])
            if not (
                source["effectiveTimeMs"] == 3600000
                and source["symbol"] == "ETHUSDT"
            )
        ]
        unavailable = build_market_context_summary(
            rows,
            dataset_id=self.fixture["datasetId"],
            scanner_point_summaries={
                int(key): value for key, value in self.fixture["scannerSummaries"].items()
            },
        )[-1]
        self.assertEqual(unavailable["eth"]["quality"], "UNAVAILABLE")
        self.assertIn("ETH_CONTEXT_UNAVAILABLE", unavailable["eth"]["qualityReasons"])
        self.assertIn("ETH_CONTEXT_UNAVAILABLE", unavailable["qualityReasons"])

    def test_n2_price15m_coverage_is_explicit_and_denominator_safe(self):
        rows = copy.deepcopy(self.fixture["rows"])
        for source in rows:
            if source["effectiveTimeMs"] == 3600000 and source["symbol"] == "BTCUSDT":
                source["return15mPct"] = None
        row = build_market_context_summary(
            rows,
            dataset_id=self.fixture["datasetId"],
            scanner_point_summaries={
                int(key): value for key, value in self.fixture["scannerSummaries"].items()
            },
        )[-1]
        self.assertEqual(row["activeUniverse"]["price15mValidN"], 2)
        self.assertAlmostEqual(row["activeUniverse"]["price15mCoveragePct"], 200 / 3)
        self.assertEqual(row["liquidUniverse"]["price15mValidN"], 1)
        self.assertEqual(row["liquidUniverse"]["price15mCoveragePct"], 50.0)
        empty = market_breadth._summary_for_universe([], liquid=False)
        self.assertIsNone(empty["price15mCoveragePct"])

    def test_causality_rejects_future_benchmark_or_oi_source(self):
        rows = copy.deepcopy(self.fixture["rows"])
        rows[-3]["latestClosed15mCloseTimeMs"] = 3600000
        with self.assertRaisesRegex(RuntimeError, "non-closed/future candle"):
            build_market_context_summary(
                rows,
                dataset_id=self.fixture["datasetId"],
                scanner_point_summaries={
                    int(key): value for key, value in self.fixture["scannerSummaries"].items()
                },
            )
        rows = copy.deepcopy(self.fixture["rows"])
        rows[-3]["openInterestTimestampMs"] = 3600001
        with self.assertRaisesRegex(RuntimeError, "future OI"):
            build_market_context_summary(
                rows,
                dataset_id=self.fixture["datasetId"],
                scanner_point_summaries={
                    int(key): value for key, value in self.fixture["scannerSummaries"].items()
                },
            )

    def test_scanner_timeline_loader_is_authoritative_and_duplicate_safe(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            timeline = run_dir / "timeline.jsonl"
            rows = [
                {
                    "effectiveTimeUtc": "1970-01-01T00:30:00+00:00",
                    "summary": {"activeSymbols": 3, "volumeCandidateSymbols": 2, "phase1PassedSymbols": 1},
                },
                {
                    "effectiveTimeUtc": "1970-01-01T00:45:00+00:00",
                    "summary": {"activeSymbols": 4, "volumeCandidateSymbols": 2, "phase1PassedSymbols": 1},
                },
            ]
            timeline.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            loaded, provenance = load_scanner_point_summaries(run_dir)
            self.assertEqual(loaded[1800000]["activeSymbols"], 3)
            self.assertEqual(provenance["scannerTimelinePointCount"], 2)
            self.assertTrue(provenance["scannerTimelineLogicalSha256"])
            timeline.write_text(
                timeline.read_text(encoding="utf-8") + json.dumps(rows[-1]) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "duplicate analysis timestamp"):
                load_scanner_point_summaries(run_dir)

    def test_m1_canonical_run_rejects_missing_scanner_timeline_before_fetch(self):
        point = 200 * FIFTEEN_MINUTES_MS
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": market_breadth._iso_ms(point),
                "effectiveToUtc": market_breadth._iso_ms(point),
                "stepMinutes": 15,
                "pointCount": 1,
                "datasetId": "M1_MISSING_TIMELINE",
                "datasetRole": "CONTROL",
            }), encoding="utf-8")
            with patch("market_breadth.BinanceReader") as reader:
                with self.assertRaisesRegex(RuntimeError, "requires scanner timeline"):
                    run_analysis(run_dir, workers=1, enable_pre_entry_binding=False)
                reader.assert_not_called()

    def test_m1_canonical_run_rejects_run_metadata_point_count_mismatch(self):
        point = 200 * FIFTEEN_MINUTES_MS
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": market_breadth._iso_ms(point),
                "effectiveToUtc": market_breadth._iso_ms(point),
                "stepMinutes": 15,
                "pointCount": 2,
                "datasetId": "M1_POINT_COUNT",
                "datasetRole": "CONTROL",
            }), encoding="utf-8")
            (run_dir / "timeline.jsonl").write_text(json.dumps({
                "effectiveTimeUtc": market_breadth._iso_ms(point),
                "summary": {
                    "activeSymbols": 1,
                    "volumeCandidateSymbols": 1,
                    "phase1PassedSymbols": 1,
                },
            }) + "\n", encoding="utf-8")
            with patch("market_breadth.BinanceReader") as reader:
                with self.assertRaisesRegex(RuntimeError, "source pointCount mismatch"):
                    run_analysis(run_dir, workers=1, enable_pre_entry_binding=False)
                reader.assert_not_called()

    def test_m1_canonical_run_rejects_equal_count_mismatched_timestamp_set(self):
        point = 200 * FIFTEEN_MINUTES_MS
        wrong_point = point + FIFTEEN_MINUTES_MS
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": market_breadth._iso_ms(point),
                "effectiveToUtc": market_breadth._iso_ms(point),
                "stepMinutes": 15,
                "pointCount": 1,
                "datasetId": "M1_TIMESET",
                "datasetRole": "CONTROL",
            }), encoding="utf-8")
            (run_dir / "timeline.jsonl").write_text(json.dumps({
                "effectiveTimeUtc": market_breadth._iso_ms(wrong_point),
                "summary": {
                    "activeSymbols": 1,
                    "volumeCandidateSymbols": 1,
                    "phase1PassedSymbols": 1,
                },
            }) + "\n", encoding="utf-8")
            with patch("market_breadth.BinanceReader") as reader:
                with self.assertRaisesRegex(RuntimeError, "scanner/context point mismatch"):
                    run_analysis(run_dir, workers=1, enable_pre_entry_binding=False)
                reader.assert_not_called()

    def test_m1_canonical_run_rejects_missing_scanner_funnel_count(self):
        point = 200 * FIFTEEN_MINUTES_MS
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": market_breadth._iso_ms(point),
                "effectiveToUtc": market_breadth._iso_ms(point),
                "stepMinutes": 15,
                "pointCount": 1,
                "datasetId": "M1_SCANNER_COUNTS",
                "datasetRole": "CONTROL",
            }), encoding="utf-8")
            (run_dir / "timeline.jsonl").write_text(json.dumps({
                "effectiveTimeUtc": market_breadth._iso_ms(point),
                "summary": {
                    "activeSymbols": 1,
                    "volumeCandidateSymbols": 1,
                },
            }) + "\n", encoding="utf-8")
            with patch("market_breadth.BinanceReader") as reader:
                with self.assertRaisesRegex(RuntimeError, "scanner counts unavailable"):
                    run_analysis(run_dir, workers=1, enable_pre_entry_binding=False)
                reader.assert_not_called()

    def test_m2_canonical_run_rejects_missing_dataset_id_before_fetch(self):
        point = 200 * FIFTEEN_MINUTES_MS
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": market_breadth._iso_ms(point),
                "effectiveToUtc": market_breadth._iso_ms(point),
                "stepMinutes": 15,
                "pointCount": 1,
                "datasetRole": "CONTROL",
            }), encoding="utf-8")
            (run_dir / "timeline.jsonl").write_text(json.dumps({
                "effectiveTimeUtc": market_breadth._iso_ms(point),
                "summary": {
                    "activeSymbols": 1,
                    "volumeCandidateSymbols": 1,
                    "phase1PassedSymbols": 1,
                },
            }) + "\n", encoding="utf-8")
            with patch("market_breadth.BinanceReader") as reader:
                with self.assertRaisesRegex(RuntimeError, "datasetId is required"):
                    run_analysis(run_dir, workers=1, enable_pre_entry_binding=False)
                reader.assert_not_called()

    def test_a4_existing_reader_exposes_request_and_cache_observability(self):
        class Response:
            status_code = 200
            text = "{}"
            def raise_for_status(self):
                return None
            def json(self):
                return {}

        class Session:
            def get(self, *args, **kwargs):
                return Response()

        reader = BinanceReader(retries=1)
        with patch.object(reader, "_session", return_value=Session()):
            reader.get("/fapi/v1/exchangeInfo")
            reader.get("/fapi/v1/klines")
            reader.get("/futures/data/openInterestHist")
        reader.record_cache_lookup("futures", hit=True)
        reader.record_cache_lookup("oi", hit=False)
        snapshot = reader.observability_snapshot()
        self.assertEqual(snapshot["marketContextRequestCount"], 3)
        self.assertEqual(snapshot["cacheHitCount"], 1)
        self.assertEqual(snapshot["cacheMissCount"], 1)
        self.assertEqual(snapshot["requestBreakdown"]["futuresKline"], 1)
        self.assertEqual(snapshot["requestBreakdown"]["openInterest"], 1)
        self.assertEqual(snapshot["requestBreakdown"]["exchangeInfo"], 1)


    def test_canonical_run_analysis_writes_one_context_row_per_scanner_point(self):
        point = 200 * FIFTEEN_MINUTES_MS
        klines_by_symbol = {
            "BTCUSDT": [candle(i * FIFTEEN_MINUTES_MS, 100 + i * 0.1, 250_000) for i in range(200)],
            "ETHUSDT": [candle(i * FIFTEEN_MINUTES_MS, 200 + i * 0.08, 250_000) for i in range(200)],
        }
        for rows in klines_by_symbol.values():
            for row in rows:
                row[10] = "130000"
        oi_by_symbol = {
            symbol: [
                {"timestamp": i * FIFTEEN_MINUTES_MS, "sumOpenInterest": str(1_000_000 + i * 1000)}
                for i in range(201)
            ]
            for symbol in klines_by_symbol
        }

        class DeterministicReader(BinanceReader):
            def get(self, path, params=None, *, base_url=market_breadth.FUTURES_BASE_URL):
                self._record_request(path, base_url)
                if path == "/fapi/v1/exchangeInfo":
                    return {"symbols": [
                        {
                            "symbol": symbol, "quoteAsset": "USDT", "marginAsset": "USDT",
                            "onboardDate": 0, "deliveryDate": 0,
                            "contractType": "PERPETUAL", "status": "TRADING",
                        }
                        for symbol in klines_by_symbol
                    ]}
                if path == "/api/v3/exchangeInfo":
                    return {"symbols": [
                        {"symbol": symbol, "status": "TRADING"}
                        for symbol in klines_by_symbol
                    ]}
                raise AssertionError(path)

        def fake_symbol_history(reader, cache_dir, symbol, start_ms, end_ms, *, fetch_oi=True):
            return symbol, copy.deepcopy(klines_by_symbol[symbol]), [], None

        def fake_aux_history(reader, cache_dir, symbol, start_ms, end_ms, *, kind, request_symbol=None):
            if kind == "oi":
                return symbol, copy.deepcopy(oi_by_symbol[symbol]), None
            if kind == "spot":
                return symbol, copy.deepcopy(klines_by_symbol[symbol]), None
            raise AssertionError(kind)

        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            (run_dir / "run_metadata.json").write_text(json.dumps({
                "effectiveFromUtc": market_breadth._iso_ms(point),
                "effectiveToUtc": market_breadth._iso_ms(point),
                "stepMinutes": 15,
                "pointCount": 1,
                "datasetId": "PHASE2_E2E",
                "datasetRole": "CONTROL",
            }), encoding="utf-8")
            (run_dir / "lifecycle_history.json").write_text(
                json.dumps({"signals": []}), encoding="utf-8"
            )
            (run_dir / "timeline.jsonl").write_text(json.dumps({
                "effectiveTimeUtc": market_breadth._iso_ms(point),
                "summary": {
                    "activeSymbols": 2,
                    "volumeCandidateSymbols": 2,
                    "phase1PassedSymbols": 1,
                },
            }) + "\n", encoding="utf-8")
            with patch("market_breadth.BinanceReader", DeterministicReader), patch(
                "market_breadth.fetch_symbol_history", side_effect=fake_symbol_history
            ), patch(
                "market_breadth.fetch_aux_history", side_effect=fake_aux_history
            ):
                result = run_analysis(
                    run_dir, workers=1, enable_pre_entry_binding=False
                )

            output = run_dir / "research_market_context"
            context_rows = [
                json.loads(line)
                for line in (output / "market_context_summary.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            quality = json.loads((output / "data_quality_report.json").read_text(encoding="utf-8"))
            binding_artifacts = [
                output / "candidate_context_features.jsonl",
                output / "candidate_context_features.csv",
                output / "hypothesis_summary.json",
                output / "lifecycle_history_pre_entry_context.json",
            ]

        self.assertEqual(len(context_rows), 1)
        row = context_rows[0]
        self.assertEqual(row["datasetId"], "PHASE2_E2E")
        self.assertEqual(row["analysisTimeMs"], point)
        self.assertEqual(row["marketContextRowId"], market_context_row_id("PHASE2_E2E", point))
        self.assertEqual(row["activeSymbols"], 2)
        self.assertEqual(row["volumeCandidateSymbols"], 2)
        self.assertEqual(row["phase1PassedSymbols"], 1)
        self.assertEqual(row["qualityByFamily"]["scannerCounts"], "COMPLETE")
        self.assertEqual(manifest["canonicalMarketContextSchemaVersion"], "1.0")
        self.assertEqual(manifest["sourceRunPointCount"], 1)
        self.assertEqual(manifest["derivedAnalysisPointCount"], 1)
        self.assertEqual(manifest["contextRowCount"], 1)
        self.assertEqual(manifest["scannerTimelinePointCount"], 1)
        self.assertFalse(manifest["preEntryBindingEnabled"])
        self.assertIsNone(manifest["preEntryContextVersion"])
        self.assertTrue(all(not path.exists() for path in binding_artifacts))
        self.assertEqual(manifest["marketContextRequestCount"], 2)
        self.assertEqual(manifest["cacheHitCount"], 0)
        self.assertEqual(manifest["cacheMissCount"], 0)
        self.assertEqual(quality["marketContextBuildObservability"]["marketContextRequestCount"], 2)
        self.assertEqual(result["manifest"], manifest)


    def test_a4_fetch_symbol_history_records_existing_cache_hit_and_miss(self):
        point = 120 * FIFTEEN_MINUTES_MS
        klines = [candle(i * FIFTEEN_MINUTES_MS, 100 + i, 200_000) for i in range(120)]

        class CacheReader(BinanceReader):
            def get(self, path, params=None, *, base_url=market_breadth.FUTURES_BASE_URL):
                self._record_request(path, base_url)
                if path != "/fapi/v1/klines":
                    raise AssertionError(path)
                params = params or {}
                return [
                    row for row in klines
                    if int(params["startTime"]) <= int(row[0]) <= int(params["endTime"])
                ]

        with tempfile.TemporaryDirectory() as temporary:
            reader = CacheReader(retries=1)
            cache_dir = Path(temporary)
            first = fetch_symbol_history(
                reader, cache_dir, "BTCUSDT", point, point + FIFTEEN_MINUTES_MS,
                fetch_oi=False,
            )
            second = fetch_symbol_history(
                reader, cache_dir, "BTCUSDT", point, point + FIFTEEN_MINUTES_MS,
                fetch_oi=False,
            )
            snapshot = reader.observability_snapshot()
        self.assertIsNone(first[3])
        self.assertIsNone(second[3])
        self.assertEqual(snapshot["cacheMissCount"], 1)
        self.assertEqual(snapshot["cacheHitCount"], 1)
        self.assertGreater(snapshot["marketContextRequestCount"], 0)


    def test_scanner_panel_mismatch_is_observable_without_overwriting_scanner_counts(self):
        scanner = {
            int(key): dict(value)
            for key, value in self.fixture["scannerSummaries"].items()
        }
        scanner[3600000]["activeSymbols"] = 4
        scanner[3600000]["volumeCandidateSymbols"] = 3
        row = self.build_context(scanner)[-1]
        self.assertEqual(row["activeSymbols"], 4)
        self.assertEqual(row["volumeCandidateSymbols"], 3)
        self.assertEqual(row["activeUniverse"]["symbolCount"], 3)
        self.assertEqual(row["liquidUniverse"]["symbolCount"], 2)
        self.assertIn("ACTIVE_UNIVERSE_COUNT_MISMATCH", row["qualityReasons"])
        self.assertIn(
            "LIQUID_UNIVERSE_SCANNER_VOLUME_COUNT_MISMATCH",
            row["qualityReasons"],
        )
        self.assertEqual(row["dataQuality"], "PARTIAL")

    def test_missing_market_inputs_remain_null_with_family_quality(self):
        rows = copy.deepcopy(self.fixture["rows"])
        for source in rows:
            if source["effectiveTimeMs"] == 3600000 and source["symbol"] == "BTCUSDT":
                source["rvol15m"] = None
                break
        context = build_market_context_summary(
            rows,
            dataset_id=self.fixture["datasetId"],
            scanner_point_summaries={
                int(key): value for key, value in self.fixture["scannerSummaries"].items()
            },
        )
        row = context[-1]
        self.assertIsNone(row["btc"]["rvol15m"])
        self.assertEqual(row["btc"]["quality"], "PARTIAL")
        self.assertEqual(row["qualityByFamily"]["liquidUniverseRvol"], "PARTIAL")
        self.assertNotEqual(row["btc"]["rvol15m"], 0)

    def test_canonical_context_build_is_deterministic_for_same_fixture(self):
        first = self.build_context()
        second = self.build_context()
        first_bytes = "".join(
            json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
            for row in first
        ).encode("utf-8")
        second_bytes = "".join(
            json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
            for row in second
        ).encode("utf-8")
        self.assertEqual(first_bytes, second_bytes)
