import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import feature_snapshot
import main
from post_entry_research.acquisition import (
    PostEntryCollectionRetryableError, PostEntryMarketDataProvider,
)
from post_entry_research.artifacts import (
    ArtifactIdentityConflict, PostEntryArtifactCorruptionError,
    PostEntryFeatureArtifactStore, PostEntryMarketStructureArtifactStore,
    WRITE_ALREADY_WRITTEN, WRITE_WRITTEN,
)
from post_entry_research.collector import (
    FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME,
    OBSERVATION_POINT_IN_TIME_FETCH, OBSERVATION_TIMELINE_REUSE,
    PostEntryCollectionIntegrityError, build_timeline_result_index,
    run_post_entry_collection_pass, validate_post_entry_feature_record,
)
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.eligibility import (
    evaluate_snapshot_scanner_eligibility, evaluate_snapshot_threshold_membership,
)
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.scheduler import get_due_snapshot_obligations
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository, TRACKER_COMPLETED
from post_entry_research.temporal_prefetch import (
    ATTESTATION_SCHEMA_VERSION, POST_ENTRY_CACHE_POLICY_HASH, POST_ENTRY_CACHE_VERSION,
    PostEntryTemporalPrefetch,
)

ENTRY = 1_800_000_000_000
IV15 = 900_000
IV1H = 3_600_000


def kline(open_time, interval_ms, price, quote_volume=1000.0, taker=550.0):
    price = float(price)
    return [
        int(open_time), str(price), str(price + 0.1), str(price - 0.1),
        str(price + 0.02), "10", int(open_time + interval_ms - 1),
        str(quote_volume), "0", "0", str(taker),
    ]


def series(count, interval_ms, cutoff, start=100.0, step=0.01):
    start_time = cutoff - count * interval_ms
    return [
        kline(start_time + i * interval_ms, interval_ms, start + i * step)
        for i in range(count)
    ]


def oi_series(cutoff=ENTRY, minutes=60):
    step = minutes * 60_000 // 4
    return [
        {
            "timestamp": cutoff - (4 - i) * step,
            "sumOpenInterest": str(100 + i),
            "sumOpenInterestValue": str(1000 + 10 * i),
        }
        for i in range(5)
    ]


