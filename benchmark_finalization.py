"""Offline replay of provenance and quality finalization on an isolated run copy.

Usage: python3.13 -m benchmark_finalization --source-run RUN --output-dir NEW_DIR
Repeat with a different output directory and --profile for diagnostic timings.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import cProfile
import functools
import hashlib
import json
from pathlib import Path
import pstats
import resource
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
from unittest.mock import patch
import urllib.request

import requests

from artifact_catalog import ARTIFACT_MANIFEST_RELATIVE_PATH, logical_artifact_sha256
from market_structure_research.payload_store import ResearchPayloadStore
from post_entry_research import quality_attestation, structural_provenance


STAGES = (
    ("GENESIS_SR_PROVENANCE", structural_provenance.run_structural_provenance_artifacts,
     structural_provenance.STRUCTURAL_PROVENANCE_PATH_RELATIVE,
     structural_provenance.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE),
    ("QUALITY_MISSINGNESS_ATTESTATION", quality_attestation.run_phase11_quality_attestation_artifacts,
     quality_attestation.QUALITY_ATTESTATION_PATH_RELATIVE,
     quality_attestation.QUALITY_ATTESTATION_SUMMARY_RELATIVE),
)
TARGETS = frozenset(str(path) for _, _, rows, summary in STAGES for path in (rows, summary))


def _write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _peak_rss_bytes():
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(value if sys.platform == "darwin" else value * 1024)


def inventory(root):
    """Hash all physical files, including payload blobs and control metadata."""
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Source run must not contain symlinks: {path}")
        if not path.is_file():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result[path.relative_to(root).as_posix()] = {
            "sha256": digest.hexdigest(), "bytes": path.stat().st_size,
        }
    return result


def _difference(before, after):
    return sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))


def prepare_copy(source, work):
    shutil.copytree(source, work)
    manifest_path = work / ARTIFACT_MANIFEST_RELATIVE_PATH
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    removable = {work / relative for relative in TARGETS}
    removable.update(work / (str(rows) + ".zst") for _, _, rows, _ in STAGES)
    if manifest is not None:
        kept = []
        for entry in manifest["artifacts"]:
            if entry["logicalPath"] in TARGETS:
                physical = work / entry["physicalPath"]
                if not physical.resolve().is_relative_to(work.resolve()):
                    raise ValueError("Output artifact escapes the isolated run copy")
                removable.add(physical)
            else:
                kept.append(entry)
        manifest["artifacts"] = kept
        manifest["artifactCount"] = len(kept)
        _write_json(manifest_path, manifest)
    for path in removable:
        path.unlink(missing_ok=True)


@contextmanager
def offline_guard():
    """Refuse HTTP and raw socket connections, including from worker threads."""
    attempts = {"count": 0}

    def deny(*args, **kwargs):
        attempts["count"] += 1
        raise RuntimeError("Offline finalization attempted a network request")
    with patch.object(requests.sessions.Session, "request", deny), patch.object(
        urllib.request, "urlopen", deny,
    ), patch.object(socket, "create_connection", deny), patch.object(
        socket.socket, "connect", deny,
    ), patch.object(socket.socket, "connect_ex", deny):
        try:
            yield attempts
        finally:
            if attempts["count"] and sys.exception() is None:
                raise RuntimeError("Offline finalization caught a blocked network request")


@contextmanager
def diagnostic_counters():
    """Observe byte reads and payload requests only in the separate profile run."""
    counts = Counter()
    loader_calls, loader_seconds = Counter(), Counter()
    counts["loaderCallsByFunction"] = loader_calls
    counts["loaderInclusiveSecondsByFunction"] = loader_seconds
    read_bytes = Path.read_bytes
    decode = ResearchPayloadStore._decode_ref
    cache_insert = ResearchPayloadStore._cache_insert

    def counted_read(path):
        data = read_bytes(path)
        counts["pathReadBytesCalls"] += 1
        counts["pathReadBytesReturnedBytes"] += len(data)
        return data

    def counted_decode(store, ref, *, use_cache):
        counts["payloadDecodeCalls"] += 1
        counts["payloadRequestedRawBytes"] += int(ref.get("rawBytes") or 0)
        if use_cache and ref.get("sha256") in store._cache:
            counts["payloadCacheHitCalls"] += 1
        elif use_cache:
            counts["payloadCacheMissCalls"] += 1
        else:
            counts["payloadIntegrityDecodeCalls"] += 1
        started = time.perf_counter()
        try:
            return decode(store, ref, use_cache=use_cache)
        finally:
            counts["payloadDecodeInclusiveSeconds"] += time.perf_counter() - started

    def counted_insert(store, sha, raw_size, compressed_size, value):
        counts["payloadCacheInsertCalls"] += 1
        started = time.perf_counter()
        try:
            return cache_insert(store, sha, raw_size, compressed_size, value)
        finally:
            counts["payloadCacheInsertInclusiveSeconds"] += time.perf_counter() - started

    def observe_json(function, prefix):
        @functools.wraps(function)
        def observed(*args, **kwargs):
            counts[prefix + "Calls"] += 1
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                counts[prefix + "InclusiveSeconds"] += time.perf_counter() - started

        return observed

    def observe_loader(function):
        key = function.__module__ + "." + function.__name__

        @functools.wraps(function)
        def observed(*args, **kwargs):
            loader_calls[key] += 1
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                loader_seconds[key] += time.perf_counter() - started

        return observed

    with ExitStack() as stack, patch.object(Path, "read_bytes", counted_read), patch.object(
        ResearchPayloadStore, "_decode_ref", counted_decode,
    ), patch.object(
        ResearchPayloadStore, "_cache_insert", counted_insert,
    ), patch.object(json, "dumps", observe_json(json.dumps, "jsonDumps")), patch.object(
        json, "loads", observe_json(json.loads, "jsonLoads"),
    ):
        wrappers = {}
        for name, module in list(sys.modules.items()):
            if not name.startswith("post_entry_research") or module is None:
                continue
            for attribute, value in list(vars(module).items()):
                if not callable(value) or not getattr(value, "__module__", "").startswith("post_entry_research"):
                    continue
                function_name = getattr(value, "__name__", "")
                if function_name.startswith("load_and_validate_") or function_name == "_authoritative_projection":
                    if value not in wrappers:
                        wrappers[value] = observe_loader(value)
                        wrappers[wrappers[value]] = wrappers[value]
                    stack.enter_context(patch.object(module, attribute, wrappers[value]))
        yield counts


def profile_rows(profile):
    rows = []
    for (filename, line, name), (primitive, calls, own, cumulative, callers) in pstats.Stats(profile).stats.items():
        rows.append({
            "file": filename, "line": line, "function": name,
            "primitiveCalls": primitive, "calls": calls,
            "selfSeconds": round(own, 6), "cumulativeSeconds": round(cumulative, 6),
            "callers": [
                {"file": key[0], "line": key[1], "function": key[2], "stats": value}
                for key, value in sorted(callers.items())
            ],
        })
    return sorted(rows, key=lambda row: row["cumulativeSeconds"], reverse=True)


class StackSampler:
    """Sample the callback thread without tracing every recursive Python call.

    Sample counts estimate wall-time distribution, not exact call counts.
    Exact payload/byte counters are collected separately. Long C operations
    holding the GIL may delay samples; recorded intervals expose that limitation.
    """

    def __init__(self, interval=0.02, max_stacks=4096):
        self.interval = interval
        self.max_stacks = max_stacks
        self.stopped = threading.Event()
        self.stacks = Counter()
        self.frames = []
        self.frame_ids = {}
        self.inclusive, self.exclusive = Counter(), Counter()
        self.samples = self.unretained_samples = 0
        self.max_interval = 0.0

    def __enter__(self):
        self.thread_id = threading.get_ident()
        self.started = time.perf_counter()
        self.thread = threading.Thread(target=self._sample, daemon=True)
        self.thread.start()
        return self

    def _sample(self):
        previous = time.perf_counter()
        while not self.stopped.wait(self.interval):
            now = time.perf_counter()
            frame = sys._current_frames().get(self.thread_id)
            stack = []
            while frame is not None:
                code = frame.f_code
                key = (code.co_filename, code.co_firstlineno, code.co_name)
                identity = self.frame_ids.get(key)
                if identity is None:
                    identity = len(self.frames)
                    self.frame_ids[key] = identity
                    self.frames.append(key)
                stack.append(identity)
                frame = frame.f_back
            del frame
            stack_key = tuple(reversed(stack))
            if stack_key in self.stacks or len(self.stacks) < self.max_stacks:
                self.stacks[stack_key] += 1
            else:
                self.unretained_samples += 1
            self.inclusive.update(set(stack))
            if stack:
                self.exclusive[stack[0]] += 1
            self.samples += 1
            self.max_interval = max(self.max_interval, now - previous)
            previous = now

    def __exit__(self, *args):
        self.stopped.set()
        self.thread.join()
        self.elapsed = time.perf_counter() - self.started

    def result(self):
        samples = self.samples
        scale = self.elapsed / samples if samples else 0
        return {
            "method": "thread-stack-sampling", "requestedIntervalSeconds": self.interval,
            "samples": samples, "maxObservedIntervalSeconds": self.max_interval,
            "maxRetainedStacks": self.max_stacks,
            "unretainedStackSamples": self.unretained_samples,
            "secondsAreEstimates": True, "functionCountsAreSamplesNotCalls": True,
            "functions": sorted([
                {"file": self.frames[key][0], "line": self.frames[key][1], "function": self.frames[key][2],
                 "inclusiveSamples": count, "selfSamples": self.exclusive[key],
                 "estimatedCumulativeSeconds": round(count * scale, 6),
                 "estimatedSelfSeconds": round(self.exclusive[key] * scale, 6)}
                for key, count in self.inclusive.items()
            ], key=lambda row: row["inclusiveSamples"], reverse=True),
            "frameTable": self.frames,
            "stacks": [{"frameIds": stack, "samples": count} for stack, count in self.stacks.most_common()],
        }


def _event(kind, **values):
    print(json.dumps({"event": kind, **values}), flush=True)


@contextmanager
def _heartbeat(stage):
    stopped = threading.Event()
    started = time.perf_counter()

    def heartbeat():
        while not stopped.wait(30):
            _event("stageRunning", stage=stage, seconds=round(time.perf_counter() - started, 1),
                   processPeakRssBytes=_peak_rss_bytes())

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def run_benchmark(source_run, output_dir, *, profile=False, profile_method="sampling"):
    if profile_method not in {"sampling", "cprofile"}:
        raise ValueError("Unsupported profile method")
    source = Path(source_run).resolve()
    output = Path(output_dir).resolve()
    if not (source / "run_metadata.json").is_file():
        raise ValueError("Source run_metadata.json is required")
    if output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError("Source and output directories must be disjoint")
    output.mkdir(parents=True, exist_ok=False)
    report = {
        "schemaVersion": "1.0", "status": "RUNNING", "profiled": profile,
        "sourceRun": str(source), "pythonVersion": sys.version,
        "profileMethod": profile_method if profile else None,
        "timingScope": "Two real finalization callbacks including their official re-read validators; preparation and parity checks excluded",
        "stages": [],
    }
    try:
        report["codeRevision"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, text=True,
        ).strip()
        report["codeDirty"] = bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=Path(__file__).parent, text=True,
        ).strip())
    except (OSError, subprocess.CalledProcessError):
        report["codeRevision"] = None
    _write_json(output / "benchmark.json", report)
    before = None
    failure = None
    network_attempts = None
    try:
        _event("inventoryStarted", sourceRun=str(source))
        before = inventory(source)
        _write_json(output / "source_inventory_before.json", before)
        report["sourceFileCount"] = len(before)
        report["sourceStoredBytes"] = sum(item["bytes"] for item in before.values())
        report["datasetId"] = json.loads((source / "run_metadata.json").read_text())["datasetId"]
        expected = {}
        for _, _, rows, summary in STAGES:
            expected[str(rows)] = logical_artifact_sha256(source / rows)
            expected[str(summary)] = json.loads((source / summary).read_text(encoding="utf-8"))
        _event("copyStarted")
        work = output / "run"
        prepare_copy(source, work)
        # These inputs must remain byte-identical even inside the working copy.
        work_before = inventory(work)
        _write_json(output / "work_inventory_before.json", work_before)
        with offline_guard() as network_attempts:
            for stage, callback, rows, summary in STAGES:
                item = {"stage": stage, "status": "RUNNING"}
                report["stages"].append(item)
                _write_json(output / "benchmark.json", report)
                _event("stageStarted", stage=stage, profiled=profile)
                profiler = cProfile.Profile() if profile and profile_method == "cprofile" else None
                sampler = StackSampler() if profile and profile_method == "sampling" else None
                started = time.perf_counter()
                try:
                    with _heartbeat(stage):
                        if profile:
                            with diagnostic_counters() as counters:
                                try:
                                    if profiler is not None:
                                        profiler.enable()
                                        try:
                                            callback(work)
                                        finally:
                                            profiler.disable()
                                    else:
                                        with sampler:
                                            callback(work)
                                finally:
                                    item["diagnosticCounters"] = dict(counters)
                        else:
                            callback(work)
                    item["status"] = "COMPLETED"
                except BaseException:
                    item["status"] = "INTERRUPTED" if isinstance(sys.exception(), KeyboardInterrupt) else "FAILED"
                    raise
                finally:
                    item["seconds"] = round(time.perf_counter() - started, 6)
                    item["processPeakRssBytes"] = _peak_rss_bytes()
                    if profiler is not None:
                        profiler.dump_stats(str(output / (stage + ".prof")))
                        _write_json(output / (stage + "_profile.json"), profile_rows(profiler))
                    if sampler is not None and hasattr(sampler, "elapsed"):
                        _write_json(output / (stage + "_sampling.json"), sampler.result())
                    _write_json(output / "benchmark.json", report)
                item["logicalSha256"] = logical_artifact_sha256(work / rows)
                item["rowsEqual"] = item["logicalSha256"] == expected[str(rows)]
                item["summaryEqual"] = json.loads((work / summary).read_text(encoding="utf-8")) == expected[str(summary)]
                _event("stageFinished", **{key: item[key] for key in (
                    "stage", "status", "seconds", "processPeakRssBytes", "rowsEqual", "summaryEqual",
                )})
                if not item["rowsEqual"] or not item["summaryEqual"]:
                    item["status"] = "FAILED"
                    raise RuntimeError(f"Archive output parity failed: {stage}")
        work_after = inventory(work)
        input_after = {key: value for key, value in work_after.items() if key not in TARGETS}
        report["workingInputChanges"] = _difference(work_before, input_after)
        if report["workingInputChanges"]:
            raise RuntimeError("Finalization modified working-copy source inputs")
        report["status"] = "COMPLETED"
    except BaseException as error:
        failure = error
        report["status"] = "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED"
        report["error"] = {"type": type(error).__name__, "message": str(error), "traceback": traceback.format_exc()}
    finally:
        if network_attempts is not None:
            report["networkRequestAttempts"] = network_attempts["count"]
        if before is not None:
            after = inventory(source)
            _write_json(output / "source_inventory_after.json", after)
            report["sourceChanges"] = _difference(before, after)
            report["sourceUnchanged"] = not report["sourceChanges"]
            if report["sourceChanges"]:
                report["status"] = "FAILED"
                failure = RuntimeError("Source archive changed during benchmark")
        report["totalStageSeconds"] = round(sum(item.get("seconds", 0) for item in report["stages"]), 6)
        report["processPeakRssBytes"] = _peak_rss_bytes()
        _write_json(output / "benchmark.json", report)
        _event("benchmarkFinished", status=report["status"], totalStageSeconds=report["totalStageSeconds"],
               sourceUnchanged=report.get("sourceUnchanged"))
    if failure is not None:
        raise failure
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--profile", action="store_true", help="Separate diagnostic run; timings include profiling overhead")
    parser.add_argument("--profile-method", choices=("sampling", "cprofile"), default="sampling",
                        help="Sampling avoids tracing every recursive call; cprofile records exact function calls")
    args = parser.parse_args()
    run_benchmark(args.source_run, args.output_dir, profile=args.profile, profile_method=args.profile_method)


if __name__ == "__main__":
    main()
