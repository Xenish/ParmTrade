import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from post_entry_research.temporal_prefetch import (
    ATTESTATION_SCHEMA_VERSION, FUNDING_FILENAME, MANIFEST_FILENAME,
    PARITY_FILENAME, POST_ENTRY_CACHE_POLICY_HASH,
    POST_ENTRY_CACHE_VERSION, POST_ENTRY_CACHE_DEFAULT_MODE,
    PostEntryTemporalPrefetch, TemporalPrefetchArtifactError,
    TemporalPrefetchLegacyMigrationRequired, normalize_post_entry_cache_mode,
    _initialize_cache_manifest, _load_attestation,
)


STEP = 15 * 60_000
CUTOFF = 1_800_000_000_000


def spot_candle(open_time, quote_volume=100.0):
    return [
        open_time, "1", "2", "0.5", "1.5", "10",
        open_time + STEP - 1, str(quote_volume), 1, "5", "50", "0",
    ]


def complete_funding(symbol, start, end):
    return {
        "complete": True,
        "records": [
            {"symbol": symbol, "fundingTime": end - 1, "fundingRate": "0.0001"}
        ],
    }


def complete_spot(symbol, start, end):
    first = end - 30 * STEP
    return {
        "complete": True,
        "records": [spot_candle(first + index * STEP) for index in range(31)],
    }


def passed_attestation(path):
    family = {
        "keyStatuses": {f"TESTUSDT@{CUTOFF}": "MATCH"},
        "fallbackCount": 0,
        "mismatchSamples": [],
        "matchCount": 1,
        "mismatchCount": 0,
        "unverifiedCount": 0,
        "comparisonCount": 1,
        "status": "PASSED",
    }
    payload = {
        "schemaVersion": ATTESTATION_SCHEMA_VERSION,
        "cacheVersion": POST_ENTRY_CACHE_VERSION,
        "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
        "mode": "shadow",
        "overallStatus": "PASSED",
        "expectedComparisonCount": 1,
        "parityStateLost": False,
        "workload": {
            "comparisonKeys": [f"TESTUSDT@{CUTOFF}"],
            "spotResolutionBySymbol": {
                "TESTUSDT": {"spotSymbol": "TESTUSDT", "available": True},
            },
        },
        "families": {
            "funding": dict(family),
            "spot": dict(family),
        },
    }
    Path(path).write_text(json.dumps(payload), encoding="utf-8")
    return path


