import copy
import hashlib
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import candidate_variants as cv
import main
from artifact_catalog import open_artifact_text
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    artifact_storage_contract,
)


def point(minute):
    return datetime(2026, 8, 5, 16, minute, tzinfo=timezone.utc)


def make_item(minute, price_change, price=100.0, *, quality="COMPLETE", symbol="TESTUSDT"):
    dt = point(minute)
    signal_time_ms = int(dt.timestamp() * 1000)
    item = {
        "symbol": symbol,
        "signalCandleOpenTime": signal_time_ms - 900_000,
        "signalCandleCloseTime": signal_time_ms - 1,
        "signalStatus": "WATCH",
        "score": 60,
        "legacyScore": 60,
        "scores": {
            "opportunity": 50,
            "setupQuality": 55,
            "risk": 40,
            "confidence": 90,
        },
        "scoreDetails": {},
        "scoreVersion": main.SHADOW_SCORE_VERSION,
        "decisionScoreVersion": main.LEGACY_SCORE_VERSION,
        "setupType": "MOMENTUM_BELOW_RESISTANCE",
        "positioningScenario": "MIXED_POSITIONING",
        "opportunityType": "UNCLASSIFIED",
        "opportunityTags": [],
        "opportunityReasonCodes": [],
        "classificationQuality": quality,
        "opportunityClassificationVersion": main.OPPORTUNITY_CLASSIFICATION_VERSION,
        "marketPhaseCandidate": "IGNITION",
        "marketPhase": "IGNITION",
        "marketPhaseReasonCodes": ["INITIAL_PHASE"],
        "phaseConfirmationCount": 0,
        "marketPhaseVersion": main.MARKET_PHASE_VERSION,
        "analysisPrice": price,
        "signalPrice": price,
        "currentPrice": price,
        "dataQuality": quality,
        "signalDirection": "LONG",
        "priceChange1hPct": price_change,
        "priceChange24hPct": 3.0,
        "quoteVolume24h": 50_000_000,
        "atr14_1h": 2.0,
        "atrPct1h": 2.0,
        "normalizedMove1h": 1.2,
        "ema20_1h": 98.0,
        "ema50_1h": 97.0,
        "emaDistanceAtr": 1.0,
        "relativeVolume15m": 2.0,
        "breakoutCandleRvol15m": 2.0,
        "breakoutExtensionAtr": None,
        "openInterestChange1hPct": 0.5,
        "takerBuyShare15mPct": 52.0,
        "takerBuyShare1hPct": 52.0,
        "cvdDeltaRatio1hPct": 4.0,
        "fundingRatePct": 0.0,
        "spotConfirmation": "MODERATE",
        "spotRvol15m": 1.8,
        "trend1h": "IMPROVING",
        "breakoutFreshness": "NO_BREAKOUT",
        "labels": ["WATCH"],
        "warnings": [],
    }
    item.update(main.create_outcome_contract(item["signalCandleCloseTime"]))
    return item


def row(minute, items, *, uncertain=None, status="COMPLETED"):
    return {
        "effectiveTimeUtc": point(minute).isoformat(timespec="seconds"),
        "status": status,
        "modelMetadataRef": main.build_model_metadata_ref(),
        "matchedResults": copy.deepcopy(items),
        "uncertainSymbols": sorted(uncertain or []),
        "lifecycleEvents": [],
    }


def make_item_at(dt, price_change, price=100.0, *, quality="COMPLETE", symbol="TESTUSDT"):
    item = make_item(30, price_change, price, quality=quality, symbol=symbol)
    signal_time_ms = int(dt.timestamp() * 1000)
    item["signalCandleOpenTime"] = signal_time_ms - main.FIFTEEN_MINUTES_MS
    item["signalCandleCloseTime"] = signal_time_ms - 1
    item.update(main.create_outcome_contract(item["signalCandleCloseTime"]))
    return item


def row_at(dt, items, *, uncertain=None, status="COMPLETED"):
    return {
        "effectiveTimeUtc": dt.isoformat(timespec="seconds"),
        "status": status,
        "modelMetadataRef": main.build_model_metadata_ref(),
        "matchedResults": copy.deepcopy(items),
        "uncertainSymbols": sorted(uncertain or []),
        "lifecycleEvents": [],
    }


def tree_hashes(root):
    root = Path(root)
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


