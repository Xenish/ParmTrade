import ast
import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

import main
from post_entry_research.registration import (
    REGISTRATION_REGISTERED, register_main_lifecycles_from_timeline,
)
from post_entry_research.scheduler import get_due_snapshot_obligations
from post_entry_research.tracker import PostEntryTrackerRepository, TRACKER_ACTIVE
from stage0_baseline import load_stage0_fixture, verify_stage0_fixture
from test_post_entry_stage0 import build_current_stage0_payload
from test_post_entry_stage2 import (
    CURRENT_FIXTURE_PATH, FIXTURE_PATH, ScannerParityHarness, normalized_output,
)

BASE_DIR = Path(__file__).resolve().parent
ENTRY = 1785947400000
EXPECTED_STAGE0_HASH = "323f52cc044c518e979a8dbafeae3b9f59fd88f8630f32f82485a5ee652b054c"
EXPECTED_STAGE1 = {
    "post_entry_research/__init__.py": "2ddb9c5989544d47be9b9229655dd0c66248fbb7d49be68e9849ba321c9c5ea2",
    "post_entry_research/version.py": "c03a22662c78499817afbeab703132a9c435f848f3d15cd2b74213fb01574ff8",
    "post_entry_research/config.py": "c04893047389bf68430b4072e97009eb84cf115d96bc16fa3f7f5c57ba7e83a1",
    "post_entry_research/models.py": "cd1d6a9e109473711eb0b526b03f923dedbce034d8e3443b000d48a97cef8399",
    "post_entry_research/analysis_contract.py": "124d09f884a29b4ab9b0ef3623ec2d65ed8f9d077a1dc033459c497d36592d43",
    "fixtures/post_entry_stage1_contract_v1.json": "08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a",
}
EXPECTED_STAGE2_FIXTURE_SHA = "fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c"


def setUpModule():
    """Keep this regression suite hermetic as new sidecar evaluators are added."""

    global _evaluation_candle_patch
    _evaluation_candle_patch = patch("main.get_evaluation_candles", return_value=[])
    _evaluation_candle_patch.start()


def tearDownModule():
    _evaluation_candle_patch.stop()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def realistic_result():
    fixture = json.loads(CURRENT_FIXTURE_PATH.read_text(encoding="utf-8"))
    item = copy.deepcopy(fixture["cases"]["matchedComplete"]["output"]["results"][0])
    item["signalTimeMs"] = ENTRY
    item["signalTimeUtc"] = datetime.fromtimestamp(ENTRY / 1000, timezone.utc).isoformat(timespec="seconds")
    item["signalCandleOpenTime"] = ENTRY - 15 * 60_000
    item["signalCandleCloseTime"] = ENTRY - 1
    item["signalPrice"] = 100.0
    item["analysisPrice"] = 100.0
    item["currentPrice"] = 100.0
    item["lastPrice"] = 100.0
    item["signalId"] = None
    item["signalEvent"] = "HISTORICAL_SNAPSHOT"
    return item