class TemporalPrefetchTest(unittest.TestCase):
    def cache(self, root, *, mode="shadow", funding=complete_funding,
              spot=complete_spot, attestation=None, spot_symbols=None):
        return PostEntryTemporalPrefetch(
            run_dir=root, mode=mode,
            bounds_by_symbol={"TESTUSDT": (CUTOFF, CUTOFF)},
            funding_fetcher=funding, spot_fetcher=spot,
            spot_symbols={"TESTUSDT"} if spot_symbols is None else spot_symbols,
            spot_aliases={}, attestation_path=attestation,
            expected_comparison_count=1,
        )

    def test_shadow_uses_direct_and_emits_passed_attestation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = self.cache(tmp)
            funding = cache.resolve_funding(
                "TESTUSDT", CUTOFF, lambda: 0.01
            )
            target = CUTOFF - STEP
            expected_spot = main.spot_confirmation_from_candles(
                complete_spot("TESTUSDT", 0, CUTOFF)["records"][-30:-1],
                target,
            )
            spot = cache.resolve_spot(
                "TESTUSDT", CUTOFF, direct=lambda: expected_spot,
                evaluate_cached=lambda rows: main.spot_confirmation_from_candles(
                    rows, target
                ),
            )
            report = cache.finalize()
            self.assertEqual(funding, 0.01)
            self.assertEqual(spot, expected_spot)
            self.assertEqual(report["overallStatus"], "PASSED")
            self.assertEqual(report["families"]["funding"]["matchCount"], 1)
            self.assertEqual(report["families"]["spot"]["matchCount"], 1)
            self.assertTrue((Path(tmp) / PARITY_FILENAME).exists())

    def test_real_shadow_report_is_accepted_as_safe_attestation(self):
        with tempfile.TemporaryDirectory() as tmp:
            shadow_dir = Path(tmp) / "shadow"
            shadow = self.cache(shadow_dir)
            shadow.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.01)
            target = CUTOFF - STEP
            expected_spot = main.spot_confirmation_from_candles(
                complete_spot("TESTUSDT", 0, CUTOFF)["records"][-30:-1],
                target,
            )
            shadow.resolve_spot(
                "TESTUSDT", CUTOFF, direct=lambda: expected_spot,
                evaluate_cached=lambda rows: main.spot_confirmation_from_candles(
                    rows, target
                ),
            )
            self.assertEqual(shadow.finalize()["overallStatus"], "PASSED")

            safe = self.cache(
                Path(tmp) / "safe", mode="safe",
                attestation=shadow_dir / PARITY_FILENAME,
            )
            self.assertEqual(
                safe.resolve_funding("TESTUSDT", CUTOFF, lambda: 8.0), 0.01
            )

    def test_shadow_mismatch_keeps_direct_result_and_rejects_attestation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = self.cache(tmp)
            result = cache.resolve_funding(
                "TESTUSDT", CUTOFF, lambda: 9.9
            )
            cache.resolve_spot(
                "TESTUSDT", CUTOFF,
                direct=lambda: (None, "NO_SPOT_PAIR", 0),
                evaluate_cached=lambda rows: (1.0, "WEAK", 1),
            )
            report = cache.finalize()
            self.assertEqual(result, 9.9)
            self.assertEqual(report["overallStatus"], "FAILED")
            self.assertEqual(report["families"]["funding"]["mismatchCount"], 1)

    def test_safe_mode_requires_passed_current_attestation(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                self.cache(tmp, mode="safe")
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"overallStatus": "FAILED"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.cache(Path(tmp) / "bad-run", mode="safe", attestation=bad)

            incomplete = Path(tmp) / "incomplete.json"
            incomplete.write_text(json.dumps({
                "schemaVersion": ATTESTATION_SCHEMA_VERSION,
                "cacheVersion": POST_ENTRY_CACHE_VERSION,
                "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
                "mode": "shadow", "overallStatus": "PASSED",
                "expectedComparisonCount": 1,
                "parityStateLost": False,
                "workload": {
                    "comparisonKeys": [f"TESTUSDT@{CUTOFF}"],
                    "spotResolutionBySymbol": {
                        "TESTUSDT": {"spotSymbol": "TESTUSDT", "available": True},
                    },
                },
                "families": {},
            }), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.cache(
                    Path(tmp) / "incomplete-run", mode="safe",
                    attestation=incomplete,
                )

    def test_legacy_safe_resume_has_explicit_fail_closed_migration_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_path = passed_attestation(root / "current.json")
            legacy = json.loads(Path(current_path).read_text(encoding="utf-8"))
            legacy["schemaVersion"] = "1.0"
            legacy.pop("workload")
            (root / MANIFEST_FILENAME).write_text(
                json.dumps({"mode": "safe", "attestation": legacy}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                TemporalPrefetchLegacyMigrationRequired,
                "in-place resume güvenli değil",
            ):
                self.cache(root, mode="safe", attestation=None)

    def test_safe_mode_uses_cache_and_resume_embedded_attestation(self):
        with tempfile.TemporaryDirectory() as tmp:
            attestation = passed_attestation(Path(tmp) / "passed.json")
            run_dir = Path(tmp) / "run"
            direct_calls = []
            cache = self.cache(run_dir, mode="safe", attestation=attestation)
            self.assertEqual(
                cache.resolve_funding(
                    "TESTUSDT", CUTOFF,
                    lambda: direct_calls.append("funding") or 8.0,
                ),
                0.01,
            )
            target = CUTOFF - STEP
            cached_spot = cache.resolve_spot(
                "TESTUSDT", CUTOFF,
                direct=lambda: direct_calls.append("spot") or (None, "X", 0),
                evaluate_cached=lambda rows: main.spot_confirmation_from_candles(
                    rows, target
                ),
            )
            self.assertEqual(direct_calls, [])
            self.assertEqual(cached_spot[1], "WEAK")
            resumed = self.cache(run_dir, mode="safe", attestation=None)
            self.assertEqual(
                resumed.resolve_funding("TESTUSDT", CUTOFF, lambda: 7.0), 0.01
            )

    def test_safe_resume_rejects_tampered_cache_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            attestation = passed_attestation(Path(tmp) / "passed.json")
            run_dir = Path(tmp) / "run"
            cache = self.cache(run_dir, mode="safe", attestation=attestation)
            self.assertEqual(
                cache.resolve_funding("TESTUSDT", CUTOFF, lambda: 8.0), 0.01
            )
            funding_path = run_dir / FUNDING_FILENAME
            row = json.loads(funding_path.read_text(encoding="utf-8"))
            row["records"][0]["fundingRate"] = "0.777"
            funding_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            with self.assertRaises(TemporalPrefetchArtifactError):
                self.cache(run_dir, mode="safe", attestation=None)

    def test_spot_gap_falls_back_without_filling(self):
        def gapped(symbol, start, end):
            rows = complete_spot(symbol, start, end)["records"]
            del rows[-5]
            return {"complete": True, "records": rows}

        with tempfile.TemporaryDirectory() as tmp:
            attestation = passed_attestation(Path(tmp) / "passed.json")
            cache = self.cache(
                Path(tmp) / "run", mode="safe", spot=gapped,
                attestation=attestation,
            )
            calls = []
            expected = (None, "TIME_MISMATCH", 0)
            result = cache.resolve_spot(
                "TESTUSDT", CUTOFF,
                direct=lambda: calls.append(1) or expected,
                evaluate_cached=lambda rows: (1.0, "WEAK", 1),
            )
            self.assertEqual(result, expected)
            self.assertEqual(calls, [1])

    def test_prefetch_failure_falls_back_but_passthrough_can_escape(self):
        def broken(*args):
            raise RuntimeError("network")

        with tempfile.TemporaryDirectory() as tmp:
            cache = self.cache(tmp, funding=broken)
            self.assertEqual(
                cache.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.5), 0.5
            )
            report = cache.finalize()
            self.assertEqual(report["families"]["funding"]["unverifiedCount"], 1)

    def test_off_mode_does_not_touch_existing_shadow_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.cache(tmp, mode="shadow")
            before = {
                path.name: path.read_bytes() for path in Path(tmp).iterdir()
            }
            disabled = PostEntryTemporalPrefetch(
                run_dir=tmp, mode="off", bounds_by_symbol={},
                funding_fetcher=complete_funding, spot_fetcher=complete_spot,
                spot_symbols=set(), spot_aliases={},
            )
            self.assertEqual(disabled.resolve_funding("TESTUSDT", CUTOFF, lambda: 4.2), 4.2)
            self.assertEqual(disabled.finalize()["overallStatus"], "NOT_APPLICABLE")
            after = {
                path.name: path.read_bytes() for path in Path(tmp).iterdir()
            }
            self.assertEqual(after, before)

    def test_off_mode_creates_no_temporal_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = PostEntryTemporalPrefetch(
                run_dir=tmp, mode="off", bounds_by_symbol={},
                funding_fetcher=complete_funding, spot_fetcher=complete_spot,
                spot_symbols=set(), spot_aliases={},
            )
            self.assertEqual(cache.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.5), 0.5)
            cache.finalize()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_integrity_row_format_has_distinct_cache_version(self):
        self.assertEqual(POST_ENTRY_CACHE_VERSION, "1.1")

    def test_shadow_resume_restores_counts_before_attesting(self):
        with tempfile.TemporaryDirectory() as tmp:
            def two_funding(symbol, start, end):
                return {"complete": True, "records": [
                    {"fundingTime": CUTOFF - STEP - 1, "fundingRate": "0.0001"},
                    {"fundingTime": CUTOFF - 1, "fundingRate": "0.0001"},
                ]}

            first = PostEntryTemporalPrefetch(
                run_dir=tmp, mode="shadow",
                bounds_by_symbol={"TESTUSDT": (CUTOFF - STEP, CUTOFF)},
                funding_fetcher=two_funding, spot_fetcher=complete_spot,
                spot_symbols={"TESTUSDT"}, spot_aliases={},
                expected_comparison_count=2,
                expected_comparison_keys={
                    f"TESTUSDT@{CUTOFF - STEP}", f"TESTUSDT@{CUTOFF}",
                },
            )
            first_time = CUTOFF - STEP
            first.resolve_funding("TESTUSDT", first_time, lambda: 0.01)
            first_target = first_time - STEP
            first_window = [
                row for row in complete_spot("TESTUSDT", 0, CUTOFF)["records"]
                if row[0] <= first_time
            ][-30:-1]
            first_spot = main.spot_confirmation_from_candles(
                first_window, first_target
            )
            first.resolve_spot(
                "TESTUSDT", first_time, direct=lambda: first_spot,
                evaluate_cached=lambda rows: main.spot_confirmation_from_candles(
                    rows, first_target
                ),
            )
            self.assertEqual(first.finalize()["overallStatus"], "FAILED")

            resumed = PostEntryTemporalPrefetch(
                run_dir=tmp, mode="shadow",
                bounds_by_symbol={"TESTUSDT": (CUTOFF, CUTOFF)},
                funding_fetcher=two_funding, spot_fetcher=complete_spot,
                spot_symbols={"TESTUSDT"}, spot_aliases={},
                expected_comparison_count=1,
                expected_comparison_keys={f"TESTUSDT@{CUTOFF}"},
            )
            resumed.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.01)
            target = CUTOFF - STEP
            expected_spot = main.spot_confirmation_from_candles(
                complete_spot("TESTUSDT", 0, CUTOFF)["records"][-30:-1], target
            )
            resumed.resolve_spot(
                "TESTUSDT", CUTOFF, direct=lambda: expected_spot,
                evaluate_cached=lambda rows: main.spot_confirmation_from_candles(
                    rows, target
                ),
            )
            report = resumed.finalize()
            self.assertEqual(report["expectedComparisonCount"], 2)
            self.assertEqual(report["overallStatus"], "PASSED")

    def test_safe_attestation_rejects_unattested_runtime_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            attestation = passed_attestation(Path(tmp) / "passed.json")
            with self.assertRaisesRegex(ValueError, "kapsamıyor"):
                PostEntryTemporalPrefetch(
                    run_dir=Path(tmp) / "run", mode="safe",
                    bounds_by_symbol={"UNSEENUSDT": (CUTOFF, CUTOFF)},
                    funding_fetcher=complete_funding,
                    spot_fetcher=complete_spot,
                    spot_symbols={"UNSEENUSDT"}, spot_aliases={},
                    attestation_path=attestation,
                    expected_comparison_count=1,
                    expected_comparison_keys={f"UNSEENUSDT@{CUTOFF}"},
                )

    def test_shadow_resume_does_not_double_count_repeated_pending_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self.cache(tmp)
            first.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.01)
            first.resolve_spot(
                "TESTUSDT", CUTOFF,
                direct=lambda: (None, "NO_SPOT_PAIR", 0),
                evaluate_cached=lambda rows: (None, "NO_SPOT_PAIR", 0),
            )
            self.assertEqual(first.finalize()["expectedComparisonCount"], 1)

            resumed = self.cache(tmp)
            resumed.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.01)
            resumed.resolve_spot(
                "TESTUSDT", CUTOFF,
                direct=lambda: (None, "NO_SPOT_PAIR", 0),
                evaluate_cached=lambda rows: (None, "NO_SPOT_PAIR", 0),
            )
            report = resumed.finalize()
            self.assertEqual(report["expectedComparisonCount"], 1)
            self.assertEqual(report["overallStatus"], "PASSED")

    def test_missing_parity_checkpoint_cannot_produce_passed_attestation(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self.cache(tmp)
            first.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.01)
            resumed = self.cache(tmp)
            resumed.resolve_funding("TESTUSDT", CUTOFF, lambda: 0.01)
            report = resumed.finalize()
            self.assertTrue(report["parityStateLost"])
            self.assertEqual(report["overallStatus"], "FAILED")


