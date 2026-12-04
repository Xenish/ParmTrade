import copy
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import feature_snapshot
import main
from artifact_catalog import artifact_exists, read_jsonl_rows
from post_entry_research.acquisition import (
    PostEntryCollectionIrrecoverableError, PostEntryMarketDataProvider,
)
from post_entry_research.artifacts import (
    ArtifactIdentityConflict,
    PostEntryArtifactCorruptionError,
    PostEntryFeatureArtifactStore,
    PostEntryMarketStructureArtifactStore,
)
from post_entry_research.collector import (
    COLLECTION_SUMMARY_FILENAME,
    FEATURE_PATH_FILENAME,
    MARKET_STRUCTURE_RAW_FILENAME,
    OBSERVATION_TIMELINE_REUSE,
    PostEntryCollectionIntegrityError,
    project_timeline_result_to_observation,
    run_post_entry_collection_pass,
    validate_market_structure_raw_record,
    validate_post_entry_feature_record,
)
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.market_structure_snapshot import (
    build_market_structure_raw_record,
    build_post_entry_market_structure_summary,
)
from post_entry_research.eligibility import (
    evaluate_snapshot_threshold_membership, validate_snapshot_scanner_eligibility,
)
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository, TRACKER_ACTIVE, TRACKER_COMPLETED
from test_post_entry_stage3_regression import realistic_result
from test_post_entry_stage4 import (
    ENTRY, IV15, IV1H, observation, oi_series, repository_with_tracker, series, thresholds,
)


def available_ms_shadow(symbol="TESTUSDT", analysis_time=ENTRY):
    c15 = series(200, IV15, analysis_time, 100.0, 0.01)
    c1 = series(200, IV1H, analysis_time, 90.0, 0.02)
    return main.build_market_structure_shadow_from_history(c15, c1, analysis_time, 100.0)


def timeline_result(symbol="TESTUSDT", analysis_time=ENTRY):
    item = realistic_result()
    item.update({
        "symbol": symbol,
        "signalTimeMs": analysis_time,
        "signalTimeUtc": datetime.fromtimestamp(analysis_time / 1000, timezone.utc).isoformat(timespec="seconds"),
        "signalCandleOpenTime": analysis_time - IV15,
        "signalCandleCloseTime": analysis_time - 1,
        "signalPrice": 100.0,
        "analysisPrice": 100.0,
        "currentPrice": 100.0,
        "lastPrice": 100.0,
        "openInterestLatestTimestamp": analysis_time,
        "openInterestCutoffTime": analysis_time,
        "openInterestWindowMinutes": 60.0,
    })
    return item


