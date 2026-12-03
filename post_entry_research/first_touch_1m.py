"""Durable four-hour 1m first-touch research labels for canonical LONG lifecycles."""
from __future__ import annotations

import argparse
from collections import Counter
import copy
from collections.abc import Mapping
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path

from artifact_catalog import logical_artifact_sha256
from .artifacts import _JsonlIdentityStore
from .derived_artifacts import write_json_atomic
from .durability import fsync_parent_directory
from .label_math import barrier_first_touch_on_schedule
from .micro_reversal import normalize_closed_binance_futures_kline
from .state_store import PostEntryTrackerStateStore

VERSION = "1.0"
MINUTE_MS = 60_000
HORIZON_MINUTES = 240
THRESHOLDS_PCT = (1, 2, 3)
SOURCE_PATH = Path("first_touch_1m/source_candles.jsonl")
LABEL_PATH = Path("first_touch_1m/labels.jsonl")
SUMMARY_PATH = Path("first_touch_1m/summary.json")


def _hash(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _source_identity(dataset_id, tracker) -> dict:
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise ValueError("First-touch datasetId must be a nonempty string")
    if tracker.source_direction != "LONG":
        raise ValueError("First-touch V1 requires canonical LONG lifecycles")
    if tracker.entry_time_ms % MINUTE_MS:
        raise ValueError("First-touch entry must be minute aligned")
    return {
        "schemaVersion": VERSION,
        "datasetId": dataset_id,
        "lifecycleId": tracker.lifecycle_id,
        "symbol": tracker.symbol,
        "sourceDirection": tracker.source_direction,
        "entryTimeMs": tracker.entry_time_ms,
        "entryPrice": tracker.entry_price,
        "exchange": "BINANCE",
        "market": "USD_M_FUTURES",
        "interval": "1m",
        "endpoint": "/fapi/v1/klines",
        "requestedStartMs": tracker.entry_time_ms,
        "requestedEndExclusiveMs": tracker.entry_time_ms + HORIZON_MINUTES * MINUTE_MS,
    }


def _normalized_bars(raw_rows, start_ms, end_ms) -> dict:
    if not isinstance(raw_rows, list):
        raise ValueError("First-touch source candles must be a list")
    bars = {}
    for raw in raw_rows:
        bar = normalize_closed_binance_futures_kline(raw, interval_minutes=1)
        opened, boundary = bar["openTimeMs"], bar["closeBoundaryMs"]
        if opened % MINUTE_MS:
            raise ValueError("First-touch candle must be minute aligned")
        if not start_ms <= opened < boundary <= end_ms:
            raise ValueError("First-touch source candle is outside the requested closed range")
        if boundary in bars:
            raise ValueError("First-touch source contains a duplicate minute")
        bars[boundary] = bar
    return bars


def _validate_source(source) -> None:
    identity = source["request"]
    if identity["schemaVersion"] != VERSION or identity["interval"] != "1m":
        raise ValueError("First-touch source version or interval mismatch")
    if source["sourceRequestId"] != _hash(identity):
        raise ValueError("First-touch source identity hash mismatch")
    if source["sourceDataSha256"] != _hash(source["rawCandles"]):
        raise ValueError("First-touch raw candle hash mismatch")
    _normalized_bars(
        source["rawCandles"], identity["requestedStartMs"], identity["requestedEndExclusiveMs"],
    )


def build_first_touch_1m_labels(source: Mapping) -> list[dict]:
    _validate_source(source)
    identity = source["request"]
    entry, end = identity["requestedStartMs"], identity["requestedEndExclusiveMs"]
    if end - entry != HORIZON_MINUTES * MINUTE_MS:
        raise ValueError("First-touch source must cover exactly four hours")
    bars = _normalized_bars(source["rawCandles"], entry, end)
    expected = list(range(entry + MINUTE_MS, end + 1, MINUTE_MS))
    missing = [boundary for boundary in expected if (
        boundary not in bars or bars[boundary]["low"] is None
    )]
    event_id = _hash({key: identity[key] for key in (
        "exchange", "market", "symbol", "sourceDirection", "entryTimeMs",
    )})
    labels = []
    for threshold in THRESHOLDS_PCT:
        outcome = barrier_first_touch_on_schedule(
            reference_price=identity["entryPrice"], bars_by_boundary=bars,
            expected_boundaries_ms=expected, entry_time_ms=entry,
            tp_pct=threshold, sl_pct=threshold,
            tp_label=f"TP{threshold}_FIRST", sl_label=f"SL{threshold}_FIRST",
        )
        boundary = outcome["firstTouchBarCloseBoundaryMs"]
        outcome["firstTouchBarOpenTimeMs"] = (
            None if boundary is None else boundary - MINUTE_MS
        )
        label_available = boundary
        if outcome["label"] == "NEITHER_WITHIN_HORIZON":
            label_available = end
        labels.append({
            "schemaVersion": VERSION,
            "outcomeRecordId": _hash({
                "sourceRequestId": source["sourceRequestId"],
                "sourceDataSha256": source["sourceDataSha256"],
                "thresholdPct": threshold, "labelVersion": VERSION,
            }),
            "datasetId": identity["datasetId"],
            "lifecycleId": identity["lifecycleId"],
            "economicEventId": event_id,
            "symbol": identity["symbol"],
            "sourceDirection": identity["sourceDirection"],
            "entryTimeMs": entry,
            "entryPrice": identity["entryPrice"],
            "entryFeatureCutoffTimeMs": entry,
            "horizonEndMs": end,
            "horizonMinutes": HORIZON_MINUTES,
            "thresholdPct": threshold,
            "sourceResolution": "1m",
            "dependencyDomain": "FUTURE_LABEL_QUALITY",
            "labelAvailableAtMs": label_available,
            "availabilityBasis": "PROVING_CANDLE_CLOSE_BOUNDARY",
            "expectedBarCount": HORIZON_MINUTES,
            "observedBarCount": len(expected) - len(missing),
            "coverageQuality": "COMPLETE" if not missing else "PARTIAL",
            "missingBarBoundariesMs": missing,
            "sourceRequestId": source["sourceRequestId"],
            "sourceDataSha256": source["sourceDataSha256"],
            **outcome,
        })
    return labels


class FirstTouch1mCandleSource:
    """Serve exact covered ranges from durable raw candles, with provider fallback."""

    def __init__(self, output_dir, fallback):
        self.fallback = fallback
        self.by_symbol = {}
        store = _JsonlIdentityStore(
            Path(output_dir) / SOURCE_PATH,
            key_field="sourceRequestId", validator=_validate_source,
        )
        for source in store.payloads_in_file_order():
            symbol = source["request"]["symbol"]
            indexed = self.by_symbol.setdefault(symbol, {})
            for raw in source["rawCandles"]:
                bar = normalize_closed_binance_futures_kline(raw, interval_minutes=1)
                opened = bar["openTimeMs"]
                semantic = {key: value for key, value in bar.items() if key != "rawCloseTimeMs"}
                if opened in indexed and indexed[opened][0] != semantic:
                    raise ValueError("Conflicting durable 1m candles for the same symbol and time")
                indexed[opened] = (semantic, raw)

    def __call__(self, symbol, start, end, as_of):
        indexed = self.by_symbol.get(symbol, {})
        expected = range(start, end, MINUTE_MS)
        complete = (
            start < end and start % MINUTE_MS == 0 and end % MINUTE_MS == 0
            and end <= as_of
            and all(
                opened in indexed
                and indexed[opened][0]["open"] is not None
                and indexed[opened][0]["low"] is not None
                for opened in expected
            )
        )
        if complete:
            return [copy.deepcopy(indexed[opened][1]) for opened in expected]
        return self.fallback(symbol, start, end, as_of)


def load_and_validate_first_touch_1m(output_dir, *, repository, dataset_id):
    root = Path(output_dir)
    sources = _JsonlIdentityStore(
        root / SOURCE_PATH, key_field="sourceRequestId", validator=_validate_source,
    )
    labels = _JsonlIdentityStore(root / LABEL_PATH, key_field="outcomeRecordId")
    expected_rows = []
    expected_sources = set()
    for tracker in repository.all():
        identity = _source_identity(dataset_id, tracker)
        key = _hash(identity)
        source = sources.get(key)
        if source is None or source["request"] != identity:
            raise ValueError("First-touch source differs from the canonical tracker universe")
        expected_sources.add(key)
        expected_rows.extend(build_first_touch_1m_labels(source))
    if set(sources.keys()) != expected_sources:
        raise ValueError("First-touch source contains unexpected lifecycles")
    actual = {row["outcomeRecordId"]: row for row in labels.payloads_in_file_order()}
    expected = {row["outcomeRecordId"]: row for row in expected_rows}
    if actual != expected:
        raise ValueError("First-touch labels differ from durable raw source reprojection")
    summary = json.loads((root / SUMMARY_PATH).read_text())
    projected = _summary(root, dataset_id, len(repository.all()), sources, expected_rows)
    if summary != projected:
        raise ValueError("First-touch summary differs from durable source reprojection")
    return expected_rows, summary


def run_first_touch_1m_artifacts(
    output_dir, *, repository, dataset_id, provider, as_of_time_ms,
) -> dict:
    root = Path(output_dir)
    folder = root / SOURCE_PATH.parent
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".collection.lock").open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        _recover_uncommitted_tail(root / SOURCE_PATH)
        _recover_uncommitted_tail(root / LABEL_PATH)
        return _collect(
            root, repository=repository, dataset_id=dataset_id,
            provider=provider, as_of_time_ms=as_of_time_ms,
        )


