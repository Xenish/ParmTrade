import copy
import json
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
import post_entry_research.collector as collector
from api_quota import QuotaEmergencyError
from pareto_selection import pareto_selection_config_hash
from post_entry_research.acquisition import (
    PostEntryCancellationToken, PostEntryCollectionCancelledError,
    PostEntryCollectionRetryableError,
    PostEntryMarketDataProvider,
)
from post_entry_research.collector import run_post_entry_collection_pass
from post_entry_research.config import (
    DEFAULT_POST_ENTRY_CONFIG,
    post_entry_config_hash,
)
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository
from test_post_entry_stage4 import ENTRY, IV15, observation, thresholds
from test_post_entry_stage4_hardening import available_ms_shadow, timeline_result


PARITY_FILES = (
    "post_entry_feature_path.jsonl",
    "post_entry_market_structure_raw.jsonl",
    "post_entry_tracker_state.json",
    "post_entry_collection_summary.json",
    "post_entry_collection_progress.json",
)


def fixture_repository():
    repository = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
    for lifecycle_id, symbol, price in (
        ("BTC-A", "BTCUSDT", 100.0),
        ("BTC-B", "BTCUSDT", 101.0),
        ("ETH-A", "ETHUSDT", 200.0),
        ("SOL-A", "SOLUSDT", 50.0),
    ):
        repository.register_plan(build_lifecycle_plan(
            lifecycle_id, symbol, "LONG", ENTRY, price,
            DEFAULT_POST_ENTRY_CONFIG,
        ))
    return repository


def fixture_observations():
    payloads = {}
    for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        for analysis_time in (ENTRY, ENTRY + IV15):
            payloads[(symbol, analysis_time)] = observation(
                symbol, analysis_time,
                market_structure=available_ms_shadow(symbol, analysis_time),
            )
    return payloads


def fixture_timeline():
    return [{
        "effectiveTimeMs": ENTRY,
        "effectiveTimeUtc": "2027-01-15T08:00:00+00:00",
        "status": "COMPLETED",
        "matchedResults": [timeline_result("BTCUSDT", ENTRY)],
    }]


class InstrumentedProvider:
    def __init__(self, payloads, *, failure=None):
        self.payloads = payloads
        self.failure = failure
        self.lock = threading.Lock()
        self.calls = []
        self.completions = []
        self.active = 0
        self.max_active = 0
        self.active_by_symbol = {}
        self.max_active_by_symbol = {}

    def acquire(self, symbol, analysis_time):
        key = (symbol, analysis_time)
        with self.lock:
            self.calls.append(key)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.active_by_symbol[symbol] = self.active_by_symbol.get(symbol, 0) + 1
            self.max_active_by_symbol[symbol] = max(
                self.max_active_by_symbol.get(symbol, 0),
                self.active_by_symbol[symbol],
            )
        try:
            if self.failure is not None:
                error = self.failure(symbol, analysis_time)
                if error is not None:
                    raise error
            # Force completion order away from sequence order.
            time.sleep({"BTCUSDT": 0.03, "ETHUSDT": 0.012}.get(symbol, 0.003))
            return copy.deepcopy(self.payloads[key])
        finally:
            with self.lock:
                self.completions.append(key)
                self.active -= 1
                self.active_by_symbol[symbol] -= 1

    def request_counts(self):
        with self.lock:
            return {"postEntryRequestCount": len(self.calls)}


def run_fixture(
    directory, workers, instrumented, *, repository=None,
    scheduler_observer=None, checkpoint_callback=None,
):
    repository = repository or fixture_repository()
    state_store = PostEntryTrackerStateStore(
        Path(directory) / "post_entry_tracker_state.json"
    )
    state_store.save(repository)
    provider = PostEntryMarketDataProvider(
        instrumented.acquire,
        passthrough_exceptions=(QuotaEmergencyError,),
    )
    summary = run_post_entry_collection_pass(
        repository=repository,
        state_store=state_store,
        timeline=fixture_timeline(),
        provider=provider,
        run_dir=directory,
        scan_end_ms=ENTRY,
        collection_as_of_ms=ENTRY + IV15,
        thresholds=thresholds(),
        request_counts=instrumented.request_counts,
        max_workers=workers,
        scheduler_observer=scheduler_observer,
        checkpoint_callback=checkpoint_callback,
    )
    return repository, summary


class PostEntryParallelParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payloads = fixture_observations()

    def test_workers_one_and_eight_are_byte_identical_and_bounded(self):
        events = []
        with TemporaryDirectory() as sequential_dir, TemporaryDirectory() as parallel_dir:
            sequential = InstrumentedProvider(self.payloads)
            parallel = InstrumentedProvider(self.payloads)
            _, sequential_summary = run_fixture(sequential_dir, 1, sequential)
            _, parallel_summary = run_fixture(
                parallel_dir, 8, parallel, scheduler_observer=events.append
            )

            for filename in (
                "post_entry_feature_path.jsonl",
                "post_entry_market_structure_raw.jsonl",
                "post_entry_tracker_state.json",
            ):
                self.assertEqual(
                    (Path(sequential_dir) / filename).read_bytes(),
                    (Path(parallel_dir) / filename).read_bytes(),
                    filename,
                )
            self.assertEqual(sequential_summary, parallel_summary)
            self.assertEqual(sequential.request_counts(), parallel.request_counts())
            self.assertNotIn(("BTCUSDT", ENTRY), parallel.calls)
            self.assertGreaterEqual(parallel.max_active, 2)
            self.assertLessEqual(parallel.max_active, 8)
            self.assertTrue(all(
                maximum == 1
                for maximum in parallel.max_active_by_symbol.values()
            ))
            self.assertTrue(events)
            self.assertLessEqual(
                max(event["readyBufferSize"] for event in events), 16
            )
            self.assertLessEqual(
                max(event["activeFetchCount"] for event in events), 8
            )

    def test_referenced_collection_materializes_inventory_once(self):
        from market_structure_research.payload_store import ResearchPayloadStore, artifact_storage_contract

        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = ResearchPayloadStore(root, create=True)
            store.checkpoint_manifest()
            (root / "run_metadata.json").write_text(json.dumps({
                "mode": "BATCH_HISTORICAL", "artifactStorage": artifact_storage_contract(),
            }))
            original = ResearchPayloadStore._materialize_manifest_locked
            with patch.object(
                ResearchPayloadStore, "_materialize_manifest_locked",
                autospec=True, side_effect=original,
            ) as materialize:
                run_fixture(directory, 1, InstrumentedProvider(self.payloads))
            self.assertEqual(materialize.call_count, 1)
            reopened = ResearchPayloadStore(root)
            self.assertEqual(json.loads(reopened.manifest_path.read_text()), reopened.manifest)

    def test_referenced_ack_recovers_before_final_inventory_export(self):
        from market_structure_research.payload_store import ResearchPayloadStore, artifact_storage_contract

        with TemporaryDirectory() as directory, TemporaryDirectory() as reference:
            for folder in (directory, reference):
                root = Path(folder)
                store = ResearchPayloadStore(root, create=True)
                store.checkpoint_manifest()
                (root / "run_metadata.json").write_text(json.dumps({
                    "mode": "BATCH_HISTORICAL", "artifactStorage": artifact_storage_contract(),
                }))
            root = Path(directory)
            def fail_after_first_group(symbol, analysis_time):
                if symbol == "ETHUSDT":
                    return RuntimeError("stop after durable ACK")
                return None
            with self.assertRaisesRegex(RuntimeError, "durable ACK"):
                run_fixture(directory, 1, InstrumentedProvider(self.payloads, failure=fail_after_first_group))
            reopened = ResearchPayloadStore(root)
            exported = json.loads(reopened.manifest_path.read_text())
            self.assertGreater(
                reopened.manifest["lastManifestJournalSequence"],
                exported["lastManifestJournalSequence"],
            )
            state = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
            run_fixture(directory, 1, InstrumentedProvider(self.payloads), repository=state.load())
            run_fixture(reference, 1, InstrumentedProvider(self.payloads))
            for filename in PARITY_FILES:
                self.assertEqual((root / filename).read_bytes(), (Path(reference) / filename).read_bytes(), filename)

    def test_completed_artifact_resume_does_not_refetch(self):
        with TemporaryDirectory() as directory:
            first = InstrumentedProvider(self.payloads)
            run_fixture(directory, 4, first)
            before = {
                filename: (Path(directory) / filename).read_bytes()
                for filename in PARITY_FILES
            }
            state_store = PostEntryTrackerStateStore(
                Path(directory) / "post_entry_tracker_state.json"
            )
            loaded = state_store.load()
            resumed = InstrumentedProvider(self.payloads, failure=lambda *_: AssertionError(
                "completed obligation refetch edilmemeli"
            ))
            run_fixture(directory, 4, resumed, repository=loaded)
            self.assertEqual(resumed.calls, [])
            for filename in (
                "post_entry_feature_path.jsonl",
                "post_entry_market_structure_raw.jsonl",
                "post_entry_tracker_state.json",
            ):
                self.assertEqual(
                    before[filename], (Path(directory) / filename).read_bytes(),
                    filename,
                )

    def test_progress_is_monotonic(self):
        progress = []
        original = collector._atomic_write_json

        def capture(path, payload):
            if Path(path).name == "post_entry_collection_progress.json":
                progress.append(payload["completedObligations"])
            return original(path, payload)

        with TemporaryDirectory() as directory, patch.object(
            collector, "_atomic_write_json", side_effect=capture
        ):
            run_fixture(directory, 4, InstrumentedProvider(self.payloads))
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[0], 0)
        self.assertEqual(progress[-1], 8)

    def test_quota_checkpoint_runs_at_durable_collection_boundaries(self):
        checkpoints = []
        with TemporaryDirectory() as directory:
            run_fixture(
                directory, 4, InstrumentedProvider(self.payloads),
                checkpoint_callback=lambda: checkpoints.append("checkpoint"),
            )
        # Initial progress + fetched groups + committed rows + final progress.
        self.assertGreaterEqual(len(checkpoints), 10)


class PostEntryParallelFailureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payloads = fixture_observations()

    def test_worker_exception_writes_no_failed_group_artifact_or_ack(self):
        failure = lambda symbol, _: (
            PostEntryCollectionRetryableError("temporary")
            if symbol == "BTCUSDT" else None
        )
        with TemporaryDirectory() as directory:
            repository = fixture_repository()
            with self.assertRaises(PostEntryCollectionRetryableError):
                run_fixture(
                    directory, 4,
                    InstrumentedProvider(self.payloads, failure=failure),
                    repository=repository,
                )
            rows = [
                json.loads(line)
                for line in (Path(directory) / "post_entry_feature_path.jsonl").read_text().splitlines()
            ]
            self.assertFalse(any(
                row["symbol"] == "BTCUSDT"
                and row["analysisTimeMs"] == ENTRY + IV15
                for row in rows
            ))
            self.assertNotIn(
                ENTRY + IV15,
                repository.get("BTC-A").completed_snapshot_times_ms,
            )

    def test_quota_emergency_cancels_without_ack(self):
        failure = lambda symbol, _: (
            QuotaEmergencyError("POST_ENTRY_EMERGENCY")
            if symbol == "BTCUSDT" else None
        )
        with TemporaryDirectory() as directory:
            repository = fixture_repository()
            with self.assertRaises(QuotaEmergencyError):
                run_fixture(
                    directory, 4,
                    InstrumentedProvider(self.payloads, failure=failure),
                    repository=repository,
                )
            rows = [
                json.loads(line)
                for line in (Path(directory) / "post_entry_feature_path.jsonl").read_text().splitlines()
            ]
            self.assertFalse(any(
                row["symbol"] == "BTCUSDT"
                and row["analysisTimeMs"] == ENTRY + IV15
                for row in rows
            ))
            self.assertNotIn(
                ENTRY + IV15,
                repository.get("BTC-A").completed_snapshot_times_ms,
            )

    def test_quota_emergency_cooperatively_stops_active_workers(self):
        token = PostEntryCancellationToken()
        barrier = threading.Barrier(3)
        steps = {"BUSDT": 0, "CUSDT": 0}
        lock = threading.Lock()

        def acquire(symbol, _):
            barrier.wait(timeout=1)
            if symbol == "AUSDT":
                raise QuotaEmergencyError("probe")
            for _ in range(200):
                token.raise_if_cancelled()
                with lock:
                    steps[symbol] += 1
                time.sleep(0.002)
            return {}

        items = tuple(
            collector.PostEntryGroupWorkItem(
                index, symbol, ENTRY, (object(),), (object(),), (), None
            )
            for index, symbol in enumerate(("AUSDT", "BUSDT", "CUSDT"))
        )
        provider = PostEntryMarketDataProvider(
            acquire, passthrough_exceptions=(QuotaEmergencyError,)
        )
        started = time.monotonic()
        with self.assertRaises(QuotaEmergencyError):
            list(collector._iter_post_entry_fetch_results(
                items, provider=provider, thresholds={}, max_workers=3,
                cancellation_token=token,
            ))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(token.is_cancelled())
        self.assertTrue(all(count < 200 for count in steps.values()))

    def test_keyboard_interrupt_waits_for_active_worker_before_scope_exit(self):
        token = PostEntryCancellationToken()
        barrier = threading.Barrier(2)
        release = threading.Event()
        blocked_finished = threading.Event()

        def acquire(symbol, _):
            barrier.wait(timeout=1)
            if symbol == "AUSDT":
                raise KeyboardInterrupt()
            try:
                release.wait(timeout=2)
                token.raise_if_cancelled()
                return {}
            finally:
                blocked_finished.set()

        items = tuple(
            collector.PostEntryGroupWorkItem(
                index, symbol, ENTRY, (object(),), (object(),), (), None
            )
            for index, symbol in enumerate(("AUSDT", "BUSDT"))
        )
        provider = PostEntryMarketDataProvider(acquire)
        releaser = threading.Timer(0.05, release.set)
        releaser.start()
        started = time.monotonic()
        try:
            with self.assertRaises(KeyboardInterrupt):
                list(collector._iter_post_entry_fetch_results(
                    items, provider=provider, thresholds={}, max_workers=2,
                    cancellation_token=token,
                ))
        finally:
            release.set()
            releaser.cancel()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(blocked_finished.is_set())

    def test_interrupt_resume_matches_uninterrupted_run(self):
        interrupted_once = {"value": False}

        def interrupt(symbol, _):
            if symbol == "BTCUSDT" and not interrupted_once["value"]:
                interrupted_once["value"] = True
                return KeyboardInterrupt()
            return None

        with TemporaryDirectory() as resumed_dir, TemporaryDirectory() as reference_dir:
            repository = fixture_repository()
            with self.assertRaises(KeyboardInterrupt):
                run_fixture(
                    resumed_dir, 4,
                    InstrumentedProvider(self.payloads, failure=interrupt),
                    repository=repository,
                )
            state_store = PostEntryTrackerStateStore(
                Path(resumed_dir) / "post_entry_tracker_state.json"
            )
            run_fixture(
                resumed_dir, 4, InstrumentedProvider(self.payloads),
                repository=state_store.load(),
            )
            run_fixture(reference_dir, 4, InstrumentedProvider(self.payloads))
            for filename in PARITY_FILES:
                self.assertEqual(
                    (Path(resumed_dir) / filename).read_bytes(),
                    (Path(reference_dir) / filename).read_bytes(),
                    filename,
                )


