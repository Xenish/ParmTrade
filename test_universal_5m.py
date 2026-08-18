import copy
import json
import tempfile
import zipfile
import unittest
from pathlib import Path

from post_entry_research.models import build_lifecycle_plan
from post_entry_research.micro_reversal import Closed5mCandle, FIVE_MINUTES_MS
from post_entry_research.running_state import advance_running_state, initialize_running_state
from post_entry_research.artifacts import ArtifactIdentityConflict
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.state_store import PostEntryTrackerStateStore
from artifact_catalog import (
    artifact_exists,
    build_artifact_manifest,
    logical_artifact_sha256,
    read_jsonl_rows,
    seal_completed_run_artifacts,
)
from post_entry_research.universal_5m import (
    EXACT_PATH_EXTREMA,
    NO_NATIVE_5M_OI_SOURCE,
    NO_NATIVE_5M_RVOL_SOURCE,
    OBSERVED_PATH_EXTREMA_WITH_GAPS,
    UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE,
    Universal5mArtifactStore,
    Universal5mIntegrityError,
    build_universal_5m_rows,
    build_universal_5m_summary,
    lifecycle_universe_hash,
    universal_5m_schedule,
    validate_universal_5m_row,
    run_universal_5m_artifacts,
)

FIXTURE = Path(__file__).parent / "fixtures" / "universal_5m_causal_v1.json"
MINUTE_MS = 60_000


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def repository_from_fixture(data):
    tracker = data["tracker"]
    repository = PostEntryTrackerRepository()
    repository.register_plan(build_lifecycle_plan(
        tracker["lifecycleId"], tracker["symbol"], tracker["sourceDirection"],
        tracker["entryTimeMs"], tracker["entryPrice"],
    ))
    return repository


def provider_from_rows(rows):
    calls = []
    def provider(symbol, start, end, as_of):
        calls.append((symbol, start, end, as_of))
        return copy.deepcopy(rows)
    provider.calls = calls
    return provider