def _collect(root, *, repository, dataset_id, provider, as_of_time_ms):
    if type(as_of_time_ms) is not int or as_of_time_ms < 0:
        raise TypeError("First-touch as_of_time_ms must be a nonnegative integer")
    trackers = repository.all()
    identities = [_source_identity(dataset_id, tracker) for tracker in trackers]
    if any(identity["requestedEndExclusiveMs"] > as_of_time_ms for identity in identities):
        raise ValueError("First-touch four-hour horizon has not fully closed")
    sources = _JsonlIdentityStore(
        root / SOURCE_PATH, key_field="sourceRequestId", validator=_validate_source,
    )
    labels = _JsonlIdentityStore(root / LABEL_PATH, key_field="outcomeRecordId")
    expected_sources = {_hash(identity) for identity in identities}
    if set(sources.keys()) - expected_sources:
        raise ValueError("First-touch output belongs to a different tracker universe")
    for identity in identities:
        key = _hash(identity)
        source = sources.get(key)
        if source is None:
            raw = provider(
                identity["symbol"], identity["requestedStartMs"],
                identity["requestedEndExclusiveMs"], as_of_time_ms,
            )
            source = {
                "sourceRequestId": key,
                "request": identity,
                "rawCandles": raw,
                "sourceDataSha256": _hash(raw),
                "acquiredAtUtc": datetime.now(timezone.utc).isoformat(),
            }
            sources.append_if_absent(source)
        if source["request"] != identity:
            raise ValueError("First-touch cached source identity mismatch")
        rows = build_first_touch_1m_labels(source)
        for row in rows:
            stored = labels.get(row["outcomeRecordId"])
            if stored is not None and stored != row:
                raise ValueError("First-touch persisted label differs from raw source")
        pending = [row for row in rows if not labels.contains(row["outcomeRecordId"])]
        if pending:
            labels.append_many(pending)
    sources.ensure_exists()
    labels.ensure_exists()
    rows = labels.payloads_in_file_order()
    if {row["outcomeRecordId"] for row in rows} != {
        row["outcomeRecordId"]
        for source in sources.payloads_in_file_order()
        for row in build_first_touch_1m_labels(source)
    }:
        raise ValueError("First-touch label universe mismatch")
    summary = _summary(root, dataset_id, len(trackers), sources, rows)
    write_json_atomic(root / SUMMARY_PATH, summary)
    load_and_validate_first_touch_1m(root, repository=repository, dataset_id=dataset_id)
    return summary