class CandidateVariantEligibilityTest(unittest.TestCase):
    def assertEligible(self, value, expected):
        result = cv.evaluate_candidate_variants(make_item(30, value))
        actual = {key: detail["eligible"] for key, detail in result.items()}
        self.assertEqual(actual, expected)

    def test_099_rejects_all(self):
        self.assertEligible(0.99, {
            "PRICE_1H_MIN_1_5": False,
            "PRICE_1H_MIN_2_0": False,
        })

    def test_100_accepts_baseline_only(self):
        self.assertEligible(1.0, {
            "PRICE_1H_MIN_1_5": False,
            "PRICE_1H_MIN_2_0": False,
        })

    def test_149_accepts_baseline_only(self):
        self.assertEligible(1.49, {
            "PRICE_1H_MIN_1_5": False,
            "PRICE_1H_MIN_2_0": False,
        })

    def test_150_accepts_first_two(self):
        self.assertEligible(1.5, {
            "PRICE_1H_MIN_1_5": True,
            "PRICE_1H_MIN_2_0": False,
        })

    def test_199_accepts_first_two(self):
        self.assertEligible(1.99, {
            "PRICE_1H_MIN_1_5": True,
            "PRICE_1H_MIN_2_0": False,
        })

    def test_200_accepts_all(self):
        self.assertEligible(2.0, {
            "PRICE_1H_MIN_1_5": True,
            "PRICE_1H_MIN_2_0": True,
        })

    def test_900_accepts_all_threshold_variants(self):
        self.assertEligible(9.0, {
            "PRICE_1H_MIN_1_5": True,
            "PRICE_1H_MIN_2_0": True,
        })

    def test_unavailable_price_is_rejected(self):
        item = make_item(30, 1.5)
        item["priceChange1hPct"] = None
        result = cv.evaluate_candidate_variants(item)
        self.assertTrue(all(not x["eligible"] for x in result.values()))
        self.assertTrue(all(
            x["rejectionReason"] == cv.VARIANT_REJECTION_PRICE_UNAVAILABLE
            for x in result.values()
        ))

    def test_partial_is_explicitly_uncertain(self):
        result = cv.evaluate_candidate_variants(
            make_item(30, 2.5, quality="PARTIAL")
        )
        self.assertTrue(result["PRICE_1H_MIN_2_0"]["eligible"])
        self.assertEqual(
            result["PRICE_1H_MIN_2_0"]["evaluationStatus"],
            cv.VARIANT_EVALUATION_UNCERTAIN,
        )

    def test_config_hash_is_deterministic(self):
        self.assertEqual(
            cv.candidate_variant_config_hash(),
            cv.candidate_variant_config_hash(),
        )