class Stage3RegressionTest(unittest.TestCase):
    def test_stage0_semantic_hash_is_unchanged(self):
        verification = verify_stage0_fixture(build_current_stage0_payload(), load_stage0_fixture())
        self.assertTrue(verification["verified"])
        self.assertEqual(verification["semanticHash"], EXPECTED_STAGE0_HASH)

    def test_legacy_config_hash_excludes_only_reviewed_additive_sections(self):
        self.assertEqual(
            main.LEGACY_CONFIG_HASH_ADDITIVE_SECTION_ALLOWLIST,
            frozenset({
                "canonicalCandidateObservation",
                "prod4LongEntryPolicy",
                "roleLifecycleKernel",
                "rolePolicy",
            }),
        )
        config = main.build_model_config()
        baseline = main.build_config_hash(config)
        for section in main.LEGACY_CONFIG_HASH_ADDITIVE_SECTION_ALLOWLIST:
            changed = copy.deepcopy(config)
            changed[section] = {"independentSidecarRevision": section}
            with self.subTest(section=section):
                self.assertEqual(main.build_config_hash(changed), baseline)

        changed_legacy = copy.deepcopy(config)
        changed_legacy["filters"]["minPriceChange1hPct"] += 0.01
        self.assertNotEqual(main.build_config_hash(changed_legacy), baseline)

        unknown_addition = copy.deepcopy(config)
        unknown_addition["unreviewedAdditiveSection"] = {"enabled": True}
        self.assertNotEqual(main.build_config_hash(unknown_addition), baseline)

    def test_stage1_core_and_fixture_are_byte_identical(self):
        for relative, expected in EXPECTED_STAGE1.items():
            with self.subTest(relative=relative):
                self.assertEqual(sha(BASE_DIR / relative), expected)

    def test_stage2_parity_fixture_is_byte_identical(self):
        self.assertEqual(sha(FIXTURE_PATH), EXPECTED_STAGE2_FIXTURE_SHA)

    def test_stage2_candidate_prod_v2_output_and_request_parity_is_exact(self):
        fixture = json.loads(CURRENT_FIXTURE_PATH.read_text(encoding="utf-8"))
        harness = ScannerParityHarness()
        try:
            for name, kwargs in harness.specs().items():
                with self.subTest(case=name):
                    output, request_contract, _ = harness.run_case(**kwargs)
                    self.assertEqual(output, fixture["cases"][name]["output"])
                    self.assertEqual(request_contract, fixture["cases"][name]["requestContract"])
        finally:
            harness.close()

    def test_main_lifecycle_new_registers_but_expiry_does_not_cancel_tracker(self):
        t0 = datetime.fromtimestamp(ENTRY / 1000, timezone.utc)
        timeline = [{
            "effectiveTimeUtc": t0.isoformat(timespec="seconds"),
            "status": "COMPLETED", "matchedResults": [realistic_result()],
            "uncertainSymbols": [], "modelMetadataRef": {},
        }]
        main.rebuild_batch_lifecycle(timeline)
        repo = PostEntryTrackerRepository()
        registration = register_main_lifecycles_from_timeline(timeline, repo)
        self.assertEqual(sum(x.status == REGISTRATION_REGISTERED for x in registration), 1)
        lifecycle_id = repo.all()[0].lifecycle_id

        # Two missing scanner points exceed continuity grace and EXPIRE the main
        # lifecycle, but the independent post-entry tracker must stay ACTIVE.
        for minutes in (15, 30):
            point = t0.timestamp() * 1000 + minutes * 60_000
            timeline.append({
                "effectiveTimeUtc": datetime.fromtimestamp(point / 1000, timezone.utc).isoformat(timespec="seconds"),
                "status": "COMPLETED", "matchedResults": [], "uncertainSymbols": [],
                "modelMetadataRef": {},
            })
        _, history = main.rebuild_batch_lifecycle(timeline)
        self.assertEqual(history["signals"][0]["lifecycleStatus"], "EXPIRED")
        register_main_lifecycles_from_timeline(timeline, repo)
        tracker = repo.get(lifecycle_id)
        self.assertEqual(tracker.status, TRACKER_ACTIVE)
        self.assertEqual(tracker.end_time_ms, ENTRY + 240 * 60_000)
        self.assertEqual([x.minutes_since_entry for x in get_due_snapshot_obligations(repo, ENTRY + 30 * 60_000)], [0, 15, 30])

    def test_stage3_modules_do_not_import_market_or_network_layers(self):
        forbidden = ("import main", "from main", "import requests", "from requests", "market_structure")
        for relative in (
            "post_entry_research/tracker.py", "post_entry_research/scheduler.py",
            "post_entry_research/state_store.py", "post_entry_research/registration.py",
        ):
            text = (BASE_DIR / relative).read_text(encoding="utf-8")
            for token in forbidden:
                with self.subTest(file=relative, token=token):
                    self.assertNotIn(token, text)

    def test_stage3_tracker_contract_remains_free_of_stage5_plus_runtime(self):
        # Stage-5 running/delta modules now legitimately exist, but Stage-3
        # tracker/scheduler/persistence code must remain unaware of them. The
        # preserved invariant is reverse-dependency isolation.
        stage3_modules = (
            "post_entry_research/tracker.py",
            "post_entry_research/scheduler.py",
            "post_entry_research/state_store.py",
            "post_entry_research/registration.py",
        )
        forbidden_prefixes = (
            "post_entry_research.running_state",
            "post_entry_research.deltas",
            "post_entry_research.derived",
            "post_entry_phase_adapter",
            "post_entry_stage5",
            "post_entry_research.future_labels",
            "post_entry_research.future_label_config",
            "post_entry_research.future_label_artifacts",
            "post_entry_research.label_math",
            "post_entry_stage6",
            "post_entry_research.policy_simulator",
        )
        for relative in stage3_modules:
            tree = ast.parse((BASE_DIR / relative).read_text(encoding="utf-8"))
            imported_modules = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported_modules.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported_modules.add(node.module)
            for module in imported_modules:
                for prefix in forbidden_prefixes:
                    with self.subTest(file=relative, module=module, prefix=prefix):
                        self.assertFalse(module == prefix or module.startswith(prefix + "."))
        # Stage-6 may exist globally now, but Stage-3 modules above must not
        # depend on it. Stage-7 policy implementation is still absent.
        self.assertFalse((BASE_DIR / "post_entry_research/policy_simulator.py").exists())


    def _context(self):
        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        return main.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:30:00+00:00",
            "15m", "UTC", server,
        )

    def _snapshot(self):
        return {
            "analysisContext": {}, "summary": {"matchedSymbols": 1},
            "rejectionSummary": {}, "results": [realistic_result()],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }

    def _run(self, root, *, config=None):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        config = config or main.DEFAULT_POST_ENTRY_CONFIG
        with patch("main.BACKTEST_RUNS_PATH", root), \
             patch("main.POST_ENTRY_CONFIG", config), \
             patch("main.get_exchange_symbols", return_value=[]), \
             patch("main.get_spot_symbols", return_value=set()), \
             patch("main.run_historical_snapshot", return_value=copy.deepcopy(self._snapshot())), \
             patch("main.evaluate_historical_outcomes_with_workers", side_effect=lambda signals, *a, **k: main.historical_outcome_summary(signals)), \
             patch("main.evaluate_outcome_record_sets", return_value=None), \
             patch("main.build_mfe_path_analysis", return_value=None):
            return main.run_batch_historical(self._context(), enable_tp_sl=False, enable_post_entry_collection=False)

    def test_batch_new_main_lifecycle_persists_unacked_tracker_state(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            self.assertEqual(self._run(root), 0)
            run_dir = next(root.iterdir())
            state_path = run_dir / main.POST_ENTRY_TRACKER_STATE_FILENAME
            self.assertTrue(state_path.exists())
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["trackers"]), 1)
            tracker = next(iter(payload["trackers"].values()))
            self.assertEqual(tracker["status"], "ACTIVE")
            self.assertEqual(tracker["completedSnapshotTimesMs"], [])
            self.assertEqual(len(tracker["pendingSnapshotTimesMs"]), 17)
            self.assertEqual(tracker["nextPendingSnapshotTimeMs"], ENTRY)

    def test_disabled_batch_does_not_write_tracker_state(self):
        from tempfile import TemporaryDirectory
        from post_entry_research.config import PostEntryConfig
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            self.assertEqual(self._run(root, config=PostEntryConfig(enabled=False)), 0)
            run_dir = next(root.iterdir())
            self.assertFalse((run_dir / main.POST_ENTRY_TRACKER_STATE_FILENAME).exists())

