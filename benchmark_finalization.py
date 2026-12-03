"""Offline replay of provenance and quality finalization on an isolated run copy.

Usage: python3.13 -m benchmark_finalization --source-run RUN --output-dir NEW_DIR
Repeat with a different output directory and --profile for diagnostic timings.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import cProfile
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
    def deny(*args, **kwargs):
        raise RuntimeError("Offline finalization attempted a network request")
    with patch.object(requests.sessions.Session, "request", deny), patch.object(
        urllib.request, "urlopen", deny,
    ), patch.object(socket, "create_connection", deny), patch.object(
        socket.socket, "connect", deny,
    ), patch.object(socket.socket, "connect_ex", deny):
        yield


@contextmanager
def diagnostic_counters():
    """Observe byte reads and payload requests only in the separate profile run."""
    counts = Counter()
    read_bytes = Path.read_bytes
    decode = ResearchPayloadStore._decode_ref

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
        return decode(store, ref, use_cache=use_cache)

    with patch.object(Path, "read_bytes", counted_read), patch.object(
        ResearchPayloadStore, "_decode_ref", counted_decode,
    ):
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


def run_benchmark(source_run, output_dir, *, profile=False):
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
        with offline_guard():
            for stage, callback, rows, summary in STAGES:
                item = {"stage": stage, "status": "RUNNING"}
                report["stages"].append(item)
                _write_json(output / "benchmark.json", report)
                _event("stageStarted", stage=stage, profiled=profile)
                profiler = cProfile.Profile() if profile else None
                started = time.perf_counter()
                try:
                    with _heartbeat(stage):
                        if profiler is not None:
                            with diagnostic_counters() as counters:
                                profiler.enable()
                                try:
                                    callback(work)
                                finally:
                                    profiler.disable()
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
                    _write_json(output / "benchmark.json", report)
                item["logicalSha256"] = logical_artifact_sha256(work / rows)
                item["rowsEqual"] = item["logicalSha256"] == expected[str(rows)]
                item["summaryEqual"] = json.loads((work / summary).read_text(encoding="utf-8")) == expected[str(summary)]
                _event("stageFinished", **item)
                if not item["rowsEqual"] or not item["summaryEqual"]:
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
    args = parser.parse_args()
    run_benchmark(args.source_run, args.output_dir, profile=args.profile)


if __name__ == "__main__":
    main()