class CandidateVariantLifecycleTest(unittest.TestCase):
    def rebuild(self, rows):
        return cv.rebuild_candidate_variant_lifecycles(
            rows,
            main.apply_lifecycle_step,
            continuity_grace_steps=main.BATCH_CONTINUITY_GRACE_STEPS,
        )

    def test_each_variant_gets_its_own_entry_time_and_price(self):
        timeline = [
            row(30, [make_item(30, 1.6, 100.0)]),
            row(45, [make_item(45, 1.7, 110.0)]),
            row(0, [make_item(0, 2.2, 120.0)]),
        ]
        # The helper wraps hour 16; use a chronological explicit third point.
        timeline[2]["effectiveTimeUtc"] = "2026-08-05T17:00:00+00:00"
        timeline[2]["matchedResults"][0] = make_item(0, 2.2, 120.0)
        timeline[2]["matchedResults"][0]["signalCandleOpenTime"] = int(datetime(2026,8,5,16,45,tzinfo=timezone.utc).timestamp()*1000)
        timeline[2]["matchedResults"][0]["signalCandleCloseTime"] = int(datetime(2026,8,5,17,0,tzinfo=timezone.utc).timestamp()*1000)-1
        timeline[2]["matchedResults"][0].update(main.create_outcome_contract(timeline[2]["matchedResults"][0]["signalCandleCloseTime"]))

        result = self.rebuild(timeline)
        baseline = result["histories"]["PRICE_1H_MIN_1_5"]["signals"][0]
        v20 = result["histories"]["PRICE_1H_MIN_2_0"]["signals"][0]
        self.assertEqual((baseline["signalPrice"], v20["signalPrice"]), (100.0, 120.0))
        self.assertEqual(v20["entryDelayFromBaselineMinutes"], 30)
        self.assertEqual(baseline["baselineLineageStatus"], "BASELINE")
        self.assertEqual(v20["baselineLineageStatus"], "RETAINED_DELAYED")
        self.assertTrue(baseline["signalId"].startswith("PRICE_1H_MIN_1_5:TESTUSDT:"))
        self.assertTrue(v20["signalId"].startswith("PRICE_1H_MIN_2_0:TESTUSDT:"))

    def test_baseline_variant_matches_legacy_entry_contract(self):
        timeline = [
            row(30, [make_item(30, 1.6, 100.0)]),
            row(45, [make_item(45, 1.7, 101.0)]),
        ]
        legacy_rows = copy.deepcopy(timeline)
        _, legacy_history = main.rebuild_batch_lifecycle(legacy_rows)
        variants = self.rebuild(copy.deepcopy(timeline))
        baseline = variants["histories"][cv.BASELINE_VARIANT_ID]["signals"]
        self.assertEqual(len(legacy_history["signals"]), len(baseline))
        legacy = legacy_history["signals"][0]
        shadow = baseline[0]
        for field in (
            "symbol", "firstSeenAt", "lastSeenAt", "signalTimeMs",
            "signalPrice", "initialScore", "latestScore", "highestScore",
            "initialSetupType", "latestSetupType", "observedStepCount",
            "missingStepCount",
        ):
            self.assertEqual(legacy[field], shadow[field], field)
        self.assertEqual(
            [event["event"] for event in legacy["events"]],
            [event["event"] for event in shadow["events"]],
        )

    def test_parent_lineage_points_to_active_baseline(self):
        timeline = [
            row(30, [make_item(30, 1.6, 100.0)]),
            row(45, [make_item(45, 2.1, 101.0)]),
        ]
        result = self.rebuild(timeline)
        baseline = result["histories"][cv.BASELINE_VARIANT_ID]["signals"][0]
        child = result["histories"]["PRICE_1H_MIN_2_0"]["signals"][0]
        self.assertEqual(child["parentBaselineVariantLifecycleId"], baseline["signalId"])
        self.assertEqual(child["entryDelayFromBaselineMinutes"], 15)

    def test_partial_snapshot_does_not_start_new_variant_lifecycle(self):
        result = self.rebuild([
            row(30, [make_item(30, 2.5, 100.0, quality="PARTIAL")])
        ])
        for history in result["histories"].values():
            self.assertEqual(history["signals"], [])

    def test_partial_snapshot_preserves_existing_variant_lifecycle(self):
        timeline = [
            row(30, [make_item(30, 1.6, 100.0)]),
            row(45, [make_item(45, 0.5, 99.0, quality="PARTIAL")]),
        ]
        result = self.rebuild(timeline)
        history = result["histories"]["PRICE_1H_MIN_1_5"]["signals"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["lifecycleStatus"], "ACTIVE")
        self.assertEqual(history[0]["missingStepCount"], 0)
        self.assertEqual(history[0]["observedStepCount"], 2)
        self.assertEqual(result["timeline"][1]["variants"]["PRICE_1H_MIN_1_5"]["partialPreservedCount"], 1)

    def test_variant_expires_after_own_grace_and_can_reenter_while_baseline_continues(self):
        times = [
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc),
            datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc),
            datetime(2026, 8, 5, 17, 0, tzinfo=timezone.utc),
            datetime(2026, 8, 5, 17, 15, tzinfo=timezone.utc),
        ]
        timeline = [
            row_at(times[0], [make_item_at(times[0], 2.1, 100.0)]),
            row_at(times[1], [make_item_at(times[1], 1.6, 101.0)]),
            row_at(times[2], [make_item_at(times[2], 1.6, 102.0)]),
            row_at(times[3], [make_item_at(times[3], 2.2, 103.0)]),
        ]
        result = self.rebuild(timeline)
        baseline_records = result["histories"][cv.BASELINE_VARIANT_ID]["signals"]
        variant_records = result["histories"]["PRICE_1H_MIN_2_0"]["signals"]
        self.assertEqual(len(baseline_records), 1)
        self.assertEqual(len(variant_records), 2)
        self.assertEqual(variant_records[0]["lifecycleStatus"], "EXPIRED")
        self.assertEqual(variant_records[0]["closedAt"], times[2].isoformat(timespec="seconds"))
        self.assertEqual(variant_records[1]["lifecycleStatus"], "ACTIVE")
        self.assertNotEqual(variant_records[0]["signalId"], variant_records[1]["signalId"])
        self.assertEqual(
            variant_records[1]["parentBaselineVariantLifecycleId"],
            baseline_records[0]["signalId"],
        )

    def test_rebuild_is_deterministic(self):
        timeline = [
            row(30, [make_item(30, 1.2, 100.0)]),
            row(45, [make_item(45, 1.7, 101.0)]),
        ]
        first = self.rebuild(copy.deepcopy(timeline))
        second = self.rebuild(copy.deepcopy(timeline))
        self.assertEqual(first["histories"], second["histories"])
        self.assertEqual(first["timeline"], second["timeline"])

    def test_variant_initial_snapshot_keeps_stage2_features(self):
        result = self.rebuild([row(30, [make_item(30, 1.7, 100.0)])])
        snapshot = result["histories"]["PRICE_1H_MIN_1_5"]["signals"][0]["initialSnapshot"]
        self.assertEqual(snapshot["priceChange1hPct"], 1.7)
        self.assertEqual(snapshot["emaDistanceAtr"], 1.0)
        self.assertEqual(snapshot["openInterestChange1hPct"], 0.5)
        self.assertEqual(snapshot["variantId"], "PRICE_1H_MIN_1_5")

    def test_raw_timeline_receives_only_additive_variant_fields(self):
        timeline = [row(30, [make_item(30, 1.7, 100.0)])]
        before = copy.deepcopy(timeline[0]["matchedResults"][0])
        self.rebuild(timeline)
        after = timeline[0]["matchedResults"][0]
        for key, value in before.items():
            self.assertEqual(after[key], value, key)
        self.assertIn("candidateVariantEligibility", after)
        self.assertIn("candidateVariantEvaluation", after)

    def test_mark_active_at_range_end_is_variant_local(self):
        result = self.rebuild([row(30, [make_item(30, 2.5, 100.0)])])
        cv.mark_active_at_range_end(result)
        for history in result["histories"].values():
            self.assertEqual(history["signals"][0]["lifecycleStatus"], "ACTIVE_AT_RANGE_END")


