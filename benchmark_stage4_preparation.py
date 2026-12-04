"""Offline native Stage-4 preparation acceptance; no batch runner or HTTP."""
import argparse
import copy
import gc
import hashlib
import json
import math
import platform
import socket
import statistics
import subprocess
import tempfile
import time
import weakref
from pathlib import Path
from unittest.mock import patch

import main
from post_entry_research import collector, market_structure_snapshot as snapshots
from test_stage4_preparation import (
    BASELINE, ENTRY, IV15, IV1H, series, observation, thresholds,
    group_obligations, reference_collector_module, reference_snapshot_module,
)
from test_stage4_history_preparation import reference_history_functions, observation_from_history


REPO = Path(__file__).resolve().parent


def git(*args):
    return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def history(count, *, wave=False):
    result = {"15m": series(count, IV15, ENTRY), "1h": series(count, IV1H, ENTRY),
              "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY}}
    if wave:
        for candles in (result["15m"], result["1h"]):
            for i, candle in enumerate(candles):
                p = 100 + 2 * math.sin(i * .45) + math.sin(i * .137)
                candle[1:5] = [str(p - .1), str(p + .4), str(p - .4), str(p + .1)]
    return result


def old_history(env, data):
    covers = env["market_structure_history_covers"](data, ENTRY)
    phase = {tf: [c for c in data[tf] if int(c[6]) < ENTRY][-main.MARKET_STRUCTURE_FETCH_LIMIT:] for tf in ("15m", "1h")}
    if not env["_market_structure_history_contiguous_through"](phase, ENTRY):
        raise AssertionError("Invalid benchmark phase window")
    contiguous = env["_market_structure_history_contiguous_through"](data, ENTRY)
    full = {tf: [c for c in data[tf] if int(c[6]) < ENTRY] for tf in ("15m", "1h")}
    research = {tf: [c for c in full[tf] if int(c[6]) < ENTRY] for tf in full}
    return covers, contiguous, phase, full, research


def new_history(data):
    prepared = main._PreparedObservationHistory(data, ENTRY)
    phase = {tf: prepared.closed[tf][-main.MARKET_STRUCTURE_FETCH_LIMIT:] for tf in ("15m", "1h")}
    research = {tf: prepared.research("research" + tf, prepared.closed[tf]) for tf in phase}
    return prepared.covers, prepared.contiguous, phase, prepared.closed, research


def calibrated_loops(task, minimum):
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        task()
        timings.append(time.perf_counter() - started)
    return max(minimum, math.ceil(2.0 / max(statistics.median(timings), 1e-6)))


def run(output, repetitions=5):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    old_rows, old_snapshots, old_history_env = reference_collector_module(), reference_snapshot_module(), reference_history_functions()
    code_files = [REPO / p for p in ("main.py", "post_entry_research/collector.py", "post_entry_research/market_structure_snapshot.py", "benchmark_stage4_preparation.py", "test_stage4_preparation.py", "test_stage4_history_preparation.py")]
    hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in code_files}
    report = {"baselineCommit": git("rev-parse", BASELINE), "optimizedCommit": git("rev-parse", "HEAD"),
              "python": platform.python_version(), "repetitions": repetitions,
              "networkRequestAttempts": 0, "trials": [], "summaries": [],
              "targetBaselineTrialSeconds": 2.0,
              "minimumNativeLoops": 32,
              "pairing": "Ten interleaved blocks per repetition; alternating implementation order per block",
              "loopCalibration": "Three untimed baseline calls; same loop count for both implementations"}
    cases = []
    inputs = []
    for label, wave in (("monotonic", False), ("wave", True)):
        data = history(200, wave=wave)
        obs, _ = observation_from_history(main.build_post_entry_point_in_time_observation, data)
        shadow = obs["marketStructureShadow"]
        inputs.append((data, obs, digest((data, obs))))
        def raw(module, shadow=shadow):
            return module.build_market_structure_raw_record(symbol="TESTUSDT", analysis_time_ms=ENTRY, shadow=shadow, config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash())
        cases.append((label + "-projection", "projection", 100, lambda raw=raw: raw(old_snapshots), lambda raw=raw: raw(snapshots)))
        for count in (1, 2, 3):
            obligations = group_obligations(count)
            def rows(module, obs=obs, obligations=obligations):
                ctx = module._prepare_group_observation(obligations, obs, "POINT_IN_TIME_FETCH", thresholds()) if module is collector else None
                return [module._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), **({"_prepared": ctx} if module is collector else {})) for o in obligations]
            cases.append((f"{label}-rows-{count}", "rows", 30, lambda rows=rows: rows(old_rows), lambda rows=rows: rows(collector)))
            def native(module, function, data=data, obligations=obligations):
                current, _ = observation_from_history(function, data)
                ctx = module._prepare_group_observation(obligations, current, "POINT_IN_TIME_FETCH", thresholds()) if module is collector else None
                return current, [module._build_feature_row(o, current, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), **({"_prepared": ctx} if module is collector else {})) for o in obligations]
            cases.append((f"{label}-native-{count}", "native", 32,
                          lambda native=native: native(old_rows, old_history_env["build_post_entry_point_in_time_observation"]),
                          lambda native=native: native(collector, main.build_post_entry_point_in_time_observation)))
    for count in (200, 2000, 20000):
        data = history(count)
        inputs.append((data, None, digest((data, None))))
        cases.append((f"history-{count}", "history", 20, lambda data=data: old_history(old_history_env, data), lambda data=data: new_history(data)))

    def deny(*args, **kwargs):
        report["networkRequestAttempts"] += 1
        raise AssertionError("Network disabled")
    try:
        with patch.object(socket.socket, "connect", deny), patch.object(socket, "create_connection", deny), patch.object(socket, "getaddrinfo", deny):
            for label, kind, loops, old, new in cases:
                loops = calibrated_loops(old, loops)
                records = []
                for repeat in range(repetitions):
                    pair = []
                    old()
                    new()
                    gc.collect()
                    elapsed = {"baseline": 0.0, "optimized": 0.0}
                    cpu = {"baseline": 0.0, "optimized": 0.0}
                    results = {}
                    block_count = min(10, loops)
                    for block in range(block_count):
                        block_loops = loops // block_count + (block < loops % block_count)
                        ordered = (("baseline", old), ("optimized", new))
                        if (repeat + block) % 2:
                            ordered = tuple(reversed(ordered))
                        for implementation, task in ordered:
                            cpu_started = time.process_time()
                            started = time.perf_counter()
                            for _ in range(block_loops):
                                value = task()
                            elapsed[implementation] += time.perf_counter() - started
                            cpu[implementation] += time.process_time() - cpu_started
                            results[implementation] = value
                    for implementation in ("baseline", "optimized"):
                        record = {"case": label, "implementation": implementation, "repeat": repeat, "loops": loops, "seconds": elapsed[implementation], "cpuSeconds": cpu[implementation], "sha256": digest(results[implementation])}
                        pair.append(record)
                        records.append(record)
                        report["trials"].append(record)
                    if pair[0]["sha256"] != pair[1]["sha256"]:
                        raise AssertionError("Output mismatch: " + label)
                medians = {name: statistics.median(r["seconds"] for r in records if r["implementation"] == name) for name in ("baseline", "optimized")}
                ratio = medians["baseline"] / medians["optimized"]
                target = 1.25 if kind == "projection" else 1 / .9 if label in ("history-2000", "history-20000") else 1 / 1.05 if kind in ("rows", "native") else 0
                summary = {"case": label, "kind": kind, "loops": loops, "medianSeconds": medians, "speedup": ratio, "outputsEqual": True, "gatePassed": ratio >= target}
                report["summaries"].append(summary)
                print(json.dumps(summary), flush=True)
        # The factory transfers an acquired snapshot; no private context may be
        # retained by rows, raw outputs, or global caches after group completion.
        obs = inputs[0][1]
        obligations = group_obligations(3)
        context = collector._prepare_group_observation(obligations, obs, "POINT_IN_TIME_FETCH", thresholds())
        reference = weakref.ref(context)
        values = [collector._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context) for o in obligations]
        del context
        gc.collect()
        report["groupContextReleased"] = reference() is None
        report["acceptancePassed"] = all(s["gatePassed"] for s in report["summaries"]) and report["groupContextReleased"]
    except BaseException as error:
        report["error"] = repr(error)
        raise
    finally:
        report["inputChanges"] = [i for i, (data, obs, before) in enumerate(inputs) if digest((data, obs)) != before]
        report["codeUnchanged"] = hashes == {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in code_files}
        report["acceptancePassed"] = bool(report.get("acceptancePassed")) and not report["inputChanges"] and report["codeUnchanged"] and report["networkRequestAttempts"] == 0
        (output / "benchmark.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if not report["acceptancePassed"]:
        raise AssertionError("Preparation acceptance failed; inspect benchmark.json")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    report = run(args.output_dir, args.repetitions)
    print(json.dumps({k: report[k] for k in ("acceptancePassed", "groupContextReleased", "networkRequestAttempts", "inputChanges", "codeUnchanged")}), flush=True)
