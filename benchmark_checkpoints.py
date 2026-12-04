"""Offline paired timeline-checkpoint benchmark on temporary archive projections.

Never constructs a store on the source run: constructors can clean up files.
Only blob bodies are read from the source. Journals and writes stay in temporary
directories, and all source files are hashed before and after the experiment.
"""
from __future__ import annotations

import argparse
import copy
import gc
import hashlib
import json
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path
from unittest.mock import patch

from market_structure_research.journal import TimelineJournal, TIMELINE_JOURNAL_FILENAME
from market_structure_research.payload_store import ResearchPayloadStore


REPOSITORY = Path(__file__).resolve().parent
BASELINE_REF = "c5514f1ce7c3d17273c2cf9ace7992243e963ab0"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=REPOSITORY, text=True).strip()


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def source_hashes(root):
    return {
        str(path.relative_to(root)): file_hash(path)
        for path in sorted(root.rglob("*")) if path.is_file()
    }


def load_baseline(ref):
    modules = []
    for filename, suffix in (("payload_store.py", "payload"), ("journal.py", "journal")):
        name = f"market_structure_research._checkpoint_baseline_{suffix}"
        module = types.ModuleType(name)
        module.__package__ = "market_structure_research"
        module.__file__ = f"{ref}:market_structure_research/{filename}"
        sys.modules[name] = module
        code = git("show", f"{ref}:market_structure_research/{filename}")
        exec(compile(code, module.__file__, "exec"), module.__dict__)
        modules.append(module)
    return modules[0].ResearchPayloadStore, modules[1].TimelineJournal


def payload_prefixes(journal_lines, payload_journal, points):
    """Use only the durable inventory preceding each requested scan point."""
    lines = payload_journal.splitlines(keepends=True)
    bindings = {}
    for index, line in enumerate(lines):
        checkpoint = json.loads(line)["checkpoint"]
        if checkpoint is not None:
            sha = checkpoint["timelineEntrySha256"]
            if sha in bindings:
                raise ValueError("Source contains duplicate timeline checkpoint bindings")
            bindings[sha] = index
    prefixes = {}
    for point in points:
        sha = json.loads(journal_lines[point - 1])["entrySha256"]
        if sha not in bindings:
            raise ValueError(f"Source manifest checkpoint missing for point {point}")
        prefixes[point] = b"".join(lines[:bindings[sha]])
    return prefixes


