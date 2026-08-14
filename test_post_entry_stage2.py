import ast
import copy
import hashlib
import inspect
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import main
from feature_snapshot import validate_feature_snapshot_core
from stage0_baseline import load_stage0_fixture, verify_stage0_fixture
from test_main import DeferredExpensiveRequestsTest
from test_post_entry_stage0 import build_current_stage0_payload

BASE_DIR = Path(__file__).resolve().parent
FIXTURE_PATH = BASE_DIR / "fixtures/post_entry_stage2_scanner_parity_v1.json"
CURRENT_FIXTURE_PATH = BASE_DIR / "fixtures/post_entry_stage2_scanner_candidate_prod_v2.json"
LEGACY_STAGE0_HASH = "dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d"
EXPECTED_STAGE0_HASH = "302b8c2990eb688f1287f50547f4b92c3f1ef56d117fbadb95204e1e17445827"
EXPECTED_PRE_REFACTOR_MAIN_SHA = "495be4fdaf5b677f81d15edbd1fd8cc9a0fa1423472cec9f42fa9f594d0f6930"
EXPECTED_STAGE1_SHA = {
    "post_entry_research/__init__.py": "2ddb9c5989544d47be9b9229655dd0c66248fbb7d49be68e9849ba321c9c5ea2",
    "post_entry_research/version.py": "c03a22662c78499817afbeab703132a9c435f848f3d15cd2b74213fb01574ff8",
    "post_entry_research/config.py": "c04893047389bf68430b4072e97009eb84cf115d96bc16fa3f7f5c57ba7e83a1",
    "post_entry_research/models.py": "cd1d6a9e109473711eb0b526b03f923dedbce034d8e3443b000d48a97cef8399",
    "post_entry_research/analysis_contract.py": "124d09f884a29b4ab9b0ef3623ec2d65ed8f9d077a1dc033459c497d36592d43",
    "fixtures/post_entry_stage1_contract_v1.json": "08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a",
}
DYNAMIC_TIMING_FIELDS = (
    "tickerStageDurationSeconds", "phase1StageDurationSeconds",
    "fundingStageDurationSeconds", "analysisStageDurationSeconds",
)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def normalized_output(output):
    result = copy.deepcopy(output)
    if isinstance(result.get("uncertainSymbols"), set):
        result["uncertainSymbols"] = sorted(result["uncertainSymbols"])
    for key in DYNAMIC_TIMING_FIELDS:
        result.get("summary", {}).pop(key, None)
        result.get("stageDurations", {}).pop(key, None)
    for key in main.LEGACY_PARITY_ADDITIVE_OUTPUT_FIELD_ALLOWLIST:
        result.pop(key, None)
    # Compare every pre-existing field exactly while permitting only the
    # reviewed additive LONG-policy/research sidecars.  Popping exact keys at
    # exact scopes preserves all legacy values and list/event ordering.
    summary = result.get("summary")
    if isinstance(summary, dict):
        for key in main.LEGACY_PARITY_ADDITIVE_SUMMARY_FIELD_ALLOWLIST:
            summary.pop(key, None)
    for item in result.get("results", []):
        if not isinstance(item, dict):
            continue
        for key in main.LEGACY_PARITY_ADDITIVE_RESULT_FIELD_ALLOWLIST:
            item.pop(key, None)
    return result