class CandidateVariantOutcomeAndArtifactTest(unittest.TestCase):
    def test_legacy_one_percent_artifacts_remain_loadable_as_frozen_research(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "candidate_variants"
            history_root = root / "PRICE_1H_MIN_1_0"
            history_root.mkdir(parents=True)
            (root / "manifest.json").write_text(json.dumps({
                "candidateVariantEngineVersion": "1.0",
                "variants": [{
                    "id": "PRICE_1H_MIN_1_0",
                    "role": "BASELINE",
                    "minPriceChange1hPct": 1.0,
                }],
            }), encoding="utf-8")
            (history_root / "lifecycle_history.json").write_text(json.dumps({
                "variantId": "PRICE_1H_MIN_1_0",
                "signals": [],
            }), encoding="utf-8")

            bundle = cv.load_candidate_variant_artifacts(directory)
            self.assertEqual(set(bundle["histories"]), {"PRICE_1H_MIN_1_0"})
            summary = cv.candidate_variant_evaluation_summary(bundle["histories"])
            self.assertEqual(
                summary["PRICE_1H_MIN_1_0"]["role"],
                "LEGACY_RESEARCH_BASELINE",
            )

    def test_variant_excursions_use_each_variant_signal_price(self):
        timeline = [
            row(30, [make_item(30, 1.6, 100.0)]),
            row(45, [make_item(45, 2.2, 110.0)]),
        ]
        result = cv.rebuild_candidate_variant_lifecycles(
            timeline, main.apply_lifecycle_step,
            continuity_grace_steps=main.BATCH_CONTINUITY_GRACE_STEPS,
        )
        base = result["histories"][cv.BASELINE_VARIANT_ID]["signals"][0]
        child = result["histories"]["PRICE_1H_MIN_2_0"]["signals"][0]

        def evaluate(record):
            mapping = {}
            for step in range(1, 17):
                due = record["signalTimeMs"] + step * main.FIFTEEN_MINUTES_MS
                mapping[due] = [
                    due - main.FIFTEEN_MINUTES_MS,
                    "120", "130", "99", "125", "1", str(due - 1),
                    "1", "0", "0", "0",
                ]
            main.evaluate_outcome_fields(
                record, mapping, record["signalTimeMs"] + 240 * 60_000,
                "2026-08-06T00:00:00+00:00",
            )

        evaluate(base)
        evaluate(child)
        self.assertAlmostEqual(base["excursions"]["4h"]["mfePct"], 30.0)
        self.assertAlmostEqual(child["excursions"]["4h"]["mfePct"], (130-110)/110*100)
        self.assertNotEqual(
            base["excursions"]["4h"]["mfePct"],
            child["excursions"]["4h"]["mfePct"],
        )

    def test_evaluation_cache_reuses_legacy_fetch_for_variant_records(self):
        legacy = main.create_outcome_contract(int(point(30).timestamp()*1000)-1)
        legacy.update({"signalId": "LEGACY", "symbol": "TESTUSDT", "signalPrice": 100.0, "outcomeTrackingStatus": "PENDING"})
        child = main.create_outcome_contract(int(point(45).timestamp()*1000)-1)
        child.update({"signalId": "CHILD", "symbol": "TESTUSDT", "signalPrice": 101.0, "outcomeTrackingStatus": "PENDING"})
        server_time = legacy["signalTimeMs"] + 5 * 60 * 60_000

        start = legacy["signalTimeMs"]
        candles = []
        for step in range(20):
            open_time = start + step * main.FIFTEEN_MINUTES_MS
            close_time = open_time + main.FIFTEEN_MINUTES_MS - 1
            candles.append([open_time, "100", "102", "99", "101", "1", close_time, "1", "0", "0", "0"])

        with patch("main.get_outcome_klines_paginated", return_value=candles) as fetch:
            with main.evaluation_candle_cache_scope():
                main.evaluate_outcome_record_sets(
                    {"legacy": [legacy], "snapshot": [copy.deepcopy(child)]},
                    server_time, max_workers=1,
                )
                main.evaluate_outcome_record_sets({"candidate": [child]}, server_time, max_workers=1)
        self.assertEqual(fetch.call_count, 1)

    def test_artifact_writer_creates_required_layout(self):
        result = cv.rebuild_candidate_variant_lifecycles(
            [row(30, [make_item(30, 2.5, 100.0)])],
            main.apply_lifecycle_step,
            continuity_grace_steps=main.BATCH_CONTINUITY_GRACE_STEPS,
        )
        with TemporaryDirectory() as directory:
            cv.write_candidate_variant_artifacts(
                Path(directory), result, common_filter_reference="abc"
            )
            root = Path(directory) / "candidate_variants"
            self.assertTrue((root / "manifest.json").exists())
            self.assertTrue((root / "timeline.jsonl").exists())
            self.assertTrue((root / "summary.json").exists())
            for variant_id in cv.CANDIDATE_VARIANTS:
                self.assertTrue((root / variant_id / "lifecycle_history.json").exists())
                self.assertTrue((root / variant_id / "summary.json").exists())
            manifest = json.loads((root / "manifest.json").read_text())
            self.assertEqual(manifest["commonFilterReference"], "abc")
            self.assertEqual(manifest["variantEngineAdditionalHttpRequests"], 0)

    def test_summary_is_additive_to_backtest_summary(self):
        context = main.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T16:30:00+00:00",
            "15m", "Europe/Istanbul",
            int(datetime(2026,8,6,tzinfo=timezone.utc).timestamp()*1000),
        )
        data = {key: {"uniqueLifecycleCount": index} for index, key in enumerate(cv.CANDIDATE_VARIANTS, 1)}
        summary = main.build_backtest_summary(
            context, {"signals": []}, [], 0,
            main.historical_outcome_summary([]),
            candidate_variant_summary_data=data,
        )
        self.assertEqual(summary["candidateVariantSummary"], data)


