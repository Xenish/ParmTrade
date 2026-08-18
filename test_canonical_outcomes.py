import copy
import json
import tempfile
import unittest
from pathlib import Path

from post_entry_research.models import build_lifecycle_plan
from post_entry_research.artifacts import PostEntryArtifactCorruptionError
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.future_label_artifacts import CanonicalLifecycleOutcomeArtifactStore, sha256_file
from post_entry_research.future_labels import (
    CanonicalOutcomeIntegrityError,
    build_canonical_lifecycle_outcome_rows,
    run_canonical_lifecycle_outcome_pass,
    load_and_validate_canonical_lifecycle_outcome_outputs,
    validate_canonical_lifecycle_outcome_record,
    validate_canonical_outcome_horizon_consistency,
)
from post_entry_research.label_math import close_returns, future_excursion
from post_entry_research.acquisition import FrozenMarketDataProvider
from post_entry_research.collector import run_post_entry_collection_pass
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.universal_5m import run_universal_5m_artifacts
from test_post_entry_stage4 import ENTRY, observation, repository_with_tracker, thresholds
from tp_sl import (AMBIGUOUS_CONSERVATIVE, AMBIGUOUS_OPTIMISTIC, EXIT_STOP_LOSS, EXIT_TAKE_PROFIT, simulate_tp_sl)
from pareto_selection import SAME_CANDLE_AMBIGUOUS, evaluate_first_touch_record

FIXTURE = Path(__file__).parent / "fixtures" / "canonical_outcomes_v1.json"
MINUTE_MS = 60_000


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def make_repo(data):
    t = data["tracker"]
    repo = PostEntryTrackerRepository()
    repo.register_plan(build_lifecycle_plan(
        t["lifecycleId"], t["symbol"], t["sourceDirection"],
        t["entryTimeMs"], t["entryPrice"],
    ))
    return repo


def source_rows(data):
    t = data["tracker"]
    entry = t["entryTimeMs"]
    price = t["entryPrice"]
    five = data["fiveMinuteBars"]
    universal = [{
        "lifecycleId": t["lifecycleId"], "symbol": t["symbol"],
        "sourceDirection": t["sourceDirection"], "entryTimeMs": entry,
        "entryPrice": price, "analysisTimeMs": entry, "minutesSinceEntry": 0,
        "isEntrySnapshot": True,
        "closed5mBar": {
            "openTimeMs": entry - 5 * MINUTE_MS, "closeBoundaryMs": entry,
            "open": price, "high": price * 50, "low": price / 50, "close": price,
        },
    }]
    for i, bar in enumerate(five, 1):
        universal.append({
            "lifecycleId": t["lifecycleId"], "symbol": t["symbol"],
            "sourceDirection": t["sourceDirection"], "entryTimeMs": entry,
            "entryPrice": price, "analysisTimeMs": bar["closeBoundaryMs"],
            "minutesSinceEntry": i * 5, "isEntrySnapshot": False,
            "closed5mBar": copy.deepcopy(bar),
        })

    stage4 = [{
        "lifecycleId": t["lifecycleId"], "symbol": t["symbol"],
        "sourceDirection": t["sourceDirection"], "entryTimeMs": entry,
        "entryPrice": price, "analysisTimeMs": entry, "minutesSinceEntry": 0,
        "isEntrySnapshot": True,
        "latestClosed15mBar": {
            "openTimeMs": entry - 15 * MINUTE_MS, "closeTimeMs": entry - 1,
            "open": price, "high": price * 100, "low": price / 100, "close": price,
        },
    }]
    for block in range(16):
        bars = five[block * 3:(block + 1) * 3]
        boundary = bars[-1]["closeBoundaryMs"]
        stage4.append({
            "lifecycleId": t["lifecycleId"], "symbol": t["symbol"],
            "sourceDirection": t["sourceDirection"], "entryTimeMs": entry,
            "entryPrice": price, "analysisTimeMs": boundary,
            "minutesSinceEntry": (block + 1) * 15, "isEntrySnapshot": False,
            "latestClosed15mBar": {
                "openTimeMs": bars[0]["openTimeMs"], "closeTimeMs": boundary - 1,
                "open": bars[0]["open"], "high": max(b["high"] for b in bars),
                "low": min(b["low"] for b in bars), "close": bars[-1]["close"],
            },
        })
    return stage4, universal