def _summary(root, dataset_id, lifecycle_count, sources, rows):
    counts = Counter((row["thresholdPct"], row["label"] or "INCOMPLETE") for row in rows)
    return {
        "schemaVersion": VERSION,
        "datasetId": dataset_id,
        "horizonMinutes": HORIZON_MINUTES,
        "thresholdsPct": list(THRESHOLDS_PCT),
        "lifecycleCount": lifecycle_count,
        "labelCount": len(rows),
        "sourceCandleCount": sum(len(source["rawCandles"]) for source in sources.payloads_in_file_order()),
        "sourceArtifactSha256": logical_artifact_sha256(root / SOURCE_PATH),
        "labelArtifactSha256": logical_artifact_sha256(root / LABEL_PATH),
        "labelCountsByThreshold": {
            str(value): {label: count for (threshold, label), count in sorted(counts.items()) if threshold == value}
            for value in THRESHOLDS_PCT
        },
    }


def _recover_uncommitted_tail(path):
    if not path.is_file():
        return
    data = path.read_bytes()
    if not data or data.endswith(b"\n"):
        return
    prefix_end = data.rfind(b"\n") + 1
    tail = data[prefix_end:]
    recovery = path.parent / "recovery" / (path.name + "." + hashlib.sha256(tail).hexdigest())
    recovery.parent.mkdir(parents=True, exist_ok=True)
    if recovery.exists():
        if recovery.read_bytes() != tail:
            raise ValueError("First-touch recovery file differs from the uncommitted tail")
    else:
        with recovery.open("xb") as handle:
            handle.write(tail)
            handle.flush()
            os.fsync(handle.fileno())
        fsync_parent_directory(recovery)
    with path.open("r+b") as handle:
        handle.truncate(prefix_end)
        handle.flush()
        os.fsync(handle.fileno())
    fsync_parent_directory(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    source, output = args.source_run.resolve(), args.output_dir.resolve()
    if source == output or source in output.parents:
        parser.error("Use an output directory outside the archived source run")
    state = source / "post_entry_tracker_state.json"
    if not state.is_file():
        parser.error("Source run must contain canonical tracker state")
    metadata = json.loads((source / "run_metadata.json").read_text())
    from main import (
        get_exchange_symbols, get_server_time, get_v1_micro_1m_klines,
        post_entry_collection_request_scope, profile_config,
    )
    repository = PostEntryTrackerStateStore(state).load()
    as_of = get_server_time()
    with post_entry_collection_request_scope(profile_config("P0"), run_dir=output):
        get_exchange_symbols()
        summary = run_first_touch_1m_artifacts(
            output, repository=repository, dataset_id=metadata["datasetId"],
            provider=get_v1_micro_1m_klines, as_of_time_ms=as_of,
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