class CandidateVariantBatchIntegrationTest(unittest.TestCase):
    @staticmethod
    def snapshot(item):
        return {
            "analysisContext": {},
            "summary": {"matchedSymbols": 1, "volumeCandidateSymbols": 1},
            "rejectionSummary": {},
            "results": [copy.deepcopy(item)],
            "uncertainSymbols": set(),
            "failedSymbols": 0,
        }

    def test_batch_writes_real_variant_lifecycles_with_delayed_entries(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = main.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00",
            "2026-08-05T17:00:00+00:00",
            "15m", "UTC", server,
        )
        third = make_item(0, 2.2, 120.0)
        third_time = datetime(2026, 8, 5, 17, 0, tzinfo=timezone.utc)
        third["signalCandleOpenTime"] = int((third_time.timestamp() * 1000) - 900_000)
        third["signalCandleCloseTime"] = int(third_time.timestamp() * 1000) - 1
        third.update(main.create_outcome_contract(third["signalCandleCloseTime"]))
        snapshots = [
            self.snapshot(make_item(30, 1.6, 100.0)),
            self.snapshot(make_item(45, 1.7, 110.0)),
            self.snapshot(third),
        ]
        with TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.run_historical_snapshot", side_effect=snapshots):
                code = main.run_batch_historical(
                    context, enable_tp_sl=False,
                    benchmark_scope=main.BENCHMARK_SCAN_ONLY,
                enable_post_entry_collection=False,)
            self.assertEqual(code, 0)
            run_dir = next(root.iterdir())
            variant_root = run_dir / "candidate_variants"
            histories = {}
            for variant_id in cv.CANDIDATE_VARIANTS:
                histories[variant_id] = json.loads(
                    (variant_root / variant_id / "lifecycle_history.json").read_text()
                )
            self.assertEqual(histories["PRICE_1H_MIN_1_5"]["signals"][0]["signalPrice"], 100.0)
            self.assertEqual(histories["PRICE_1H_MIN_2_0"]["signals"][0]["signalPrice"], 120.0)
            summary = json.loads((run_dir / "backtest_summary.json").read_text())
            self.assertEqual(summary["candidateVariantSummary"]["PRICE_1H_MIN_1_5"]["uniqueLifecycleCount"], 1)
            self.assertEqual(summary["candidateVariantSummary"]["PRICE_1H_MIN_2_0"]["uniqueLifecycleCount"], 1)
            timeline = [json.loads(line) for line in (run_dir / "timeline.jsonl").read_text().splitlines()]
            self.assertEqual(
                timeline[0]["matchedResults"][0]["candidateVariantEligibility"],
                {"PRICE_1H_MIN_1_5": True, "PRICE_1H_MIN_2_0": False},
            )