def fixture_semantic_hash(fixture):
    payload = copy.deepcopy(fixture)
    payload.pop("semanticHash", None)
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ScannerParityHarness:
    def __init__(self):
        self.helper = DeferredExpensiveRequestsTest()
        self.helper.setUp()

    def close(self):
        self.helper.tearDown()

    def run_case(self, *, latest_close=102, latest_volume=30, atr=1,
                 hourly_available=True, funding_effect=0.0, oi_effect=None,
                 spot_effect=(2.0, "STRONG", 10), adapter_wrap=False):
        h = self.helper
        candles_15m = h.candles(latest_close, latest_volume)
        oi_effect = h.oi(candles_15m) if oi_effect is None else oi_effect
        adapter_patch = patch(
            "main._build_legacy_candidate_result",
            wraps=main._build_legacy_candidate_result,
        ) if adapter_wrap else None
        with patch("main.build_historical_ticker", return_value=(h.ticker, ["hourly"])) as ticker_call, \
             patch("main.get_futures_klines", return_value=candles_15m) as futures_call, \
             patch("main.calculate_hourly_metrics", return_value=(h.hourly(atr) if hourly_available else None)) as hourly_call, \
             patch("main.get_historical_funding_rate",
                   side_effect=funding_effect if isinstance(funding_effect, Exception) else None,
                   return_value=None if isinstance(funding_effect, Exception) else funding_effect) as funding_call, \
             patch("main.get_open_interest_history",
                   side_effect=oi_effect if isinstance(oi_effect, Exception) else None,
                   return_value=None if isinstance(oi_effect, Exception) else oi_effect) as oi_call, \
             patch("main.spot_confirmation", return_value=spot_effect) as spot_call:
            if adapter_patch:
                adapter_mock = adapter_patch.start()
            else:
                adapter_mock = None
            try:
                output = main.run_historical_snapshot(
                    h.context, futures_catalog=h.catalog,
                    spot_symbols_cache={"TESTUSDT"}, spot_catalog_available=True,
                    worker_config=main.HistoricalWorkerConfig(2, 2, 2),
                )
            finally:
                if adapter_patch:
                    adapter_patch.stop()
        request_contract = {
            "historicalTickerRequestCount": ticker_call.call_count,
            "futuresKlineLogicalCallCount": futures_call.call_count,
            "hourlyMetricCalculationCount": hourly_call.call_count,
            "fundingRequestCount": funding_call.call_count,
            "openInterestRequestCount": oi_call.call_count,
            "spotRequestCount": spot_call.call_count,
            "marketStructureHistoryCallCount": max(0, futures_call.call_count - 1),
        }
        return normalized_output(output), request_contract, adapter_mock

    def specs(self):
        h = self.helper
        candles = h.candles()
        end = int(candles[-1][6]) + 1
        misaligned = [
            {
                "timestamp": end - (4 - index) * 450_000,
                "sumOpenInterest": str(100 + index),
                "sumOpenInterestValue": str(1000 + index * 10),
            }
            for index in range(5)
        ]
        return {
            "matchedComplete": {},
            "priceChangeTooLow": {"latest_close": 100.5},
            "priceChangeTooHigh": {"latest_close": 111},
            "rvolTooLow": {"latest_volume": 10},
            "hourlyDataInsufficient": {"hourly_available": False},
            "atrPct1hTooLow": {"latest_close": 101.7, "atr": 0.9999},
            "normalizedMoveTooLow": {"atr": 3},
            "oiWindowMisaligned": {"oi_effect": misaligned},
            "partialExternalData": {
                "funding_effect": RuntimeError("funding"),
                "spot_effect": (None, "UNAVAILABLE", 0),
            },
        }


class Stage2ParityFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def test_fixture_hash_and_pre_refactor_identity_are_frozen(self):
        self.assertEqual(self.fixture["fixtureVersion"], "post-entry-stage2-scanner-parity-v1")
        self.assertEqual(self.fixture["semanticHash"], fixture_semantic_hash(self.fixture))
        self.assertEqual(
            self.fixture["baseline"]["preRefactorMainSha256"],
            EXPECTED_PRE_REFACTOR_MAIN_SHA,
        )
        self.assertEqual(self.fixture["baseline"]["stage0SemanticHash"], LEGACY_STAGE0_HASH)

    def test_all_eight_pre_refactor_cases_remain_frozen_history(self):
        self.assertEqual(len(self.fixture["cases"]), 8)
        for name, payload in self.fixture["cases"].items():
            with self.subTest(case=name):
                self.assertIn("output", payload)
                self.assertIn("requestContract", payload)

    def test_request_short_circuits_are_frozen(self):
        cases = self.fixture["cases"]
        for name in ("priceChangeTooLow", "priceChangeTooHigh", "rvolTooLow"):
            req = cases[name]["requestContract"]
            self.assertEqual(req["futuresKlineLogicalCallCount"], 1)
            self.assertEqual(req["fundingRequestCount"], 0)
            self.assertEqual(req["openInterestRequestCount"], 0)
            self.assertEqual(req["spotRequestCount"], 0)
            self.assertEqual(req["marketStructureHistoryCallCount"], 0)
        for name in ("hourlyDataInsufficient", "normalizedMoveTooLow"):
            req = cases[name]["requestContract"]
            self.assertEqual(req["fundingRequestCount"], 0)
            self.assertEqual(req["openInterestRequestCount"], 0)
            self.assertEqual(req["spotRequestCount"], 0)
            self.assertEqual(req["marketStructureHistoryCallCount"], 0)
        matched = cases["matchedComplete"]["requestContract"]
        self.assertEqual(matched["fundingRequestCount"], 1)
        self.assertEqual(matched["openInterestRequestCount"], 1)
        self.assertEqual(matched["spotRequestCount"], 1)
        self.assertEqual(matched["marketStructureHistoryCallCount"], 2)