class RangePaginationTest(unittest.TestCase):
    def test_funding_range_exhausts_full_limit_page(self):
        first = [
            {"fundingTime": index + 1, "fundingRate": "0"}
            for index in range(1000)
        ]
        second = [{"fundingTime": 1001, "fundingRate": "0"}]
        with patch("main.get_json", side_effect=[first, second]) as get:
            result = main.get_funding_rate_history_range("TEST", 1, 2000)
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["records"]), 1001)
        self.assertEqual(get.call_count, 2)

    def test_spot_range_exhausts_full_limit_page(self):
        first = [spot_candle(index * STEP) for index in range(1000)]
        second = [spot_candle(1000 * STEP)]
        with patch("main.get_json", side_effect=[first, second]) as get:
            result = main.get_spot_klines_range("TEST", 0, 1000 * STEP)
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["records"]), 1001)
        self.assertEqual(get.call_count, 2)


class SafeDefaultConfigurationTest(unittest.TestCase):
    def test_default_is_safe_and_cli_keeps_unspecified_mode_for_resume(self):
        self.assertEqual(POST_ENTRY_CACHE_DEFAULT_MODE, "safe")
        self.assertEqual(normalize_post_entry_cache_mode(None), "safe")
        self.assertIsNone(main.parse_arguments([]).post_entry_cache_mode)
        for mode in ("shadow", "off", "safe"):
            args = main.parse_arguments(["--post-entry-cache-mode", mode])
            self.assertEqual(normalize_post_entry_cache_mode(args.post_entry_cache_mode), mode)

    def test_default_safe_uses_prefetch_with_passed_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            proof = passed_attestation(Path(tmp) / "passed.json")
            cache = PostEntryTemporalPrefetch(
                run_dir=Path(tmp) / "run", mode=None,
                bounds_by_symbol={"TESTUSDT": (CUTOFF, CUTOFF)},
                funding_fetcher=complete_funding, spot_fetcher=complete_spot,
                spot_symbols={"TESTUSDT"}, spot_aliases={},
                attestation_path=proof, expected_comparison_count=1,
            )
            with patch.object(cache, "funding_fetcher", wraps=complete_funding) as fetch:
                result = cache.resolve_funding(
                    "TESTUSDT", CUTOFF,
                    lambda: self.fail("Default safe mode must use the verified cache"),
                )
            self.assertEqual(result, 0.01)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(cache.mode, "safe")

    def test_proof_is_embedded_before_stage4_and_external_file_is_not_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            proof = Path(passed_attestation(Path(tmp) / "passed.json"))
            payload, sha = _load_attestation(proof)
            root = Path(tmp) / "run"
            _initialize_cache_manifest(root, "safe", payload, sha)
            proof.unlink()
            cache = PostEntryTemporalPrefetch(
                run_dir=root, mode=None,
                bounds_by_symbol={"TESTUSDT": (CUTOFF, CUTOFF)},
                funding_fetcher=complete_funding, spot_fetcher=complete_spot,
                spot_symbols={"TESTUSDT"}, spot_aliases={},
                expected_comparison_count=1,
            )
            self.assertEqual(cache.mode, "safe")
            self.assertEqual(cache._attestation_hash, sha)

    def test_early_manifest_preserves_explicit_modes_and_rejects_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mode in ("shadow", "off"):
                with self.subTest(mode=mode):
                    root = Path(tmp) / mode
                    _initialize_cache_manifest(root, mode, None, None)
                    self.assertEqual(json.loads((root / MANIFEST_FILENAME).read_text())["mode"], mode)
                    _initialize_cache_manifest(root, mode, None, None)
                    with self.assertRaises(TemporalPrefetchArtifactError):
                        _initialize_cache_manifest(root, "safe", None, None)

    def test_missing_proof_fails_before_lock_catalog_or_scan(self):
        with patch.object(main, "POST_ENTRY_CONFIG", SimpleNamespace(enabled=True)), \
             patch.object(main, "acquire_batch_lock") as lock, \
             patch.object(main, "get_exchange_symbols") as catalog:
            with self.assertRaisesRegex(ValueError, "--post-entry-cache-attestation.*shadow"):
                main.run_batch_historical(object())
        lock.assert_not_called()
        catalog.assert_not_called()

    def test_invalid_proof_fails_before_lock_catalog_or_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            proof = Path(tmp) / "failed.json"
            proof.write_text(json.dumps({"overallStatus": "FAILED"}))
            with patch.object(main, "POST_ENTRY_CONFIG", SimpleNamespace(enabled=True)), \
                 patch.object(main, "acquire_batch_lock") as lock, \
                 patch.object(main, "get_exchange_symbols") as catalog:
                with self.assertRaisesRegex(ValueError, "PASSED"):
                    main.run_batch_historical(object(), post_entry_cache_attestation=proof)
            lock.assert_not_called()
            catalog.assert_not_called()

    def assert_reaches_startup(self, **kwargs):
        # Stop before starting a run, invoking APIs, or writing any artifacts.
        with patch.object(main, "POST_ENTRY_CONFIG", SimpleNamespace(enabled=True)), \
             patch.object(main, "batch_run_base_name", return_value="dry-config"), \
             patch.object(main, "acquire_batch_lock", side_effect=RuntimeError("startup sentinel")) as lock, \
             patch.object(main, "get_exchange_symbols") as catalog:
            with self.assertRaisesRegex(RuntimeError, "startup sentinel"):
                main.run_batch_historical(object(), **kwargs)
        lock.assert_called_once()
        catalog.assert_not_called()

    def test_valid_proof_allows_default_safe_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            proof = passed_attestation(Path(tmp) / "passed.json")
            self.assert_reaches_startup(post_entry_cache_attestation=proof)

    def test_explicit_shadow_and_off_do_not_require_proof(self):
        for mode in ("shadow", "off"):
            with self.subTest(mode=mode):
                self.assert_reaches_startup(post_entry_cache_mode=mode)

    def test_scan_only_disabled_collection_and_resume_skip_fresh_proof_requirement(self):
        self.assert_reaches_startup(benchmark_scope=main.BENCHMARK_SCAN_ONLY)
        self.assert_reaches_startup(enable_post_entry_collection=False)
        self.assert_reaches_startup(resume_directory="existing-run")


if __name__ == "__main__":
    unittest.main()