class Stage3FixtureContractTest(unittest.TestCase):
    def test_realistic_epoch_tracker_fixture_matches_exact_builders(self):
        from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG, post_entry_config_hash
        from post_entry_research.registration import register_post_entry_lifecycle
        from post_entry_research.scheduler import get_due_snapshot_obligations, required_tail_replay_end_ms
        from post_entry_research.state_store import build_tracker_state_payload
        from post_entry_research.tracker import PostEntryTrackerRepository

        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle({
            "signalId": "TESTUSDT-1785947400000",
            "symbol": "TESTUSDT",
            "signalEvent": "NEW",
            "signalDirection": "LONG",
            "signalTimeMs": ENTRY,
            "signalPrice": 100.0,
            "dataQuality": "COMPLETE",
        }, repo)
        actual = {
            "fixtureVersion": "post-entry-stage3-tracker-state-v1",
            "entryTimeUtc": "2026-08-05T16:30:00+00:00",
            "entryTimeMs": ENTRY,
            "configHash": post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG),
            "state": build_tracker_state_payload(repo),
            "dueAtT45": [
                item.to_dict() for item in get_due_snapshot_obligations(
                    repo, ENTRY + 45 * 60_000
                )
            ],
            "tailReplayAtScanEndT60": {
                "scanEndMs": ENTRY + 60 * 60_000,
                "requiredTailEndMs": required_tail_replay_end_ms(
                    repo, ENTRY + 60 * 60_000
                ),
            },
        }
        expected = json.loads(
            (BASE_DIR / "fixtures/post_entry_stage3_tracker_state_v1.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(actual, expected)

class BatchResumeStage3Test(unittest.TestCase):
    def test_interrupted_batch_resume_preserves_single_tracker_and_catches_up(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from post_entry_research.scheduler import get_due_snapshot_obligations
        from post_entry_research.state_store import PostEntryTrackerStateStore

        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = main.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:45:00+00:00",
            "15m", "UTC", server,
        )
        matched = {
            "analysisContext": {}, "summary": {"matchedSymbols": 1},
            "rejectionSummary": {}, "results": [realistic_result()],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }
        empty = {
            "analysisContext": {}, "summary": {"matchedSymbols": 0},
            "rejectionSummary": {}, "results": [],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }

        def common(root, effect):
            return (
                patch("main.BACKTEST_RUNS_PATH", root),
                patch("main.get_exchange_symbols", return_value=[]),
                patch("main.get_spot_symbols", return_value=set()),
                patch("main.run_historical_snapshot", side_effect=effect),
                patch("main.evaluate_historical_outcomes_with_workers", side_effect=lambda signals, *a, **k: main.historical_outcome_summary(signals)),
                patch("main.evaluate_outcome_record_sets", return_value=None),
                patch("main.build_mfe_path_analysis", return_value=None),
            )

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            patches = common(root, [copy.deepcopy(matched), KeyboardInterrupt()])
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                self.assertEqual(main.run_batch_historical(context, enable_tp_sl=False, enable_post_entry_collection=False), 130)
            run_dir = next(root.iterdir())
            store = PostEntryTrackerStateStore(run_dir / main.POST_ENTRY_TRACKER_STATE_FILENAME)
            repo = store.load()
            self.assertEqual(len(repo), 1)
            self.assertEqual(
                [item.minutes_since_entry for item in get_due_snapshot_obligations(repo, ENTRY + 15 * 60_000)],
                [0, 15],
            )

            patches = common(root, [copy.deepcopy(empty)])
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                self.assertEqual(
                    main.run_batch_historical(context, resume_directory=run_dir, enable_tp_sl=False, enable_post_entry_collection=False),
                    0,
                )
            resumed = store.load()
            self.assertEqual(len(resumed), 1)
            self.assertEqual(
                [item.minutes_since_entry for item in get_due_snapshot_obligations(resumed, ENTRY + 15 * 60_000)],
                [0, 15],
            )

    def test_resume_existing_enabled_state_with_disabled_config_hard_fails(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from post_entry_research.config import PostEntryConfig
        from post_entry_research.state_store import PostEntryStateConfigMismatch

        server = int(datetime(2026, 8, 6, tzinfo=timezone.utc).timestamp() * 1000)
        context = main.build_batch_analysis_context(
            "2026-08-05T16:30:00+00:00", "2026-08-05T16:45:00+00:00",
            "15m", "UTC", server,
        )
        matched = {
            "analysisContext": {}, "summary": {"matchedSymbols": 1},
            "rejectionSummary": {}, "results": [realistic_result()],
            "uncertainSymbols": set(), "failedSymbols": 0,
        }

        def common(root, effect):
            return (
                patch("main.BACKTEST_RUNS_PATH", root),
                patch("main.get_exchange_symbols", return_value=[]),
                patch("main.get_spot_symbols", return_value=set()),
                patch("main.run_historical_snapshot", side_effect=effect),
                patch("main.evaluate_historical_outcomes_with_workers", side_effect=lambda signals, *a, **k: main.historical_outcome_summary(signals)),
                patch("main.evaluate_outcome_record_sets", return_value=None),
                patch("main.build_mfe_path_analysis", return_value=None),
            )

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            patches = common(root, [copy.deepcopy(matched), KeyboardInterrupt()])
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
                self.assertEqual(main.run_batch_historical(context, enable_tp_sl=False, enable_post_entry_collection=False), 130)
            run_dir = next(root.iterdir())
            state_path = run_dir / main.POST_ENTRY_TRACKER_STATE_FILENAME
            before = state_path.read_bytes()

            patches = common(root, [])
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], \
                 patch("main.POST_ENTRY_CONFIG", PostEntryConfig(enabled=False)):
                with self.assertRaises(PostEntryStateConfigMismatch):
                    main.run_batch_historical(
                        context, resume_directory=run_dir, enable_tp_sl=False
                    , enable_post_entry_collection=False)
            self.assertEqual(state_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