class Universal5mTest(unittest.TestCase):
    def setUp(self):
        self.data = load_fixture()
        self.repo = repository_from_fixture(self.data)
        self.entry = self.data["tracker"]["entryTimeMs"]
        self.provider = provider_from_rows(self.data["fiveMinuteCandles"])

    def build(self, *, stage4=None, provider=None):
        return build_universal_5m_rows(
            repository=self.repo,
            stage4_rows=copy.deepcopy(self.data["stage4Rows"] if stage4 is None else stage4),
            provider=provider or self.provider,
            as_of_time_ms=self.entry + 300 * MINUTE_MS,
        )

    def test_schedule_feature_cutoff_and_universe_contract(self):
        rows, metadata = self.build()
        self.assertEqual(len(rows), UNIVERSAL_5M_EXPECTED_ROWS_PER_LIFECYCLE)
        self.assertEqual([row["minutesSinceEntry"] for row in rows], list(range(0, 241, 5)))
        self.assertEqual(universal_5m_schedule(self.entry)[-1], self.entry + 240 * MINUTE_MS)
        self.assertEqual(metadata["trackerLifecycleIds"], metadata["stage4LifecycleIds"])
        self.assertEqual(metadata["requestCount"], 1)
        for row in rows:
            self.assertEqual(row["featureCutoffTimeMs"], row["analysisTimeMs"])
            self.assertLessEqual(row["closed5mBar"]["closeBoundaryMs"], row["featureCutoffTimeMs"])
            self.assertLessEqual(row["latestKnown15mContext"]["sourceAnalysisTimeMs"], row["featureCutoffTimeMs"])
            self.assertLessEqual(row["latestKnown15mContext"]["oiObservedAtMs"], row["featureCutoffTimeMs"])
            self.assertLessEqual(row["breakout5m"]["breakoutReferenceSourceAnalysisTimeMs"], row["featureCutoffTimeMs"])
            validate_universal_5m_row(row)
        summary = build_universal_5m_summary(
            rows, universe_metadata=metadata, stage4_feature_sha256="a" * 64,
        )
        self.assertEqual(summary["trackerLifecycleCount"], 1)
        self.assertEqual(summary["stage4LifecycleCount"], 1)
        self.assertEqual(summary["universalLifecycleCount"], 1)
        self.assertEqual(summary["missingFromUniversal"], [])
        self.assertEqual(summary["unexpectedInUniversal"], [])
        self.assertEqual(summary["lifecycleUniverseHash"], lifecycle_universe_hash(metadata["trackerLifecycleIds"]))
        self.assertEqual(summary["plannedRowCount"], 49)
        self.assertEqual(summary["persistedRowCount"], 49)
        self.assertEqual(summary["observedPriceBarCount"], 49)
        self.assertEqual(summary["missingPriceBarCount"], 0)
        self.assertEqual(summary["completeLifecycleCount"], 1)
        self.assertEqual(summary["lifecycleWithGapCount"], 0)
        self.assertEqual(summary["zeroGapLifecycleRate"], 1.0)
        self.assertEqual(summary["requestCount"], 1)
        for required_key in (
            "expectedRowsPerLifecycle", "plannedRowCount", "persistedRowCount",
            "observedPriceBarCount", "missingPriceBarCount", "completeLifecycleCount",
            "lifecycleWithGapCount", "zeroGapLifecycleRate",
            "stage4ContextCompleteRowCount", "stage4ContextStaleRowCount",
            "oiQualityCounts", "maxStage4ContextAgeMinutes", "maxOiAgeMinutes",
            "requestCount",
        ):
            self.assertIn(required_key, summary)
        self.assertEqual(sum(summary["oiQualityCounts"].values()), 49)

    def test_timestamp_normalizes_both_supported_raw_close_conventions(self):
        raw = copy.deepcopy(self.data["fiveMinuteCandles"][0])
        candle_minus_one = Closed5mCandle.from_raw(raw)
        raw[6] = int(raw[0]) + FIVE_MINUTES_MS
        candle_boundary = Closed5mCandle.from_raw(raw)
        self.assertEqual(candle_minus_one.analysis_time_ms, candle_boundary.analysis_time_ms)
        self.assertEqual(candle_minus_one.close_boundary_ms, candle_boundary.close_boundary_ms)
        raw[6] = int(raw[0]) + FIVE_MINUTES_MS + 1
        with self.assertRaises(ValueError):
            Closed5mCandle.from_raw(raw)

    def test_exact_duplicate_5m_close_boundary_is_rejected(self):
        raw = copy.deepcopy(self.data["fiveMinuteCandles"])
        raw.append(copy.deepcopy(raw[0]))
        with self.assertRaisesRegex(Universal5mIntegrityError, "Duplicate 5m candle"):
            self.build(provider=provider_from_rows(raw))

    def test_conflicting_duplicate_5m_close_boundary_is_rejected(self):
        raw = copy.deepcopy(self.data["fiveMinuteCandles"])
        conflicting = copy.deepcopy(raw[0])
        conflicting[4] = str(float(conflicting[4]) + 0.01)
        raw.append(conflicting)
        with self.assertRaisesRegex(Universal5mIntegrityError, "Aynı 5m close boundary farklı candle içeriyor"):
            self.build(provider=provider_from_rows(raw))

    def test_t0_preentry_extrema_do_not_enter_running_state(self):
        raw = copy.deepcopy(self.data["fiveMinuteCandles"])
        # Candle ending exactly at T0 is pre-entry. Make its extremes absurdly wide.
        for candle in raw:
            if int(candle[0]) + FIVE_MINUTES_MS == self.entry:
                candle[2] = "999.0"
                candle[3] = "1.0"
                break
        rows, _ = self.build(provider=provider_from_rows(raw))
        t0 = rows[0]
        self.assertEqual(t0["currentReturnPct"], 0.0)
        self.assertEqual(t0["runningState"]["runningMfePct"], 0.0)
        self.assertEqual(t0["runningState"]["runningMaePct"], 0.0)
        self.assertEqual(t0["runningState"]["extremaSemantics"], EXACT_PATH_EXTREMA)

    def test_dynamic_delta_primitives_and_native_oi_rvol_null_contract(self):
        rows, _ = self.build()
        t15 = rows[3]
        for key in (
            "rollingReturn1hPct", "momentumDelta5mPctPoints",
            "momentumDelta10mPctPoints", "momentumDelta15mPctPoints",
            "takerBuyShare5mPct", "takerBuyShare5mDelta5mPctPoints",
            "takerBuyShare5mDelta10mPctPoints", "takerBuyShare5mDelta15mPctPoints",
            "signedTakerFlow5mQuote", "cumulativeSignedTakerFlowQuoteSinceEntry",
        ):
            self.assertIsNotNone(t15[key], key)
        for key in ("oiDelta5m", "oiDelta10m", "oiDelta15m", "rvolDelta5m", "rvolDelta10m", "rvolDelta15m"):
            self.assertIsNone(t15[key])
        self.assertEqual(t15["qualityByFamily"]["oiDelta"], "UNAVAILABLE")
        self.assertEqual(t15["qualityByFamily"]["rvolDelta"], "UNAVAILABLE")
        self.assertIn(NO_NATIVE_5M_OI_SOURCE, t15["qualityReasons"])
        self.assertIn(NO_NATIVE_5M_RVOL_SOURCE, t15["qualityReasons"])
        call = self.provider.calls[0]
        self.assertEqual(call[1], self.entry - 65 * MINUTE_MS)
        self.assertEqual(call[2], self.entry + 240 * MINUTE_MS)

    def test_t15_dynamic_delta_primitives_match_exact_fixture_values(self):
        rows, _ = self.build()
        t15 = rows[3]
        self.assertEqual(t15["minutesSinceEntry"], 15)
        expected = {
            "rollingReturn1hPct": 0.599101347978026,
            "momentumDelta5mPctPoints": -0.00029925142257525295,
            "momentumDelta10mPctPoints": -0.0005988019470271055,
            "momentumDelta15mPctPoints": -0.0008986520219744776,
            "takerBuyShare5mPct": 52.0,
            "takerBuyShare5mDelta5mPctPoints": -4.0,
            "takerBuyShare5mDelta10mPctPoints": -3.0,
            "takerBuyShare5mDelta15mPctPoints": -2.0,
            "signedTakerFlow5mQuote": 406.0,
            "cumulativeSignedTakerFlowQuoteSinceEntry": 2635.7999999999993,
        }
        for field, value in expected.items():
            with self.subTest(field=field):
                self.assertEqual(t15[field], value)

    def test_gap_keeps_observed_extrema_but_history_never_recovers_complete(self):
        raw = [
            row for row in copy.deepcopy(self.data["fiveMinuteCandles"])
            if int(row[0]) + FIVE_MINUTES_MS != self.entry + 10 * MINUTE_MS
        ]
        rows, metadata = self.build(provider=provider_from_rows(raw))
        t5, t10, t15, final = rows[1], rows[2], rows[3], rows[-1]
        self.assertIsNone(t10["closed5mBar"])
        self.assertEqual(t10["runningState"]["runningMfePct"], t5["runningState"]["runningMfePct"])
        self.assertEqual(t10["runningState"]["runningMaePct"], t5["runningState"]["runningMaePct"])
        self.assertFalse(t10["runningState"]["runningStateHistoryComplete"])
        self.assertEqual(t10["runningState"]["extremaSemantics"], OBSERVED_PATH_EXTREMA_WITH_GAPS)
        self.assertEqual(t10["qualityByFamily"]["runningState"], "PARTIAL")
        self.assertFalse(t15["runningState"]["runningStateHistoryComplete"])
        self.assertFalse(final["runningState"]["runningStateHistoryComplete"])
        self.assertEqual(final["runningState"]["extremaSemantics"], OBSERVED_PATH_EXTREMA_WITH_GAPS)
        summary = build_universal_5m_summary(rows, universe_metadata=metadata, stage4_feature_sha256="b"*64)
        self.assertEqual(summary["missingPriceBarCount"], 1)
        self.assertEqual(summary["completeLifecycleCount"], 0)
        self.assertEqual(summary["lifecycleWithGapCount"], 1)
        self.assertEqual(summary["zeroGapLifecycleRate"], 0.0)

    def test_running_extrema_equal_single_running_state_implementation_at_every_15m_boundary(self):
        rows, _ = self.build()
        # Re-aggregate each three-candle 5m block into the exact 15m OHLC range
        # and feed the same canonical running_state primitive Stage-5 uses.
        state = initialize_running_state(entry_time_ms=self.entry, entry_price=100.0)
        for minutes in range(15, 241, 15):
            end_index = minutes // 5
            post = rows[end_index - 2:end_index + 1]
            aggregate = {
                "openTimeMs": post[0]["closed5mBar"]["openTimeMs"],
                "closeTimeMs": post[-1]["analysisTimeMs"],
                "high": max(row["closed5mBar"]["high"] for row in post),
                "low": min(row["closed5mBar"]["low"] for row in post),
            }
            state, current_return, quality = advance_running_state(
                state, entry_time_ms=self.entry, entry_price=100.0,
                analysis_time_ms=self.entry + minutes * MINUTE_MS,
                analysis_price=post[-1]["closed5mBar"]["close"],
                latest_closed_15m_bar=aggregate, interval_minutes=15,
            )
            universal = rows[end_index]
            with self.subTest(minutes=minutes):
                self.assertEqual(quality, "COMPLETE")
                self.assertAlmostEqual(current_return, universal["currentReturnPct"])
                self.assertAlmostEqual(state["runningMfePct"], universal["runningState"]["runningMfePct"])
                self.assertAlmostEqual(state["runningMaePct"], universal["runningState"]["runningMaePct"])
                self.assertAlmostEqual(state["runningPeakPrice"], universal["runningState"]["runningPeakPrice"])
                self.assertAlmostEqual(state["runningTroughPrice"], universal["runningState"]["runningTroughPrice"])


    def test_unaligned_entry_is_rejected_without_rounding(self):
        with self.assertRaisesRegex(Universal5mIntegrityError, "ENTRY_NOT_5M_ALIGNED"):
            universal_5m_schedule(self.entry + MINUTE_MS)

    def test_breakout_transition_is_unavailable_when_stage4_reference_changes(self):
        stage4 = copy.deepcopy(self.data["stage4Rows"])
        for row in stage4:
            if int(row["analysisTimeMs"]) == self.entry + 15 * MINUTE_MS:
                row["features"]["latestBreakoutLevel"] = float(row["features"]["latestBreakoutLevel"]) + 1.0
                break
        rows, _ = self.build(stage4=stage4)
        t15 = rows[3]
        self.assertFalse(t15["breakout5m"]["transitionAvailable"])
        self.assertIsNone(t15["breakout5m"]["lostOnCloseThisBar"])
        self.assertIsNone(t15["breakout5m"]["reclaimedOnCloseThisBar"])
        self.assertEqual(t15["breakout5m"]["missingReason"], "BREAKOUT_REFERENCE_CHANGED")


    def test_nested_future_semantic_is_rejected_from_causal_x(self):
        rows, _ = self.build()
        leaked = copy.deepcopy(rows[0])
        leaked["latestKnown15mContext"]["futurePeak"] = 123.0
        with self.assertRaisesRegex(ValueError, "Future/outcome semantic"):
            validate_universal_5m_row(leaked)

    def test_future_oi_timestamp_is_hard_failure(self):
        stage4 = copy.deepcopy(self.data["stage4Rows"])
        stage4[0]["features"]["openInterestLatestTimestamp"] = self.entry + 5 * MINUTE_MS
        with self.assertRaises(Universal5mIntegrityError):
            self.build(stage4=stage4)

    def test_exact_universe_equality_is_hard_failure(self):
        stage4 = copy.deepcopy(self.data["stage4Rows"])
        stage4 = [row for row in stage4 if row["lifecycleId"] != self.data["tracker"]["lifecycleId"]]
        with self.assertRaisesRegex(Universal5mIntegrityError, "UNIVERSAL_STAGE4_TRACKER_UNIVERSE_MISMATCH"):
            self.build(stage4=stage4)


    def test_frozen_stage4_fixture_exact_universe_integration(self):
        fixture_zip = Path(__file__).parent / "fixtures" / "append_only_phase2_full_stage_v1.zip"
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(fixture_zip) as archive:
                archive.extractall(tmp)
            root = next(Path(tmp).iterdir())
            repository = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json").load()
            max_end = max(
                tracker.entry_time_ms + 240 * MINUTE_MS
                for tracker in repository.all()
            )

            def provider(symbol, start, end, as_of):
                rows = []
                index = 0
                for open_time in range(start, end, 5 * MINUTE_MS):
                    close = 100.0 + index * 0.01
                    open_price = close - 0.02
                    high = close + 0.04
                    low = open_price - 0.04
                    quote = 10_000.0 + index
                    rows.append([
                        open_time, open_price, high, low, close, 1000.0,
                        open_time + 5 * MINUTE_MS - 1, quote, 100 + index,
                        500.0, quote * 0.55, 0,
                    ])
                    index += 1
                return rows

            summary = run_universal_5m_artifacts(
                root, repository=repository, provider=provider,
                as_of_time_ms=max_end + MINUTE_MS,
            )
            self.assertEqual(summary["trackerLifecycleCount"], 15)
            self.assertEqual(summary["stage4LifecycleCount"], 15)
            self.assertEqual(summary["universalLifecycleCount"], 15)
            self.assertEqual(summary["plannedRowCount"], 15 * 49)
            self.assertEqual(summary["persistedRowCount"], 15 * 49)
            self.assertEqual(summary["missingFromUniversal"], [])
            self.assertEqual(summary["unexpectedInUniversal"], [])
            manifest = build_artifact_manifest(root)
            universal_entries = [
                item for item in manifest["artifacts"]
                if item["logicalPath"].startswith("universal_5m/")
            ]
            self.assertEqual({item["logicalGroup"] for item in universal_entries}, {"UNIVERSAL_5M"})
            self.assertIn(
                "universal_5m/universal_5m_path.jsonl",
                {item["logicalPath"] for item in universal_entries},
            )


    def test_summary_observes_stale_stage4_context_and_oi_quality(self):
        stage4 = [
            row for row in copy.deepcopy(self.data["stage4Rows"])
            if int(row["analysisTimeMs"]) != self.entry + 15 * MINUTE_MS
        ]
        rows, metadata = self.build(stage4=stage4)
        t15 = rows[3]
        self.assertEqual(t15["latestKnown15mContext"]["sourceAgeMinutes"], 15.0)
        self.assertEqual(t15["qualityByFamily"]["stage4Context"], "PARTIAL")
        self.assertIn("STAGE4_CONTEXT_STALE", t15["qualityReasons"])
        summary = build_universal_5m_summary(
            rows, universe_metadata=metadata, stage4_feature_sha256="d" * 64,
        )
        self.assertGreaterEqual(summary["stage4ContextStaleRowCount"], 1)
        self.assertGreaterEqual(summary["maxStage4ContextAgeMinutes"], 15.0)
        self.assertEqual(
            sum(summary["oiQualityCounts"].values()),
            summary["persistedRowCount"],
        )

    def test_nested_universal_artifact_seals_through_phase0_catalog(self):
        rows, _ = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logical = root / "universal_5m" / "universal_5m_path.jsonl"
            store = Universal5mArtifactStore(logical)
            store.append_many(rows)
            before_sha = logical_artifact_sha256(logical)
            result = seal_completed_run_artifacts(root)
            self.assertTrue(result["phase1Universal5mAdded"])
            self.assertFalse(logical.exists())
            self.assertTrue((logical.parent / (logical.name + ".zst")).is_file())
            self.assertTrue(artifact_exists(logical))
            self.assertEqual(read_jsonl_rows(logical), rows)
            self.assertEqual(logical_artifact_sha256(logical), before_sha)
            sealed_store = Universal5mArtifactStore(logical)
            self.assertEqual(sealed_store.payloads_in_file_order(), rows)
            with self.assertRaises(ArtifactIdentityConflict):
                sealed_store.append_if_absent(rows[0])

    def test_deterministic_rows_and_summary(self):
        rows_a, meta_a = self.build(provider=provider_from_rows(self.data["fiveMinuteCandles"]))
        rows_b, meta_b = self.build(provider=provider_from_rows(self.data["fiveMinuteCandles"]))
        self.assertEqual(rows_a, rows_b)
        summary_a = build_universal_5m_summary(rows_a, universe_metadata=meta_a, stage4_feature_sha256="c"*64)
        summary_b = build_universal_5m_summary(rows_b, universe_metadata=meta_b, stage4_feature_sha256="c"*64)
        self.assertEqual(summary_a, summary_b)
        self.assertEqual(
            json.dumps(rows_a, sort_keys=True, separators=(",", ":")),
            json.dumps(rows_b, sort_keys=True, separators=(",", ":")),
        )


if __name__ == "__main__":
    unittest.main()