def observation(symbol, analysis_time, *, partial=False, market_structure=None):
    missing = ["fundingRatePct"] if partial else []
    core = feature_snapshot.build_feature_snapshot_core(
        identity={
            "symbol": symbol,
            "analysisTimeMs": analysis_time,
            "analysisPrice": 100.0,
            "currentPrice": 100.0,
            "signalCandleOpenTime": analysis_time - IV15,
            "signalCandleCloseTime": analysis_time - 1,
        },
        price={
            "quoteVolume24h": 50_000_000.0,
            "priceChange24hPct": 4.0,
            "priceChange1hPct": 0.4,
        },
        hourly={
            "normalizedMove1h": 0.7,
            "atr14_1h": 1.0,
            "atrPct1h": 1.0,
            "smaAtr14_1h": 1.0,
            "smaAtrPct1h": 1.0,
            "ema20_1h": 99.0,
            "ema50_1h": 98.0,
            "emaDistanceAtr": 1.0,
            "trend1h": "BULLISH",
        },
        volume_order_flow={
            "relativeVolume15m": 0.8,
            "rvolBasis": "LATEST_CANDLE",
            "rvolCandleOpenTime": analysis_time - IV15,
            "breakoutCandleRvol15m": 0.8,
            "breakoutCandleOpenTime": analysis_time - IV15,
            "takerBuyShare15mPct": 55.0,
            "takerBuyShare1hPct": 54.0,
            "cvdProxy1hQuote": 100.0,
            "cvdDeltaRatio1hPct": 8.0,
            "cvdDirection": "POSITIVE",
            "takerDeltaDirection": "POSITIVE",
        },
        oi={
            "openInterestChange1hPct": 2.0,
            "openInterestOldest": 100.0,
            "openInterestLatest": 102.0,
            "openInterestValueOldest": 1000.0,
            "openInterestValueLatest": 1020.0,
            "openInterestLatestTimestamp": analysis_time,
            "openInterestCutoffTime": analysis_time,
            "openInterestWindowMinutes": 60.0,
            "oiDataAvailable": True,
            "oiChangeAvailable": True,
            "oiSampleCount": 5,
        },
        funding={
            "fundingRatePct": None if partial else 0.001,
            "fundingDataAvailable": not partial,
        },
        spot={
            "spotSymbol": symbol,
            "spotRvol15m": None,
            "spotConfirmation": "NO_SPOT_PAIR",
            "spotDataQuality": "NOT_APPLICABLE",
            "spotDataAvailable": True,
            "timeAlignmentAvailable": True,
        },
        breakout={
            "breakout": False,
            "breakoutLevel": 101.0,
            "breakoutHolding": False,
            "barsSinceBreakout": None,
            "breakoutFreshness": "NO_BREAKOUT",
            "breakoutObservationWindow": [],
            "breakoutAttempts": [],
            "initialVisibleBreakoutAttempt": None,
            "latestBreakoutAttempt": None,
            "initialBreakoutLevel": None,
            "latestBreakoutLevel": None,
            "initialSetupHolding": False,
            "latestBreakoutAttemptHolding": False,
            "breakoutAttemptCount": 0,
            "retestCount": 0,
            "breakoutExtensionAtr": None,
        },
        candle_shape={
            "latestOpen": 99.8,
            "latestHigh": 100.2,
            "latestLow": 99.7,
            "latestClose": 100.0,
            "candleRange": 0.5,
            "upperWickRatio": 0.4,
            "lowerWickRatio": 0.2,
            "closeLocation": 0.6,
        },
        positioning={
            "positioningScenario": "MIXED_POSITIONING",
            "positioningScore": 0,
            "fundingModifier": 0,
            "riskModifier": 0,
            "excessVolatilityRisk": False,
            "buyerAbsorptionRisk": False,
            "leverageOnlyMove": False,
        },
        quality={
            "dataQuality": "PARTIAL" if partial else "COMPLETE",
            "missingFeatures": missing,
        },
    )
    return {
        "featureCore": core,
        "derived": {
            "legacyScore": 33,
            "scoreBreakdown": {"rawScore": 33},
            "setupType": "MOMENTUM_BELOW_RESISTANCE",
            "scores": {"opportunity": 50, "setupQuality": 40, "risk": 30, "confidence": 80},
            "scoreDetails": {},
            "scoreVersion": main.SHADOW_SCORE_VERSION,
            "decisionScoreVersion": main.LEGACY_SCORE_VERSION,
            "opportunityType": "UNCLASSIFIED",
            "opportunityTags": [],
            "opportunityReasonCodes": [],
            "classificationQuality": "COMPLETE",
            "opportunityClassificationVersion": main.OPPORTUNITY_CLASSIFICATION_VERSION,
            "marketPhaseCandidate": "IGNITION",
            "marketPhase": None,
            "marketPhaseReasonCodes": [],
            "phaseConfirmationCount": None,
            "marketPhaseVersion": main.MARKET_PHASE_VERSION,
        },
        "latestClosed15mBar": {
            "openTimeMs": analysis_time - IV15,
            "closeTimeMs": analysis_time - 1,
            "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0,
            "volume": 10.0, "quoteVolume": 1000.0,
        },
        "marketStructureShadow": market_structure or {
            "marketStructure": None,
            "marketStructureStatus": "UNAVAILABLE",
            "marketStructureQualityReasons": ["TEST_UNAVAILABLE"],
            "marketStructureError": None,
        },
        "marketStructureConfigHash": main.MARKET_STRUCTURE_CONFIG.config_hash(),
        "dataQuality": "PARTIAL" if partial else "COMPLETE",
        "missingFeatures": missing,
        "qualityReasons": ["TEST_PARTIAL"] if partial else [],
        "qualityByFamily": {"price": "COMPLETE"},
    }


def repository_with_tracker(lifecycle="L1", symbol="TESTUSDT", entry=ENTRY):
    repo = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
    repo.register_plan(build_lifecycle_plan(
        lifecycle, symbol, "LONG", entry, 100.0, DEFAULT_POST_ENTRY_CONFIG
    ))
    return repo


def thresholds():
    return {
        "candidateEligibilityVersion": main.CANDIDATE_ELIGIBILITY_VERSION,
        "minPriceChange1hPct": main.MIN_PRICE_CHANGE_1H_PCT,
        "maxPriceChange1hPct": main.MAX_PRICE_CHANGE_1H_PCT,
        "minAtrPct1h": main.MIN_ATR_PCT_1H,
        "minRelativeVolume15m": main.MIN_RELATIVE_VOLUME_15M,
        "minNormalizedMoveAtr": main.MIN_NORMALIZED_MOVE_ATR,
        "oiMinSamples": main.OI_SAMPLE_COUNT,
        "oiWindowMinMinutes": main.OI_WINDOW_MINIMUM_MINUTES,
        "oiWindowMaxMinutes": main.OI_WINDOW_MAXIMUM_MINUTES,
        "marketStructureConfigHash": main.MARKET_STRUCTURE_CONFIG.config_hash(),
    }