class TimelineProjectionHardeningTest(unittest.TestCase):
    def test_timeline_projection_has_uniform_stage2_core_shape(self):
        result = timeline_result()
        projected = project_timeline_result_to_observation(
            result,
            analysis_time_ms=ENTRY,
            market_structure_config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        core = projected["featureCore"]
        self.assertEqual(set(core), feature_snapshot.FEATURE_SNAPSHOT_FIELDS)
        feature_snapshot.validate_feature_snapshot_core(core)
        self.assertEqual(core["symbol"], "TESTUSDT")
        self.assertEqual(core["analysisTimeMs"], ENTRY)
        self.assertEqual(core["priceChange1hPct"], result["priceChange1hPct"])
        self.assertEqual(core["normalizedMove1h"], result["normalizedMove1h"])
        self.assertEqual(core["relativeVolume15m"], result["relativeVolume15m"])
        self.assertEqual(core["openInterestChange1hPct"], result["openInterestChange1hPct"])
        self.assertEqual(core["fundingRatePct"], result["fundingRatePct"])
        self.assertEqual(core["dataQuality"], "PARTIAL")
        self.assertIn("oiSampleCount", core["missingFeatures"])
        self.assertIn("latestOpen", core["missingFeatures"])

    def test_projection_does_not_mutate_timeline_result(self):
        result = timeline_result()
        before = copy.deepcopy(result)
        project_timeline_result_to_observation(
            result,
            analysis_time_ms=ENTRY,
            market_structure_config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        self.assertEqual(result, before)


    def test_timeline_projection_missing_features_include_core_and_artifact_provenance(self):
        projected = project_timeline_result_to_observation(
            timeline_result(), analysis_time_ms=ENTRY,
            market_structure_config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        self.assertIn("oiSampleCount", projected["missingFeatures"])
        self.assertIn("latestOpen", projected["missingFeatures"])
        self.assertIn("latestClosed15mBar.open", projected["missingFeatures"])
        self.assertIn("latestClosed15mBar.high", projected["missingFeatures"])



class FeatureRecordHardeningTest(unittest.TestCase):
    def _row(self):
        repo = repository_with_tracker()
        obligation = __import__("post_entry_research.scheduler", fromlist=["get_due_snapshot_obligations"]).get_due_snapshot_obligations(repo, ENTRY)[0]
        from post_entry_research.collector import _build_feature_row
        row, raw = _build_feature_row(
            obligation,
            observation("TESTUSDT", ENTRY, market_structure=available_ms_shadow()),
            observation_source="POINT_IN_TIME_FETCH",
            thresholds=thresholds(),
        )
        return row, raw

    def test_complete_row_requires_complete_bar_core_and_available_ms(self):
        row, raw = self._row()
        self.assertEqual(row["dataQuality"], "COMPLETE")
        self.assertIsNotNone(raw)
        validate_post_entry_feature_record(row)

        broken = copy.deepcopy(row)
        broken["latestClosed15mBar"]["high"] = None
        with self.assertRaises(ValueError):
            validate_post_entry_feature_record(broken)

        broken = copy.deepcopy(row)
        broken["marketStructureSummary"]["status"] = "UNAVAILABLE"
        broken["marketStructureRef"] = None
        with self.assertRaises(ValueError):
            validate_post_entry_feature_record(broken)

    def test_entire_record_future_guard_is_recursive_and_futures_is_allowed(self):
        row, _ = self._row()
        row["features"]["futuresRvol"] = 2.0
        # unknown research feature is okay at Stage-4 artifact level if future-safe.
        validate_post_entry_feature_record(row)
        for key in ("futureLongMfe4h", "remainingLongMfePct", "mfePct", "tpSlOutcome"):
            mutated = copy.deepcopy(row)
            mutated["marketStructureSummary"]["nested"] = {key: 1}
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_post_entry_feature_record(mutated)

    def test_future_latest_bar_is_rejected(self):
        row, _ = self._row()
        row["latestClosed15mBar"]["closeTimeMs"] = row["analysisTimeMs"]
        with self.assertRaises(ValueError):
            validate_post_entry_feature_record(row)

    def test_full_market_structure_is_not_embedded_in_feature_row(self):
        row, raw = self._row()
        self.assertNotIn("marketStructure", row)
        self.assertNotIn("timeframes", row["marketStructureSummary"])
        self.assertNotIn("marketStructure", row["features"])
        self.assertIsNotNone(raw)
        self.assertNotIn("timeframes", raw["data"])
        self.assertEqual(raw["data"]["artifactProjection"], "POST_ENTRY_RESEARCH_COMPACT_V2")
        self.assertIn("summary", raw["data"])
        self.assertIn("transitionSets", raw["data"])


    def test_persisted_feature_core_is_revalidated_on_artifact_boundary(self):
        row, _ = self._row()
        mutations = (
            ("negative analysis price", lambda x: x["features"].__setitem__("analysisPrice", -1)),
            ("future signal close", lambda x: x["features"].__setitem__("signalCandleCloseTime", x["analysisTimeMs"] + 1)),
            ("future OI timestamp", lambda x: x["features"].__setitem__("openInterestLatestTimestamp", x["analysisTimeMs"] + 1)),
            ("wrong price change type", lambda x: x["features"].__setitem__("priceChange1hPct", "oops")),
        )
        for label, mutate in mutations:
            mutated = copy.deepcopy(row)
            mutate(mutated)
            with self.subTest(label=label), self.assertRaises((TypeError, ValueError)):
                validate_post_entry_feature_record(mutated)

        mutated = copy.deepcopy(row)
        mutated["features"]["analysisPrice"] = -1
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / FEATURE_PATH_FILENAME
            path.write_text(json.dumps(mutated, sort_keys=True) + "\n", encoding="utf-8")
            with self.assertRaises(PostEntryArtifactCorruptionError):
                PostEntryFeatureArtifactStore(path, validator=validate_post_entry_feature_record)

    def test_persisted_snapshot_identity_rederives_stage1_contract(self):
        row, _ = self._row()
        mutations = (
            ("minutesSinceEntry", 999),
            ("barsSinceEntry", 999),
            ("isEntrySnapshot", False),
            ("entryTimeMs", row["entryTimeMs"] - IV15),
            ("entryPrice", -5),
            ("sourceDirection", "SIDEWAYS"),
        )
        for field, value in mutations:
            mutated = copy.deepcopy(row)
            mutated[field] = value
            with self.subTest(field=field), self.assertRaises((TypeError, ValueError)):
                validate_post_entry_feature_record(mutated)

        plan = build_lifecycle_plan("L45", "TESTUSDT", "LONG", ENTRY, 100.0, DEFAULT_POST_ENTRY_CONFIG)
        from post_entry_research.scheduler import get_due_snapshot_obligations
        repo = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
        repo.register_plan(plan)
        obligation = [x for x in get_due_snapshot_obligations(repo, ENTRY + 45 * 60_000) if x.analysis_time_ms == ENTRY + 45 * 60_000][0]
        from post_entry_research.collector import _build_feature_row
        row45, _ = _build_feature_row(
            obligation, observation("TESTUSDT", obligation.analysis_time_ms, market_structure=available_ms_shadow(analysis_time=obligation.analysis_time_ms)),
            observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(),
        )
        self.assertEqual((row45["minutesSinceEntry"], row45["barsSinceEntry"], row45["isEntrySnapshot"]), (45, 3, False))
        validate_post_entry_feature_record(row45)

    def test_latest_closed_bar_enforces_market_semantics(self):
        row, _ = self._row()
        mutators = (
            lambda x: x["latestClosed15mBar"].__setitem__("high", -1),
            lambda x: x["latestClosed15mBar"].update({"high": 90, "low": 110}),
            lambda x: x["latestClosed15mBar"].__setitem__("volume", -10),
            lambda x: x["latestClosed15mBar"].__setitem__("quoteVolume", -10),
            lambda x: x["latestClosed15mBar"].update({"open": 101, "high": 100}),
            lambda x: x["latestClosed15mBar"].update({"close": 99, "low": 100}),
        )
        for index, mutate in enumerate(mutators):
            mutated = copy.deepcopy(row)
            mutate(mutated)
            with self.subTest(index=index), self.assertRaises((TypeError, ValueError)):
                validate_post_entry_feature_record(mutated)

    def test_latest_closed_bar_and_feature_core_must_describe_same_candle(self):
        row, _ = self._row()
        mutations = (
            lambda x: x["latestClosed15mBar"].__setitem__("high", 120.24),
            lambda x: x["latestClosed15mBar"].__setitem__("close", 100.1),
            lambda x: x["latestClosed15mBar"].__setitem__("openTimeMs", x["latestClosed15mBar"]["openTimeMs"] - IV15),
            lambda x: x["latestClosed15mBar"].__setitem__("closeTimeMs", x["latestClosed15mBar"]["closeTimeMs"] - 1),
        )
        for index, mutate in enumerate(mutations):
            mutated = copy.deepcopy(row)
            mutate(mutated)
            with self.subTest(index=index), self.assertRaises(ValueError):
                validate_post_entry_feature_record(mutated)

    def test_threshold_membership_is_rederived_from_price_change(self):
        row, _ = self._row()
        expected = evaluate_snapshot_threshold_membership(row["features"]["priceChange1hPct"])
        self.assertEqual(row["thresholdMembership"], expected)
        for key in expected:
            mutated = copy.deepcopy(row)
            mutated["thresholdMembership"][key] = not bool(expected[key])
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_post_entry_feature_record(mutated)


    def test_persisted_scanner_eligibility_contract_is_strict(self):
        row, _ = self._row()
        validate_snapshot_scanner_eligibility(row["scannerEligibilityAtTime"])

        mutations = (
            lambda x: x["scannerEligibilityAtTime"].__setitem__(
                "passesCommonFilters", not x["scannerEligibilityAtTime"]["passesCommonFilters"]
            ),
            lambda x: x["scannerEligibilityAtTime"].__setitem__("eligibilityProvenance", "GARBAGE"),
            lambda x: x["scannerEligibilityAtTime"].__setitem__("extra", 123),
        )
        for index, mutate in enumerate(mutations):
            mutated = copy.deepcopy(row)
            mutate(mutated)
            with self.subTest(index=index), self.assertRaises((TypeError, ValueError)):
                validate_post_entry_feature_record(mutated)

        impossible = copy.deepcopy(row)
        impossible["scannerEligibilityAtTime"].update({
            "passesPriceGate": False,
            "passesRvolGate": False,
            "passesNormalizedMoveGate": False,
            "oiWindowUsable": False,
            "passesCommonFilters": True,
        })
        with self.assertRaises(ValueError):
            validate_post_entry_feature_record(impossible)

        true_with_reason = copy.deepcopy(row)
        true_with_reason["scannerEligibilityAtTime"]["passesCommonFilters"] = True
        true_with_reason["scannerEligibilityAtTime"]["rejectionReasons"] = ["RVOL_BELOW_MIN"]
        with self.assertRaises(ValueError):
            validate_post_entry_feature_record(true_with_reason)

    def test_standalone_market_structure_summary_shape_is_strict(self):
        row, _ = self._row()
        validate_post_entry_feature_record(row)
        for summary in (
            {"status": "AVAILABLE"},
            {**copy.deepcopy(row["marketStructureSummary"]), "extra": 1},
        ):
            mutated = copy.deepcopy(row)
            mutated["marketStructureSummary"] = summary
            with self.assertRaises((TypeError, ValueError)):
                validate_post_entry_feature_record(mutated)


class MarketStructureArtifactHardeningTest(unittest.TestCase):
    def _raw(self):
        shadow = available_ms_shadow()
        raw = build_market_structure_raw_record(
            symbol="TESTUSDT", analysis_time_ms=ENTRY, shadow=shadow,
            config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(),
        )
        self.assertIsNotNone(raw)
        return raw

    def test_raw_contract_binds_ref_and_envelope_to_payload(self):
        raw = self._raw()
        validate_market_structure_raw_record(raw)
        for mutator in (
            lambda x: x.__setitem__("marketStructureRef", "MS:WRONG"),
            lambda x: x.__setitem__("configHash", "wrong"),
            lambda x: x.__setitem__("engineVersion", "wrong"),
            lambda x: x.__setitem__("status", "GARBAGE"),
        ):
            mutated = copy.deepcopy(raw)
            mutator(mutated)
            with self.assertRaises(ValueError):
                validate_market_structure_raw_record(mutated)

    def test_raw_store_idempotent_conflict_and_corruption(self):
        raw = self._raw()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME
            store = PostEntryMarketStructureArtifactStore(path, validator=validate_market_structure_raw_record)
            self.assertEqual(store.append_if_absent(raw), "WRITTEN")
            self.assertEqual(store.append_if_absent(copy.deepcopy(raw)), "ALREADY_WRITTEN")
            different = copy.deepcopy(raw)
            different["data"]["summary"]["semantic"]["15m"][
                "referenceAtr"
            ] += 0.01
            with self.assertRaises(ArtifactIdentityConflict):
                store.append_if_absent(different)
            path.write_text(path.read_text() + "{broken\n", encoding="utf-8")
            with self.assertRaises(PostEntryArtifactCorruptionError):
                PostEntryMarketStructureArtifactStore(path, validator=validate_market_structure_raw_record)

    def test_raw_market_structure_is_current_time_safe(self):
        raw = self._raw()
        self.assertEqual(raw["data"]["analysisTimeMs"], ENTRY)
        coverage = raw["data"].get("historyCoverageThroughMs")
        if coverage is not None:
            self.assertLessEqual(coverage, ENTRY)
        for timeframe in ("15m", "1h"):
            imbalance = raw["data"]["summary"]["semantic"][timeframe]["imbalance"]
            for field in ("nearestBullishFvg", "nearestBearishFvg"):
                fvg = imbalance.get(field)
                if fvg is not None and fvg.get("availableAtMs") is not None:
                    self.assertLessEqual(fvg["availableAtMs"], ENTRY)
                if fvg is not None and fvg.get("originAnchorPivotTimeMs") is not None:
                    self.assertLessEqual(fvg["originAnchorPivotTimeMs"], ENTRY)


    def test_raw_market_structure_persisted_temporal_fields_cannot_exceed_analysis_time(self):
        raw = self._raw()
        mutations = [
            lambda x: x["data"].__setitem__("historyCoverageThroughMs", ENTRY + 1),
        ]
        for timeframe in ("15m", "1h"):
            for field in ("nearestBullishFvg", "nearestBearishFvg"):
                imbalance = raw["data"]["summary"]["semantic"][timeframe]["imbalance"]
                if imbalance.get(field) is not None:
                    mutations.extend([
                        lambda x, tf=timeframe, f=field: x["data"]["summary"]["semantic"][tf]["imbalance"][f].__setitem__("availableAtMs", ENTRY + 1),
                        lambda x, tf=timeframe, f=field: x["data"]["summary"]["semantic"][tf]["imbalance"][f].__setitem__("originAnchorPivotTimeMs", ENTRY + 1),
                    ])
        for index, mutate in enumerate(mutations):
            mutated = copy.deepcopy(raw)
            mutate(mutated)
            with self.subTest(index=index), self.assertRaises((TypeError, ValueError)):
                validate_market_structure_raw_record(mutated)

        mutated = copy.deepcopy(raw)
        mutated["data"]["historyCoverageThroughMs"] = ENTRY + 1
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME
            path.write_text(json.dumps(mutated, sort_keys=True) + "\n", encoding="utf-8")
            with self.assertRaises(PostEntryArtifactCorruptionError):
                PostEntryMarketStructureArtifactStore(path, validator=validate_market_structure_raw_record)


    def test_compact_raw_rejects_unbounded_event_state_injection(self):
        raw = self._raw()
        mutated = copy.deepcopy(raw)
        mutated["data"]["timeframes"] = {
            "15m": {"pivots": [{"pivot_time_ms": 3000, "confirmed_at_ms": 2000}]}
        }
        with self.assertRaises(ValueError):
            validate_market_structure_raw_record(mutated)

    def test_raw_market_structure_metadata_types_are_strict(self):
        raw = self._raw()
        mutated = copy.deepcopy(raw)
        mutated["qualityReasons"] = "oops"
        with self.assertRaises(TypeError):
            validate_market_structure_raw_record(mutated)
        mutated = copy.deepcopy(raw)
        mutated["error"] = {"bad": 1}
        with self.assertRaises(TypeError):
            validate_market_structure_raw_record(mutated)



class CollectorFailureOrderingHardeningTest(unittest.TestCase):
    def _state(self, tmp, repo):
        store = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
        store.save(repo)
        return store

    def test_invalid_provider_core_never_acks(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = self._state(tmp, repo)
            bad = observation("TESTUSDT", ENTRY)
            bad["featureCore"]["analysisPrice"] = -1
            provider = PostEntryMarketDataProvider(lambda s, t: bad)
            with self.assertRaises(ValueError):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[], provider=provider,
                    run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                    thresholds=thresholds(), request_counts={},
                )
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())
            self.assertFalse((Path(tmp) / FEATURE_PATH_FILENAME).exists())

    def test_feature_write_failure_occurs_before_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = self._state(tmp, repo)
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            with patch(
                "post_entry_research.collector.PostEntryFeatureArtifactStore.append_if_absent",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    run_post_entry_collection_pass(
                        repository=repo, state_store=state, timeline=[], provider=provider,
                        run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                        thresholds=thresholds(), request_counts={},
                    )
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())

    def test_raw_ms_write_failure_occurs_before_feature_and_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = self._state(tmp, repo)
            obs = observation("TESTUSDT", ENTRY, market_structure=available_ms_shadow())
            provider = PostEntryMarketDataProvider(lambda s, t: obs)
            with patch(
                "post_entry_research.collector.PostEntryMarketStructureArtifactStore.append_if_absent",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    run_post_entry_collection_pass(
                        repository=repo, state_store=state, timeline=[], provider=provider,
                        run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                        thresholds=thresholds(), request_counts={},
                    )
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())
            self.assertFalse((Path(tmp) / FEATURE_PATH_FILENAME).exists())

    def test_existing_feature_with_missing_ms_ref_is_hard_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = self._state(tmp, repo)
            provider = PostEntryMarketDataProvider(
                lambda s, t: observation(s, t, market_structure=available_ms_shadow())
            )
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            # Simulate crash-recovery state: feature is durable, tracker ACK was not.
            pending = repository_with_tracker()
            state.save(pending)
            (Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME).unlink()
            loaded = state.load()
            with self.assertRaises(PostEntryCollectionIntegrityError):
                run_post_entry_collection_pass(
                    repository=loaded, state_store=state, timeline=[], provider=provider,
                    run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                    thresholds=thresholds(), request_counts={},
                )

    def test_same_symbol_time_two_lifecycle_share_one_raw_ms_record_and_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker("A", "BTCUSDT", ENTRY)
            repo.register_plan(build_lifecycle_plan(
                "B", "BTCUSDT", "LONG", ENTRY, 101.0, DEFAULT_POST_ENTRY_CONFIG
            ))
            state = self._state(tmp, repo)
            calls = []
            provider = PostEntryMarketDataProvider(
                lambda s, t: calls.append((s, t)) or observation(
                    s, t, market_structure=available_ms_shadow(s, t)
                )
            )
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            rows = [json.loads(x) for x in (Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()]
            raw_rows = [json.loads(x) for x in (Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME).read_text().splitlines()]
            self.assertEqual(calls, [("BTCUSDT", ENTRY)])
            self.assertEqual(len(rows), 2)
            self.assertEqual(len(raw_rows), 1)
            self.assertEqual(rows[0]["marketStructureRef"], rows[1]["marketStructureRef"])

    def test_compact_market_structure_summary_must_match_raw_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = self._state(tmp, repo)
            provider = PostEntryMarketDataProvider(
                lambda s, t: observation(s, t, market_structure=available_ms_shadow(s, t))
            )
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            feature_path = Path(tmp) / FEATURE_PATH_FILENAME
            row = json.loads(feature_path.read_text(encoding="utf-8").splitlines()[0])
            current = row["marketStructureSummary"]["1h"].get("insideResistance")
            row["marketStructureSummary"]["1h"]["insideResistance"] = (
                not current if isinstance(current, bool) else True
            )
            # The row remains locally well-formed; the cross-artifact reconciliation
            # must catch that its compact summary no longer matches the raw ref.
            validate_post_entry_feature_record(row)
            feature_path.write_text(json.dumps(row, sort_keys=True) + "\n", encoding="utf-8")
            with self.assertRaises(PostEntryCollectionIntegrityError):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[], provider=provider,
                    run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                    thresholds=thresholds(), request_counts={},
                )

    def test_as_of_before_tail_end_leaves_tracker_active_without_fake_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = self._state(tmp, repo)
            calls = []
            provider = PostEntryMarketDataProvider(
                lambda s, t: calls.append(t) or observation(s, t)
            )
            summary = run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY + 45 * 60_000,
                thresholds=thresholds(), request_counts={},
            )
            self.assertEqual(calls, [ENTRY + x * IV15 for x in range(4)])
            self.assertEqual(repo.get("L1").status, TRACKER_ACTIVE)
            self.assertTrue(summary["tailReplayRequired"])
            self.assertEqual(summary["writtenSnapshotCount"], 4)


class PointAcquisitionQualityHardeningTest(unittest.TestCase):
    def setUp(self):
        self.c15 = series(200, IV15, ENTRY, 100.0, 0.01)
        self.c1 = series(200, IV1H, ENTRY, 90.0, 0.02)

    def _run(self, *, oi=None, funding=0.0, spot=(None, "NO_SPOT_PAIR", 0), spot_symbols=None):
        with patch("main.get_futures_klines", side_effect=lambda symbol, interval, limit, cutoff, historical=False: self.c15 if interval == "15m" else self.c1), \
             patch("main.get_open_interest_history", return_value=oi or oi_series()), \
             patch("main.get_historical_funding_rate", return_value=funding), \
             patch("main.spot_confirmation", return_value=spot):
            return main.build_post_entry_point_in_time_observation(
                "TESTUSDT", ENTRY, spot_symbols=set() if spot_symbols is None else spot_symbols
            )

    def test_70m_oi_window_is_partial(self):
        result = self._run(oi=oi_series(minutes=70))
        self.assertEqual(result["dataQuality"], "PARTIAL")
        self.assertFalse(result["featureCore"]["oiChangeAvailable"])
        self.assertIsNone(result["featureCore"]["openInterestChange1hPct"])
        self.assertIn("OI_WINDOW_MISALIGNED", result["qualityReasons"])

    def test_no_spot_pair_is_not_a_data_failure(self):
        result = self._run()
        self.assertEqual(result["featureCore"]["spotDataQuality"], "NOT_APPLICABLE")
        self.assertFalse(result["featureCore"]["spotDataAvailable"])
        self.assertFalse(result["featureCore"]["spotPairAvailable"])
        self.assertFalse(result["featureCore"]["spotObservationAvailable"])
        self.assertEqual(result["featureCore"]["spotUnavailableReason"], "NO_SPOT_PAIR")
        self.assertEqual(result["featureCore"]["spotContextState"], "SPOT_UNKNOWN")
        self.assertNotIn("SPOT_DATA_UNAVAILABLE", result["qualityReasons"])
        self.assertEqual(result["dataQuality"], "COMPLETE")

    def test_spot_unavailable_is_partial(self):
        result = self._run(spot=(None, "UNAVAILABLE", 0), spot_symbols={"TESTUSDT"})
        self.assertEqual(result["dataQuality"], "PARTIAL")
        self.assertFalse(result["featureCore"]["spotDataAvailable"])
        self.assertIn("spotRvol15m", result["missingFeatures"])

    def test_funding_unavailable_is_partial(self):
        result = self._run(funding=None)
        self.assertEqual(result["dataQuality"], "PARTIAL")
        self.assertFalse(result["featureCore"]["fundingDataAvailable"])
        self.assertIsNone(result["featureCore"]["fundingRatePct"])


class BatchEndToEndStage4Test(unittest.TestCase):
    def test_one_point_legacy_scan_then_separate_collection_creates_17_rows(self):
        # The scan phase is one point only. T0 reuses its timeline observation
        # without a market request; the remaining 16 obligations are fetched in
        # the separate Stage-4 pass.
        server = ENTRY + 8 * 60 * 60_000
        context = main.build_batch_analysis_context(
            datetime.fromtimestamp(ENTRY / 1000, timezone.utc).isoformat(),
            datetime.fromtimestamp(ENTRY / 1000, timezone.utc).isoformat(),
            "15m", "UTC", server,
        )
        matched = timeline_result()
        matched["signalId"] = None
        matched["signalEvent"] = "HISTORICAL_SNAPSHOT"
        snapshot = {
            "analysisContext": {}, "summary": {"matchedSymbols": 1},
            "rejectionSummary": {}, "results": [matched],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }
        point_calls = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.get_json") as network, \
                 patch("main.run_historical_snapshot", return_value=copy.deepcopy(snapshot)) as scan, \
                 patch("main.evaluate_historical_outcomes_with_workers", side_effect=lambda signals, *a, **k: main.historical_outcome_summary(signals)), \
                 patch("main.evaluate_outcome_record_sets", return_value=None), \
                 patch("main.get_evaluation_candles", return_value=[]), \
                 patch("main.build_mfe_path_analysis", return_value=None), \
                 patch("main.get_market_structure_backtest_history", return_value={"15m": [], "1h": []}), \
                 patch("main.run_pre_entry_market_context_artifacts", return_value={"status": "COMPLETE"}), \
                 patch("main.run_post_entry_phase4_v1_micro_artifacts", return_value={"status": "COMPLETE"}), \
                 patch("main.run_post_entry_phase5_v1_execution_labels", return_value={"status": "COMPLETE"}), \
                 patch("main.run_micro_reversal_research_pass", return_value={}), \
                 patch("main.run_q10_reversal_native_artifacts", return_value={"status": "COMPLETE"}), \
                 patch("main.run_phase8_genesis_sr_provenance_artifacts", return_value={"status": "COMPLETE"}), \
                 patch("main.run_phase11_quality_missingness_attestation", return_value={"status": "COMPLETE"}), \
                 patch("main.get_micro_reversal_5m_klines", return_value=[]) as universal_5m, \
                 patch("main.build_post_entry_point_in_time_observation", side_effect=lambda s, t, **k: point_calls.append((s, t)) or observation(s, t)):
                code = main.run_batch_historical(
                    context, enable_tp_sl=False, parallel_profile="P0",
                    post_entry_cache_mode="shadow",
                )
            network.assert_not_called()
            universal_5m.assert_called_once()
            self.assertEqual(code, 0)
            self.assertEqual(scan.call_count, 1)
            # T0 preserves the scanner decision while refetching missing OHLC/OI.
            self.assertEqual(len(point_calls), 17)
            run_dir = next(root.iterdir())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            finalization_stages = list(metadata["finalization"]["stages"])
            self.assertLess(
                finalization_stages.index("PRE_ENTRY_MARKET_CONTEXT"),
                finalization_stages.index("POST_ENTRY_V1_MICRO_1M"),
            )
            rows = read_jsonl_rows(run_dir / FEATURE_PATH_FILENAME)
            self.assertEqual(len(rows), 17)
            self.assertEqual(len({row["pathSnapshotId"] for row in rows}), 17)
            self.assertEqual(rows[0]["observationSource"], OBSERVATION_TIMELINE_REUSE)
            self.assertEqual([row["minutesSinceEntry"] for row in rows], list(range(0, 241, 15)))
            state = json.loads((run_dir / main.POST_ENTRY_TRACKER_STATE_FILENAME).read_text())
            tracker = next(iter(state["trackers"].values()))
            self.assertEqual(tracker["status"], TRACKER_COMPLETED)
            self.assertEqual(len(tracker["completedSnapshotTimesMs"]), 17)
            summary = json.loads((run_dir / COLLECTION_SUMMARY_FILENAME).read_text())
            self.assertEqual(summary["writtenSnapshotCount"], 17)
            self.assertEqual(summary["timelineReuseCount"], 1)
            self.assertEqual(summary["pointInTimeFetchCount"], 16)
            self.assertEqual(summary["timelineEnrichmentFetchCount"], 1)
            self.assertTrue(artifact_exists(run_dir / "post_entry_derived_path.jsonl"))
            self.assertTrue((run_dir / "post_entry_derived_summary.json").exists())
            self.assertTrue(artifact_exists(run_dir / "post_entry_future_labels.jsonl"))
            self.assertTrue((run_dir / "post_entry_future_labels_summary.json").exists())
            self.assertTrue(artifact_exists(run_dir / "canonical_lifecycle_outcomes.jsonl"))
            canonical_summary = json.loads((run_dir / "canonical_lifecycle_outcomes_summary.json").read_text())
            self.assertEqual(canonical_summary["persistedRecordCount"], 6)
            self.assertEqual(canonical_summary["apiRequestCount"], 0)
            self.assertTrue(artifact_exists(run_dir / "universal_5m" / "universal_5m_path.jsonl"))
            universal_summary = json.loads((run_dir / "universal_5m" / "universal_5m_summary.json").read_text())
            self.assertEqual(universal_summary["trackerLifecycleCount"], 1)
            self.assertEqual(universal_summary["stage4LifecycleCount"], 1)
            self.assertEqual(universal_summary["universalLifecycleCount"], 1)
            self.assertEqual(universal_summary["plannedRowCount"], 49)
            self.assertEqual(universal_summary["persistedRowCount"], 49)
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["status"], "COMPLETED")
            stage4_record = metadata["finalization"]["stages"][
                "POST_ENTRY_STAGE_4"
            ]
            self.assertEqual(stage4_record["status"], "COMPLETED")
            finalization_stage_names = list(metadata["finalization"]["stages"])
            self.assertLess(finalization_stage_names.index("POST_ENTRY_STAGE_4"), finalization_stage_names.index("POST_ENTRY_UNIVERSAL_5M"))
            self.assertLess(finalization_stage_names.index("POST_ENTRY_UNIVERSAL_5M"), finalization_stage_names.index("POST_ENTRY_STAGE_5"))
            self.assertLess(finalization_stage_names.index("POST_ENTRY_STAGE_5"), finalization_stage_names.index("POST_ENTRY_STAGE_6"))
            self.assertLess(finalization_stage_names.index("POST_ENTRY_STAGE_6"), finalization_stage_names.index("POST_ENTRY_V1_EXECUTION_LABELS"))
            self.assertLess(finalization_stage_names.index("MICRO_REVERSAL"), finalization_stage_names.index("Q10_REVERSAL_NATIVE"))
            self.assertLess(finalization_stage_names.index("Q10_REVERSAL_NATIVE"), finalization_stage_names.index("GENESIS_SR_PROVENANCE"))
            self.assertEqual(
                metadata["finalization"]["stages"]["POST_ENTRY_UNIVERSAL_5M"]["status"],
                "COMPLETED",
            )
            self.assertGreaterEqual(stage4_record["durationSeconds"], 0)
            benchmark = json.loads(
                (run_dir / "parallel_benchmark.json").read_text()
            )
            self.assertEqual(
                benchmark["postEntryCollectionDurationSeconds"],
                stage4_record["durationSeconds"],
            )
            self.assertEqual(
                metadata["finalization"]["stages"]["POST_ENTRY_STAGE_6"]["status"],
                "COMPLETED",
            )
            self.assertTrue(
                metadata["finalization"]["stages"]["PHASE_0_ARTIFACT_SEAL"]["result"]["phase1Universal5mAdded"]
            )

    def test_incomplete_stage4_coverage_cannot_finalize_run(self):
        from post_entry_research.acquisition import (
            PostEntryCollectionIrrecoverableError,
        )

        server = ENTRY + 8 * 60 * 60_000
        context = main.build_batch_analysis_context(
            datetime.fromtimestamp(ENTRY / 1000, timezone.utc).isoformat(),
            datetime.fromtimestamp(ENTRY / 1000, timezone.utc).isoformat(),
            "15m", "UTC", server,
        )
        matched = timeline_result()
        matched["signalId"] = None
        matched["signalEvent"] = "HISTORICAL_SNAPSHOT"
        snapshot = {
            "analysisContext": {}, "summary": {"matchedSymbols": 1},
            "rejectionSummary": {}, "results": [matched],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }

        def point_observation(symbol, analysis_time, **_kwargs):
            if analysis_time == ENTRY:
                return observation(symbol, analysis_time)
            raise PostEntryCollectionIrrecoverableError("history unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            with patch("main.BACKTEST_RUNS_PATH", root), \
                 patch("main.get_exchange_symbols", return_value=[]), \
                 patch("main.get_spot_symbols", return_value=set()), \
                 patch("main.get_json") as network, \
                 patch("main.run_historical_snapshot", return_value=copy.deepcopy(snapshot)), \
                 patch("main.evaluate_historical_outcomes_with_workers", side_effect=lambda signals, *a, **k: main.historical_outcome_summary(signals)), \
                 patch("main.evaluate_outcome_record_sets", return_value=None), \
                 patch("main.get_evaluation_candles", return_value=[]), \
                 patch("main.build_mfe_path_analysis", return_value=None), \
                 patch("main.run_movement_viability", return_value={}), \
                 patch("main.run_pre_entry_market_context_artifacts", return_value={"status": "COMPLETE"}), \
                 patch("main.get_market_structure_backtest_history", return_value={"15m": [], "1h": []}), \
                 patch("main.build_post_entry_point_in_time_observation", side_effect=point_observation):
                with self.assertRaisesRegex(RuntimeError, "written=1/17"):
                    main.run_batch_historical(
                        context, enable_tp_sl=False, post_entry_cache_mode="shadow"
                    )
                run_dir = next(root.iterdir())
                with self.assertRaisesRegex(
                    ValueError, "resume sırasında post-entry collection kapatılamaz"
                ):
                    main.run_batch_historical(
                        context, resume_directory=run_dir, enable_tp_sl=False,
                        enable_post_entry_collection=False,
                    )
                with self.assertRaisesRegex(
                    ValueError, "SCAN_ONLY benchmark kapsamına geçirilemez"
                ):
                    main.run_batch_historical(
                        context, resume_directory=run_dir, enable_tp_sl=False,
                        benchmark_scope=main.BENCHMARK_SCAN_ONLY,
                    )
            network.assert_not_called()
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["status"], "FINALIZATION_FAILED")
            self.assertEqual(
                metadata["finalization"]["currentStage"], "POST_ENTRY_STAGE_4"
            )
            self.assertFalse((run_dir / "post_entry_derived_path.jsonl").exists())
            self.assertFalse((run_dir / "post_entry_future_labels.jsonl").exists())