def one_trial(source, output, journal_lines, payload_journal, point, implementation, classes, warm):
    store_class, journal_class = classes
    with tempfile.TemporaryDirectory(prefix="checkpoint-", dir=output) as directory:
        root = Path(directory)
        (root / "research_payload_store").mkdir()
        (root / "research_payload_store/manifest_journal.jsonl").write_bytes(payload_journal)
        (root / TIMELINE_JOURNAL_FILENAME).write_bytes(b"".join(journal_lines[:point - 1]))
        store = store_class(root, create=False, defer_manifest_materialization=True)
        # Every method that can write sees the temporary root. Blob reading is
        # the sole source access; compact records contain refs, no inline blobs.
        store.blobs_root = source / "research_payload_store/blobs"
        def reject_blob_write(*args, **kwargs):
            raise AssertionError("Recorded compact inputs must not write source blobs")
        store.put = reject_blob_write
        journal = journal_class(root, create=False)
        if warm:
            if implementation == "optimized":
                with journal._thread_lock, journal._locked():
                    journal._replay_locked(
                        recover_tail=False, payload_store=store,
                        _content_verification_cache=journal._checkpoint_blob_verifications,
                    )
            else:
                journal.replay(recover_tail=False, payload_store=store)
        source_record = json.loads(journal_lines[point - 1])["record"]
        store.validate_compact_shape(source_record)
        metrics = {
            "blobReadCount": 0, "compressedBytesRead": 0,
            "fullBlobChecks": 0, "historicalFullBlobChecks": 0,
        }
        read_bytes = Path.read_bytes
        replay = journal._replay_locked
        check_name = "_validate_blob_bytes" if implementation == "optimized" else "_decode_ref"
        full_check = getattr(store, check_name)
        in_history = False

        def counted_read(path):
            content = read_bytes(path)
            if path.is_relative_to(store.blobs_root):
                metrics["blobReadCount"] += 1
                metrics["compressedBytesRead"] += len(content)
            return content

        def counted_check(*args, **kwargs):
            metrics["fullBlobChecks"] += 1
            if in_history:
                metrics["historicalFullBlobChecks"] += 1
            return full_check(*args, **kwargs)

        def counted_replay(*args, **kwargs):
            nonlocal in_history
            in_history = True
            try:
                return replay(*args, **kwargs)
            finally:
                in_history = False

        setattr(store, check_name, counted_check)
        journal._replay_locked = counted_replay
        gc.collect()
        with patch.object(Path, "read_bytes", counted_read):
            started = time.perf_counter()
            entry = journal.append(copy.deepcopy(source_record), payload_store=store)
            append_seconds = time.perf_counter() - started
        started = time.perf_counter()
        store.checkpoint_manifest(materialize=False, timeline_entry_sha256=entry["entrySha256"])
        manifest_seconds = time.perf_counter() - started
        store.materialize_manifest()
        bindings = [
            row["checkpoint"]["timelineEntrySha256"]
            for line in store.manifest_journal_path.read_bytes().splitlines()
            if (row := json.loads(line))["checkpoint"] is not None
        ]
        if len(bindings) != len(set(bindings)) or len(bindings) != point:
            raise AssertionError("Projected checkpoint bindings are not one-to-one")
        hashes = {
            name: file_hash(root / name) for name in (
                TIMELINE_JOURNAL_FILENAME, "research_payload_store/manifest_journal.jsonl",
                "research_payload_store/manifest.json",
            )
        }
        expected = hashlib.sha256(b"".join(journal_lines[:point])).hexdigest()
        if hashes[TIMELINE_JOURNAL_FILENAME] != expected:
            raise AssertionError("Timeline projection differs from recorded source bytes")
        if implementation == "optimized" and warm and metrics["historicalFullBlobChecks"]:
            raise AssertionError("Unchanged historical blobs were decoded on a warm checkpoint")
        return {
            "point": point, "implementation": implementation,
            "verificationCache": "warm" if warm else "cold",
            "appendSeconds": append_seconds, "manifestCheckpointSeconds": manifest_seconds,
            "checkpointSeconds": append_seconds + manifest_seconds,
            "inventoryBlobCount": store._manifest["uniqueBlobCount"],
            **metrics, "hashes": hashes,
        }


