import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import main
from post_entry_research import first_touch_1m as first_touch
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository

ENTRY = 1_800_000_000
MINUTE = 60_000
END = ENTRY + 240 * MINUTE


def repository(extra=False):
    result = PostEntryTrackerRepository()
    result.register_plan(build_lifecycle_plan("event-a", "BTCUSDT", "LONG", ENTRY, 100.0))
    if extra:
        result.register_plan(build_lifecycle_plan("event-b", "ETHUSDT", "LONG", ENTRY, 100.0))
    return result


def candles():
    return [
        [ENTRY + i * MINUTE, "100", "100.25", "99.75", "100", "10",
         ENTRY + (i + 1) * MINUTE - 1, "1000", 5, "5", "500", "0"]
        for i in range(240)
    ]


class FirstTouch1mTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = repository()
        self.raw = candles()
        self.calls = []

    def provider(self, symbol, start, end, as_of):
        self.calls.append((symbol, start, end, as_of))
        return copy.deepcopy(self.raw)

    def run_collection(self, **kwargs):
        options = dict(
            repository=self.repo, dataset_id="block-a", provider=self.provider,
            as_of_time_ms=END,
        )
        options.update(kwargs)
        first_touch.run_first_touch_1m_artifacts(self.root, **options)
        return first_touch.load_and_validate_first_touch_1m(
            self.root, repository=options["repository"], dataset_id=options["dataset_id"],
        )

    def test_three_thresholds_use_the_full_240_minute_horizon(self):
        rows, summary = self.run_collection()
        self.assertEqual(self.calls, [("BTCUSDT", ENTRY, END, END)])
        self.assertEqual([row["thresholdPct"] for row in rows], [1, 2, 3])
        self.assertEqual(summary["sourceCandleCount"], 240)
        for row in rows:
            self.assertEqual(row["label"], "NEITHER_WITHIN_HORIZON")
            self.assertEqual(row["labelAvailableAtMs"], END)
            self.assertEqual(row["quality"], "COMPLETE")
            self.assertEqual(row["entryFeatureCutoffTimeMs"], ENTRY)
            self.assertEqual(row["sourceResolution"], "1m")

    def test_tp_then_sl_inside_one_5m_bar_has_a_provable_order(self):
        self.raw[1][2] = "103.5"
        self.raw[3][3] = "96.5"
        rows, _ = self.run_collection()
        for row in rows:
            self.assertEqual(row["label"], f'TP{row["thresholdPct"]}_FIRST')
            self.assertEqual(row["firstTpTouchTimeMs"], ENTRY + 2 * MINUTE)
            self.assertEqual(row["firstSlTouchTimeMs"], ENTRY + 4 * MINUTE)
            self.assertEqual(row["firstTouchBarOpenTimeMs"], ENTRY + MINUTE)
            self.assertEqual(row["labelAvailableAtMs"], ENTRY + 2 * MINUTE)

    def test_sl_before_tp_and_inclusive_boundaries(self):
        self.raw[0][3] = "97"
        self.raw[1][2] = "103"
        rows, _ = self.run_collection()
        self.assertEqual([row["label"] for row in rows], ["SL1_FIRST", "SL2_FIRST", "SL3_FIRST"])
        self.assertTrue(all(row["firstTouchBarCloseBoundaryMs"] == ENTRY + MINUTE for row in rows))

    def test_thresholds_have_distinct_first_touch_labels(self):
        self.raw[0][2] = "101.5"
        self.raw[1][3] = "97.5"
        self.raw[2][2] = "103.5"
        rows, _ = self.run_collection()
        self.assertEqual([row["label"] for row in rows], ["TP1_FIRST", "SL2_FIRST", "TP3_FIRST"])

    def test_same_minute_double_touch_remains_ambiguous(self):
        self.raw[0][2:4] = ["103.5", "96.5"]
        rows, _ = self.run_collection()
        self.assertTrue(all(row["label"] == "AMBIGUOUS_SAME_BAR" for row in rows))

    def test_gap_before_first_touch_prevents_a_definite_label(self):
        self.raw[1][2] = "103.5"
        del self.raw[0]
        rows, _ = self.run_collection()
        for row in rows:
            self.assertIsNone(row["label"])
            self.assertIsNone(row["labelAvailableAtMs"])
            self.assertEqual(row["quality"], "PARTIAL")
            self.assertEqual(row["missingBarBoundariesMs"], [ENTRY + MINUTE])

    def test_later_gap_preserves_an_already_proved_order(self):
        self.raw[0][2] = "103.5"
        self.raw.pop()
        rows, _ = self.run_collection()
        self.assertTrue(all(row["quality"] == "COMPLETE" for row in rows))
        self.assertTrue(all(row["coverageQuality"] == "PARTIAL" for row in rows))
        self.assertTrue(all(row["missingBarBoundariesMs"] == [END] for row in rows))

    def test_empty_source_is_incomplete_with_all_gaps_explicit(self):
        self.raw = []
        rows, _ = self.run_collection()
        self.assertTrue(all(row["label"] is None for row in rows))
        self.assertTrue(all(len(row["missingBarBoundariesMs"]) == 240 for row in rows))

    def test_incomplete_horizon_stops_before_any_provider_call(self):
        with self.assertRaisesRegex(ValueError, "fully closed"):
            self.run_collection(as_of_time_ms=END - 1)
        self.assertFalse(self.calls)

    def test_duplicate_or_out_of_range_minutes_are_rejected(self):
        for extra in (self.raw[0], [ENTRY - MINUTE, "100", "101", "99", "100", "10", ENTRY - 1]):
            with self.subTest(extra=extra):
                self.raw = candles() + [extra]
                with self.assertRaises(ValueError):
                    self.run_collection()
        self.assertFalse((self.root / first_touch.LABEL_PATH).exists())

    def test_both_raw_close_timestamp_conventions_are_supported(self):
        self.raw[-1][6] += 1
        rows, _ = self.run_collection()
        self.assertTrue(all(row["observedBarCount"] == 240 for row in rows))

    def test_noop_resume_reads_raw_source_without_http_or_output_rewrite(self):
        rows, summary = self.run_collection()
        paths = [self.root / path for path in (first_touch.SOURCE_PATH, first_touch.LABEL_PATH)]
        before = [path.read_bytes() for path in paths]
        with patch.object(self, "provider", side_effect=AssertionError("Unexpected refetch")):
            resumed, resumed_summary = self.run_collection()
        self.assertEqual(rows, resumed)
        self.assertEqual(summary, resumed_summary)
        self.assertEqual(before, [path.read_bytes() for path in paths])

    def test_provider_failure_resumes_after_the_last_durable_lifecycle(self):
        self.repo = repository(extra=True)
        def failing(symbol, *args):
            if symbol == "ETHUSDT":
                raise RuntimeError("provider failed")
            return self.provider(symbol, *args)
        with self.assertRaisesRegex(RuntimeError, "provider failed"):
            self.run_collection(provider=failing)
        self.calls.clear()
        rows, _ = self.run_collection()
        self.assertEqual([call[0] for call in self.calls], ["ETHUSDT"])
        self.assertEqual(len(rows), 6)

    def test_source_written_before_label_failure_is_reused(self):
        with patch.object(first_touch, "build_first_touch_1m_labels", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.run_collection()
        self.calls.clear()
        self.run_collection()
        self.assertFalse(self.calls)

    def test_partial_tail_is_quarantined_and_labels_are_rebuilt(self):
        self.run_collection()
        path = self.root / first_touch.LABEL_PATH
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(lines[0] + b'{"outcomeRecordId":')
        with (self.root / first_touch.SOURCE_PATH).open("ab") as handle:
            handle.write(b'{"sourceRequestId":')
        self.calls.clear()
        rows, _ = self.run_collection()
        self.assertEqual(len(rows), 3)
        self.assertFalse(self.calls)
        self.assertEqual(len(list((path.parent / "recovery").iterdir())), 2)

    def test_tampered_raw_data_and_labels_fail_closed(self):
        self.run_collection()
        for relative, field in ((first_touch.SOURCE_PATH, "sourceDataSha256"), (first_touch.LABEL_PATH, "label")):
            path = self.root / relative
            original = path.read_text()
            lines = original.splitlines()
            row = json.loads(lines[0])
            row[field] = "tampered"
            path.write_text("\n".join([json.dumps(row), *lines[1:]]) + "\n")
            with self.assertRaises((ValueError, RuntimeError)):
                self.run_collection()
            path.write_text(original)

    def test_summary_reprojection_detects_forged_counts(self):
        self.run_collection()
        path = self.root / first_touch.SUMMARY_PATH
        summary = json.loads(path.read_text())
        summary["labelCount"] = 999
        path.write_text(json.dumps(summary))
        with self.assertRaisesRegex(ValueError, "summary differs"):
            first_touch.load_and_validate_first_touch_1m(self.root, repository=self.repo, dataset_id="block-a")

    def test_dataset_identity_is_separate_from_economic_event_identity(self):
        rows, _ = self.run_collection()
        with TemporaryDirectory() as other:
            first_touch.run_first_touch_1m_artifacts(
                other, repository=self.repo, dataset_id="block-b", provider=self.provider, as_of_time_ms=END,
            )
            other_rows, _ = first_touch.load_and_validate_first_touch_1m(other, repository=self.repo, dataset_id="block-b")
        self.assertEqual(rows[0]["economicEventId"], other_rows[0]["economicEventId"])
        self.assertNotEqual(rows[0]["outcomeRecordId"], other_rows[0]["outcomeRecordId"])
        with self.assertRaisesRegex(ValueError, "different tracker universe"):
            self.run_collection(dataset_id="block-b")

    def test_concurrent_resume_fetches_each_lifecycle_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.run_collection) for _ in range(2)]
            outputs = [future.result() for future in futures]
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(outputs[0], outputs[1])

    def test_archive_entry_point_writes_to_a_separate_output(self):
        source = self.root / "archive"
        source.mkdir()
        PostEntryTrackerStateStore(source / "post_entry_tracker_state.json").save(self.repo)
        (source / "run_metadata.json").write_text(json.dumps({"datasetId": "block-a"}))
        before = {path.name: path.read_bytes() for path in source.iterdir()}
        with patch.object(main, "get_server_time", return_value=END), patch.object(
            main, "get_exchange_symbols", return_value=[],
        ), patch.object(
            main, "get_v1_micro_1m_klines", side_effect=self.provider,
        ), patch("builtins.print"):
            self.assertEqual(first_touch.main([
                "--source-run", str(source), "--output-dir", str(self.root / "new-output"),
            ]), 0)
        self.assertEqual(before, {path.name: path.read_bytes() for path in source.iterdir()})

    def test_micro_source_reuses_exact_durable_minutes(self):
        self.run_collection()
        fallback = unittest.mock.Mock(side_effect=AssertionError("Unexpected refetch"))
        source = first_touch.FirstTouch1mCandleSource(self.root, fallback)
        result = source("BTCUSDT", ENTRY + 10 * MINUTE, ENTRY + 25 * MINUTE, END)
        self.assertEqual(result, self.raw[10:25])
        result[0][4] = "mutated"
        self.assertEqual(source("BTCUSDT", ENTRY + 10 * MINUTE, ENTRY + 25 * MINUTE, END), self.raw[10:25])
        fallback.assert_not_called()

    def test_micro_source_falls_back_for_gaps_or_uncovered_tail(self):
        del self.raw[5]
        self.run_collection()
        fallback = unittest.mock.Mock(return_value=["fallback"])
        source = first_touch.FirstTouch1mCandleSource(self.root, fallback)
        for symbol, start, end in (
            ("BTCUSDT", ENTRY, ENTRY + 15 * MINUTE),
            ("BTCUSDT", END - 10 * MINUTE, END + 5 * MINUTE),
            ("ETHUSDT", ENTRY, ENTRY + 15 * MINUTE),
        ):
            self.assertEqual(source(symbol, start, end, END + 15 * MINUTE), ["fallback"])
        self.assertEqual(fallback.call_count, 3)

    def test_micro_source_falls_back_for_incomplete_price_fields(self):
        self.raw[0][3] = None
        rows, _ = self.run_collection()
        self.assertTrue(all(row["coverageQuality"] == "PARTIAL" for row in rows))
        fallback = unittest.mock.Mock(return_value=[])
        source = first_touch.FirstTouch1mCandleSource(self.root, fallback)
        source("BTCUSDT", ENTRY, ENTRY + 15 * MINUTE, END)
        fallback.assert_called_once()

    def test_existing_micro_entry_point_uses_the_durable_provider(self):
        self.run_collection()

        def consume(root, *, provider, as_of_time_ms):
            self.assertEqual(
                provider("BTCUSDT", ENTRY, ENTRY + 15 * MINUTE, as_of_time_ms),
                self.raw[:15],
            )
            return {"microRows": 15}

        with patch.object(main, "run_v1_trigger_projection", return_value={}), patch.object(
            main, "run_v1_micro_1m_artifacts", side_effect=consume,
        ), patch.object(main, "get_v1_micro_1m_klines", side_effect=AssertionError("Unexpected refetch")):
            summary = main.run_post_entry_phase4_v1_micro_artifacts(
                self.root, as_of_time_ms=END, reuse_first_touch_1m=True,
            )
        self.assertEqual(summary["microSummary"], {"microRows": 15})

    def test_main_batch_cli_passes_the_requested_1m_scope(self):
        with patch.object(main, "get_server_time", return_value=END), patch.object(
            main, "run_batch_historical", return_value=0,
        ) as run, patch("builtins.print"):
            result = main.main([
                "--from", "1970-01-21T20:00:00+00:00",
                "--to", "1970-01-21T20:00:00+00:00", "--step", "15m",
                "--dataset-role", "DISCOVERY", "--first-touch-1m",
            ])
        self.assertEqual(result, 0)
        self.assertIs(run.call_args.kwargs["enable_first_touch_1m"], True)

    def test_real_batch_finalization_runs_1m_collection(self):
        from test_post_entry_stage4_hardening import BatchEndToEndStage4Test

        run_batch = main.run_batch_historical
        collect = first_touch.run_first_touch_1m_artifacts
        captured = []

        def enabled_batch(*args, **kwargs):
            kwargs["enable_first_touch_1m"] = True
            return run_batch(*args, **kwargs)

        def minute_provider(symbol, start, end, as_of):
            shift = start - ENTRY
            rows = candles()
            for row in rows:
                row[0] += shift
                row[6] += shift
            return rows

        def capture(*args, **kwargs):
            metadata = json.loads((Path(args[0]) / "run_metadata.json").read_text())
            self.assertIs(metadata["firstTouch1mEnabled"], True)
            summary = collect(*args, **kwargs)
            captured.append(summary)
            return summary

        case = BatchEndToEndStage4Test(
            "test_one_point_legacy_scan_then_separate_collection_creates_17_rows"
        )
        with patch.object(main, "run_batch_historical", side_effect=enabled_batch), patch.object(
            main, "get_v1_micro_1m_klines", side_effect=minute_provider,
        ), patch.object(first_touch, "run_first_touch_1m_artifacts", side_effect=capture), patch("builtins.print"):
            case.test_one_point_legacy_scan_then_separate_collection_creates_17_rows()
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["labelCount"], 3)
        self.assertEqual(captured[0]["sourceCandleCount"], 240)

    def test_batch_flag_rejects_non_batch_modes_before_network(self):
        self.assertTrue(main.parse_arguments(["--first-touch-1m"]).first_touch_1m)
        with patch.object(main, "get_server_time", side_effect=AssertionError("network")), patch("sys.stderr"):
            self.assertEqual(main.main(["--first-touch-1m"]), 1)


if __name__ == "__main__":
    unittest.main()