class Stage2CandidateProdV2FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(CURRENT_FIXTURE_PATH.read_text(encoding="utf-8"))

    def test_current_fixture_hash_and_version(self):
        self.assertEqual(
            self.fixture["fixtureVersion"],
            "post-entry-stage2-scanner-candidate-prod-v2",
        )
        self.assertEqual(self.fixture["semanticHash"], fixture_semantic_hash(self.fixture))
        self.assertEqual(
            self.fixture["candidateEligibilityVersion"],
            main.CANDIDATE_ELIGIBILITY_VERSION,
        )

    def test_current_cases_match_exactly(self):
        harness = ScannerParityHarness()
        try:
            specs = harness.specs()
            self.assertEqual(set(specs), set(self.fixture["cases"]))
            for name, kwargs in specs.items():
                with self.subTest(case=name):
                    output, requests, _ = harness.run_case(**kwargs)
                    expected = self.fixture["cases"][name]
                    self.assertEqual(output, expected["output"])
                    self.assertEqual(requests, expected["requestContract"])
        finally:
            harness.close()

    def test_legacy_parity_allowlist_is_exact_and_scope_limited(self):
        self.assertEqual(
            main.LEGACY_PARITY_ADDITIVE_OUTPUT_FIELD_ALLOWLIST,
            frozenset({"views"}),
        )
        self.assertEqual(
            main.LEGACY_PARITY_ADDITIVE_SUMMARY_FIELD_ALLOWLIST,
            frozenset({"longEligibleSymbols", "longSuppressedSymbols"}),
        )
        self.assertEqual(
            main.LEGACY_PARITY_ADDITIVE_RESULT_FIELD_ALLOWLIST,
            frozenset({
                "analysisTimeMs",
                "candidateObservationId",
                "candidateObservationEvidenceEligible",
                "candidateObservationTimeMs",
                "candidateObservationTimeSource",
                "candidateObservationVersion",
                "candidateVisibility",
                "currentPriceObservedAtMs",
                "effectiveSignalStatus",
                "isolationInvariants",
                "last30mPct",
                "longEligibility",
                "longSuppressionContext",
                "marketEpisodeId",
                "marketEpisodeIdentitySource",
                "marketEpisodeSignalPrice",
                "marketEpisodeSignalTimeMs",
                "marketStructureRolePolicy",
                "momentum1h30mAgoPct",
                "momentum1hNowPct",
                "rolling1hMomentumDelta30mPctPoints",
                "nonOverlapping30mAccelerationPctPoints",
                "priceChange45mPct",
                "prior30mPct",
                "prod4Evaluation",
                "prod4FeatureContext",
                "rawSignalStatus",
                "recoveryFromRecentLowAtr",
                "reverseShortEligibility",
                "spotToFuturesRvolRatio",
            }),
        )
        payload = {
            "views": {"contractVersion": "additive"},
            "unreviewedOutputField": "must-remain",
            "summary": {
                "matchedSymbols": 1,
                "longEligibleSymbols": 1,
                "unreviewedSummaryField": "must-remain",
            },
            "results": [{
                "symbol": "TESTUSDT",
                "longEligibility": {"eligible": True},
                "unreviewedResultField": "must-remain",
            }],
        }
        projected = normalized_output(payload)
        self.assertNotIn("views", projected)
        self.assertEqual(
            projected["unreviewedOutputField"], "must-remain"
        )
        self.assertNotIn("longEligibleSymbols", projected["summary"])
        self.assertNotIn("longEligibility", projected["results"][0])
        self.assertEqual(
            projected["summary"]["unreviewedSummaryField"], "must-remain"
        )
        self.assertEqual(
            projected["results"][0]["unreviewedResultField"], "must-remain"
        )

    def test_atr_rejection_short_circuits_before_oi(self):
        case = self.fixture["cases"]["atrPct1hTooLow"]
        self.assertEqual(case["output"]["rejectionSummary"], {"atrPct1hTooLow": 1})
        self.assertEqual(case["requestContract"]["openInterestRequestCount"], 0)
        self.assertEqual(case["requestContract"]["fundingRequestCount"], 0)

    def test_historical_snapshot_exposes_additive_authoritative_views(self):
        harness = ScannerParityHarness()
        try:
            h = harness.helper
            candles_15m = h.candles()
            with patch("main.build_historical_ticker", return_value=(h.ticker, ["hourly"])), \
                 patch("main.get_futures_klines", return_value=candles_15m), \
                 patch("main.calculate_hourly_metrics", return_value=h.hourly(1)), \
                 patch("main.get_historical_funding_rate", return_value=0.0), \
                 patch("main.get_open_interest_history", return_value=h.oi(candles_15m)), \
                 patch("main.spot_confirmation", return_value=(2.0, "STRONG", 10)):
                raw = main.run_historical_snapshot(
                    h.context,
                    futures_catalog=h.catalog,
                    spot_symbols_cache={"TESTUSDT"},
                    spot_catalog_available=True,
                    worker_config=main.HistoricalWorkerConfig(2, 2, 2),
                )
        finally:
            harness.close()
        self.assertEqual(raw["views"]["rawCandidates"]["count"], len(raw["results"]))
        self.assertEqual(
            raw["views"]["reverseShortSourceResults"],
            raw["views"]["rawCandidates"],
        )

    def test_real_prod4_switch_changes_only_additive_long_consumer_view(self):
        harness = ScannerParityHarness()
        try:
            outputs = {}
            for enabled in (True, False):
                with self.subTest(enabled=enabled), \
                     patch.object(
                         main,
                         "PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED",
                         enabled,
                     ), \
                     patch(
                         __name__ + ".normalized_output",
                         side_effect=lambda value: copy.deepcopy(value),
                     ):
                    outputs[enabled], _, _ = harness.run_case(
                        spot_effect=(2.0, "WEAK", 10)
                    )
        finally:
            harness.close()

        on_result = outputs[True]["results"][0]
        off_result = outputs[False]["results"][0]
        self.assertNotIn("momentumDelta30m", on_result)
        self.assertNotIn("momentumDelta30m", on_result["prod4FeatureContext"])
        prod4_context = on_result["prod4FeatureContext"]
        for field in (
            "nonOverlapping30mAccelerationPctPoints",
            "momentum1hNowPct",
            "momentum1h30mAgoPct",
            "rolling1hMomentumDelta30mPctPoints",
        ):
            self.assertEqual(on_result[field], prod4_context[field])
        self.assertAlmostEqual(
            on_result["rolling1hMomentumDelta30mPctPoints"],
            on_result["momentum1hNowPct"]
            - on_result["momentum1h30mAgoPct"],
        )
        self.assertAlmostEqual(
            on_result["nonOverlapping30mAccelerationPctPoints"],
            on_result["last30mPct"] - on_result["prior30mPct"],
        )
        self.assertTrue(on_result["prod4Evaluation"]["fourFilterFlag"])
        for field in (
            "manifestVersion", "manifestHash", "fourFilterFlag",
            "filtersTriggered", "filtersWithUnavailableInput", "filters",
            "desiredDecision",
        ):
            self.assertEqual(
                on_result["prod4Evaluation"][field],
                off_result["prod4Evaluation"][field],
            )
        self.assertEqual(on_result["longEligibility"]["decision"], "REJECT")
        self.assertEqual(
            off_result["longEligibility"]["decision"], "PASS_THROUGH"
        )
        self.assertEqual(
            outputs[True]["views"]["rawCandidates"],
            outputs[False]["views"]["rawCandidates"],
        )
        self.assertEqual(
            outputs[True]["views"]["reverseShortSourceResults"],
            outputs[False]["views"]["reverseShortSourceResults"],
        )
        self.assertEqual(
            outputs[True]["views"]["longEntryResults"]["count"], 0
        )
        self.assertEqual(
            outputs[False]["views"]["longEntryResults"]["count"], 1
        )
        # The complete pre-existing scanner projection stays byte/semantic
        # equivalent. Only reviewed additive PROD-4/view fields differ.
        self.assertEqual(
            normalized_output(outputs[True]),
            normalized_output(outputs[False]),
        )
        self.assertEqual(
            on_result["reverseShortEligibility"],
            off_result["reverseShortEligibility"],
        )