class FutureSafetyAndEligibilityTest(unittest.TestCase):
    def test_future_families_rejected_but_futures_prefix_allowed(self):
        for key in (
            "futureLongMfe4h", "futureLongMae1h", "futureShortMfe4h",
            "futureReturnPct", "remainingLongMfePct", "tpSlOutcome",
            "takeProfitHit", "stopLossHit", "mfePct", "maePct",
        ):
            paths = feature_snapshot.find_forbidden_future_paths({"nested": {key: 1}})
            self.assertEqual(paths, (f"$.nested.{key}",), key)
        self.assertEqual(feature_snapshot.find_forbidden_future_paths({
            "futuresRvol": 2.0, "futuresVolume": 10, "futuresDataAvailable": True,
        }), ())

    def test_threshold_membership_and_filter_neutral_eligibility(self):
        self.assertEqual(evaluate_snapshot_threshold_membership(1.4), {
            "price1h1_0": True, "price1h1_5": False, "price1h2_0": False,
        })
        result = evaluate_snapshot_scanner_eligibility(
            {
                "priceChange1hPct": 0.4, "relativeVolume15m": 0.8,
                "atrPct1h": 1.0, "normalizedMove1h": 0.7, "oiSampleCount": 5,
                "openInterestWindowMinutes": 60.0, "oiChangeAvailable": True,
            },
            eligibility_version=main.CANDIDATE_ELIGIBILITY_VERSION,
            min_price_change_1h_pct=1.0, max_price_change_1h_pct=10.0,
            min_atr_pct_1h=1.0,
            min_relative_volume_15m=1.5, min_normalized_move_atr=1.0,
            oi_min_samples=5, oi_window_min_minutes=55, oi_window_max_minutes=65,
        )
        self.assertFalse(result["passesCommonFilters"])
        self.assertIn("PRICE_CHANGE_BELOW_MIN", result["rejectionReasons"])
        self.assertIn("RVOL_BELOW_MIN", result["rejectionReasons"])

    def test_production_price_atr_and_normalized_boundaries_are_independent(self):
        def eligibility(*, price, atr, normalized=1.4):
            return evaluate_snapshot_scanner_eligibility(
                {
                    "priceChange1hPct": price,
                    "atrPct1h": atr,
                    "relativeVolume15m": 2.0,
                    "normalizedMove1h": normalized,
                    "oiSampleCount": 5,
                    "openInterestWindowMinutes": 60.0,
                    "oiChangeAvailable": True,
                },
                eligibility_version=main.CANDIDATE_ELIGIBILITY_VERSION,
                min_price_change_1h_pct=main.MIN_PRICE_CHANGE_1H_PCT,
                max_price_change_1h_pct=main.MAX_PRICE_CHANGE_1H_PCT,
                min_atr_pct_1h=main.MIN_ATR_PCT_1H,
                min_relative_volume_15m=main.MIN_RELATIVE_VOLUME_15M,
                min_normalized_move_atr=main.MIN_NORMALIZED_MOVE_ATR,
                oi_min_samples=main.OI_SAMPLE_COUNT,
                oi_window_min_minutes=main.OI_WINDOW_MINIMUM_MINUTES,
                oi_window_max_minutes=main.OI_WINDOW_MAXIMUM_MINUTES,
            )

        price_fail = eligibility(price=1.4999, atr=1.2)
        self.assertFalse(price_fail["passesPriceGate"])
        self.assertIn("PRICE_CHANGE_BELOW_MIN", price_fail["rejectionReasons"])
        self.assertTrue(eligibility(price=1.5, atr=1.2)["passesCommonFilters"])

        atr_fail = eligibility(price=1.7, atr=0.9999)
        self.assertFalse(atr_fail["passesAtrPctGate"])
        self.assertIn("ATR_PCT_1H_BELOW_MIN", atr_fail["rejectionReasons"])
        self.assertTrue(eligibility(price=1.7, atr=1.0)["passesCommonFilters"])

        normalized_fail = eligibility(price=2.0, atr=1.5, normalized=0.9)
        self.assertFalse(normalized_fail["passesNormalizedMoveGate"])
        self.assertIn("NORMALIZED_MOVE_BELOW_MIN", normalized_fail["rejectionReasons"])