def run_benchmark(source_run, output_dir, *, baseline_ref=BASELINE_REF, points=(25, 100, 385), repetitions=3):
    source = Path(source_run).resolve()
    output = Path(output_dir).resolve()
    if output == source or source in output.parents or output in source.parents:
        raise ValueError("Source and output directories must be separate")
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    journal_lines = (source / TIMELINE_JOURNAL_FILENAME).read_bytes().splitlines(keepends=True)
    payload_journal = (source / "research_payload_store/manifest_journal.jsonl").read_bytes()
    if not payload_journal.endswith(b"\n") or not all(line.endswith(b"\n") for line in journal_lines):
        raise ValueError("Benchmark requires complete source journals; it will not repair the source")
    if not points or any(point < 1 or point > len(journal_lines) for point in points):
        raise ValueError("points must identify existing source entries")
    prefixes = payload_prefixes(journal_lines, payload_journal, points)
    classes = {
        "baseline": load_baseline(baseline_ref),
        "optimized": (ResearchPayloadStore, TimelineJournal),
    }
    output.mkdir(parents=True, exist_ok=False)
    before = source_hashes(source)
    (output / "source_hashes_before.json").write_text(json.dumps(before, sort_keys=True) + "\n")
    report = {
        "source": str(source), "baselineCommit": git("rev-parse", baseline_ref),
        "optimizedCommit": git("rev-parse", "HEAD"), "codeChanges": git("status", "--porcelain"),
        "python": sys.version, "platform": platform.platform(), "repetitions": repetitions,
        "cacheConditions": "Verification cache cold/warm; OS filesystem cache is not flushed",
        "timingBoundary": "timeline append plus durable manifest checkpoint; setup, priming and materialization excluded",
        "inventoryBoundary": "Source manifest journal prefix before each requested timeline checkpoint; no later scan or Stage-4 inventory",
        "trials": [], "summaries": [], "networkRequestAttempts": 0,
    }

    def deny_network(*args, **kwargs):
        report["networkRequestAttempts"] += 1
        raise AssertionError("Network is disabled for the checkpoint benchmark")

    try:
        with patch.object(socket.socket, "connect", deny_network), \
             patch.object(socket, "create_connection", deny_network), \
             patch.object(socket, "getaddrinfo", deny_network):
            for point in points:
                trials = []
                # One verification-cache-cold pair, followed by three warm
                # pairs by default. Alternate pair order to limit order bias.
                for iteration in range(repetitions + 1):
                    order = ("baseline", "optimized") if iteration % 2 == 0 else ("optimized", "baseline")
                    pair = []
                    for implementation in order:
                        print(json.dumps({"starting": implementation, "point": point, "warm": iteration > 0, "iteration": iteration}), flush=True)
                        trial = one_trial(
                            source, output, journal_lines, prefixes[point], point,
                            implementation, classes[implementation], warm=iteration > 0,
                        )
                        trial["iteration"] = iteration
                        pair.append(trial)
                        trials.append(trial)
                        report["trials"].append(trial)
                        with (output / "trials.jsonl").open("a") as handle:
                            handle.write(json.dumps(trial, sort_keys=True) + "\n")
                        print(json.dumps({key: value for key, value in trial.items() if key != "hashes"}), flush=True)
                    if pair[0]["hashes"] != pair[1]["hashes"]:
                        raise AssertionError("Baseline and optimized durable outputs differ")
                medians = {
                    implementation: statistics.median(
                        trial["checkpointSeconds"] for trial in trials
                        if trial["implementation"] == implementation and trial["verificationCache"] == "warm"
                    ) for implementation in classes
                }
                report["summaries"].append({
                    "point": point, "warmMedianSeconds": medians,
                    "warmSpeedup": medians["baseline"] / medians["optimized"],
                    "outputsEqual": True,
                })
                print(json.dumps(report["summaries"][-1]), flush=True)
        report["acceptancePassed"] = (
            max(report["summaries"], key=lambda summary: summary["point"])["warmSpeedup"] >= 4
            and report["networkRequestAttempts"] == 0
        )
    except BaseException as error:
        report["error"] = repr(error)
        raise
    finally:
        after = source_hashes(source)
        (output / "source_hashes_after.json").write_text(json.dumps(after, sort_keys=True) + "\n")
        report["sourceFileCount"] = len(before)
        report["sourceChanges"] = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
        report["sourceUnchanged"] = not report["sourceChanges"]
        report["acceptancePassed"] = bool(report.get("acceptancePassed")) and report["sourceUnchanged"]
        (output / "benchmark.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if not report["acceptancePassed"]:
        raise AssertionError("Checkpoint benchmark acceptance gate failed; see benchmark.json")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--baseline-ref", default=BASELINE_REF)
    parser.add_argument("--points", type=int, nargs="+", default=[25, 100, 385])
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    report = run_benchmark(
        args.source_run, args.output_dir, baseline_ref=args.baseline_ref,
        points=args.points, repetitions=args.repetitions,
    )
    print(json.dumps({key: report[key] for key in ("acceptancePassed", "sourceUnchanged", "sourceFileCount", "networkRequestAttempts", "summaries")}), flush=True)


if __name__ == "__main__":
    main()