class FeatureCoreIntegrationTest(unittest.TestCase):
    def test_scanner_uses_core_and_core_matches_result_fields(self):
        harness = ScannerParityHarness()
        try:
            output, _, adapter = harness.run_case(adapter_wrap=True)
            self.assertEqual(adapter.call_count, 1)
            core = copy.deepcopy(adapter.call_args.args[0])
            validate_feature_snapshot_core(core)
            result = output["results"][0]
            mapping = (
                "priceChange1hPct", "normalizedMove1h", "relativeVolume15m",
                "openInterestChange1hPct", "fundingRatePct", "emaDistanceAtr",
                "breakoutLevel", "spotConfirmation", "positioningScenario",
                "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
            )
            for field in mapping:
                with self.subTest(field=field):
                    self.assertEqual(core[field], result[field])
        finally:
            harness.close()

    def test_legacy_adapter_uses_mutated_core_value_instead_of_hidden_recalculation(self):
        harness = ScannerParityHarness()
        try:
            _, _, adapter = harness.run_case(adapter_wrap=True)
            core = copy.deepcopy(adapter.call_args.args[0])
            kwargs = copy.deepcopy(adapter.call_args.kwargs)
        finally:
            harness.close()
        unique = 123.456789
        core["priceChange24hPct"] = unique
        result = main._build_legacy_candidate_result(core, **kwargs)
        self.assertEqual(result["priceChange24hPct"], unique)

    def test_phase1_external_context_keys_remain_available(self):
        h = DeferredExpensiveRequestsTest(); h.setUp()
        try:
            candles = h.candles()
            with patch("main.get_futures_klines", return_value=candles), \
                 patch("main.calculate_hourly_metrics", return_value=h.hourly(1)):
                phase = main.analyze_symbol_phase_1(
                    h.ticker, h.context.effective_time_ms, True, ["hourly"]
                )
            self.assertEqual(phase["status"], "CONTINUE")
            expected = {
                "closed15m", "latest", "latestClose", "close4CandlesAgo",
                "totalVolume1h", "takerBuyVolume1h", "latestVolume", "priceChange",
                "breakoutLevel", "breakoutHolding", "barsSince", "freshness",
                "breakoutScore", "futuresRvol", "breakoutCandleRvol",
                "breakoutCandleOpenTime", "breakoutSnapshot",
                "breakoutObservationWindow", "hourly", "normalizedMove",
            }
            self.assertTrue(expected.issubset(phase["context"]))
        finally:
            h.tearDown()

    def test_candle_shape_parse_still_occurs_after_spot_request(self):
        h = DeferredExpensiveRequestsTest(); h.setUp()
        try:
            candles = h.candles()
            candles[-1][1] = "BAD_OPEN"
            oi_data = h.oi(candles)
            with patch("main.build_historical_ticker", return_value=(h.ticker, ["hourly"])), \
                 patch("main.get_futures_klines", return_value=candles), \
                 patch("main.calculate_hourly_metrics", return_value=h.hourly(1)), \
                 patch("main.get_historical_funding_rate", return_value=0.0) as funding, \
                 patch("main.get_open_interest_history", return_value=oi_data) as oi_call, \
                 patch("main.spot_confirmation", return_value=(2.0, "STRONG", 10)) as spot:
                output = main.run_historical_snapshot(
                    h.context, futures_catalog=h.catalog,
                    spot_symbols_cache={"TESTUSDT"}, spot_catalog_available=True,
                    worker_config=main.HistoricalWorkerConfig(2, 2, 2),
                )
            self.assertEqual(output["results"], [])
            self.assertEqual(output["failedSymbols"], 1)
            funding.assert_called_once(); oi_call.assert_called_once(); spot.assert_called_once()
        finally:
            h.tearDown()

    def test_feature_core_is_internal_only_not_new_production_artifact_field(self):
        harness = ScannerParityHarness()
        try:
            output, _, _ = harness.run_case()
            result = output["results"][0]
            for forbidden in ("featureCore", "featureCorePartial", "missingFeatures", "featureCoreVersion"):
                self.assertNotIn(forbidden, result)
        finally:
            harness.close()


