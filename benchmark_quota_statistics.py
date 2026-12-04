"""Offline paired quota-summary benchmark; never invokes a backtest/provider."""
import argparse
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

import api_quota


BASELINE = "f3cb45fbe64e91393af76667f63cc5990f15012c"
REPO = Path(__file__).resolve().parent


def git(*args):
    return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def baseline_module(ref):
    module = types.ModuleType("_quota_benchmark_reference")
    module.__file__ = "baseline:api_quota.py"
    sys.modules[module.__name__] = module
    exec(compile(git("show", ref + ":api_quota.py"), module.__file__, "exec"), module.__dict__)
    return module


def trial(module, events, count, case, disk, steps, root):
    # Wall timestamps are fixed only for deterministic outputs; perf_counter
    # remains real. Priming and source loading are excluded from timing.
    module.utc_now_iso = lambda: "2026-12-04T00:00:00+00:00"
    telemetry = module.RateLimitTelemetry(run_id="quota-benchmark", now_fn=lambda: 1800000000.)
    telemetry._events = list(events[:count])
    if disk:
        telemetry.attach_run_directory(root)
    telemetry.checkpoint() if disk else telemetry.summary()
    results = []
    index = count
    gc.collect()
    started = time.perf_counter()
    for step in range(steps):
        if case == "new" or (case == "mixed" and step % 2 == 0):
            telemetry._events.append(events[index])
            index += 1
        results.append(telemetry.checkpoint() if disk else telemetry.summary())
    seconds = time.perf_counter() - started
    logical = hashlib.sha256(json.dumps(results, sort_keys=True, allow_nan=False).encode()).hexdigest()
    outputs = {"allSummaryResults": logical}
    if disk:
        for name in ("api_quota_summary.json", "api_quota_windows.jsonl"):
            outputs[name] = sha(root / name)
    cache = getattr(telemetry, "_window_cache", {})
    return {"seconds": seconds, "outputs": outputs, "windowDurationCacheEntries": len(cache)}


def run(source, output, repetitions=5, steps=8, sizes=(5500, 14000)):
    source, output = Path(source).resolve(), Path(output).resolve()
    if output == source or source in output.parents or output in source.parents:
        raise ValueError("Source and output must be separate")
    if repetitions < 1 or steps < 2:
        raise ValueError("Positive repetitions and at least two steps required")
    before = sha(source)
    events = []
    with source.open() as handle:
        for _, line in zip(range(max(sizes) + steps), handle):
            events.append(json.loads(line))
    if len(events) < max(sizes) + steps:
        raise ValueError("Source event corpus too short")
    output.mkdir(parents=True, exist_ok=False)
    reference = baseline_module(BASELINE)
    code_paths = [REPO / "api_quota.py", Path(__file__).resolve()]
    code_before = {str(path): sha(path) for path in code_paths}
    report = {
        "baselineCommit": git("rev-parse", BASELINE), "optimizedCommit": git("rev-parse", "HEAD"),
        "worktreeStatus": git("status", "--porcelain"), "source": str(source),
        "python": sys.version, "platform": platform.platform(),
        "sourceSha256Before": before, "repetitions": repetitions, "steps": steps,
        "timingScope": "Summary or file-export checkpoint calls; setup and warm priming excluded; no profiler",
        "mixedPattern": "One new event followed by one unchanged-history call",
        "networkRequestAttempts": 0, "trials": [], "summaries": [],
    }
    def deny(*args, **kwargs):
        report["networkRequestAttempts"] += 1
        raise AssertionError("Network disabled for quota benchmark")
    try:
        with patch.object(socket.socket, "connect", deny), patch.object(socket, "create_connection", deny), patch.object(socket, "getaddrinfo", deny):
            for count in sizes:
                for disk in (False, True):
                    for case in ("unchanged", "mixed", "new"):
                        rows = []
                        for repeat in range(repetitions):
                            pair = []
                            order = (("baseline", reference), ("optimized", api_quota))
                            if repeat % 2:
                                order = tuple(reversed(order))
                            for name, module in order:
                                with tempfile.TemporaryDirectory(prefix="quota-", dir=output) as directory:
                                    row = trial(module, events, count, case, disk, steps, Path(directory))
                                row.update({"events": count, "mode": "checkpoint" if disk else "summary", "case": case, "repeat": repeat, "implementation": name})
                                rows.append(row)
                                pair.append(row)
                                report["trials"].append(row)
                            if pair[0]["outputs"] != pair[1]["outputs"]:
                                raise AssertionError("Reference and optimized outputs differ")
                        medians = {name: statistics.median(row["seconds"] for row in rows if row["implementation"] == name) for name in ("baseline", "optimized")}
                        speedup = medians["baseline"] / medians["optimized"]
                        passed = speedup >= (2 if case == "unchanged" else 1.25 if case == "mixed" else 1 / 1.1)
                        summary = {"events": count, "mode": "checkpoint" if disk else "summary", "case": case, "medianSeconds": medians, "speedup": speedup, "outputsEqual": True, "performanceGatePassed": passed}
                        report["summaries"].append(summary)
                        print(json.dumps(summary), flush=True)
        report["acceptancePassed"] = all(row["performanceGatePassed"] for row in report["summaries"])
    except BaseException as error:
        report["error"] = repr(error)
        raise
    finally:
        report["sourceSha256After"] = sha(source)
        report["sourceUnchanged"] = report["sourceSha256After"] == before
        report["codeUnchanged"] = code_before == {str(path): sha(path) for path in code_paths}
        report["acceptancePassed"] = bool(report.get("acceptancePassed")) and report["sourceUnchanged"] and report["codeUnchanged"] and report["networkRequestAttempts"] == 0
        (output / "benchmark.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if not report["acceptancePassed"]:
        raise AssertionError("Quota benchmark acceptance failed; see benchmark.json")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-events", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--steps", type=int, default=8)
    args = parser.parse_args()
    result = run(args.source_events, args.output_dir, args.repetitions, args.steps)
    print(json.dumps({key: result[key] for key in ("acceptancePassed", "sourceUnchanged", "codeUnchanged", "networkRequestAttempts")}), flush=True)
