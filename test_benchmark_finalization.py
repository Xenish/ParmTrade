from contextlib import redirect_stdout
from collections import OrderedDict
from io import StringIO
import json
from pathlib import Path
import socket
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import requests
import zstandard

import benchmark_finalization as benchmark
from artifact_catalog import ARTIFACT_MANIFEST_RELATIVE_PATH, open_artifact_text


class FinalizationBenchmarkTest(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        benchmark._write_json(self.source / "run_metadata.json", {"datasetId": "test-dataset"})
        self.calls = []
        self.stages = []
        entries = []
        self.input_bytes = b'{"input":1}\n'
        input_path = self.source / "input.jsonl.zst"
        input_path.write_bytes(zstandard.ZstdCompressor().compress(self.input_bytes))
        entries.append({"logicalPath": "input.jsonl", "physicalPath": "input.jsonl.zst"})
        for index, (stage, _, rows, summary) in enumerate(benchmark.STAGES):
            (self.source / rows).parent.mkdir(exist_ok=True)
            data = json.dumps({"id": index}, sort_keys=True).encode() + b"\n"
            (self.source / (str(rows) + ".zst")).write_bytes(zstandard.ZstdCompressor().compress(data))
            benchmark._write_json(self.source / summary, {"rows": 1, "stage": stage})
            entries.append({"logicalPath": str(rows), "physicalPath": str(rows) + ".zst"})
            entries.append({"logicalPath": str(summary), "physicalPath": str(summary)})

            def producer(root, *, index=index, stage=stage, rows=rows, summary=summary, data=data):
                self.calls.append(stage)
                with open_artifact_text(root / "input.jsonl") as handle:
                    self.assertEqual(handle.read().encode(), self.input_bytes)
                (root / "run_metadata.json").read_bytes()
                (root / rows).write_bytes(data)
                benchmark._write_json(root / summary, {"rows": 1, "stage": stage})
                # Re-read resolves the new output, rather than its old sealed copy.
                with open_artifact_text(root / rows) as handle:
                    self.assertEqual(json.loads(handle.read()), {"id": index})

            self.stages.append((stage, producer, rows, summary))
        manifest_path = self.source / ARTIFACT_MANIFEST_RELATIVE_PATH
        manifest_path.parent.mkdir()
        benchmark._write_json(manifest_path, {"schemaVersion": "1.0", "artifacts": entries, "artifactCount": len(entries)})

    def run_case(self, output="result", *, stages=None, profile=False, profile_method="sampling"):
        with patch.object(benchmark, "STAGES", stages or self.stages), redirect_stdout(StringIO()):
            return benchmark.run_benchmark(self.source, self.root / output, profile=profile, profile_method=profile_method)

    def test_complete_replay_preserves_sources_and_resolves_sealed_inputs(self):
        before = benchmark.inventory(self.source)
        report = self.run_case()
        self.assertEqual(report["status"], "COMPLETED")
        self.assertTrue(report["sourceUnchanged"])
        self.assertEqual(report["workingInputChanges"], [])
        self.assertEqual(before, benchmark.inventory(self.source))
        self.assertEqual(self.calls, [stage[0] for stage in self.stages])
        self.assertTrue(all(item["rowsEqual"] and item["summaryEqual"] for item in report["stages"]))
        manifest = json.loads((self.root / "result/run" / ARTIFACT_MANIFEST_RELATIVE_PATH).read_text())
        self.assertEqual(manifest["artifacts"], [{"logicalPath": "input.jsonl", "physicalPath": "input.jsonl.zst"}])
        self.assertEqual(manifest["artifactCount"], 1)

    def test_profile_is_separate_and_records_calls_and_read_bytes(self):
        report = self.run_case(profile=True, profile_method="cprofile")
        self.assertTrue(report["profiled"])
        for item in report["stages"]:
            self.assertGreater(item["diagnosticCounters"]["pathReadBytesReturnedBytes"], 0)
            self.assertGreater(item["diagnosticCounters"]["jsonDumpsCalls"], 0)
            self.assertGreater(item["diagnosticCounters"]["jsonLoadsCalls"], 0)
            path = self.root / "result" / (item["stage"] + "_profile.json")
            self.assertTrue(any(row["function"] == "producer" for row in json.loads(path.read_text())))
            self.assertTrue(path.with_name(item["stage"] + ".prof").exists())

    def test_sampling_keeps_stack_coverage_separate_from_call_counters(self):
        stage, original, rows, summary = self.stages[0]

        def producer(root):
            time.sleep(0.06)
            original(root)

        report = self.run_case(profile=True, stages=[(stage, producer, rows, summary)])
        self.assertEqual(report["profileMethod"], "sampling")
        data = json.loads((self.root / "result" / (stage + "_sampling.json")).read_text())
        self.assertGreater(data["samples"], 0)
        self.assertTrue(data["functionCountsAreSamplesNotCalls"])
        self.assertTrue(any(row["function"] == "producer" for row in data["functions"]))

    def test_sampling_stack_limit_does_not_drop_function_statistics(self):
        def first():
            time.sleep(0.04)

        def second():
            time.sleep(0.04)

        with benchmark.StackSampler(interval=0.001, max_stacks=1) as sampler:
            first()
            second()
        data = sampler.result()
        self.assertEqual(len(data["stacks"]), 1)
        self.assertGreater(data["unretainedStackSamples"], 0)
        self.assertEqual(sum(row["samples"] for row in data["stacks"]) + data["unretainedStackSamples"], data["samples"])
        self.assertTrue({"first", "second"}.issubset({row["function"] for row in data["functions"]}))
        self.assertEqual(sum(row["selfSamples"] for row in data["functions"]), data["samples"])

    def test_diagnostic_loader_aliases_count_once_and_restore_after_failure(self):
        def loader():
            raise ValueError("loader failed")

        loader.__module__ = benchmark.quality_attestation.__name__
        loader.__name__ = "load_and_validate_benchmark_test"
        modules = (benchmark.quality_attestation, benchmark.structural_provenance)
        with patch.object(modules[0], loader.__name__, loader, create=True), patch.object(
            modules[1], loader.__name__, loader, create=True,
        ):
            with benchmark.diagnostic_counters() as counts:
                for module in modules:
                    with self.assertRaisesRegex(ValueError, "loader failed"):
                        getattr(module, loader.__name__)()
            key = loader.__module__ + "." + loader.__name__
            self.assertEqual(counts["loaderCallsByFunction"][key], 2)
            self.assertGreater(counts["loaderInclusiveSecondsByFunction"][key], 0)
            for module in modules:
                self.assertIs(getattr(module, loader.__name__), loader)

    def test_cache_insert_counter_preserves_the_real_cache_operation(self):
        def new_store():
            store = benchmark.ResearchPayloadStore.__new__(benchmark.ResearchPayloadStore)
            store.cache_bytes, store._cache_size, store._cache = 100, 0, OrderedDict()
            return store

        reference, store = new_store(), new_store()
        value = {"values": [1, 2, 3]}
        reference._cache_insert("test-hash", 20, 10, value)
        with benchmark.diagnostic_counters() as counts:
            store._cache_insert("test-hash", 20, 10, value)
        self.assertEqual(counts["payloadCacheInsertCalls"], 1)
        self.assertGreater(counts["payloadCacheInsertInclusiveSeconds"], 0)
        self.assertEqual(store._cache, reference._cache)
        self.assertEqual(store._cache_size, reference._cache_size)
        self.assertEqual(store._cache["test-hash"][2] is value, reference._cache["test-hash"][2] is value)

    def test_row_or_summary_mismatch_fails_and_records_source_parity(self):
        for field in ("rows", "summary"):
            with self.subTest(field=field):
                stage, original, rows, summary = self.stages[0]

                def corrupt(root):
                    original(root)
                    if field == "rows":
                        (root / rows).write_text('{"wrong": true}\n')
                    else:
                        benchmark._write_json(root / summary, {"wrong": True})

                with self.assertRaisesRegex(RuntimeError, "parity failed"):
                    self.run_case(field, stages=[(stage, corrupt, rows, summary)])
                report = json.loads((self.root / field / "benchmark.json").read_text())
                self.assertEqual(report["status"], "FAILED")
                self.assertTrue(report["sourceUnchanged"])

    def test_offline_guard_blocks_http_and_raw_sockets(self):
        with self.assertRaisesRegex(RuntimeError, "network request"):
            with benchmark.offline_guard():
                requests.get("https://example.invalid")
        with self.assertRaisesRegex(RuntimeError, "network request"):
            with benchmark.offline_guard(), socket.socket() as connection:
                connection.connect(("127.0.0.1", 80))

    def test_caught_network_attempt_still_fails_the_offline_pass(self):
        with self.assertRaisesRegex(RuntimeError, "caught a blocked network request"):
            with benchmark.offline_guard() as attempts:
                try:
                    requests.get("https://example.invalid")
                except RuntimeError:
                    pass
        self.assertEqual(attempts["count"], 1)

    def test_network_failure_is_recorded_and_original_is_preserved(self):
        stage, _, rows, summary = self.stages[0]
        with self.assertRaisesRegex(RuntimeError, "network request"):
            self.run_case(stages=[(stage, lambda root: requests.get("https://example.invalid"), rows, summary)])
        report = json.loads((self.root / "result/benchmark.json").read_text())
        self.assertEqual(report["stages"][0]["status"], "FAILED")
        self.assertTrue(report["sourceUnchanged"])

    def test_interrupted_run_is_not_reused_and_fresh_directory_succeeds(self):
        stage, _, rows, summary = self.stages[0]

        def interrupt(root):
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_case(stages=[(stage, interrupt, rows, summary)])
        path = self.root / "result/benchmark.json"
        report = json.loads(path.read_text())
        self.assertEqual(report["status"], "INTERRUPTED")
        self.assertTrue(report["sourceUnchanged"])
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.run_case()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.run_case("fresh")["status"], "COMPLETED")

    def test_source_and_output_must_be_disjoint(self):
        for output in (self.source, self.source / "nested", self.root):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "disjoint"):
                benchmark.run_benchmark(self.source, output)

    def test_working_input_mutation_is_rejected(self):
        stage, original, rows, summary = self.stages[0]

        def mutate(root):
            original(root)
            (root / "run_metadata.json").write_text('{"datasetId":"changed"}')

        with self.assertRaisesRegex(RuntimeError, "working-copy source inputs"):
            self.run_case(stages=[(stage, mutate, rows, summary)])
        report = json.loads((self.root / "result/benchmark.json").read_text())
        self.assertEqual(report["workingInputChanges"], ["run_metadata.json"])
        self.assertTrue(report["sourceUnchanged"])

    def test_original_source_mutation_is_reported(self):
        stage, original, rows, summary = self.stages[0]

        def mutate(root):
            original(root)
            (self.source / "new_file.json").write_text("{}")

        with self.assertRaisesRegex(RuntimeError, "Source archive changed"):
            self.run_case(stages=[(stage, mutate, rows, summary)])
        report = json.loads((self.root / "result/benchmark.json").read_text())
        self.assertFalse(report["sourceUnchanged"])
        self.assertEqual(report["sourceChanges"], ["new_file.json"])

    def test_symlinked_sources_are_rejected(self):
        (self.source / "linked").symlink_to(self.source / "run_metadata.json")
        with self.assertRaisesRegex(ValueError, "symlinks"):
            self.run_case()


if __name__ == "__main__":
    unittest.main()