class RegressionAndScopeTest(unittest.TestCase):
    def test_stage0_semantic_hash_is_unchanged(self):
        verification = verify_stage0_fixture(build_current_stage0_payload(), load_stage0_fixture())
        self.assertTrue(verification["verified"])
        self.assertEqual(verification["semanticHash"], EXPECTED_STAGE0_HASH)

    def test_stage1_domain_and_contract_files_are_byte_identical(self):
        for relative, expected in EXPECTED_STAGE1_SHA.items():
            with self.subTest(file=relative):
                self.assertEqual(sha(BASE_DIR / relative), expected)

    def test_main_signature_is_unchanged(self):
        signature = inspect.signature(main.analyze_symbol)
        self.assertEqual(list(signature.parameters), [
            "ticker", "funding", "cutoff_time_ms", "scanned_at", "spot_symbols",
            "funding_data_available", "spot_universe_available", "historical",
            "hourly_klines", "phase_1",
        ])
        self.assertEqual(signature.parameters["funding_data_available"].default, True)
        self.assertEqual(signature.parameters["spot_universe_available"].default, True)
        self.assertEqual(signature.parameters["historical"].default, False)
        self.assertIsNone(signature.parameters["hourly_klines"].default)
        self.assertIsNone(signature.parameters["phase_1"].default)

    def test_dependency_direction_is_main_to_feature_snapshot_only(self):
        main_tree = ast.parse((BASE_DIR / "main.py").read_text(encoding="utf-8"))
        main_imports = {
            node.module.split(".")[0]
            for node in ast.walk(main_tree)
            if isinstance(node, ast.ImportFrom) and node.module
        }
        self.assertIn("feature_snapshot", main_imports)
        feature_text = (BASE_DIR / "feature_snapshot.py").read_text(encoding="utf-8")
        self.assertNotIn("import main", feature_text)
        self.assertNotIn("from main", feature_text)

    def test_stage2_core_remains_independent_after_later_stages(self):
        # Later stages may consume the shared core, but feature_snapshot.py
        # itself must remain dependency-clean. Stage-5 files are now expected
        # to exist; the invariant is import/dependency direction, not global
        # file absence.
        feature_tree = ast.parse((BASE_DIR / "feature_snapshot.py").read_text(encoding="utf-8"))
        imported_modules = set()
        for node in ast.walk(feature_tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
        forbidden_prefixes = (
            "post_entry_research",
            "post_entry_phase_adapter",
            "post_entry_stage5",
            "post_entry_stage6",
        )
        for module in imported_modules:
            for prefix in forbidden_prefixes:
                with self.subTest(module=module, prefix=prefix):
                    self.assertFalse(module == prefix or module.startswith(prefix + "."))
        # Later-stage implementations may now exist globally; Stage-2 remains
        # protected by the one-way import graph above. Stage-7 policy is still
        # intentionally absent.
        self.assertFalse((BASE_DIR / "post_entry_research/policy_simulator.py").exists())



if __name__ == "__main__":
    unittest.main()