class ArtifactStoreTest(unittest.TestCase):
    def test_idempotent_write_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PostEntryFeatureArtifactStore(Path(tmp) / "x.jsonl")
            payload = {"pathSnapshotId": "A", "x": 1}
            self.assertEqual(store.append_if_absent(payload), WRITE_WRITTEN)
            self.assertEqual(store.append_if_absent(copy.deepcopy(payload)), WRITE_ALREADY_WRITTEN)
            self.assertEqual(len(store), 1)
            with self.assertRaises(ArtifactIdentityConflict):
                store.append_if_absent({"pathSnapshotId": "A", "x": 2})

    def test_corrupt_jsonl_is_hard_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.jsonl"
            path.write_text('{"pathSnapshotId":"A"}\n{broken\n', encoding="utf-8")
            with self.assertRaises(PostEntryArtifactCorruptionError):
                PostEntryFeatureArtifactStore(path)


class PointInTimeAcquisitionTest(unittest.TestCase):
    def setUp(self):
        self.c15 = series(200, IV15, ENTRY, 100.0, 0.01)
        self.c1 = series(200, IV1H, ENTRY, 90.0, 0.02)

    def _patches(self, oi=None):
        return (
            patch("main.get_futures_klines", side_effect=lambda symbol, interval, limit, cutoff, historical=False:
                  self.c15 if interval == "15m" else self.c1),
            patch("main.get_open_interest_history", return_value=oi or oi_series()),
            patch("main.get_historical_funding_rate", return_value=0.0),
            patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)),
        )

    def test_below_price_and_rvol_gates_still_produces_observation(self):
        managers = self._patches()
        with managers[0], managers[1], managers[2], managers[3]:
            result = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set()
            )
        self.assertLess(result["featureCore"]["priceChange1hPct"], 1.0)
        self.assertLess(result["featureCore"]["relativeVolume15m"], 1.5)
        self.assertEqual(result["latestClosed15mBar"]["closeTimeMs"], ENTRY - 1)
        self.assertEqual(result["marketStructureShadow"]["marketStructureStatus"], "AVAILABLE")

    def test_misaligned_oi_is_partial_and_never_fake_numeric(self):
        oi = [
            {"timestamp": ENTRY - 20 * 60_000, "sumOpenInterest": "100", "sumOpenInterestValue": "1000"},
            {"timestamp": ENTRY, "sumOpenInterest": "110", "sumOpenInterestValue": "1100"},
        ]
        managers = self._patches(oi)
        with managers[0], managers[1], managers[2], managers[3]:
            result = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set()
            )
        self.assertEqual(result["dataQuality"], "PARTIAL")
        self.assertIsNone(result["featureCore"]["openInterestChange1hPct"])
        self.assertFalse(result["featureCore"]["oiChangeAvailable"])
        self.assertIn("OI_WINDOW_MISALIGNED", result["qualityReasons"])

    def test_one_oi_sample_is_null_not_zero(self):
        oi = [{
            "timestamp": ENTRY, "sumOpenInterest": "100", "sumOpenInterestValue": "1000",
        }]
        managers = self._patches(oi)
        with managers[0], managers[1], managers[2], managers[3]:
            result = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set()
            )
        self.assertIsNone(result["featureCore"]["openInterestChange1hPct"])
        self.assertEqual(result["featureCore"]["oiSampleCount"], 1)

    def test_future_candles_are_filtered_by_existing_acquisition_contract(self):
        future = kline(ENTRY, IV15, 999)
        c15 = self.c15 + [future]
        managers = (
            patch("main.get_futures_klines", side_effect=lambda symbol, interval, limit, cutoff, historical=False:
                  [c for c in (c15 if interval == "15m" else self.c1) if int(c[6]) < cutoff]),
            patch("main.get_open_interest_history", return_value=oi_series()),
            patch("main.get_historical_funding_rate", return_value=0.0),
            patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)),
        )
        with managers[0], managers[1], managers[2], managers[3]:
            result = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set()
            )
        self.assertLess(result["latestClosed15mBar"]["closeTimeMs"], ENTRY)
        self.assertNotEqual(result["latestClosed15mBar"]["close"], 999.02)

    def test_market_structure_reuses_same_history_pair(self):
        calls = []
        def get(symbol, interval, limit, cutoff, historical=False):
            calls.append((interval, limit))
            return self.c15 if interval == "15m" else self.c1
        with patch("main.get_futures_klines", side_effect=get), \
             patch("main.get_open_interest_history", return_value=oi_series()), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            main.build_post_entry_point_in_time_observation("TESTUSDT", ENTRY, spot_symbols=set())
        self.assertEqual(calls, [("15m", 200), ("1h", 200)])

    def test_covered_batch_history_skips_duplicate_klines_with_exact_parity(self):
        history = {
            "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY},
            "15m": copy.deepcopy(self.c15),
            "1h": copy.deepcopy(self.c1),
        }
        fallback_history = copy.deepcopy(history)
        fallback_history["historyCoverageByTimeframeMs"] = {
            "15m": 0, "1h": 0,
        }
        dependencies = (
            patch("main.get_open_interest_history", return_value=oi_series()),
            patch("main.get_historical_funding_rate", return_value=0.0),
            patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)),
        )
        with patch(
            "main.get_futures_klines",
            side_effect=lambda symbol, interval, limit, cutoff, historical=False:
            self.c15 if interval == "15m" else self.c1,
        ), dependencies[0], dependencies[1], dependencies[2]:
            fetched = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set(),
                market_structure_history=fallback_history,
            )
        with patch(
            "main.get_futures_klines",
            side_effect=AssertionError("covered history varken kline çağrılmamalı"),
        ), patch(
            "main.get_open_interest_history", return_value=oi_series()
        ), patch(
            "main.get_historical_funding_rate", return_value=0.0
        ), patch(
            "main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)
        ):
            reused = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set(),
                market_structure_history=history,
            )
        self.assertEqual(reused, fetched)

    def test_incomplete_batch_history_falls_back_to_point_requests(self):
        calls = []

        def get(symbol, interval, limit, cutoff, historical=False):
            calls.append((interval, limit))
            return self.c15 if interval == "15m" else self.c1

        incomplete = {
            "historyCoverageByTimeframeMs": {"15m": 0, "1h": 0},
            "15m": [], "1h": [],
        }
        with patch("main.get_futures_klines", side_effect=get), \
             patch("main.get_open_interest_history", return_value=oi_series()), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set(),
                market_structure_history=incomplete,
            )
        self.assertEqual(calls, [("15m", 200), ("1h", 200)])

    def test_gapped_batch_history_cannot_skip_point_fallback(self):
        calls = []

        def get(symbol, interval, limit, cutoff, historical=False):
            calls.append((interval, limit))
            return self.c15 if interval == "15m" else self.c1

        gapped = {
            "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY},
            "15m": copy.deepcopy(self.c15),
            "1h": copy.deepcopy(self.c1),
        }
        del gapped["15m"][-5]
        self.assertFalse(main.market_structure_history_covers(gapped, ENTRY))
        with patch("main.get_futures_klines", side_effect=get), \
             patch("main.get_open_interest_history", return_value=oi_series()), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set(),
                market_structure_history=gapped,
            )
        self.assertEqual(calls, [("15m", 200), ("1h", 200)])

    def test_safe_temporal_prefetch_has_exact_full_observation_parity(self):
        history = {
            "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY},
            "15m": copy.deepcopy(self.c15), "1h": copy.deepcopy(self.c1),
        }
        common = (
            patch("main.get_futures_klines", side_effect=AssertionError("kline fallback")),
            patch("main.get_open_interest_history", return_value=oi_series()),
        )
        with common[0], common[1], \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            baseline = main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set(),
                market_structure_history=history,
            )

        with tempfile.TemporaryDirectory() as tmp:
            attestation = Path(tmp) / "attestation.json"
            family = {
                "keyStatuses": {f"TESTUSDT@{ENTRY}": "MATCH"},
                "fallbackCount": 0, "mismatchSamples": [],
                "matchCount": 1, "mismatchCount": 0,
                "unverifiedCount": 0, "comparisonCount": 1,
                "status": "PASSED",
            }
            attestation.write_text(json.dumps({
                "schemaVersion": ATTESTATION_SCHEMA_VERSION,
                "cacheVersion": POST_ENTRY_CACHE_VERSION,
                "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
                "mode": "shadow", "overallStatus": "PASSED",
                "expectedComparisonCount": 1,
                "parityStateLost": False,
                "workload": {
                    "comparisonKeys": [f"TESTUSDT@{ENTRY}"],
                    "spotResolutionBySymbol": {
                        "TESTUSDT": {"spotSymbol": "TESTUSDT", "available": False},
                    },
                },
                "families": {
                    "funding": dict(family), "spot": dict(family),
                },
            }), encoding="utf-8")
            cache = PostEntryTemporalPrefetch(
                run_dir=Path(tmp) / "run", mode="safe",
                bounds_by_symbol={"TESTUSDT": (ENTRY, ENTRY)},
                funding_fetcher=lambda symbol, start, end: {
                    "complete": True,
                    "records": [{
                        "symbol": symbol, "fundingTime": ENTRY - 1,
                        "fundingRate": "0",
                    }],
                },
                spot_fetcher=lambda *args: (_ for _ in ()).throw(
                    AssertionError("spot pair yokken fetch edilmemeli")
                ),
                spot_symbols=set(), spot_aliases={},
                attestation_path=attestation,
                expected_comparison_count=1,
                expected_comparison_keys={f"TESTUSDT@{ENTRY}"},
            )
            with patch(
                "main.get_futures_klines", side_effect=AssertionError("kline fallback")
            ), patch(
                "main.get_open_interest_history", return_value=oi_series()
            ), patch(
                "main.get_historical_funding_rate",
                side_effect=AssertionError("funding fallback"),
            ), patch(
                "main.spot_confirmation", side_effect=AssertionError("spot fallback")
            ):
                optimized = main.build_post_entry_point_in_time_observation(
                    "TESTUSDT", ENTRY, spot_symbols=set(),
                    market_structure_history=history,
                    temporal_prefetch=cache,
                )
        self.assertEqual(optimized, baseline)