class AdditionalStage4MatrixTest(unittest.TestCase):
    def test_direct_fallback_rejects_stale_or_gapped_closed_history(self):
        stale_15m = series(200, IV15, ENTRY - IV15, 100.0, 0.01)
        stale_1h = series(200, IV1H, ENTRY - IV1H, 90.0, 0.02)
        with patch(
            "main.get_futures_klines",
            side_effect=lambda s, i, l, c, historical=False: (
                stale_15m if i == "15m" else stale_1h
            ),
        ):
            with self.assertRaisesRegex(
                PostEntryCollectionIrrecoverableError, "kesintisiz değil"
            ):
                main.build_post_entry_point_in_time_observation(
                    "TESTUSDT", ENTRY, spot_symbols=set()
                )

    def test_future_1h_candle_is_rejected_by_point_acquisition(self):
        c15 = series(200, IV15, ENTRY, 100.0, 0.01)
        c1 = series(200, IV1H, ENTRY, 90.0, 0.02) + [
            [ENTRY, "100", "101", "99", "100", "10", ENTRY + IV1H - 1, "1000", "0", "0", "550"]
        ]
        with patch("main.get_futures_klines", side_effect=lambda s, i, l, c, historical=False: c15 if i == "15m" else c1), \
             patch("main.get_open_interest_history", return_value=oi_series()), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            with self.assertRaisesRegex(ValueError, "1h history future candle"):
                main.build_post_entry_point_in_time_observation("TESTUSDT", ENTRY, spot_symbols=set())

    def test_future_oi_record_is_ignored_not_used(self):
        c15 = series(200, IV15, ENTRY, 100.0, 0.01)
        c1 = series(200, IV1H, ENTRY, 90.0, 0.02)
        oi = oi_series() + [{
            "timestamp": ENTRY + 15 * 60_000,
            "sumOpenInterest": "9999", "sumOpenInterestValue": "99999",
        }]
        with patch("main.get_futures_klines", side_effect=lambda s, i, l, c, historical=False: c15 if i == "15m" else c1), \
             patch("main.get_open_interest_history", return_value=oi), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            result = main.build_post_entry_point_in_time_observation("TESTUSDT", ENTRY, spot_symbols=set())
        self.assertEqual(result["featureCore"]["openInterestLatestTimestamp"], ENTRY)
        self.assertNotEqual(result["featureCore"]["openInterestLatest"], 9999.0)

    def test_irrecoverable_acquisition_marks_tracker_incomplete_without_row(self):
        from post_entry_research.acquisition import PostEntryCollectionIrrecoverableError
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
            state.save(repo)
            provider = PostEntryMarketDataProvider(
                lambda s, t: (_ for _ in ()).throw(PostEntryCollectionIrrecoverableError("no history"))
            )
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            tracker = repo.get("L1")
            self.assertEqual(tracker.status, "INCOMPLETE")
            self.assertFalse((Path(tmp) / FEATURE_PATH_FILENAME).exists())

    def test_irrecoverable_earlier_point_suppresses_inflight_later_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = PostEntryTrackerStateStore(
                Path(tmp) / "post_entry_tracker_state.json"
            )
            state.save(repo)

            def acquire(symbol, analysis_time):
                if analysis_time == ENTRY:
                    raise PostEntryCollectionIrrecoverableError("no history")
                return observation(
                    symbol, analysis_time,
                    market_structure=available_ms_shadow(symbol, analysis_time),
                )

            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[],
                provider=PostEntryMarketDataProvider(acquire), run_dir=tmp,
                scan_end_ms=ENTRY, collection_as_of_ms=ENTRY + IV15,
                thresholds=thresholds(), request_counts={}, max_workers=2,
            )
            self.assertEqual(repo.get("L1").status, "INCOMPLETE")
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())
            feature_path = Path(tmp) / FEATURE_PATH_FILENAME
            self.assertFalse(feature_path.exists())

    def test_irrecoverable_rejects_preexisting_later_crash_window_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            obligation = next(
                item for item in __import__(
                    "post_entry_research.scheduler",
                    fromlist=["get_due_snapshot_obligations"],
                ).get_due_snapshot_obligations(repo, ENTRY + IV15)
                if item.analysis_time_ms == ENTRY + IV15
            )
            from post_entry_research.collector import _build_feature_row
            row, _ = _build_feature_row(
                obligation, observation("TESTUSDT", ENTRY + IV15),
                observation_source="POINT_IN_TIME_FETCH",
                thresholds=thresholds(),
            )
            PostEntryFeatureArtifactStore(
                Path(tmp) / FEATURE_PATH_FILENAME,
                validator=validate_post_entry_feature_record,
            ).append_if_absent(row)
            state = PostEntryTrackerStateStore(
                Path(tmp) / "post_entry_tracker_state.json"
            )
            state.save(repo)
            provider = PostEntryMarketDataProvider(
                lambda s, t: (_ for _ in ()).throw(
                    PostEntryCollectionIrrecoverableError("missing T0")
                )
            )
            with self.assertRaisesRegex(
                PostEntryCollectionIntegrityError, "ACK'siz feature"
            ):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[],
                    provider=provider, run_dir=tmp, scan_end_ms=ENTRY,
                    collection_as_of_ms=ENTRY + IV15,
                    thresholds=thresholds(), request_counts={},
                )

    def test_raw_written_feature_failure_resume_reuses_raw_then_acks(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
            state.save(repo)
            provider = PostEntryMarketDataProvider(
                lambda s, t: observation(s, t, market_structure=available_ms_shadow(s, t))
            )
            original = PostEntryFeatureArtifactStore.append_if_absent
            with patch(
                "post_entry_research.collector.PostEntryFeatureArtifactStore.append_if_absent",
                side_effect=OSError("crash"),
            ):
                with self.assertRaises(OSError):
                    run_post_entry_collection_pass(
                        repository=repo, state_store=state, timeline=[], provider=provider,
                        run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                        thresholds=thresholds(), request_counts={},
                    )
            self.assertTrue((Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME).exists())
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())
            # Persisted state remains pending; resume must dedupe raw MS then write feature/ACK.
            loaded = state.load()
            run_post_entry_collection_pass(
                repository=loaded, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            self.assertEqual(loaded.get("L1").completed_snapshot_times_ms, (ENTRY,))
            self.assertEqual(len((Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME).read_text().splitlines()), 1)
            self.assertEqual(len((Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()), 1)

    def test_summary_artifact_bytes_and_quality_counts_are_real(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker()
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
            state.save(repo)
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t, partial=True))
            summary = run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={"postEntry15mRequestCount": 1},
            )
            self.assertEqual(summary["partialSnapshotCount"], 1)
            self.assertEqual(summary["completeSnapshotCount"], 0)
            self.assertGreater(summary["artifactBytes"]["featurePath"], 0)
            self.assertEqual(summary["requestCountsByFamily"]["postEntry15mRequestCount"], 1)

    def test_same_symbol_different_entry_identity_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker("A", "BTCUSDT", ENTRY)
            repo.register_plan(build_lifecycle_plan(
                "B", "BTCUSDT", "LONG", ENTRY, 105.0, DEFAULT_POST_ENTRY_CONFIG
            ))
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json")
            state.save(repo)
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider,
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            rows = [json.loads(x) for x in (Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()]
            by_lifecycle = {row["lifecycleId"]: row for row in rows}
            self.assertEqual(by_lifecycle["A"]["entryPrice"], 100.0)
            self.assertEqual(by_lifecycle["B"]["entryPrice"], 105.0)
            self.assertNotEqual(by_lifecycle["A"]["pathSnapshotId"], by_lifecycle["B"]["pathSnapshotId"])

    def test_due_processing_order_is_time_symbol_lifecycle_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker("Z", "ZZZUSDT", ENTRY)
            repo.register_plan(build_lifecycle_plan("A", "AAAUSDT", "LONG", ENTRY, 100, DEFAULT_POST_ENTRY_CONFIG))
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            calls = []
            provider = PostEntryMarketDataProvider(lambda s, t: calls.append((t, s)) or observation(s, t))
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=provider, run_dir=tmp,
                scan_end_ms=ENTRY, collection_as_of_ms=ENTRY + IV15, thresholds=thresholds(), request_counts={},
            )
            self.assertEqual(calls, [
                (ENTRY, "AAAUSDT"), (ENTRY, "ZZZUSDT"),
                (ENTRY + IV15, "AAAUSDT"), (ENTRY + IV15, "ZZZUSDT"),
            ])

    def test_point_fetch_feature_core_and_legacy_scanner_share_raw_values(self):
        from test_main import DeferredExpensiveRequestsTest
        h = DeferredExpensiveRequestsTest(); h.setUp()
        try:
            c30 = h.candles()
            c30_start = h.context.effective_time_ms - len(c30) * IV15
            for index, candle in enumerate(c30):
                candle[0] = c30_start + index * IV15
                candle[6] = int(candle[0]) + IV15 - 1
            older = series(170, IV15, int(c30[0][0]), 90.0, 0.01)
            c15 = older + c30
            hourly_boundary = h.context.effective_time_ms - (
                h.context.effective_time_ms % IV1H
            )
            c1 = series(200, IV1H, hourly_boundary, 90.0, 0.02)
            oi = h.oi(c30)
            def get(symbol, interval, limit, cutoff, historical=False):
                data = c15 if interval == "15m" else c1
                return [x for x in data if int(x[6]) < cutoff]
            with patch("main.get_futures_klines", side_effect=get), \
                 patch("main.calculate_hourly_metrics", return_value=h.hourly(1)), \
                 patch("main.get_open_interest_history", return_value=oi), \
                 patch("main.get_historical_funding_rate", return_value=0.0), \
                 patch("main.spot_confirmation", return_value=(2.0, "STRONG", 10)), \
                 patch("main._post_entry_historical_ticker_from_hourly", return_value=h.ticker):
                phase = main.analyze_symbol_phase_1(h.ticker, h.context.effective_time_ms, True, ["hourly"])
                legacy = main.analyze_symbol(
                    h.ticker, {"lastFundingRate": "0"}, h.context.effective_time_ms,
                    "2026-08-05T16:30:00+00:00", {"TESTUSDT"}, historical=True,
                    hourly_klines=["hourly"], phase_1=phase,
                )
                point = main.build_post_entry_point_in_time_observation(
                    "TESTUSDT", h.context.effective_time_ms, spot_symbols={"TESTUSDT"}
                )["featureCore"]
            for field in (
                "priceChange1hPct", "normalizedMove1h", "relativeVolume15m",
                "openInterestChange1hPct", "fundingRatePct", "emaDistanceAtr",
                "breakoutLevel", "spotConfirmation", "positioningScenario",
                "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
            ):
                with self.subTest(field=field):
                    self.assertEqual(point[field], legacy[field])
        finally:
            h.tearDown()

    def test_market_structure_raw_corrupt_jsonl_fails_before_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker(); state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            (Path(tmp) / MARKET_STRUCTURE_RAW_FILENAME).write_text("{broken\n", encoding="utf-8")
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            with self.assertRaises(PostEntryArtifactCorruptionError):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[], provider=provider, run_dir=tmp,
                    scan_end_ms=ENTRY, collection_as_of_ms=ENTRY, thresholds=thresholds(), request_counts={},
                )

    def test_feature_jsonl_corruption_fails_before_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker(); state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            (Path(tmp) / FEATURE_PATH_FILENAME).write_text("{broken\n", encoding="utf-8")
            provider = PostEntryMarketDataProvider(lambda s, t: observation(s, t))
            with self.assertRaises(PostEntryArtifactCorruptionError):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[], provider=provider, run_dir=tmp,
                    scan_end_ms=ENTRY, collection_as_of_ms=ENTRY, thresholds=thresholds(), request_counts={},
                )

    def test_conflict_created_during_fetch_blocks_canonical_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = repository_with_tracker()
            state = PostEntryTrackerStateStore(
                root / "post_entry_tracker_state.json"
            )
            state.save(repo)

            def acquire(symbol, analysis_time):
                (root / "post_entry_feature_path 2.jsonl").write_text(
                    "", encoding="utf-8"
                )
                return observation(symbol, analysis_time)

            with self.assertRaisesRegex(
                RuntimeError, "post_entry_feature_path 2.jsonl"
            ):
                run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[],
                    provider=PostEntryMarketDataProvider(acquire), run_dir=root,
                    scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                    thresholds=thresholds(), request_counts={},
                )
            self.assertEqual(repo.get("L1").completed_snapshot_times_ms, ())
            self.assertFalse((root / FEATURE_PATH_FILENAME).exists())

    def test_scanner_eligibility_misaligned_oi_is_descriptive_false(self):
        from post_entry_research.eligibility import evaluate_snapshot_scanner_eligibility
        value = evaluate_snapshot_scanner_eligibility(
            {"priceChange1hPct": 2.0, "atrPct1h": 1.0,
             "relativeVolume15m": 3.0, "normalizedMove1h": 2.0,
             "oiSampleCount": 5, "openInterestWindowMinutes": 20.0, "oiChangeAvailable": False},
            eligibility_version=main.CANDIDATE_ELIGIBILITY_VERSION,
            min_price_change_1h_pct=1.0, max_price_change_1h_pct=10.0,
            min_atr_pct_1h=1.0,
            min_relative_volume_15m=1.5, min_normalized_move_atr=1.0,
            oi_min_samples=5, oi_window_min_minutes=55, oi_window_max_minutes=65,
        )
        self.assertFalse(value["oiWindowUsable"])
        self.assertFalse(value["passesCommonFilters"])
        self.assertIn("OI_WINDOW_UNUSABLE", value["rejectionReasons"])

    def test_timeline_reuse_row_is_partial_not_fake_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker(); state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            result = timeline_result()
            timeline = [{"effectiveTimeMs": ENTRY, "status": "COMPLETED", "matchedResults": [result]}]
            provider = PostEntryMarketDataProvider(lambda s, t: (_ for _ in ()).throw(AssertionError("provider should not run")))
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=timeline, provider=provider, run_dir=tmp,
                scan_end_ms=ENTRY, collection_as_of_ms=ENTRY, thresholds=thresholds(), request_counts={},
            )
            row = json.loads((Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()[0])
            self.assertEqual(row["observationSource"], "TIMELINE_REUSE")
            self.assertEqual(row["dataQuality"], "PARTIAL")
            self.assertIn("LATEST_CLOSED_15M_BAR_PARTIAL", row["qualityReasons"])
            self.assertEqual(set(row["features"]).intersection(feature_snapshot.FEATURE_SNAPSHOT_FIELDS), feature_snapshot.FEATURE_SNAPSHOT_FIELDS)

    def test_collection_does_not_create_new_trackers(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker(); before = tuple(x.lifecycle_id for x in repo.all())
            state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=PostEntryMarketDataProvider(lambda s,t: observation(s,t)),
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY+240*60_000, thresholds=thresholds(), request_counts={},
            )
            self.assertEqual(tuple(x.lifecycle_id for x in repo.all()), before)

    def test_progress_and_summary_are_separate_research_artifacts(self):
        from post_entry_research.collector import COLLECTION_PROGRESS_FILENAME
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker(); state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[], provider=PostEntryMarketDataProvider(lambda s,t: observation(s,t)),
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY, thresholds=thresholds(), request_counts={},
            )
            progress=json.loads((Path(tmp)/COLLECTION_PROGRESS_FILENAME).read_text())
            summary=json.loads((Path(tmp)/COLLECTION_SUMMARY_FILENAME).read_text())
            self.assertEqual(progress["completedObligations"], 1)
            self.assertEqual(summary["writtenSnapshotCount"], 1)
            self.assertNotIn("signalStatus", progress)
            self.assertNotIn("signalStatus", summary)


    def test_timeline_reuse_eligibility_uses_legacy_matched_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository_with_tracker(); state = PostEntryTrackerStateStore(Path(tmp) / "post_entry_tracker_state.json"); state.save(repo)
            result = timeline_result()
            # The legacy matched row intentionally lacks Stage-2-internal oiSampleCount.
            self.assertNotIn("oiSampleCount", result)
            timeline = [{"effectiveTimeMs": ENTRY, "status": "COMPLETED", "matchedResults": [result]}]
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=timeline,
                provider=PostEntryMarketDataProvider(lambda s,t: (_ for _ in ()).throw(AssertionError("provider should not run"))),
                run_dir=tmp, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                thresholds=thresholds(), request_counts={},
            )
            row = json.loads((Path(tmp) / FEATURE_PATH_FILENAME).read_text().splitlines()[0])
            eligibility = row["scannerEligibilityAtTime"]
            self.assertTrue(eligibility["oiWindowUsable"])
            self.assertTrue(eligibility["passesCommonFilters"])
            self.assertEqual(eligibility["rejectionReasons"], [])
            self.assertEqual(eligibility["eligibilityProvenance"], "LEGACY_MATCHED_RESULT")
            self.assertIn("oiSampleCount", row["missingFeatures"])
            self.assertIn("latestClosed15mBar.open", row["missingFeatures"])

    def test_point_fetch_market_phase_is_deferred_not_fake_ignition(self):
        c15 = series(200, IV15, ENTRY, 100.0, 0.01)
        c1 = series(200, IV1H, ENTRY, 90.0, 0.02)
        with patch("main.get_futures_klines", side_effect=lambda symbol, interval, limit, cutoff, historical=False: c15 if interval == "15m" else c1), \
             patch("main.get_open_interest_history", return_value=oi_series()), \
             patch("main.get_historical_funding_rate", return_value=0.0), \
             patch("main.spot_confirmation", return_value=(None, "NO_SPOT_PAIR", 0)):
            observation_result = main.build_post_entry_point_in_time_observation("TESTUSDT", ENTRY, spot_symbols=set())
        derived = observation_result["derived"]
        self.assertIsNone(derived["marketPhaseCandidate"])
        self.assertIsNone(derived["marketPhase"])
        self.assertIsNone(derived["phaseConfirmationCount"])
        self.assertEqual(derived["marketPhaseReasonCodes"], ["MARKET_PHASE_TEMPORAL_CONTEXT_DEFERRED_TO_STAGE5"])
        self.assertIn("MARKET_PHASE_TEMPORAL_CONTEXT_DEFERRED_TO_STAGE5", observation_result["qualityReasons"])

    def test_default_batch_api_enables_post_entry_collection(self):
        import inspect
        signature = inspect.signature(main.run_batch_historical)
        self.assertIs(signature.parameters["enable_post_entry_collection"].default, True)