class PostEntryOperationalConfigTest(unittest.TestCase):
    def test_worker_count_does_not_change_semantic_or_pareto_hashes(self):
        post_entry_hash = post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG)
        pareto_hash = pareto_selection_config_hash()
        for workers in (1, 4, 8):
            config = main.parallel_config_with_post_entry_workers(
                main.profile_config("P0"), workers
            )
            self.assertEqual(config.post_entry_workers, workers)
            self.assertEqual(
                post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG), post_entry_hash
            )
            self.assertEqual(pareto_selection_config_hash(), pareto_hash)

    def test_cli_override_parses_and_validates(self):
        args = main.parse_arguments([
            "--from", "2026-08-01T00:00:00Z",
            "--to", "2026-08-01T01:00:00Z",
            "--step", "15m",
            "--post-entry-workers", "8",
        ])
        self.assertEqual(args.post_entry_workers, 8)
        with self.assertRaises(ValueError):
            main.parallel_config_with_post_entry_workers(
                main.profile_config("P0"), 9
            )

    def test_runtime_metadata_contains_post_entry_workers(self):
        config = main.parallel_config_with_post_entry_workers(
            main.profile_config("P0"), 4
        )
        context = main.build_batch_analysis_context(
            "2026-08-01T00:00:00Z", "2026-08-01T00:15:00Z",
            "15m", "UTC",
            int(datetime(2026, 8, 1, 2, tzinfo=timezone.utc).timestamp() * 1000),
        )
        metadata = main.batch_metadata(
            context, Path("run"), datetime.now(timezone.utc), "RUNNING", [],
            main.HistoricalWorkerConfig(), parallel_config=config,
        )
        self.assertEqual(metadata["postEntryWorkers"], 4)
        self.assertEqual(metadata["parallelExecution"]["postEntryWorkers"], 4)

    def test_resumed_worker_four_is_preserved_without_source(self):
        workers, source = main.resolve_resumed_post_entry_workers({
            "parallelExecution": {"postEntryWorkers": 4}
        })
        self.assertEqual(workers, 4)
        self.assertEqual(source, main.POST_ENTRY_WORKERS_SOURCE_RESUMED)

    def test_attributed_cli_worker_four_survives_resume(self):
        workers, source = main.resolve_resumed_post_entry_workers({
            "parallelExecution": {
                "postEntryWorkers": 4,
                "postEntryWorkersSource": main.POST_ENTRY_WORKERS_SOURCE_CLI,
            }
        })
        self.assertEqual(workers, 4)
        self.assertEqual(source, main.POST_ENTRY_WORKERS_SOURCE_CLI)

    def test_worker_source_is_persisted_in_runtime_metadata(self):
        config = main.parallel_config_with_post_entry_workers(
            main.profile_config("P0"), 4
        )
        context = main.build_batch_analysis_context(
            "2026-08-01T00:00:00Z", "2026-08-01T00:15:00Z",
            "15m", "UTC",
            int(datetime(2026, 8, 1, 2, tzinfo=timezone.utc).timestamp() * 1000),
        )
        metadata = main.batch_metadata(
            context, Path("run"), datetime.now(timezone.utc), "RUNNING", [],
            main.HistoricalWorkerConfig(), parallel_config=config,
            post_entry_workers_source=main.POST_ENTRY_WORKERS_SOURCE_CLI,
        )
        self.assertEqual(
            metadata["postEntryWorkersSource"],
            main.POST_ENTRY_WORKERS_SOURCE_CLI,
        )
        self.assertEqual(
            metadata["parallelExecution"]["postEntryWorkersSource"],
            main.POST_ENTRY_WORKERS_SOURCE_CLI,
        )

    def test_invalid_resumed_worker_metadata_is_not_coerced(self):
        for value in (True, 4.9, "4"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                main.resolve_resumed_post_entry_workers({
                    "parallelExecution": {"postEntryWorkers": value}
                })

    def test_production_timeline_reuse_enrichment_is_enabled(self):
        self.assertTrue(main.POST_ENTRY_TIMELINE_REUSE_ENRICHMENT_ENABLED)

    def test_research_limiter_scope_is_isolated_from_scanner_globals(self):
        old = (
            main.ACTIVE_REQUEST_METRICS,
            main.ACTIVE_RATE_LIMIT_TELEMETRY,
            main.ACTIVE_ENDPOINT_LIMITERS,
            main.ACTIVE_REQUEST_CANCELLATION_TOKEN,
            main.ACTIVE_PARALLEL_PROFILE_NAME,
        )
        scanner_metrics = main.RequestMetrics()
        scanner_telemetry = object()
        scanner_limiter = object()
        scanner_cancellation = object()
        main.ACTIVE_REQUEST_METRICS = scanner_metrics
        main.ACTIVE_RATE_LIMIT_TELEMETRY = scanner_telemetry
        main.ACTIVE_ENDPOINT_LIMITERS = scanner_limiter
        main.ACTIVE_REQUEST_CANCELLATION_TOKEN = scanner_cancellation
        main.ACTIVE_PARALLEL_PROFILE_NAME = "P2"
        try:
            config = main.profile_config("P0")
            with main.post_entry_collection_request_scope(config) as research:
                self.assertIsNot(main.ACTIVE_RATE_LIMIT_TELEMETRY, scanner_telemetry)
                self.assertIsNot(main.ACTIVE_ENDPOINT_LIMITERS, scanner_limiter)
                self.assertEqual(
                    main.ACTIVE_ENDPOINT_LIMITERS.config.post_entry_workers, 4
                )
                self.assertIs(
                    main.ACTIVE_REQUEST_CANCELLATION_TOKEN,
                    research.cancellation_token,
                )
                main.record_logical_request(
                    "/fapi/v1/klines", {"interval": "15m"}
                )
                self.assertEqual(research.snapshot()["futures15mRequestCount"], 1)
            self.assertIs(main.ACTIVE_REQUEST_METRICS, scanner_metrics)
            self.assertIs(main.ACTIVE_RATE_LIMIT_TELEMETRY, scanner_telemetry)
            self.assertIs(main.ACTIVE_ENDPOINT_LIMITERS, scanner_limiter)
            self.assertIs(
                main.ACTIVE_REQUEST_CANCELLATION_TOKEN, scanner_cancellation
            )
            self.assertEqual(main.ACTIVE_PARALLEL_PROFILE_NAME, "P2")
            self.assertEqual(scanner_metrics.snapshot()["futures15mRequestCount"], 0)
        finally:
            (
                main.ACTIVE_REQUEST_METRICS,
                main.ACTIVE_RATE_LIMIT_TELEMETRY,
                main.ACTIVE_ENDPOINT_LIMITERS,
                main.ACTIVE_REQUEST_CANCELLATION_TOKEN,
                main.ACTIVE_PARALLEL_PROFILE_NAME,
            ) = old

    def test_spot_quota_emergency_is_not_downgraded_to_unavailable(self):
        with patch.object(
            main, "get_spot_klines", side_effect=QuotaEmergencyError("probe")
        ):
            with self.assertRaises(QuotaEmergencyError):
                main.spot_confirmation(
                    "BTCUSDT", {"BTCUSDT"}, ENTRY, ENTRY - IV15,
                    historical=True,
                )

    def test_cancelled_scope_starts_no_new_http_request(self):
        token = PostEntryCancellationToken()
        token.cancel(QuotaEmergencyError("probe"))
        previous = main.ACTIVE_REQUEST_CANCELLATION_TOKEN
        main.ACTIVE_REQUEST_CANCELLATION_TOKEN = token
        try:
            with patch.object(main, "get_session") as get_session:
                with self.assertRaises(PostEntryCollectionCancelledError):
                    main.get_json(main.FUTURES_BASE_URL, "/fapi/v1/time")
                get_session.assert_not_called()
        finally:
            main.ACTIVE_REQUEST_CANCELLATION_TOKEN = previous

    def test_research_quota_summary_and_market_structure_count_are_persisted(self):
        with TemporaryDirectory() as directory:
            with main.post_entry_collection_request_scope(
                main.profile_config("P0"), run_id="quota-test", run_dir=directory
            ):
                main.record_logical_request(
                    "/fapi/v1/klines",
                    {"symbol": "BTCUSDT", "interval": "15m", "startTime": 1},
                )
            payload = json.loads(
                (Path(directory) / main.POST_ENTRY_API_QUOTA_SUMMARY_FILENAME).read_text()
            )
            self.assertEqual(payload["postEntryWorkers"], 4)
            self.assertEqual(
                payload["requestCounts"][
                    "postEntryMarketStructureHistoryRequestCount"
                ],
                1,
            )
            self.assertEqual(payload["requestCounts"]["postEntryRequestCount"], 1)
            self.assertEqual(payload["stage"], "POST_ENTRY_COLLECTION")
            self.assertEqual(payload["checkpointKind"], "FINAL")

    def test_research_scope_writes_in_progress_quota_checkpoint(self):
        with TemporaryDirectory() as directory:
            with main.post_entry_collection_request_scope(
                main.profile_config("P0"), run_id="checkpoint-test",
                run_dir=directory,
            ) as research:
                main.record_logical_request(
                    "/fapi/v1/klines", {"interval": "15m"}
                )
                research.checkpoint()
                payload = json.loads(
                    (Path(directory) / main.POST_ENTRY_API_QUOTA_SUMMARY_FILENAME).read_text()
                )
                self.assertEqual(payload["checkpointKind"], "IN_PROGRESS")
                self.assertEqual(
                    payload["requestCounts"]["postEntry15mRequestCount"], 1
                )
            payload = json.loads(
                (Path(directory) / main.POST_ENTRY_API_QUOTA_SUMMARY_FILENAME).read_text()
            )
            self.assertEqual(payload["checkpointKind"], "FINAL")

    def test_research_quota_and_request_counts_are_cumulative_on_resume(self):
        class Response:
            status_code = 200
            headers = {"X-MBX-USED-WEIGHT-1M": "10"}
            content = b"{}"

            def raise_for_status(self):
                return None

            def json(self):
                return []

        class Session:
            def get(self, *args, **kwargs):
                return Response()

        config = main.profile_config("P0")
        with TemporaryDirectory() as directory, patch.object(
            main, "get_session", return_value=Session()
        ):
            with main.post_entry_collection_request_scope(
                config, run_id="resume-quota", run_dir=directory,
                general_weight_limit_1m=2400,
            ) as first:
                main.get_json(
                    main.FUTURES_BASE_URL, "/fapi/v1/fundingRate",
                    {"symbol": "BTCUSDT"},
                )
                self.assertEqual(
                    first.telemetry.rolling_count("FUNDING_HISTORY_5M"), 1
                )
            with main.post_entry_collection_request_scope(
                config, run_id="resume-quota", run_dir=directory,
                general_weight_limit_1m=2400,
            ) as resumed:
                self.assertEqual(
                    resumed.telemetry.rolling_count("FUNDING_HISTORY_5M"), 1
                )
                main.get_json(
                    main.FUTURES_BASE_URL, "/fapi/v1/fundingRate",
                    {"symbol": "ETHUSDT"},
                )
            payload = json.loads(
                (Path(directory) / main.POST_ENTRY_API_QUOTA_SUMMARY_FILENAME).read_text()
            )
            self.assertEqual(payload["schemaVersion"], "1.1")
            self.assertTrue(payload["resumedFromArtifact"])
            self.assertEqual(payload["requestCounts"]["postEntryFundingRequestCount"], 2)
            self.assertEqual(payload["requestCounts"]["postEntryRequestCount"], 2)
            self.assertEqual(payload["telemetrySummary"]["requestCount"], 2)
            self.assertEqual(
                payload["telemetrySummary"]["funding5m"]["peakOwnRequests"], 2
            )
            self.assertEqual(
                len(payload["resumeState"]["specialQuotaTimestamps"][
                    "FUNDING_HISTORY_5M"
                ]),
                2,
            )

    def test_resume_does_not_apply_scanner_special_quota_seed_twice(self):
        now = time.time()
        quota_seed = {
            "generalWeight": {"limit": 2400},
            "resumeState": {
                "reportedUsage": {},
                "specialQuotaTimestamps": {
                    "FUNDING_HISTORY_5M": [now],
                    "OPEN_INTEREST_HISTORY_5M": [],
                },
            },
        }
        config = main.profile_config("P0")
        with TemporaryDirectory() as directory:
            with main.post_entry_collection_request_scope(
                config, run_id="seed-dedupe", quota_seed=quota_seed,
                run_dir=directory,
            ) as first:
                self.assertEqual(
                    first.telemetry.rolling_count("FUNDING_HISTORY_5M"), 1
                )
            with main.post_entry_collection_request_scope(
                config, run_id="seed-dedupe", quota_seed=quota_seed,
                run_dir=directory,
            ) as resumed:
                self.assertEqual(
                    resumed.telemetry.rolling_count("FUNDING_HISTORY_5M"), 1
                )

    def test_exchange_info_limit_is_discovered_when_scanner_telemetry_is_off(self):
        class Response:
            status_code = 200
            headers = {}
            content = b"{}"

            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "rateLimits": [{
                        "rateLimitType": "REQUEST_WEIGHT",
                        "interval": "MINUTE", "intervalNum": 1,
                        "limit": 2400,
                    }],
                    "symbols": [],
                }

        class Session:
            def get(self, *args, **kwargs):
                return Response()

        old_telemetry = main.ACTIVE_RATE_LIMIT_TELEMETRY
        old_limit = main.DISCOVERED_FUTURES_WEIGHT_LIMIT_1M
        main.ACTIVE_RATE_LIMIT_TELEMETRY = None
        main.DISCOVERED_FUTURES_WEIGHT_LIMIT_1M = None
        try:
            with patch.object(main, "get_session", return_value=Session()):
                main.get_json(
                    main.FUTURES_BASE_URL, "/fapi/v1/exchangeInfo"
                )
            self.assertEqual(main.DISCOVERED_FUTURES_WEIGHT_LIMIT_1M, 2400)
            with main.post_entry_collection_request_scope(
                main.profile_config("P0"),
                general_weight_limit_1m=(
                    main.DISCOVERED_FUTURES_WEIGHT_LIMIT_1M
                ),
            ) as research:
                self.assertEqual(
                    research.telemetry.general_weight_limit_1m, 2400
                )
        finally:
            main.ACTIVE_RATE_LIMIT_TELEMETRY = old_telemetry
            main.DISCOVERED_FUTURES_WEIGHT_LIMIT_1M = old_limit


if __name__ == "__main__":
    unittest.main()