class CollectorTransactionTest(unittest.TestCase):
    def _run(
        self, tmp, repo, provider, timeline=None, as_of=ENTRY,
        enrich_timeline_reuse=False,
    ):
        state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
        state.save(repo)
        return run_post_entry_collection_pass(
            repository=repo, state_store=state, timeline=timeline or [], provider=provider,
            run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=as_of,
            thresholds=thresholds(), request_counts={},
            enrich_timeline_reuse=enrich_timeline_reuse,
        )

    def test_partial_snapshot_is_written_then_acked(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            provider = PostEntryMarketDataProvider(
                lambda s, t: observation(s, t, partial=True)
            )
            self._run(tmp, repo, provider)
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, (ENTRY,))
            row = json.loads((Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()[0])
            self.assertEqual(row["dataQuality"], "PARTIAL")

    def test_retryable_failure_does_not_ack_or_create_feature(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            def fail(s, t):
                raise PostEntryCollectionRetryableError("temporary")
            provider = PostEntryMarketDataProvider(fail)
            with self.assertRaises(PostEntryCollectionRetryableError):
                self._run(tmp, repo, provider)
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())
            self.assertFalse((Path(tmp) / FEATURE_PATH_FILENAME).exists())

    def test_feature_exists_before_ack_resume_dedupes_then_acks(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
            state.save(repo)
            # Produce a valid row using a one-shot collection, then restore tracker state
            # to pending to simulate crash after durable feature write and before ACK save.
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            pending = repository_with_tracker()
            state.save(pending)
            loaded = state.load()
            calls = []
            provider2 = PostEntryMarketDataProvider(lambda s, t: calls.append((s, t)) or observation(s, t))
            run_post_entry_collection_pass(
                repository=loaded, state_store=state, timeline=[], provider=provider2,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            self.assertEqual(calls, [])
            self.assertEqual(loaded.get("L1").completed_snapshot_times_ms, (ENTRY,))
            self.assertEqual(len((Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()), 1)

    def test_resume_rejects_existing_row_from_different_entry_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = repository_with_tracker()
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            self._run(tmp, original, provider)

            changed = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
            changed.register_plan(build_lifecycle_plan(
                "L1", "TESTUSDT", "LONG", ENTRY, 101.0,
                DEFAULT_POST_ENTRY_CONFIG,
            ))
            state = PostEntryTrackerStateStore(
                Path(tmp) / "post_entry_tracker_state.json"
            )
            state.save(changed)
            with self.assertRaises(ArtifactIdentityConflict):
                run_post_entry_collection_pass(
                    repository=changed, state_store=state, timeline=[],
                    provider=PostEntryMarketDataProvider(
                        lambda s, t: (_ for _ in ()).throw(
                            AssertionError("identity conflict provider'a ulaşmamalı")
                        )
                    ),
                    run_dir=tmp, scan_end_ms=ENTRY,
                    collection_as_of_ms=ENTRY, thresholds=thresholds(),
                    request_counts={},
                )

    def test_completed_tracker_without_feature_is_hard_integrity_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            repo.acknowledge_snapshot("L1", ENTRY)
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
            state.save(repo)
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            with self.assertRaises(PostEntryCollectionIntegrityError):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[], provider=provider,
                    run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                    thresholds=thresholds(), request_counts={},
                )

    def test_same_symbol_time_two_lifecycles_acquired_once_two_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker("A", "BTCUSDT", ENTRY)
            repo.register_plan(build_lifecycle_plan(
                "B", "BTCUSDT", "LONG", ENTRY, 101.0, DEFAULT_POST_ENTRY_CONFIG
            ))
            calls = []
            provider = PostEntryMarketDataProvider(
                lambda s, t: calls.append((s, t)) or observation(s, t)
            )
            summary = self._run(tmp, repo, provider)
            self.assertEqual(calls, [("BTCUSDT", ENTRY)])
            rows = [json.loads(x) for x in (Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]["pathSnapshotId"], rows[1]["pathSnapshotId"])
            self.assertEqual(summary["observationCacheHitCount"], 1)

    def test_partial_resume_refetch_is_not_counted_as_cache_hit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker("A", "BTCUSDT", ENTRY)
            repo.register_plan(build_lifecycle_plan(
                "B", "BTCUSDT", "LONG", ENTRY, 101.0,
                DEFAULT_POST_ENTRY_CONFIG,
            ))
            obligation = get_due_snapshot_obligations(repo, ENTRY)[0]
            from post_entry_research.collector import _build_feature_row
            row, _ = _build_feature_row(
                obligation, observation("BTCUSDT", ENTRY),
                observation_source=OBSERVATION_POINT_IN_TIME_FETCH,
                thresholds=thresholds(),
            )
            PostEntryFeatureArtifactStore(
                Path(tmp) / FEATURE_PATH_FILENAME,
                validator=validate_post_entry_feature_record,
            ).append_if_absent(row)
            repo.acknowledge_snapshot(
                obligation.lifecycle_id, obligation.analysis_time_ms,
                path_snapshot_id=obligation.path_snapshot_id,
            )
            calls = []
            summary = self._run(
                tmp, repo, PostEntryMarketDataProvider(
                    lambda s, t: calls.append((s, t)) or observation(s, t)
                )
            )
            self.assertEqual(calls, [("BTCUSDT", ENTRY)])
            self.assertEqual(summary["observationCacheHitCount"], 0)

    def test_all_17_rows_complete_tracker_and_tail_only_due_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker("L1", "TAILUSDT", ENTRY)
            calls = []
            provider = PostEntryMarketDataProvider(
                lambda s, t: calls.append((s, t)) or observation(s, t)
            )
            summary = self._run(
                tmp, repo, provider, as_of=ENTRY + 240 * 60_000
            )
            self.assertEqual(len(calls), 17)
            self.assertEqual({s for s, _ in calls}, {"TAILUSDT"})
            self.assertEqual(repo.get("L1").status, TRACKER_COMPLETED)
            self.assertEqual(summary["writtenSnapshotCount"], 17)
            self.assertEqual(len({t for _, t in calls}), 17)

    def test_timeline_exact_reuse_avoids_provider_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            result = {
                "symbol": "TESTUSDT", "signalTimeMs": ENTRY,
                "analysisPrice": 100.0, "currentPrice": 100.0,
                "signalCandleOpenTime": ENTRY - IV15,
                "signalCandleCloseTime": ENTRY - 1,
                "priceChange1hPct": 1.2, "relativeVolume15m": 2.0,
                "normalizedMove1h": 1.1, "dataQuality": "COMPLETE",
                "spotDataQuality": "NOT_APPLICABLE", "spotDataAvailable": True,
                "oiDataAvailable": True, "fundingDataAvailable": True,
                "openInterestWindowMinutes": 60.0,
                "openInterestChange1hPct": 1.0,
                "marketStructure": None, "marketStructureStatus": "UNAVAILABLE",
                "marketStructureQualityReasons": ["TEST"], "marketStructureError": None,
                "legacyScore": 50, "scores": {}, "scoreDetails": {},
            }
            timeline = [{
                "effectiveTimeUtc": "2027-01-15T08:00:00+00:00",
                "effectiveTimeMs": ENTRY, "status": "COMPLETED",
                "matchedResults": [result],
            }]
            calls = []
            provider = PostEntryMarketDataProvider(
                lambda s, t: calls.append((s, t)) or observation(s, t)
            )
            summary = self._run(tmp, repo, provider, timeline=timeline)
            self.assertEqual(calls, [])
            self.assertEqual(summary["timelineReuseCount"], 1)
            row = json.loads((Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()[0])
            self.assertEqual(row["observationSource"], OBSERVATION_TIMELINE_REUSE)
            self.assertEqual(row["features"]["priceChange1hPct"], 1.2)

    def test_timeline_enrichment_refetches_missing_market_data_and_keeps_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            result = {
                "symbol": "TESTUSDT", "signalTimeMs": ENTRY,
                "analysisPrice": 100.0, "currentPrice": 100.0,
                "signalCandleOpenTime": ENTRY - IV15,
                "signalCandleCloseTime": ENTRY - 1,
                "priceChange1hPct": 1.2, "relativeVolume15m": 2.0,
                "normalizedMove1h": 1.1, "dataQuality": "COMPLETE",
                "spotDataQuality": "NOT_APPLICABLE", "spotDataAvailable": True,
                "oiDataAvailable": True, "fundingDataAvailable": True,
                "openInterestWindowMinutes": 60.0,
                "openInterestChange1hPct": 1.0,
                "marketStructure": None, "marketStructureStatus": "UNAVAILABLE",
                "marketStructureQualityReasons": ["TEST"],
                "marketStructureError": None,
                "legacyScore": 50, "scores": {}, "scoreDetails": {},
                "marketPhaseCandidate": "IGNITION", "marketPhase": "IGNITION",
                "marketPhaseReasonCodes": ["FIRST_COMPLETE_OBSERVATION"],
                "phaseConfirmationCount": 0,
                "marketPhaseVersion": main.MARKET_PHASE_VERSION,
            }
            timeline = [{
                "effectiveTimeUtc": "2027-01-15T08:00:00+00:00",
                "effectiveTimeMs": ENTRY, "status": "COMPLETED",
                "matchedResults": [result],
            }]
            calls = []
            provider = PostEntryMarketDataProvider(
                lambda s, t: calls.append((s, t)) or observation(s, t)
            )
            summary = self._run(
                tmp, repo, provider, timeline=timeline,
                enrich_timeline_reuse=True,
            )
            self.assertEqual(calls, [("TESTUSDT", ENTRY)])
            self.assertEqual(summary["timelineReuseCount"], 1)
            self.assertEqual(summary["timelineEnrichmentFetchCount"], 1)
            row = json.loads(
                (Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()[0]
            )
            self.assertEqual(row["observationSource"], OBSERVATION_TIMELINE_REUSE)
            self.assertEqual(row["features"]["latestOpen"], 99.8)
            self.assertEqual(row["features"]["latestHigh"], 100.2)
            self.assertEqual(row["features"]["oiSampleCount"], 5)
            self.assertEqual(row["features"]["marketPhase"], "IGNITION")
            self.assertIn(
                "TIMELINE_STATE_ENRICHED_FROM_POINT_IN_TIME_FETCH",
                row["qualityReasons"],
            )


class RequestIsolationTest(unittest.TestCase):
    def test_research_metrics_do_not_mutate_legacy_metrics_or_telemetry(self):
        legacy = main.RequestMetrics()
        legacy.increment("futures15mRequestCount", 7)
        sentinel_telemetry = object()
        sentinel_limiters = object()
        old = (
            main.ACTIVE_REQUEST_METRICS, main.ACTIVE_RATE_LIMIT_TELEMETRY,
            main.ACTIVE_ENDPOINT_LIMITERS, main.ACTIVE_PARALLEL_PROFILE_NAME,
        )
        main.ACTIVE_REQUEST_METRICS = legacy
        main.ACTIVE_RATE_LIMIT_TELEMETRY = sentinel_telemetry
        main.ACTIVE_ENDPOINT_LIMITERS = sentinel_limiters
        main.ACTIVE_PARALLEL_PROFILE_NAME = "P2"
        try:
            with main.post_entry_collection_request_scope() as research:
                main.record_logical_request("/fapi/v1/klines", {"interval": "15m"})
                self.assertEqual(research.snapshot()["futures15mRequestCount"], 1)
                self.assertIsNone(main.ACTIVE_RATE_LIMIT_TELEMETRY)
                self.assertIsNone(main.ACTIVE_ENDPOINT_LIMITERS)
            self.assertEqual(legacy.snapshot()["futures15mRequestCount"], 7)
            self.assertIs(main.ACTIVE_RATE_LIMIT_TELEMETRY, sentinel_telemetry)
            self.assertIs(main.ACTIVE_ENDPOINT_LIMITERS, sentinel_limiters)
            self.assertEqual(main.ACTIVE_PARALLEL_PROFILE_NAME, "P2")
        finally:
            (main.ACTIVE_REQUEST_METRICS, main.ACTIVE_RATE_LIMIT_TELEMETRY,
             main.ACTIVE_ENDPOINT_LIMITERS, main.ACTIVE_PARALLEL_PROFILE_NAME) = old


if __name__ == "__main__":
    unittest.main()