class Stage4ExampleFixtureContractTest(unittest.TestCase):
    def test_realistic_stage4_example_fixture_is_frozen(self):
        root = Path(__file__).resolve().parent / "fixtures" / "post_entry_stage4_example_v1"
        metadata = json.loads((root / "fixture_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["fixtureVersion"], "post-entry-stage4-example-v1.2")
        self.assertEqual(metadata["entryTimeMs"], 1785947400000)
        self.assertEqual(metadata["entryTimeUtc"], "2026-08-05T16:30:00+00:00")
        self.assertEqual(metadata["snapshotCount"], 17)
        self.assertEqual(metadata["timelineReuseCount"], 1)
        self.assertEqual(metadata["pointInTimeFetchCount"], 16)
        self.assertEqual(metadata["completeSnapshotCount"], 16)
        self.assertEqual(metadata["partialSnapshotCount"], 1)
        self.assertEqual(metadata["marketStructureRawRecordCount"], 16)
        expected_hashes = {
            "post_entry_collection_progress.json": "72bde579f0e8640a233194703e60eef05e5440cf0835d6c83266e9611b106372",
            "post_entry_collection_summary.json": "88adba1602748c4468857de0e7b5fcc5829b18ee1ac252c4458be5994e0f017a",
            "post_entry_feature_path.jsonl": "7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c",
            "post_entry_market_structure_raw.jsonl": "4043fb1cfed2be259191f86dba5dbef8eabd1bf987e9cabe21e4d87be69fdb31",
            "post_entry_tracker_state.json": "9cdd6d4624a73f18342ad48de689dedf1c26fcc80ed9b5efc928c3beb02b041b",
        }
        self.assertEqual(metadata["fileSha256"], expected_hashes)
        for name, expected in expected_hashes.items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), expected)

        feature_path = root / FEATURE_PATH_FILENAME
        raw_path = root / MARKET_STRUCTURE_RAW_FILENAME
        rows = [json.loads(line) for line in feature_path.read_text(encoding="utf-8").splitlines()]
        raw_rows = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines()]

        # Frozen means semantically valid under the *current* durable contract,
        # not merely byte-stable. Every row is revalidated before Stage 5 can trust it.
        for index, row in enumerate(rows):
            with self.subTest(feature_row=index):
                validate_post_entry_feature_record(row)
        for index, raw_row in enumerate(raw_rows):
            with self.subTest(raw_market_structure_row=index):
                validate_market_structure_raw_record(raw_row)

        feature_store = PostEntryFeatureArtifactStore(
            feature_path, validator=validate_post_entry_feature_record
        )
        raw_store = PostEntryMarketStructureArtifactStore(
            raw_path, validator=validate_market_structure_raw_record
        )
        self.assertEqual(len(feature_store), 17)
        self.assertEqual(len(raw_store), 16)

        self.assertEqual(len(rows), 17)
        self.assertEqual(len({row["pathSnapshotId"] for row in rows}), 17)
        self.assertEqual(rows[0]["observationSource"], "TIMELINE_REUSE")
        self.assertEqual(rows[0]["dataQuality"], "PARTIAL")
        self.assertTrue(all(row["observationSource"] == "POINT_IN_TIME_FETCH" for row in rows[1:]))
        self.assertTrue(all(row["dataQuality"] == "COMPLETE" for row in rows[1:]))

        # T0 has one canonical price/time truth even though full OHLCV is unavailable.
        t0 = rows[0]
        bar = t0["latestClosed15mBar"]
        features = t0["features"]
        self.assertEqual(bar["close"], features["latestClose"])
        self.assertEqual(bar["close"], features["analysisPrice"])
        self.assertEqual(bar["close"], features["currentPrice"])
        self.assertEqual(bar["openTimeMs"], features["signalCandleOpenTime"])
        self.assertEqual(bar["closeTimeMs"], features["signalCandleCloseTime"])
        self.assertIsNone(t0["marketStructureRef"])

        # Every non-null MarketStructure ref must exist and compact summary must
        # be exactly the projection of that raw durable record.
        for row in rows:
            ref = row.get("marketStructureRef")
            if ref is None:
                continue
            raw_record = raw_store.get(ref)
            self.assertIsNotNone(raw_record, ref)
            shadow = {
                "marketStructure": copy.deepcopy(raw_record["data"]),
                "marketStructureStatus": raw_record["status"],
                "marketStructureQualityReasons": copy.deepcopy(raw_record.get("qualityReasons") or []),
                "marketStructureError": raw_record.get("error"),
            }
            self.assertEqual(
                row["marketStructureSummary"],
                build_post_entry_market_structure_summary(shadow),
                ref,
            )

        state = json.loads((root / "post_entry_tracker_state.json").read_text(encoding="utf-8"))
        tracker = state["trackers"]["TESTUSDT-STAGE4"]
        self.assertEqual(tracker["status"], "COMPLETED")
        self.assertEqual(len(tracker["completedSnapshotTimesMs"]), 17)


if __name__ == "__main__":
    unittest.main()