def build_persisted_phase3_run(root: Path) -> dict:
    repo = repository_with_tracker()
    state = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
    state.save(repo)
    times = [ENTRY + i * 15 * MINUTE_MS for i in range(17)]
    observations = {("TESTUSDT", t): observation("TESTUSDT", t) for t in times}
    run_post_entry_collection_pass(
        repository=repo, state_store=state, timeline=[],
        provider=FrozenMarketDataProvider(observations), run_dir=root,
        scan_end_ms=ENTRY, collection_as_of_ms=ENTRY + 240 * MINUTE_MS,
        thresholds=thresholds(), request_counts={},
    )
    raw5 = []
    cursor = ENTRY - 65 * MINUTE_MS
    end = ENTRY + 240 * MINUTE_MS
    while cursor < end:
        if cursor >= ENTRY:
            pos = int(((cursor - ENTRY) // (5 * MINUTE_MS)) % 3)
            if pos == 0:
                o, h, l, c = 99.8, 100.2, 99.7, 99.9
            elif pos == 1:
                o, h, l, c = 99.9, 100.1, 99.8, 99.95
            else:
                o, h, l, c = 99.95, 100.1, 99.8, 100.0
        else:
            o, h, l, c = 100.0, 100.1, 99.9, 100.0
        raw5.append([
            cursor, str(o), str(h), str(l), str(c), "10",
            cursor + 5 * MINUTE_MS - 1, "1000", "10", "0", "550", "0",
        ])
        cursor += 5 * MINUTE_MS

    def provider(symbol, start, stop, as_of):
        return copy.deepcopy(raw5)

    run_universal_5m_artifacts(
        root, repository=repo, provider=provider,
        as_of_time_ms=ENTRY + 241 * MINUTE_MS,
    )
    (root / "run_metadata.json").write_text(
        json.dumps({"datasetId": "P3-INTEGRATION"}) + "\n", encoding="utf-8"
    )
    return run_canonical_lifecycle_outcome_pass(run_dir=root)


def tamper_canonical_rows(root: Path, mutate_rows, mutate_summary=None) -> None:
    outcome_path = root / "canonical_lifecycle_outcomes.jsonl"
    rows = [
        json.loads(line) for line in outcome_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    mutate_rows(rows)
    outcome_path.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )
    summary_path = root / "canonical_lifecycle_outcomes_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["canonicalOutcomeArtifactSha256"] = sha256_file(outcome_path)
    if mutate_summary is not None:
        mutate_summary(summary)
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n",
        encoding="utf-8",
    )

class CanonicalOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.data = load_fixture()
        self.repo = make_repo(self.data)
        self.stage4, self.universal = source_rows(self.data)
        self.entry = self.data["tracker"]["entryTimeMs"]

    def build(self, *, stage4=None, universal=None, dataset_id=None):
        return build_canonical_lifecycle_outcome_rows(
            repository=self.repo,
            dataset_id=dataset_id or self.data["datasetId"],
            stage4_rows=copy.deepcopy(self.stage4 if stage4 is None else stage4),
            universal_rows=copy.deepcopy(self.universal if universal is None else universal),
            source15m_artifact_sha256="a" * 64,
            source5m_artifact_sha256="b" * 64,
        )

    def test_a1_exact_anchor_equality_and_nonempty_dataset(self):
        rows, meta = self.build()
        self.assertEqual(len(rows), 6)
        self.assertEqual(meta["trackerLifecycleIds"], meta["stage4LifecycleIds"])
        self.assertEqual(meta["stage4LifecycleIds"], meta["universal5mLifecycleIds"])
        self.assertEqual(meta["universal5mLifecycleIds"], meta["phase3LifecycleIds"])
        for row in rows:
            self.assertEqual(row["datasetId"], self.data["datasetId"])
            validate_canonical_lifecycle_outcome_record(row)
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "datasetId"):
            self.build(dataset_id=" ")
        stage4 = copy.deepcopy(self.stage4)
        stage4[0]["entryPrice"] = 100.01
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_LIFECYCLE_ANCHOR_MISMATCH"):
            self.build(stage4=stage4)
        universal = copy.deepcopy(self.universal)
        universal[0]["symbol"] = "OTHERUSDT"
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_LIFECYCLE_ANCHOR_MISMATCH"):
            self.build(universal=universal)

    def test_universe_drop_is_hard_failure(self):
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_LIFECYCLE_UNIVERSE_MISMATCH"):
            self.build(universal=[])

    def test_a2_metric_specific_observability_gap_after_proven_touch(self):
        universal = copy.deepcopy(self.universal)
        gap_boundary = self.entry + 20 * MINUTE_MS
        for row in universal:
            if row["analysisTimeMs"] == gap_boundary:
                row["closed5mBar"] = None
                break
        rows, _ = self.build(universal=universal)
        h30 = next(row for row in rows if row["outcomeHorizonMinutes"] == 30)["outcome5m"]
        self.assertEqual(h30["coverageQuality"], "PARTIAL")
        self.assertEqual(h30["endpointQuality"], "COMPLETE")
        self.assertIsNotNone(h30["closeReturnPct"])
        self.assertEqual(h30["excursionQuality"], "PARTIAL")
        self.assertIsNone(h30["mfePct"])
        self.assertIsNone(h30["maePct"])
        self.assertEqual(h30["thresholdQuality"]["timeToMFE1"], "COMPLETE")
        self.assertEqual(h30["thresholdQuality"]["timeToMFE2"], "COMPLETE")
        self.assertEqual(h30["thresholdQuality"]["timeToMFE3"], "COMPLETE")
        self.assertEqual(h30["timeToMFE1"], 5)
        self.assertEqual(h30["timeToMFE2"], 10)
        self.assertEqual(h30["timeToMFE3"], 10)
        # MFE5 is first observed at T+25, after the missing T+20 prefix interval.
        self.assertEqual(h30["thresholdQuality"]["timeToMFE5"], "PARTIAL")
        self.assertIsNone(h30["timeToMFE5"])
        self.assertEqual(h30["barrierQuality"]["TP2_SL2"], "COMPLETE")
        self.assertEqual(h30["barrierQuality"]["TP3_SL3"], "COMPLETE")
        self.assertEqual(h30["barriers"]["TP3_SL3"]["label"], "TP3_FIRST")
        self.assertEqual(h30["barriers"]["TP3_SL3"]["firstTouchBarCloseBoundaryMs"], self.entry + 10 * MINUTE_MS)

    def test_a2_gap_before_touch_invalidates_threshold_and_barrier_order(self):
        universal = copy.deepcopy(self.universal)
        for row in universal:
            if row["analysisTimeMs"] == self.entry + 5 * MINUTE_MS:
                row["closed5mBar"] = None
                break
        rows, _ = self.build(universal=universal)
        h15 = next(row for row in rows if row["outcomeHorizonMinutes"] == 15)["outcome5m"]
        self.assertEqual(h15["thresholdQuality"]["timeToMFE3"], "PARTIAL")
        self.assertIsNone(h15["timeToMFE3"])
        self.assertEqual(h15["barrierQuality"]["TP3_SL3"], "PARTIAL")
        self.assertIsNone(h15["barriers"]["TP3_SL3"]["label"])
        self.assertNotEqual(h15["barriers"]["TP3_SL3"]["label"], "NEITHER_WITHIN_HORIZON")

    def test_a3_cross_resolution_ohlc_integrity(self):
        self.build()  # baseline must pass
        stage4 = copy.deepcopy(self.stage4)
        stage4[1]["latestClosed15mBar"]["high"] += 0.01
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "CROSS_RESOLUTION_OHLC_MISMATCH"):
            self.build(stage4=stage4)

    def test_15m_ambiguity_is_not_overwritten_by_5m_resolution(self):
        rows, _ = self.build()
        h15 = next(row for row in rows if row["outcomeHorizonMinutes"] == 15)
        self.assertEqual(h15["outcome15m"]["barriers"]["TP3_SL3"]["label"], "AMBIGUOUS_SAME_BAR")
        self.assertEqual(h15["outcome5m"]["barriers"]["TP3_SL3"]["label"], "TP3_FIRST")
        self.assertEqual(h15["outcome5m"]["barriers"]["TP3_SL3"]["firstTpTouchTimeMs"], self.entry + 10 * MINUTE_MS)
        self.assertEqual(h15["outcome5m"]["barriers"]["TP3_SL3"]["firstSlTouchTimeMs"], self.entry + 15 * MINUTE_MS)

    def test_time_to_threshold_uses_first_proving_closed_bar_boundary(self):
        rows, _ = self.build()
        h30 = next(row for row in rows if row["outcomeHorizonMinutes"] == 30)
        self.assertEqual(h30["outcome5m"]["timeToMFE1"], 5)
        self.assertEqual(h30["outcome5m"]["timeToMFE2"], 10)
        self.assertEqual(h30["outcome5m"]["timeToMFE3"], 10)
        self.assertEqual(h30["outcome5m"]["timeToMFE5"], 25)
        self.assertEqual(h30["outcome15m"]["timeToMFE3"], 15)

    def test_endpoint_excursion_exact_numeric_and_legacy_math_parity(self):
        rows, _ = self.build()
        h15 = next(row for row in rows if row["outcomeHorizonMinutes"] == 15)
        self.assertAlmostEqual(h15["outcome5m"]["closeReturnPct"], 0.0)
        self.assertAlmostEqual(h15["outcome5m"]["mfePct"], 3.2)
        self.assertAlmostEqual(h15["outcome5m"]["maePct"], -3.5)
        bars = [self.data["fiveMinuteBars"][i] for i in range(3)]
        old_excursion = future_excursion(100.0, bars)
        old_close = close_returns(100.0, bars[-1]["close"])
        self.assertAlmostEqual(h15["outcome5m"]["mfePct"], old_excursion["longMfePct"])
        self.assertAlmostEqual(h15["outcome5m"]["maePct"], old_excursion["longMaePct"])
        self.assertAlmostEqual(h15["outcome5m"]["closeReturnPct"], old_close["longCloseReturnPct"])

    def test_t0_preentry_and_post_horizon_extremes_do_not_leak(self):
        rows1, _ = self.build()
        stage4 = copy.deepcopy(self.stage4)
        universal = copy.deepcopy(self.universal)
        stage4[0]["latestClosed15mBar"].update(high=9999.0, low=0.01)
        universal[0]["closed5mBar"].update(high=9999.0, low=0.01)
        # Add post-T+240 source rows with absurd extrema. They are outside all horizons.
        universal.append({
            **copy.deepcopy(universal[-1]),
            "analysisTimeMs": self.entry + 245 * MINUTE_MS,
            "minutesSinceEntry": 245,
            "closed5mBar": {
                "openTimeMs": self.entry + 240 * MINUTE_MS,
                "closeBoundaryMs": self.entry + 245 * MINUTE_MS,
                "open": 106.0, "high": 9999.0, "low": 0.01, "close": 106.0,
            },
        })
        rows2, _ = self.build(stage4=stage4, universal=universal)
        h240_1 = next(r for r in rows1 if r["outcomeHorizonMinutes"] == 240)
        h240_2 = next(r for r in rows2 if r["outcomeHorizonMinutes"] == 240)
        self.assertEqual(h240_1["outcome15m"], h240_2["outcome15m"])
        self.assertEqual(h240_1["outcome5m"], h240_2["outcome5m"])

    def test_a4_horizon_consistency_invariants(self):
        rows, _ = self.build()
        validate_canonical_outcome_horizon_consistency(rows)
        for resolution in ("outcome15m", "outcome5m"):
            previous = None
            for row in rows:
                current = row[resolution]
                if previous is not None:
                    self.assertGreaterEqual(current["mfePct"], previous["mfePct"])
                    self.assertLessEqual(current["maePct"], previous["maePct"])
                    if previous["timeToMFE3"] is not None:
                        self.assertEqual(current["timeToMFE3"], previous["timeToMFE3"])
                    prev_label = previous["barriers"]["TP3_SL3"]["label"]
                    if prev_label not in {None, "NEITHER_WITHIN_HORIZON"}:
                        self.assertEqual(current["barriers"]["TP3_SL3"]["label"], prev_label)
                previous = current

        broken = copy.deepcopy(rows)
        broken[1]["outcome5m"]["mfePct"] = broken[0]["outcome5m"]["mfePct"] - 1.0
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "HORIZON_MFE_MONOTONICITY_VIOLATION"):
            validate_canonical_outcome_horizon_consistency(broken)
        broken = copy.deepcopy(rows)
        broken[1]["outcome5m"]["timeToMFE3"] = 15
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "HORIZON_THRESHOLD_FIRST_TOUCH_CHANGED"):
            validate_canonical_outcome_horizon_consistency(broken)
        broken = copy.deepcopy(rows)
        broken[1]["outcome5m"]["barriers"]["TP3_SL3"]["label"] = "SL3_FIRST"
        with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "HORIZON_BARRIER_LABEL_CHANGED"):
            validate_canonical_outcome_horizon_consistency(broken)


    def test_raw_label_remains_separate_from_execution_ambiguity_policy(self):
        rows, _ = self.build()
        h15 = next(row for row in rows if row["outcomeHorizonMinutes"] == 15)
        self.assertEqual(h15["outcome15m"]["barriers"]["TP3_SL3"]["label"], "AMBIGUOUS_SAME_BAR")
        first15 = self.stage4[1]["latestClosed15mBar"]
        candle = [[
            first15["openTimeMs"], first15["open"], first15["high"], first15["low"], first15["close"],
            1, self.stage4[1]["analysisTimeMs"] - 1,
        ]]
        conservative = simulate_tp_sl(
            candle, "LONG", 100.0, 103.0, 97.0, 15, AMBIGUOUS_CONSERVATIVE,
            entry_time_ms=self.entry,
        )
        optimistic = simulate_tp_sl(
            candle, "LONG", 100.0, 103.0, 97.0, 15, AMBIGUOUS_OPTIMISTIC,
            entry_time_ms=self.entry,
        )
        self.assertEqual(conservative["resolvedExitType"], EXIT_STOP_LOSS)
        self.assertEqual(optimistic["resolvedExitType"], EXIT_TAKE_PROFIT)
        self.assertEqual(h15["outcome15m"]["barriers"]["TP3_SL3"]["label"], "AMBIGUOUS_SAME_BAR")

    def test_legacy_pareto_same_bar_semantic_parity_without_authority_transfer(self):
        rows, _ = self.build()
        h240 = next(row for row in rows if row["outcomeHorizonMinutes"] == 240)
        candles = []
        for row in self.stage4[1:]:
            bar = row["latestClosed15mBar"]
            candles.append([
                bar["openTimeMs"], bar["open"], bar["high"], bar["low"], bar["close"],
                1, row["analysisTimeMs"] - 1,
            ])
        legacy = evaluate_first_touch_record({
            "signalTimeMs": self.entry, "signalPrice": 100.0,
            "tpPrice": 103.0, "slPrice": 97.0,
        }, candles, self.entry + 240 * MINUTE_MS)
        self.assertEqual(legacy["status"], SAME_CANDLE_AMBIGUOUS)
        self.assertEqual(h240["outcome15m"]["barriers"]["TP3_SL3"]["label"], "AMBIGUOUS_SAME_BAR")

    def test_1m_is_explicitly_unavailable_not_derived_from_phase4_burst(self):
        rows, _ = self.build()
        for row in rows:
            one = row["outcome1m"]
            self.assertEqual(one["coverageQuality"], "UNAVAILABLE")
            self.assertEqual(one["missingReason"], "CANONICAL_1M_PATH_UNAVAILABLE")
            self.assertIsNone(row["source1mArtifactSha256"])
            self.assertIsNone(one["closeReturnPct"])
            self.assertIsNone(one["mfePct"])
            self.assertIsNone(one["maePct"])



    def test_phase3_15m_matches_existing_stage6_t0_fixed_horizons(self):
        base = Path(__file__).parent / "fixtures" / "post_entry_compact_stage456_v1"
        stage4 = [json.loads(line) for line in (base / "post_entry_feature_path.jsonl").read_text(encoding="utf-8").splitlines() if line]
        stage6 = [json.loads(line) for line in (base / "post_entry_future_labels.jsonl").read_text(encoding="utf-8").splitlines() if line]
        t0 = next(row for row in stage4 if row["minutesSinceEntry"] == 0)
        repo = PostEntryTrackerRepository()
        repo.register_plan(build_lifecycle_plan(
            t0["lifecycleId"], t0["symbol"], t0["sourceDirection"],
            t0["entryTimeMs"], t0["entryPrice"],
        ))
        universal = [{
            "lifecycleId": t0["lifecycleId"], "symbol": t0["symbol"],
            "sourceDirection": t0["sourceDirection"], "entryTimeMs": t0["entryTimeMs"],
            "entryPrice": t0["entryPrice"], "analysisTimeMs": t0["entryTimeMs"],
            "minutesSinceEntry": 0, "isEntrySnapshot": True, "closed5mBar": None,
        }]
        for row15 in stage4[1:]:
            bar = row15["latestClosed15mBar"]
            boundary = row15["analysisTimeMs"]
            five_specs = [
                (boundary - 10 * MINUTE_MS, bar["open"], bar["high"], bar["low"], bar["close"]),
                (boundary - 5 * MINUTE_MS, bar["close"], bar["close"], bar["close"], bar["close"]),
                (boundary, bar["close"], bar["close"], bar["close"], bar["close"]),
            ]
            for close_boundary, o, h, l, c in five_specs:
                universal.append({
                    "lifecycleId": t0["lifecycleId"], "symbol": t0["symbol"],
                    "sourceDirection": t0["sourceDirection"], "entryTimeMs": t0["entryTimeMs"],
                    "entryPrice": t0["entryPrice"], "analysisTimeMs": close_boundary,
                    "minutesSinceEntry": (close_boundary - t0["entryTimeMs"]) // MINUTE_MS,
                    "isEntrySnapshot": False,
                    "closed5mBar": {
                        "openTimeMs": close_boundary - 5 * MINUTE_MS, "closeBoundaryMs": close_boundary,
                        "open": o, "high": h, "low": l, "close": c,
                    },
                })
        phase3, _ = build_canonical_lifecycle_outcome_rows(
            repository=repo, dataset_id="STAGE6-PARITY", stage4_rows=stage4, universal_rows=universal,
            source15m_artifact_sha256="a" * 64, source5m_artifact_sha256="b" * 64,
        )
        legacy_t0 = next(row for row in stage6 if row["minutesSinceEntry"] == 0)
        for horizon in (15, 30, 60, 120, 240):
            current = next(row for row in phase3 if row["outcomeHorizonMinutes"] == horizon)["outcome15m"]
            legacy = legacy_t0["fixedHorizons"][f"{horizon}m"]
            with self.subTest(horizon=horizon):
                self.assertEqual(current["coverageQuality"], "COMPLETE")
                self.assertAlmostEqual(current["closeReturnPct"], legacy["longCloseReturnPct"])
                self.assertAlmostEqual(current["mfePct"], legacy["longMfePct"])
                self.assertAlmostEqual(current["maePct"], legacy["longMaePct"])

    def test_canonical_pass_persists_from_existing_stage4_and_universal_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = repository_with_tracker()
            state = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
            state.save(repo)
            times = [ENTRY + i * 15 * MINUTE_MS for i in range(17)]
            observations = {("TESTUSDT", t): observation("TESTUSDT", t) for t in times}
            run_post_entry_collection_pass(
                repository=repo, state_store=state, timeline=[],
                provider=FrozenMarketDataProvider(observations), run_dir=root,
                scan_end_ms=ENTRY, collection_as_of_ms=ENTRY + 240 * MINUTE_MS,
                thresholds=thresholds(), request_counts={},
            )
            raw5 = []
            cursor = ENTRY - 65 * MINUTE_MS
            end = ENTRY + 240 * MINUTE_MS
            while cursor < end:
                if cursor >= ENTRY:
                    pos = int(((cursor - ENTRY) // (5 * MINUTE_MS)) % 3)
                    if pos == 0:
                        o, h, l, c = 99.8, 100.2, 99.7, 99.9
                    elif pos == 1:
                        o, h, l, c = 99.9, 100.1, 99.8, 99.95
                    else:
                        o, h, l, c = 99.95, 100.1, 99.8, 100.0
                else:
                    o, h, l, c = 100.0, 100.1, 99.9, 100.0
                raw5.append([
                    cursor, str(o), str(h), str(l), str(c), "10",
                    cursor + 5 * MINUTE_MS - 1, "1000", "10", "0", "550", "0",
                ])
                cursor += 5 * MINUTE_MS
            calls = []
            def provider(symbol, start, stop, as_of):
                calls.append((symbol, start, stop, as_of))
                return copy.deepcopy(raw5)
            run_universal_5m_artifacts(
                root, repository=repo, provider=provider,
                as_of_time_ms=ENTRY + 241 * MINUTE_MS,
            )
            self.assertEqual(len(calls), 1)  # Phase1 acquisition only.
            (root / "run_metadata.json").write_text(
                json.dumps({"datasetId": "P3-INTEGRATION"}) + "\n", encoding="utf-8"
            )
            stage4_before = (root / "post_entry_feature_path.jsonl").read_bytes()
            universal_before = (root / "universal_5m" / "universal_5m_path.jsonl").read_bytes()
            summary = run_canonical_lifecycle_outcome_pass(run_dir=root)
            self.assertEqual(len(calls), 1)  # Phase3 added zero market-data calls.
            self.assertEqual(summary["persistedRecordCount"], 6)
            self.assertEqual(summary["apiRequestCount"], 0)
            self.assertEqual(summary["coverageQualityCounts"]["15m"]["COMPLETE"], 6)
            self.assertEqual(summary["coverageQualityCounts"]["5m"]["COMPLETE"], 6)
            self.assertEqual(summary["coverageQualityCounts"]["1m"]["UNAVAILABLE"], 6)
            self.assertEqual(stage4_before, (root / "post_entry_feature_path.jsonl").read_bytes())
            self.assertEqual(universal_before, (root / "universal_5m" / "universal_5m_path.jsonl").read_bytes())
            self.assertTrue((root / "canonical_lifecycle_outcomes.jsonl").exists())
            self.assertTrue((root / "canonical_lifecycle_outcomes_summary.json").exists())
            loaded_rows, loaded_summary = load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)
            self.assertEqual(len(loaded_rows), 6)
            self.assertEqual(loaded_summary, summary)

    def test_persisted_loader_rejects_single_h30_wrong_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            tamper_canonical_rows(
                root,
                lambda rows: next(row for row in rows if row["outcomeHorizonMinutes"] == 30).__setitem__("symbol", "WRONGUSDT"),
            )
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_PERSISTED_ANCHOR_INCONSISTENT symbol"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_single_h30_wrong_entry_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            tamper_canonical_rows(
                root,
                lambda rows: next(row for row in rows if row["outcomeHorizonMinutes"] == 30).__setitem__("entryPrice", 101.25),
            )
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_PERSISTED_ANCHOR_INCONSISTENT entryPrice"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_single_h30_wrong_entry_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            def mutate(rows):
                row = next(item for item in rows if item["outcomeHorizonMinutes"] == 30)
                row["entryTimeMs"] += MINUTE_MS
                row["outcomeHorizonEndMs"] += MINUTE_MS
            tamper_canonical_rows(root, mutate)
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_PERSISTED_ANCHOR_INCONSISTENT entryTimeMs"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_single_h30_wrong_direction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            # Record-level V1 validator itself is allowed to fail closed before anchor rebind.
            tamper_canonical_rows(
                root,
                lambda rows: next(row for row in rows if row["outcomeHorizonMinutes"] == 30).__setitem__("sourceDirection", "SHORT"),
            )
            with self.assertRaises((CanonicalOutcomeIntegrityError, PostEntryArtifactCorruptionError, ValueError)):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_all_six_wrong_symbol_even_if_summary_rebound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            def mutate(rows):
                for row in rows:
                    row["symbol"] = "WRONGUSDT"
            tamper_canonical_rows(root, mutate)
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_PERSISTED_ANCHOR_MISMATCH symbol"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_tampered_source15m_logical_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            fake = "c" * 64
            def mutate(rows):
                for row in rows:
                    row["source15mArtifactSha256"] = fake
            tamper_canonical_rows(root, mutate, lambda summary: summary.__setitem__("source15mArtifactSha256", fake))
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_SOURCE15M_SHA_MISMATCH"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_tampered_source5m_logical_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            fake = "d" * 64
            def mutate(rows):
                for row in rows:
                    row["source5mArtifactSha256"] = fake
            tamper_canonical_rows(root, mutate, lambda summary: summary.__setitem__("source5mArtifactSha256", fake))
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_SOURCE5M_SHA_MISMATCH"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_rejects_missing_or_extra_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            tamper_canonical_rows(root, lambda rows: rows.clear())
            with self.assertRaises(CanonicalOutcomeIntegrityError):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_persisted_phase3_run(root)
            def add_extra(rows):
                extra = []
                for row in rows:
                    clone = copy.deepcopy(row)
                    clone["lifecycleId"] = "EXTRA-LIFECYCLE"
                    payload = f'{clone["datasetId"]}\n{clone["lifecycleId"]}\n{clone["outcomeHorizonMinutes"]}'.encode("utf-8")
                    import hashlib
                    clone["outcomeRecordId"] = hashlib.sha256(payload).hexdigest()
                    extra.append(clone)
                rows.extend(extra)
            tamper_canonical_rows(root, add_extra)
            with self.assertRaisesRegex(CanonicalOutcomeIntegrityError, "PHASE3_PERSISTED_LIFECYCLE_UNIVERSE_MISMATCH"):
                load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)

    def test_persisted_loader_correct_durable_reread_passes_authoritative_rebind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = build_persisted_phase3_run(root)
            rows, loaded_summary = load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)
            self.assertEqual(len(rows), 6)
            self.assertEqual(loaded_summary, summary)
            self.assertEqual({row["source15mArtifactSha256"] for row in rows}, {summary["source15mArtifactSha256"]})
            self.assertEqual({row["source5mArtifactSha256"] for row in rows}, {summary["source5mArtifactSha256"]})

    def test_artifact_store_is_deterministic_and_identity_conflict_safe(self):
        rows, _ = self.build()
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            pa = Path(a) / "canonical_lifecycle_outcomes.jsonl"
            pb = Path(b) / "canonical_lifecycle_outcomes.jsonl"
            CanonicalLifecycleOutcomeArtifactStore(pa, validator=validate_canonical_lifecycle_outcome_record).append_many(rows)
            CanonicalLifecycleOutcomeArtifactStore(pb, validator=validate_canonical_lifecycle_outcome_record).append_many(rows)
            self.assertEqual(pa.read_bytes(), pb.read_bytes())
            mutated = copy.deepcopy(rows[0])
            mutated["outcome15m"]["closeReturnPct"] += 0.01
            store = CanonicalLifecycleOutcomeArtifactStore(pa, validator=validate_canonical_lifecycle_outcome_record)
            with self.assertRaises(Exception):
                store.append_if_absent(mutated)


if __name__ == "__main__":
    unittest.main()