class CandidateVariantEvaluationOnlyIntegrationTest(unittest.TestCase):
    @staticmethod
    def _build_scan_only_source(root, *, include_candidates=True):
        source = Path(root) / "scan_only_source"
        source.mkdir(parents=True)
        model_metadata = main.build_model_metadata()
        metadata = {
            "mode": main.BATCH_HISTORICAL_MODE,
            "status": "COMPLETED",
            "failedPointCount": 0,
            "benchmarkScope": main.BENCHMARK_SCAN_ONLY,
            "modelMetadata": model_metadata,
            "artifactStorage": artifact_storage_contract(),
            "runStorage": {
                "schemaVersion": main.RUN_STORAGE_SCHEMA_VERSION,
                "timelineJournal": main.TIMELINE_JOURNAL_FILENAME,
                "lifecycleStorageSchemaVersion": (
                    main.LIFECYCLE_STORAGE_SCHEMA_VERSION
                ),
            },
        }
        times = [
            datetime(2026, 8, 5, 16, 30, tzinfo=timezone.utc),
            datetime(2026, 8, 5, 16, 45, tzinfo=timezone.utc),
            datetime(2026, 8, 5, 17, 0, tzinfo=timezone.utc),
        ]
        timeline = [
            row_at(times[0], [make_item_at(times[0], 1.2, 100.0)]),
            row_at(times[1], [make_item_at(times[1], 1.7, 110.0)]),
            row_at(times[2], [make_item_at(times[2], 2.2, 120.0)]),
        ]
        _, history = main.rebuild_batch_lifecycle(timeline)
        snapshot_records = main.rebuild_snapshot_outcomes(
            timeline,
            snapshot_outcome_version=model_metadata["snapshotOutcomeVersion"],
            model_metadata_ref=main.build_model_metadata_ref(model_metadata),
        )
        payload_store = ResearchPayloadStore(
            source, create=True, defer_manifest_materialization=True
        )
        payload_store.checkpoint_manifest(materialize=False)
        journal = main.TimelineJournal(source, create=True)
        for timeline_row in timeline:
            journal.append({
                key: copy.deepcopy(value)
                for key, value in timeline_row.items()
                if key not in {
                    "views", "lifecycleResults", "longLifecycleResults",
                    "candidateObservations", "lifecycleEvents",
                    "retryAttemptHistory",
                }
            }, payload_store=payload_store)
        payload_store.checkpoint_manifest(materialize=False)
        main.write_json_file(source / "run_metadata.json", metadata)
        main.write_compact_json_file(
            source / "lifecycle_history.json", history,
            payload_store=payload_store, normalize_lifecycles=True,
        )
        main.write_timeline_checkpoint(
            source, timeline, payload_store=payload_store
        )
        main.write_snapshot_outcome_checkpoint(
            source,
            snapshot_records,
            run_metadata=metadata,
            snapshot_outcome_version=model_metadata["snapshotOutcomeVersion"],
        )
        (source / main.TP_SL_LIFECYCLE_ARTIFACT).write_text("", encoding="utf-8")
        (source / main.TP_SL_SNAPSHOT_ARTIFACT).write_text("", encoding="utf-8")

        candidate_result = None
        if include_candidates:
            candidate_result = cv.rebuild_candidate_variant_lifecycles(
                timeline,
                main.apply_lifecycle_step,
                continuity_grace_steps=main.BATCH_CONTINUITY_GRACE_STEPS,
            )
            cv.mark_active_at_range_end(candidate_result)
            main.write_compact_candidate_variant_artifacts(
                source,
                candidate_result,
                common_filter_reference=model_metadata.get("configHash"),
                payload_store=payload_store,
            )
        payload_store.materialize_manifest(observed_point_count=len(timeline))
        return source, history, snapshot_records, candidate_result

    @staticmethod
    def _fake_candles(symbol, start_time_ms, end_time_ms):
        candles = []
        open_time = int(start_time_ms)
        while open_time < int(end_time_ms):
            close_time = open_time + main.FIFTEEN_MINUTES_MS - 1
            if close_time + 1 > int(end_time_ms):
                break
            candles.append([
                open_time, "100", "140", "95", "125", "1", close_time,
                "1", "0", "0", "0", "0",
            ])
            open_time += main.FIFTEEN_MINUTES_MS
        return candles

    @staticmethod
    def _evaluation_output_dir(output_root):
        dirs = sorted((Path(output_root) / "evaluation_benchmarks").iterdir())
        return dirs[-1]

    def test_scan_only_candidate_records_pending_then_evaluation_only_completes_all_variants(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, _, _, candidate_source = self._build_scan_only_source(root)
            immutable_fields = (
                "signalId", "signalPrice", "signalTimeMs",
                "parentBaselineVariantLifecycleId",
                "entryDelayFromBaselineMinutes", "baselineLineageStatus",
                "initialSnapshot",
            )
            source_views = {}
            for variant_id in cv.CANDIDATE_VARIANTS:
                records = candidate_source["histories"][variant_id]["signals"]
                self.assertTrue(records)
                for record in records:
                    self.assertEqual(record["outcomes"]["4h"]["status"], main.OUTCOME_PENDING)
                    self.assertEqual(record["excursions"]["4h"]["status"], main.OUTCOME_PENDING)
                source_views[variant_id] = [
                    {field: copy.deepcopy(record.get(field)) for field in immutable_fields}
                    for record in records
                ]

            before_hashes = tree_hashes(source)
            output_root = root / "runs"
            server_time = int(datetime(2026, 8, 5, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
            with patch.object(main, "BACKTEST_RUNS_PATH", output_root), \
                 patch("main.get_outcome_klines_paginated", side_effect=self._fake_candles):
                code = main.run_evaluation_only_benchmark(
                    source, server_time, parallel_profile="P0"
                )
            self.assertEqual(code, 0)
            self.assertEqual(before_hashes, tree_hashes(source))

            output_dir = self._evaluation_output_dir(output_root)
            variant_root = output_dir / "candidate_variants"
            self.assertTrue((variant_root / "summary.json").exists())
            self.assertTrue((output_dir / "movement_viability" / "variant_summary.json").exists())
            self.assertTrue((output_dir / "mfe_path" / "lifecycle_paths.jsonl").exists())
            path_records = [
                json.loads(line) for line in
                (output_dir / "mfe_path" / "lifecycle_paths.jsonl").read_text().splitlines()
                if line.strip()
            ]
            self.assertTrue(path_records)
            self.assertTrue(all(record["pathStatus"] == "EVALUATED" for record in path_records))
            self.assertTrue(all(record["pathDataQuality"] == "COMPLETE" for record in path_records))
            summary = json.loads((variant_root / "summary.json").read_text())
            for variant_id in cv.CANDIDATE_VARIANTS:
                history = json.loads(
                    (variant_root / variant_id / "lifecycle_history.json").read_text()
                )
                records = history["signals"]
                self.assertEqual(len(records), len(source_views[variant_id]))
                self.assertEqual(len({record["signalId"] for record in records}), len(records))
                for index, record in enumerate(records):
                    self.assertEqual(record["outcomes"]["4h"]["status"], main.OUTCOME_EVALUATED)
                    self.assertEqual(record["excursions"]["4h"]["status"], main.OUTCOME_EVALUATED)
                    for field in immutable_fields:
                        self.assertEqual(record.get(field), source_views[variant_id][index][field], field)
                self.assertEqual(
                    summary[variant_id]["completed4hLifecycleCount"], len(records)
                )
                self.assertEqual(
                    summary[variant_id]["completed4hOutcomeCount"], len(records)
                )
            viability_summary = json.loads(
                (output_dir / "movement_viability" / "variant_summary.json").read_text()
            )
            for variant_id in cv.CANDIDATE_VARIANTS:
                self.assertEqual(
                    viability_summary[variant_id]["completed4hLifecycle"],
                    len(source_views[variant_id]),
                )

    def test_candidate_evaluation_reuses_same_cache_and_does_not_change_legacy_or_snapshot(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source_with, _, _, _ = self._build_scan_only_source(root / "with")
            source_without, _, _, _ = self._build_scan_only_source(
                root / "without", include_candidates=False
            )
            server_time = int(datetime(2026, 8, 5, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)

            fetch_counts = []
            outputs = []
            for index, source in enumerate((source_without, source_with)):
                output_root = root / f"runs_{index}"
                with patch.object(main, "BACKTEST_RUNS_PATH", output_root), \
                     patch("main.get_outcome_klines_paginated", side_effect=self._fake_candles) as fetch:
                    code = main.run_evaluation_only_benchmark(
                        source, server_time, parallel_profile="P0"
                    )
                self.assertEqual(code, 0)
                fetch_counts.append(fetch.call_count)
                outputs.append(self._evaluation_output_dir(output_root))

            self.assertEqual(fetch_counts[0], fetch_counts[1])
            self.assertGreater(fetch_counts[0], 0)
            self.assertEqual(
                json.loads((outputs[0] / "lifecycle_outcomes.json").read_text()),
                json.loads((outputs[1] / "lifecycle_outcomes.json").read_text()),
            )
            with open_artifact_text(outputs[0] / "snapshot_outcomes.jsonl") as first, \
                 open_artifact_text(outputs[1] / "snapshot_outcomes.jsonl") as second:
                self.assertEqual(first.read(), second.read())

    def test_evaluation_only_without_candidate_artifacts_keeps_old_behavior(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, _, _, _ = self._build_scan_only_source(
                root, include_candidates=False
            )
            output_root = root / "runs"
            server_time = int(datetime(2026, 8, 5, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
            with patch.object(main, "BACKTEST_RUNS_PATH", output_root), \
                 patch("main.get_outcome_klines_paginated", side_effect=self._fake_candles):
                code = main.run_evaluation_only_benchmark(
                    source, server_time, parallel_profile="P0"
                )
            self.assertEqual(code, 0)
            output_dir = self._evaluation_output_dir(output_root)
            self.assertFalse((output_dir / "candidate_variants").exists())
            self.assertFalse((output_dir / "movement_viability").exists())
            self.assertFalse((output_dir / "mfe_path").exists())
            metadata = json.loads((output_dir / "run_metadata.json").read_text())
            self.assertNotIn("candidateVariantEvaluationIncluded", metadata)
            self.assertNotIn("candidateVariantSummary", metadata)

    def test_repeated_evaluation_keeps_candidate_ids_unique_and_deterministic(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, _, _, _ = self._build_scan_only_source(root)
            server_time = int(datetime(2026, 8, 5, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
            outputs = []
            output_root = root / "runs"
            with patch.object(main, "BACKTEST_RUNS_PATH", output_root), \
                 patch("main.get_outcome_klines_paginated", side_effect=self._fake_candles):
                for _ in range(2):
                    self.assertEqual(
                        main.run_evaluation_only_benchmark(
                            source, server_time, parallel_profile="P0"
                        ),
                        0,
                    )
                    outputs.append(self._evaluation_output_dir(output_root))

            for variant_id in cv.CANDIDATE_VARIANTS:
                ids_by_run = []
                for output in outputs:
                    history = json.loads(
                        (output / "candidate_variants" / variant_id / "lifecycle_history.json").read_text()
                    )
                    ids = [record["signalId"] for record in history["signals"]]
                    self.assertEqual(len(ids), len(set(ids)))
                    ids_by_run.append(ids)
                self.assertEqual(ids_by_run[0], ids_by_run[1])


if __name__ == "__main__":
    unittest.main()
