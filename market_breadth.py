"""Point-in-time Binance Futures breadth research for an existing backtest run.

The module is intentionally separate from the scanner decision path.  It enriches
completed baseline candidate lifecycles with market-wide values that were known at
the signal timestamp, then evaluates the MFE >= 1% hypothesis.
"""

from __future__ import annotations

import argparse
import copy
import csv
import gzip
import hashlib
import json
import math
import os
import statistics
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import requests


from market_structure_research.payload_store import (
    ResearchPayloadStore,
    is_payload_ref,
    validate_artifact_storage_contract,
)
from market_structure_research.lifecycle_storage import (
    INITIAL_SNAPSHOT_OVERLAY_FIELD,
    PRE_ENTRY_OVERLAY_FIELDS,
    is_normalized_lifecycle_record,
    validate_normalized_lifecycle_record,
)

from genesis import (
    GENESIS_CLASSIFIER_VERSION,
    GENESIS_OUTPUT_FIELDS,
    GENESIS_REQUIRED_FEATURES,
    classify_genesis,
)
from structural_recovery import (
    FRESH_RECOVERY_VERSION,
    reconstruct_fresh_structural_recovery,
)


FUTURES_BASE_URL = "https://fapi.binance.com"
SPOT_BASE_URL = "https://api.binance.com"
FIFTEEN_MINUTES_MS = 15 * 60_000
RVOL_LOOKBACK = 20
VOLUME_24H_CANDLES = 96
MIN_QUOTE_VOLUME_24H = 10_000_000.0
OI_SAMPLES_1H = 5
OI_DIRECTION_FLAT_EPSILON_PCT = 1e-9
SL3_STOP_DISTANCE_PCT = 3.0
EXCLUDED_SYMBOLS = frozenset({"GAIBUSDT"})
ANALYSIS_VERSION = "2.5.1"
CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION = "1.0"
CANONICAL_MARKET_CONTEXT_ENGINE_VERSION = "1.0.1-causal-15m"
CACHE_SCHEMA_VERSION = "2.0"
FETCH_PAGE_LIMIT = 500

GENESIS_SHADOW_FIELDS = (
    *GENESIS_OUTPUT_FIELDS,
    "rolling1hMomentumDelta30mPctPoints",
    "nonOverlapping30mAccelerationPctPoints",
    "featureCutoffTimeMs",
    "decisionTimeMs",
)
_FRESH_RECOVERY_CANDLES_KEY = "_freshRecoveryCandles15m"
FRESH_RECOVERY_SHADOW_FIELDS = (
    "freshRecoveryVersion",
    "featureCutoffTimeMs",
    "searchFresh_pattern",
    "searchFresh_idx",
    "searchFresh_age",
    "searchFresh_low",
    "searchFresh_priorLow",
    "searchFresh_recoveryPct",
    "searchFresh_depthAtr",
    "searchFresh_recoveryFraction",
    "searchFresh_prePeak",
    "freshGeometry",
    "freshRecoveryDataQuality",
    "freshRecoveryMissingReason",
)


def _finite(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _median(values: Iterable[float | None]) -> float | None:
    clean = [value for value in values if value is not None and math.isfinite(value)]
    return statistics.median(clean) if clean else None


def _iqr(values: Iterable[float | None]) -> float | None:
    clean = sorted(value for value in values if value is not None and math.isfinite(value))
    if len(clean) < 2:
        return None
    quartiles = statistics.quantiles(clean, n=4, method="inclusive")
    return quartiles[2] - quartiles[0]


def _change_pct(latest: float | None, earlier: float | None) -> float | None:
    if latest is None or earlier in (None, 0):
        return None
    return (latest / earlier - 1.0) * 100.0


def _pct(numerator: int, denominator: int) -> float | None:
    return numerator / denominator * 100.0 if denominator else None


def _iso_ms(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).isoformat()


def _timestamp_ms_from_iso(value: str) -> int:
    return int(datetime.fromisoformat(str(value)).timestamp() * 1000)


def market_context_row_id(dataset_id: str, analysis_time_ms: int) -> str:
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise RuntimeError("Canonical market-context datasetId must be non-empty")
    if isinstance(analysis_time_ms, bool) or not isinstance(analysis_time_ms, int):
        raise RuntimeError("Canonical market-context analysisTimeMs must be an integer")
    payload = f"{dataset_id}|{int(analysis_time_ms)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _coverage_quality(valid_n: int, total_n: int) -> str:
    if total_n <= 0 or valid_n <= 0:
        return "UNAVAILABLE"
    return "COMPLETE" if valid_n == total_n else "PARTIAL"


def _scanner_counts(summary: Mapping[str, Any] | None) -> dict[str, Any]:
    fields = ("activeSymbols", "volumeCandidateSymbols", "phase1PassedSymbols")
    values: dict[str, int | None] = {}
    missing = []
    for field in fields:
        raw = summary.get(field) if isinstance(summary, Mapping) else None
        if raw is None:
            values[field] = None
            missing.append(field)
            continue
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise RuntimeError(f"Malformed scanner count {field}={raw!r}")
        if raw < 0:
            raise RuntimeError(f"Scanner funnel invariant violated: {field}={raw}")
        values[field] = raw
    if missing:
        return {
            **values,
            "candidateCrowdingRatePct": None,
            "quality": "UNAVAILABLE",
            "qualityReasons": [f"SCANNER_COUNT_UNAVAILABLE:{field}" for field in missing],
        }
    active = values["activeSymbols"]
    volume = values["volumeCandidateSymbols"]
    passed = values["phase1PassedSymbols"]
    if not (0 <= passed <= volume <= active):
        raise RuntimeError(
            "Scanner funnel invariant violated: "
            f"phase1PassedSymbols={passed}, volumeCandidateSymbols={volume}, "
            f"activeSymbols={active}"
        )
    return {
        **values,
        "candidateCrowdingRatePct": _pct(passed, active),
        "quality": "COMPLETE",
        "qualityReasons": (
            ["SCANNER_ACTIVE_UNIVERSE_EMPTY"] if active == 0 else []
        ),
    }


def load_scanner_point_summaries(run_dir: Path) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    timeline_path = Path(run_dir) / "timeline.jsonl"
    handle_factory = None
    logical_sha = None
    try:
        from artifact_catalog import (
            artifact_exists as _artifact_exists,
            logical_artifact_sha256 as _logical_artifact_sha256,
            open_artifact_text as _open_artifact_text,
        )
    except ModuleNotFoundError as error:
        if error.name != "zstandard":
            raise
        # M3 remains an external-runtime release gate. Canonical finalization
        # invokes this stage before PHASE-0 sealing, so a plain timeline is
        # sufficient for engineering/unit execution without pretending that
        # compressed resolver validation passed.
        if not timeline_path.exists():
            return {}, {
                "scannerTimelineLogicalSha256": None,
                "scannerTimelinePointCount": 0,
                "scannerTimelineAvailable": False,
            }
        handle_factory = lambda: timeline_path.open("rt", encoding="utf-8")
        logical_sha = _sha256_file(timeline_path)
    else:
        if not _artifact_exists(timeline_path):
            return {}, {
                "scannerTimelineLogicalSha256": None,
                "scannerTimelinePointCount": 0,
                "scannerTimelineAvailable": False,
            }
        handle_factory = lambda: _open_artifact_text(timeline_path)
        logical_sha = _logical_artifact_sha256(timeline_path)

    summaries: dict[int, dict[str, Any]] = {}
    with handle_factory() as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            effective = row.get("effectiveTimeUtc")
            if effective is None:
                raise RuntimeError("Scanner timeline row missing effectiveTimeUtc")
            point = _timestamp_ms_from_iso(effective)
            if point in summaries:
                raise RuntimeError(
                    f"Scanner timeline duplicate analysis timestamp: {point}"
                )
            summaries[point] = copy.deepcopy(row.get("summary") or {})
    return summaries, {
        "scannerTimelineLogicalSha256": logical_sha,
        "scannerTimelinePointCount": len(summaries),
        "scannerTimelineAvailable": True,
    }


def _validate_canonical_source_point_coverage(
    source_run_metadata: Mapping[str, Any],
    derived_points: Sequence[int],
    scanner_point_summaries: Mapping[int, Mapping[str, Any]],
    scanner_timeline_provenance: Mapping[str, Any],
) -> int:
    source_point_count = source_run_metadata.get("pointCount")
    if (
        isinstance(source_point_count, bool)
        or not isinstance(source_point_count, int)
        or source_point_count < 0
    ):
        raise RuntimeError("Canonical source run_metadata.pointCount is required")
    dataset_id = source_run_metadata.get("datasetId")
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise RuntimeError("Canonical source run datasetId is required")
    derived_point_times = list(derived_points)
    if len(set(derived_point_times)) != len(derived_point_times):
        raise RuntimeError("Derived canonical analysis points contain duplicates")
    if source_point_count != len(derived_point_times):
        raise RuntimeError(
            "Canonical source pointCount mismatch: "
            f"run_metadata.pointCount={source_point_count}, "
            f"derivedAnalysisPointCount={len(derived_point_times)}"
        )
    if not scanner_timeline_provenance.get("scannerTimelineAvailable"):
        raise RuntimeError("Canonical market context requires scanner timeline")
    scanner_point_count = scanner_timeline_provenance.get("scannerTimelinePointCount")
    if scanner_point_count != source_point_count:
        raise RuntimeError(
            "Canonical scanner timeline pointCount mismatch: "
            f"scanner={scanner_point_count}, source={source_point_count}"
        )
    derived_set = set(derived_point_times)
    scanner_set = set(scanner_point_summaries)
    if derived_set != scanner_set:
        raise RuntimeError(
            "Canonical scanner/context point mismatch: "
            f"missing={sorted(derived_set - scanner_set)}, "
            f"unexpected={sorted(scanner_set - derived_set)}"
        )
    unavailable_counts = []
    for point in sorted(scanner_set):
        counts = _scanner_counts(scanner_point_summaries.get(point))
        if counts["quality"] != "COMPLETE":
            unavailable_counts.append(point)
    if unavailable_counts:
        raise RuntimeError(
            "Canonical completed run scanner counts unavailable at: "
            f"{unavailable_counts}"
        )
    return source_point_count


def _validate_canonical_context_output_coverage(
    *, source_point_count: int, derived_points: Sequence[int],
    scanner_point_summaries: Mapping[int, Mapping[str, Any]],
    context_rows: Sequence[Mapping[str, Any]],
) -> None:
    context_times = [row.get("analysisTimeMs") for row in context_rows]
    if any(isinstance(value, bool) or not isinstance(value, int) for value in context_times):
        raise RuntimeError("Canonical market-context output missing analysisTimeMs")
    if len(context_times) != len(set(context_times)):
        raise RuntimeError("Canonical market-context output has duplicate analysisTimeMs")
    counts = (
        source_point_count,
        len(derived_points),
        len(scanner_point_summaries),
        len(context_rows),
    )
    if len(set(counts)) != 1:
        raise RuntimeError(
            "Canonical market-context row coverage mismatch: "
            f"source={counts[0]}, derived={counts[1]}, scanner={counts[2]}, "
            f"context={counts[3]}"
        )
    derived_set = set(derived_points)
    scanner_set = set(scanner_point_summaries)
    context_set = set(context_times)
    if not (derived_set == scanner_set == context_set):
        raise RuntimeError(
            "Canonical market-context analysisTimeMs set mismatch: "
            f"derivedOnly={sorted(derived_set - scanner_set - context_set)}, "
            f"scannerOnly={sorted(scanner_set - derived_set)}, "
            f"contextOnly={sorted(context_set - derived_set)}"
        )


def validate_canonical_market_context_rows(
    rows: Sequence[Mapping[str, Any]], *, require_dataset_id: bool = True,
) -> None:
    seen: set[tuple[str | None, int]] = set()
    for row in rows:
        dataset_id = row.get("datasetId")
        analysis_time_ms = row.get("analysisTimeMs")
        cutoff = row.get("featureCutoffTimeMs")
        if require_dataset_id and (
            not isinstance(dataset_id, str) or not dataset_id.strip()
        ):
            raise RuntimeError("Canonical market-context row missing datasetId")
        if isinstance(analysis_time_ms, bool) or not isinstance(analysis_time_ms, int):
            raise RuntimeError("Canonical market-context row missing analysisTimeMs")
        if cutoff != analysis_time_ms:
            raise RuntimeError(
                "Canonical market-context feature cutoff must equal analysisTimeMs"
            )
        identity = (dataset_id, analysis_time_ms)
        if identity in seen:
            raise RuntimeError(
                "Duplicate canonical market-context identity: "
                f"datasetId={dataset_id!r}, analysisTimeMs={analysis_time_ms}"
            )
        seen.add(identity)
        if isinstance(dataset_id, str) and dataset_id.strip():
            expected_id = market_context_row_id(dataset_id, analysis_time_ms)
            row_id = row.get("marketContextRowId")
            if not isinstance(row_id, str) or not row_id or row_id != expected_id:
                raise RuntimeError("Canonical market-context row identity mismatch")
        elif require_dataset_id:
            raise RuntimeError("Canonical market-context row missing marketContextRowId")
        counts = [
            row.get("activeSymbols"), row.get("volumeCandidateSymbols"),
            row.get("phase1PassedSymbols"),
        ]
        if all(isinstance(value, int) and not isinstance(value, bool) for value in counts):
            active, volume, passed = counts
            if not (0 <= passed <= volume <= active):
                raise RuntimeError("Canonical scanner funnel invariant violated")
        else:
            scanner_quality = (row.get("qualityByFamily") or {}).get("scannerCounts")
            if scanner_quality != "UNAVAILABLE" or row.get("candidateCrowdingRatePct") is not None:
                raise RuntimeError(
                    "Incomplete scanner counts require UNAVAILABLE quality and null crowding"
                )


def latest_market_context_at_or_before(
    decision_time_ms: int, context_rows: Sequence[Mapping[str, Any]], *,
    dataset_id: str | None = None,
) -> dict[str, Any] | None:
    """Return the latest causal context row without future interpolation."""
    decision_time_ms = int(decision_time_ms)
    validate_canonical_market_context_rows(context_rows, require_dataset_id=True)
    if dataset_id is not None and (
        not isinstance(dataset_id, str) or not dataset_id.strip()
    ):
        raise RuntimeError("Explicit market-context dataset_id must be non-empty")
    eligible: list[tuple[int, Mapping[str, Any]]] = []
    available_dataset_ids = {
        row["datasetId"] for row in context_rows
    }
    if dataset_id is None and len(available_dataset_ids) > 1:
        raise RuntimeError(
            "Mixed datasetId market-context pool requires explicit dataset_id"
        )
    for row in context_rows:
        row_dataset_id = row["datasetId"]
        if dataset_id is not None and row_dataset_id != dataset_id:
            continue
        source_time = row["analysisTimeMs"]
        if source_time <= decision_time_ms:
            eligible.append((source_time, row))
    if not eligible:
        return None
    source_time, source = max(eligible, key=lambda item: item[0])
    result = copy.deepcopy(dict(source))
    result["marketContextSourceAnalysisTimeMs"] = source_time
    result["marketContextAgeMinutes"] = (decision_time_ms - source_time) / 60_000.0
    return result


class BinanceReader:
    def __init__(self, timeout: float = 20.0, retries: int = 4):
        self.timeout = timeout
        self.retries = retries
        self._local = threading.local()
        self._observability_lock = threading.Lock()
        self._market_context_request_count = 0
        self._cache_hit_count = 0
        self._cache_miss_count = 0
        self._request_breakdown = {
            "futuresKline": 0, "openInterest": 0, "spotKline": 0,
            "exchangeInfo": 0, "other": 0,
        }
        self._cache_breakdown = {}

    def _request_family(self, path: str, base_url: str) -> str:
        if path.endswith("/exchangeInfo"):
            return "exchangeInfo"
        if path == "/futures/data/openInterestHist":
            return "openInterest"
        if path == "/fapi/v1/klines":
            return "futuresKline"
        if path == "/api/v3/klines" or base_url == SPOT_BASE_URL:
            return "spotKline"
        return "other"

    def _record_request(self, path: str, base_url: str) -> None:
        family = self._request_family(path, base_url)
        with self._observability_lock:
            self._market_context_request_count += 1
            self._request_breakdown[family] = self._request_breakdown.get(family, 0) + 1

    def record_cache_lookup(self, kind: str, *, hit: bool) -> None:
        with self._observability_lock:
            if hit:
                self._cache_hit_count += 1
            else:
                self._cache_miss_count += 1
            bucket = self._cache_breakdown.setdefault(str(kind), {"hit": 0, "miss": 0})
            bucket["hit" if hit else "miss"] += 1

    def observability_snapshot(self) -> dict[str, Any]:
        with self._observability_lock:
            return {
                "marketContextRequestCount": self._market_context_request_count,
                "cacheHitCount": self._cache_hit_count,
                "cacheMissCount": self._cache_miss_count,
                "requestBreakdown": copy.deepcopy(self._request_breakdown),
                "cacheBreakdown": copy.deepcopy(self._cache_breakdown),
            }

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = "ParmTrade-market-breadth/1.0"
            self._local.session = session
        return session

    def get(
        self, path: str, params: dict[str, Any] | None = None, *,
        base_url: str = FUTURES_BASE_URL,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                self._record_request(path, base_url)
                response = self._session().get(
                    base_url + path, params=params or {}, timeout=self.timeout
                )
                if response.status_code in {418, 429} or response.status_code >= 500:
                    raise RuntimeError(
                        f"Binance HTTP {response.status_code}: {response.text[:200]}"
                    )
                response.raise_for_status()
                return response.json()
            except (requests.RequestException, RuntimeError, ValueError) as error:
                last_error = error
                if attempt + 1 < self.retries:
                    time.sleep(min(8.0, 0.5 * (2**attempt)))
        raise RuntimeError(str(last_error) if last_error else "Binance request failed")


def load_run_bounds(run_dir: Path) -> tuple[int, int, int]:
    metadata = json.loads((run_dir / "run_metadata.json").read_text(encoding="utf-8"))
    start = int(datetime.fromisoformat(metadata["effectiveFromUtc"]).timestamp() * 1000)
    end = int(datetime.fromisoformat(metadata["effectiveToUtc"]).timestamp() * 1000)
    step = int(metadata["stepMinutes"]) * 60_000
    if step != FIFTEEN_MINUTES_MS:
        raise ValueError("Bu analiz yalnızca 15m backtest noktalarını destekliyor.")
    return start, end, step


def load_baseline_candidates(
    run_dir: Path, lifecycle_path: Path | None = None,
) -> list[dict[str, Any]]:
    path = lifecycle_path or (
        run_dir / "candidate_variants" / "PRICE_1H_MIN_1_5" / "lifecycle_history.json"
    )
    payload_store = _run_payload_store(run_dir)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload_store is not None:
        payload_store.validate_references(payload)
    records = []
    for signal in payload.get("signals", []):
        if payload_store is not None and is_normalized_lifecycle_record(signal):
            validate_normalized_lifecycle_record(
                signal, payload_store=payload_store, resolve_core=False
            )
            snapshot = copy.deepcopy(signal[INITIAL_SNAPSHOT_OVERLAY_FIELD])
        else:
            snapshot = signal.get("initialSnapshot") or {}
        if (
            payload_store is not None
            and not is_normalized_lifecycle_record(signal)
        ):
            snapshot = payload_store.hydrate_copy(snapshot)
        excursion = (signal.get("excursions") or {}).get("4h") or {}
        mfe = _finite(excursion.get("mfePct")) if excursion.get("status") == "EVALUATED" else None
        record = {
            "variantLifecycleId": signal.get("signalId"),
            "symbol": signal.get("symbol"),
            "signalTimeMs": int(signal["signalTimeMs"]),
            "signalTimeUtc": signal.get("signalTimeUtc") or _iso_ms(int(signal["signalTimeMs"])),
            "candidatePriceChange1hPct": _finite(snapshot.get("priceChange1hPct")),
            "candidateRvol15m": _finite(snapshot.get("relativeVolume15m")),
            "candidateOiChange1hPct": _finite(snapshot.get("openInterestChange1hPct")),
            "candidateNormalizedMove1h": _finite(snapshot.get("normalizedMove1h")),
            "signalPrice": _finite(signal.get("signalPrice")),
            "atr14_1h": _finite(snapshot.get("atr14_1h")),
            _FRESH_RECOVERY_CANDLES_KEY: list(
                snapshot.get("breakoutObservationWindow") or []
            ),
            "mfe4hPct": mfe,
            "mfe1Hit": None if mfe is None else mfe >= 1.0,
        }
        record.update(momentum_features_from_observation_window(
            snapshot.get("breakoutObservationWindow") or [], int(signal["signalTimeMs"])
        ))
        # Preserve the existing shadow/eligibility sidecars on the same research
        # row. Fresh SR never reads or mutates these production-owned contracts.
        for field in ("prod4FeatureContext", "prod4Evaluation", "longEligibility"):
            if field in snapshot:
                record[field] = snapshot.get(field)
        records.append(record)
    return records


def _run_payload_store(run_dir: Path):
    metadata_path = run_dir / "run_metadata.json"
    if not metadata_path.exists():
        return None
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    contract = metadata.get("artifactStorage") if isinstance(metadata, Mapping) else None
    if contract is None:
        return None
    validate_artifact_storage_contract(contract)
    return ResearchPayloadStore(run_dir, create=False)


def _load_storage_aware_run_json(run_dir: Path, path: Path, *, hydrate=True):
    payload = json.loads(path.read_text(encoding="utf-8"))
    store = _run_payload_store(run_dir)
    if store is None:
        return payload
    store.validate_references(payload)
    return store.hydrate_copy(payload) if hydrate else payload


def momentum_features_from_observation_window(
    observations: list[dict[str, Any]], signal_time_ms: int,
) -> dict[str, float | str | None]:
    """Derive entry-time momentum segments from the untouched snapshot candles."""
    visible = [
        row for row in observations
        if isinstance(row, dict)
        and int(row.get("closeTime", signal_time_ms)) < signal_time_ms
    ]
    required_times = [
        signal_time_ms - 1 - offset * FIFTEEN_MINUTES_MS for offset in range(4, -1, -1)
    ]
    rows_by_time: dict[int, list[dict[str, Any]]] = {}
    for row in visible:
        rows_by_time.setdefault(int(row["closeTime"]), []).append(row)
    required_rows = [
        rows_by_time.get(close_time, []) for close_time in required_times
    ]
    complete = all(
        len(rows) == 1 and _finite(rows[0].get("close")) is not None
        for rows in required_rows
    )
    closes = [
        _finite(rows[0].get("close")) for rows in required_rows
    ] if complete else []
    output: dict[str, float | str | None] = {
        "momentumDataQuality": "COMPLETE" if complete else "UNAVAILABLE"
    }
    for bars, label in ((1, "return_0_15"), (2, "return_0_30"),
                        (3, "return_0_45"), (4, "return_0_60")):
        output[label] = _change_pct(closes[-1], closes[-1 - bars]) if len(closes) > bars else None
    segments = []
    for offset in range(4):
        latest_index = -1 - offset
        prior_index = -2 - offset
        segments.append(
            _change_pct(closes[latest_index], closes[prior_index])
            if len(closes) >= offset + 2 else None
        )
    for label, value in zip(("R0_15", "R15_30", "R30_45", "R45_60"), segments):
        output[label] = value
    output["acceleration15"] = (
        segments[0] - segments[1]
        if segments[0] is not None and segments[1] is not None else None
    )
    recent30 = output["return_0_30"]
    prior30 = (
        _change_pct(closes[-3], closes[-5]) if len(closes) >= 5 else None
    )
    output["recent30Return"] = recent30
    output["prior30Return"] = prior30
    non_overlapping_30m_acceleration = (
        recent30 - prior30 if recent30 is not None and prior30 is not None else None
    )
    output["nonOverlapping30mAccelerationPctPoints"] = (
        non_overlapping_30m_acceleration
    )
    output["acceleration30"] = non_overlapping_30m_acceleration
    return output


def eligible_contracts(
    exchange_info: dict[str, Any], start_ms: int, end_ms: int
) -> dict[str, tuple[int, int | None]]:
    contracts = {}
    for item in exchange_info.get("symbols", []):
        symbol = item.get("symbol")
        onboard = int(item.get("onboardDate") or 0)
        delivery = int(item["deliveryDate"]) if item.get("deliveryDate") else None
        if (
            item.get("contractType") == "PERPETUAL"
            and item.get("quoteAsset") == "USDT"
            and item.get("marginAsset") == "USDT"
            and symbol not in EXCLUDED_SYMBOLS
            and onboard <= end_ms
            and (delivery is None or start_ms < delivery)
        ):
            contracts[symbol] = (onboard, delivery)
    return dict(sorted(contracts.items()))


def update_historical_universe_registry(
    exchange_info: dict[str, Any], existing: list[dict[str, Any]] | None = None,
    *, observed_at_ms: int | None = None,
) -> list[dict[str, Any]]:
    """Merge today's catalog without deleting contracts absent from it.

    Keeping absent/delisted records is what lets future runs construct the
    universe as-of T instead of applying today's survivorship-biased catalog.
    """
    observed_at_ms = int(observed_at_ms or time.time() * 1000)
    registry = [dict(row) for row in (existing or [])]
    by_contract = {
        (
            str(row.get("symbol") or ""), int(row.get("onboardDate") or 0),
            str(row.get("contractType") or ""),
        ): row
        for row in registry
    }
    for item in exchange_info.get("symbols", []):
        if item.get("quoteAsset") != "USDT" or item.get("marginAsset") != "USDT":
            continue
        symbol = str(item.get("symbol") or "")
        if not symbol or symbol in EXCLUDED_SYMBOLS:
            continue
        onboard = int(item.get("onboardDate") or 0)
        contract_type = str(item.get("contractType") or "")
        delivery = int(item.get("deliveryDate") or 0) or None
        identity = (symbol, onboard, contract_type)
        record = by_contract.get(identity)
        if record is None:
            record = {}
            registry.append(record)
            by_contract[identity] = record
        intervals = [dict(value) for value in record.get("statusIntervals", [])]
        current_status = item.get("status")
        if not intervals:
            intervals.append({
                "fromMs": observed_at_ms, "toMs": None, "status": current_status,
                "source": "EXCHANGE_INFO_OBSERVATION",
            })
        elif intervals[-1].get("status") != current_status:
            intervals[-1]["toMs"] = observed_at_ms
            intervals.append({
                "fromMs": observed_at_ms, "toMs": None, "status": current_status,
                "source": "EXCHANGE_INFO_OBSERVATION",
            })
        record.update({
            "symbol": symbol,
            "onboardDate": onboard,
            "deliveryDate": delivery,
            "contractType": contract_type,
            "status": current_status,
            "statusInterval": {
                "fromMs": onboard, "toMs": delivery,
            },
            "statusIntervals": intervals,
            "lastObservedAtMs": observed_at_ms,
        })
    return sorted(
        registry,
        key=lambda row: (
            str(row.get("symbol") or ""), int(row.get("onboardDate") or 0),
            str(row.get("contractType") or ""),
        ),
    )


def contract_windows_from_registry(
    registry: list[dict[str, Any]], start_ms: int, end_ms: int,
) -> dict[str, list[tuple[int, int | None]]]:
    windows: dict[str, list[tuple[int, int | None]]] = {}
    for row in registry:
        onboard = int(row.get("onboardDate") or 0)
        delivery = int(row["deliveryDate"]) if row.get("deliveryDate") else None
        if (
            row.get("contractType") == "PERPETUAL"
            and onboard <= end_ms
            and (delivery is None or start_ms < delivery)
            and row.get("symbol") not in EXCLUDED_SYMBOLS
        ):
            windows.setdefault(str(row["symbol"]), []).append((onboard, delivery))
    return {
        symbol: sorted(values, key=lambda value: value[0])
        for symbol, values in sorted(windows.items())
    }


def _read_gzip_json(path: Path) -> Any:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def _write_gzip_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _cache_contract(
    *, kind: str, symbol: str, request_symbol: str, start_ms: int, end_ms: int,
    include_oi: bool | None = None,
) -> dict[str, Any]:
    contract = {
        "schemaVersion": CACHE_SCHEMA_VERSION,
        "kind": kind,
        "symbol": symbol,
        "requestSymbol": request_symbol,
        "requestedStartMs": int(start_ms),
        "requestedEndMs": int(end_ms),
        "warmupStartMs": int(start_ms - (VOLUME_24H_CANDLES + 5) * FIFTEEN_MINUTES_MS),
        "complete": True,
    }
    if include_oi is not None:
        contract["includeOi"] = bool(include_oi)
    return contract


def _load_compatible_cache(path: Path, expected: dict[str, Any]) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        cached = _read_gzip_json(path)
    except (OSError, EOFError, ValueError, TypeError):
        return None
    if not isinstance(cached, dict):
        return None
    metadata = cached.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if any(metadata.get(key) != value for key, value in expected.items()):
        return None
    record_key = "klines" if expected["kind"] == "futures" else "records"
    records = cached.get(record_key)
    if not isinstance(records, list):
        return None
    try:
        timestamps = [
            int(row[0])
            if expected["kind"] in {"futures", "spot"}
            else int(row["timestamp"])
            for row in records
        ]
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    if len(timestamps) != len(set(timestamps)):
        return None
    lower = int(expected["warmupStartMs"])
    upper = int(expected["requestedEndMs"])
    if any(
        timestamp < lower
        or (timestamp >= upper if expected["kind"] in {"futures", "spot"} else timestamp > upper)
        for timestamp in timestamps
    ):
        return None
    if expected.get("includeOi"):
        oi_records = cached.get("oi")
        if not isinstance(oi_records, list):
            return None
    return cached


def _deduplicate_records(records: list, timestamp) -> list:
    by_timestamp = {int(timestamp(record)): record for record in records}
    return [by_timestamp[key] for key in sorted(by_timestamp)]


def _fetch_paginated_klines(
    reader: BinanceReader, *, path: str, symbol: str, start_ms: int, end_ms: int,
    base_url: str = FUTURES_BASE_URL,
) -> list:
    records: list = []
    cursor = int(start_ms)
    last_allowed_open = int(end_ms) - 1
    while cursor <= last_allowed_open:
        page = reader.get(path, {
            "symbol": symbol, "interval": "15m", "startTime": cursor,
            "endTime": last_allowed_open, "limit": FETCH_PAGE_LIMIT,
        }, base_url=base_url)
        if not isinstance(page, list):
            raise RuntimeError("Unexpected Binance kline payload")
        if not page:
            break
        valid_page = [
            row for row in page
            if isinstance(row, list) and len(row) >= 7
            and start_ms <= int(row[0]) < end_ms
            and int(row[6]) < end_ms
        ]
        if not valid_page:
            raise RuntimeError("Binance kline pagination did not return an in-range row")
        records.extend(valid_page)
        next_cursor = max(int(row[0]) for row in valid_page) + FIFTEEN_MINUTES_MS
        if next_cursor <= cursor:
            raise RuntimeError("Binance kline pagination did not advance")
        cursor = next_cursor
    return _deduplicate_records(records, lambda row: row[0])


def _fetch_paginated_oi(
    reader: BinanceReader, *, symbol: str, start_ms: int, end_ms: int,
) -> list:
    records: list = []
    cursor = int(start_ms)
    while cursor <= end_ms:
        page = reader.get("/futures/data/openInterestHist", {
            "symbol": symbol, "period": "15m", "startTime": cursor,
            "endTime": end_ms, "limit": FETCH_PAGE_LIMIT,
        })
        if not isinstance(page, list):
            raise RuntimeError("Unexpected Binance OI payload")
        if not page:
            break
        valid_page = [
            row for row in page
            if isinstance(row, dict) and row.get("timestamp") is not None
            and start_ms <= int(row["timestamp"]) <= end_ms
        ]
        if not valid_page:
            raise RuntimeError("Binance OI pagination did not return an in-range row")
        records.extend(valid_page)
        next_cursor = max(int(row["timestamp"]) for row in valid_page) + 1
        if next_cursor <= cursor:
            raise RuntimeError("Binance OI pagination did not advance")
        cursor = next_cursor
    return _deduplicate_records(records, lambda row: row["timestamp"])


def fetch_symbol_history(
    reader: BinanceReader,
    cache_dir: Path,
    symbol: str,
    start_ms: int,
    end_ms: int, *, fetch_oi: bool = True,
) -> tuple[str, list, list, str | None]:
    cache_path = cache_dir / f"{symbol}.json.gz"
    contract = _cache_contract(
        kind="futures", symbol=symbol, request_symbol=symbol,
        start_ms=start_ms, end_ms=end_ms, include_oi=fetch_oi,
    )
    cached = _load_compatible_cache(cache_path, contract)
    if hasattr(reader, "record_cache_lookup"):
        reader.record_cache_lookup("futures", hit=cached is not None)
    if cached is not None:
        return symbol, cached.get("klines", []), cached.get("oi", []), None
    warmup_start = int(contract["warmupStartMs"])
    try:
        klines = _fetch_paginated_klines(
            reader, path="/fapi/v1/klines", symbol=symbol,
            start_ms=warmup_start, end_ms=end_ms,
        )
        oi = _fetch_paginated_oi(
            reader, symbol=symbol, start_ms=warmup_start, end_ms=end_ms,
        ) if fetch_oi else []
        _write_gzip_json(cache_path, {
            "metadata": contract, "klines": klines, "oi": oi,
        })
        return symbol, klines, oi, None
    except Exception as error:  # keep universe coverage explicit instead of aborting
        return symbol, [], [], str(error)


def fetch_aux_history(
    reader: BinanceReader, cache_dir: Path, symbol: str, start_ms: int, end_ms: int,
    *, kind: str, request_symbol: str | None = None,
) -> tuple[str, list, str | None]:
    cache_path = cache_dir / f"{symbol}.json.gz"
    api_symbol = request_symbol or symbol
    contract = _cache_contract(
        kind=kind, symbol=symbol, request_symbol=api_symbol,
        start_ms=start_ms, end_ms=end_ms,
    )
    cached = _load_compatible_cache(cache_path, contract)
    if hasattr(reader, "record_cache_lookup"):
        reader.record_cache_lookup(kind, hit=cached is not None)
    if cached is not None:
        records = cached.get("records", [])
        return (
            (symbol, records, None)
            if records else
            (symbol, [], "NO_RECORDS_IN_REQUESTED_RANGE")
        )
    warmup_start = int(contract["warmupStartMs"])
    try:
        if kind == "oi":
            records = _fetch_paginated_oi(
                reader, symbol=api_symbol, start_ms=warmup_start, end_ms=end_ms,
            )
        elif kind == "spot":
            records = _fetch_paginated_klines(
                reader, path="/api/v3/klines", symbol=api_symbol,
                start_ms=warmup_start, end_ms=end_ms, base_url=SPOT_BASE_URL,
            )
        else:
            raise ValueError(f"Unknown auxiliary history kind: {kind}")
        if not isinstance(records, list):
            raise RuntimeError("Unexpected Binance payload")
        _write_gzip_json(cache_path, {"metadata": contract, "records": records})
        return (
            (symbol, records, None)
            if records else
            (symbol, [], "NO_RECORDS_IN_REQUESTED_RANGE")
        )
    except Exception as error:
        return symbol, [], str(error)


def symbol_point_metrics(
    klines: list, oi_records: list, points: list[int]
) -> dict[int, dict[str, Any]]:
    """Build point-in-time raw/features without looking beyond ``point``.

    Binance kline index 7 is quote volume and index 10 is taker-buy quote
    volume.  Returns use closed candles only. OI changes use exact,
    non-interpolated 15m samples.
    """
    candles = [row for row in klines if isinstance(row, list) and len(row) >= 8]
    candle_by_open = {int(row[0]): row for row in candles}
    oi_by_time = {
        int(row["timestamp"]): _finite(row.get("sumOpenInterest"))
        for row in oi_records
        if isinstance(row, dict) and row.get("timestamp") is not None
    }
    result: dict[int, dict[str, Any]] = {}
    for point in points:
        expected_price_rows = [
            candle_by_open.get(point - (offset + 1) * FIFTEEN_MINUTES_MS)
            for offset in range(9)
        ]
        exact_price_window = all(
            row is not None
            and int(row[6]) == point - offset * FIFTEEN_MINUTES_MS - 1
            and _finite(row[4]) is not None
            for offset, row in enumerate(expected_price_rows[:5])
        )
        latest = expected_price_rows[0]
        latest_close = _finite(latest[4]) if latest is not None else None
        returns: dict[int, float | None] = {}
        for bars in (1, 2, 3, 4):
            earlier_row = expected_price_rows[bars]
            earlier = _finite(earlier_row[4]) if earlier_row is not None else None
            returns[bars] = _change_pct(latest_close, earlier)

        character_rows = expected_price_rows[:9]
        character_closes = [
            _finite(row[4]) if row is not None else None for row in character_rows
        ]
        character_lows = [
            _finite(row[3]) if row is not None else None for row in character_rows[:8]
        ]
        exact_character_window = all(
            row is not None
            and int(row[6]) == point - offset * FIFTEEN_MINUTES_MS - 1
            and character_closes[offset] is not None
            and character_closes[offset] > 0
            for offset, row in enumerate(character_rows)
        ) and all(low is not None and low > 0 for low in character_lows)
        max_abs_15m_move_2h = None
        recent_low = prior_low = recovery_pct = minutes_since_recent_low = None
        recent_new_low = prior_low_reclaimed = None
        if exact_character_window:
            moves = [
                abs(_change_pct(character_closes[index], character_closes[index + 1]))
                for index in range(8)
            ]
            max_abs_15m_move_2h = max(moves)
            recent_low = min(character_lows[:3])
            prior_low = min(character_lows[3:8])
            recent_new_low = recent_low < prior_low
            recovery_pct = _change_pct(latest_close, recent_low)
            latest_low_index = next(
                index for index, low in enumerate(character_lows[:3])
                if low == recent_low
            )
            minutes_since_recent_low = latest_low_index * 15
            prior_low_reclaimed = bool(recent_new_low and latest_close > prior_low)

        quote_volume = _finite(latest[7]) if latest is not None else None
        baseline_rows = [
            candle_by_open.get(point - offset * FIFTEEN_MINUTES_MS)
            for offset in range(2, RVOL_LOOKBACK + 2)
        ]
        baseline_values = [
            _finite(row[7]) if row is not None else None for row in baseline_rows
        ]
        rvol_baseline = None
        if all(value is not None for value in baseline_values):
            rvol_baseline = sum(baseline_values) / RVOL_LOOKBACK
        rvol = (
            quote_volume / rvol_baseline
            if quote_volume is not None and rvol_baseline not in (None, 0) else None
        )

        volume_24h = None
        # Match build_historical_ticker's 24 fully closed 1h candles while
        # reusing the prefetched 15m series (no extra request per scan point).
        last_closed_hour_boundary = point // (60 * 60_000) * (60 * 60_000)
        hourly_end_open = last_closed_hour_boundary - FIFTEEN_MINUTES_MS
        hourly_window = [
            candle_by_open.get(hourly_end_open - offset * FIFTEEN_MINUTES_MS)
            for offset in range(VOLUME_24H_CANDLES)
        ]
        hourly_volumes = [
            _finite(row[7]) if row is not None else None for row in hourly_window
        ]
        if all(value is not None for value in hourly_volumes):
            volume_24h = sum(hourly_volumes)

        taker_buy = (
            _finite(latest[10]) if latest is not None and len(latest) > 10 else None
        )
        taker_sell = (
            quote_volume - taker_buy
            if quote_volume is not None and taker_buy is not None else None
        )
        taker_total = (
            taker_buy + taker_sell
            if taker_buy is not None and taker_sell is not None else None
        )
        taker_share = taker_buy / taker_total * 100.0 if taker_total else None
        taker_imbalance = (
            (taker_buy - taker_sell) / taker_total if taker_total else None
        )
        taker_1h_rows = expected_price_rows[:4]
        taker_1h_quote = [
            _finite(row[7]) if row is not None else None for row in taker_1h_rows
        ]
        taker_1h_buy = [
            _finite(row[10]) if row is not None and len(row) > 10 else None
            for row in taker_1h_rows
        ]
        taker_share_1h = (
            sum(taker_1h_buy) / sum(taker_1h_quote) * 100.0
            if all(value is not None for value in taker_1h_quote + taker_1h_buy)
            and sum(taker_1h_quote) > 0 else None
        )

        oi_level = oi_by_time.get(point)
        oi_changes: dict[int, float | None] = {1: None, 2: None, 4: None}
        for bars in oi_changes:
            oi_changes[bars] = _change_pct(
                oi_level, oi_by_time.get(point - bars * FIFTEEN_MINUTES_MS)
            )
        oi_required_values = [
            oi_by_time.get(point - bars * FIFTEEN_MINUTES_MS)
            for bars in (0, 1, 2, 4)
        ]
        oi_quality = (
            "UNAVAILABLE" if not oi_by_time else
            "COMPLETE" if all(value is not None for value in oi_required_values) else
            "PARTIAL"
        )
        price_complete = (
            exact_price_window
            and all(returns[bars] is not None for bars in (1, 2, 3, 4))
            and quote_volume is not None
            and rvol is not None
            and volume_24h is not None
            and taker_buy is not None
            and taker_sell is not None
        )
        quality_reasons = []
        if not exact_price_window:
            quality_reasons.append("PRICE_WINDOW_NOT_CONTIGUOUS_AT_CUTOFF")
        if rvol is None:
            quality_reasons.append("RVOL_WINDOW_INCOMPLETE")
        if volume_24h is None:
            quality_reasons.append("LIQUIDITY_WINDOW_INCOMPLETE")
        if taker_buy is None or taker_sell is None:
            quality_reasons.append("TAKER_DATA_INCOMPLETE")
        if oi_quality == "PARTIAL":
            quality_reasons.append("OI_WINDOW_NOT_CONTIGUOUS_AT_CUTOFF")
        result[point] = {
            "close": latest_close,
            "return15mPct": returns[1],
            "return30mPct": returns[2],
            "return45mPct": returns[3],
            "return1hPct": returns[4],
            "priceChange15mPct": returns[1],
            "priceChange30mPct": returns[2],
            "priceChange45mPct": returns[3],
            "maxAbs15mMove2hPct": max_abs_15m_move_2h,
            "recentNewLow45m": recent_new_low,
            "recentLowPrice45m": recent_low,
            "priorLow75m": prior_low,
            "recoveryFromRecentLowPct": recovery_pct,
            "minutesSinceRecentLow": minutes_since_recent_low,
            "priorLowReclaimed": prior_low_reclaimed,
            "preSignalPriceCharacterQuality": (
                "COMPLETE" if exact_character_window else "UNAVAILABLE"
            ),
            "quoteVolume24h": volume_24h,
            "futuresQuoteVolume15m": quote_volume,
            "rvolBaseline": rvol_baseline,
            "rvol15m": rvol,
            "openInterest": oi_level,
            "oiChange15mPct": oi_changes[1],
            "oiChange30mPct": oi_changes[2],
            "oiChange1hPct": oi_changes[4],
            "takerBuyQuote15m": taker_buy,
            "takerSellQuote15m": taker_sell,
            "takerBuyShare15mPct": taker_share,
            "takerBuyShare1hPct": taker_share_1h,
            "takerImbalance15m": taker_imbalance,
            "priceDataQuality": "COMPLETE" if price_complete else "PARTIAL",
            "oiDataQuality": oi_quality,
            "dataQuality": "COMPLETE" if price_complete else "PARTIAL",
            "dataQualityReasons": quality_reasons,
            "latestClosed15mCloseTimeMs": int(latest[6]) if latest is not None else None,
            "openInterestTimestampMs": point if oi_level is not None else None,
            "featureCutoffTimeMs": point,
        }
    return result


def _panel_row(
    point: int, symbol: str, metric: dict[str, Any], *, active: bool, liquid: bool,
    spot_metric: dict[str, Any] | None = None,
    spot_pair_available: bool | None = None,
) -> dict[str, Any]:
    spot_metric = spot_metric or {}
    futures_rvol = metric.get("rvol15m")
    spot_rvol = spot_metric.get("rvol15m")
    price_quality = metric.get("priceDataQuality", metric.get("dataQuality"))
    oi_quality = metric.get("oiDataQuality", "UNAVAILABLE")
    overall_quality = (
        "COMPLETE"
        if price_quality == "COMPLETE" and (not liquid or oi_quality == "COMPLETE")
        else "PARTIAL"
    )
    quality_reasons = list(metric.get("dataQualityReasons") or [])
    if liquid and oi_quality != "COMPLETE" and "OI_WINDOW_NOT_CONTIGUOUS_AT_CUTOFF" not in quality_reasons:
        quality_reasons.append("OI_WINDOW_NOT_CONTIGUOUS_AT_CUTOFF")
    row = {
        "effectiveTimeMs": point,
        "effectiveTimeUtc": _iso_ms(point),
        "symbol": symbol,
        "activeUniverseEligible": active,
        "liquidUniverseEligible": liquid,
        **metric,
        "dataQuality": overall_quality,
        "dataQualityReasons": quality_reasons,
        "spotDataQuality": spot_metric.get("priceDataQuality", "UNAVAILABLE"),
        "spotDataAvailable": spot_rvol is not None,
        "spotPairAvailable": spot_pair_available,
        "spotObservationAvailable": spot_rvol is not None,
        "spotUnavailableReason": (
            None if spot_rvol is not None else
            "NO_SPOT_PAIR" if spot_pair_available is False else
            "SPOT_OBSERVATION_UNAVAILABLE"
        ),
        "spotQuoteVolume15m": spot_metric.get("futuresQuoteVolume15m"),
        "spotRvol15m": spot_rvol,
        "spotReturn15mPct": spot_metric.get("return15mPct"),
        "spotReturn30mPct": spot_metric.get("return30mPct"),
        "spotReturn1hPct": spot_metric.get("return1hPct"),
        "spotFuturesRvolSpread": (
            spot_rvol - futures_rvol
            if spot_rvol is not None and futures_rvol is not None else None
        ),
    }
    # Canonical v2 shape; flat fields above remain useful for JSONL analytics and
    # preserve compatibility with the original breadth research.
    row.update({
        "universe": {"active": active, "liquid": liquid},
        "price": {
            "close": metric.get("close"),
            "return15m": metric.get("return15mPct"),
            "return30m": metric.get("return30mPct"),
            "return45m": metric.get("return45mPct"),
            "return60m": metric.get("return1hPct"),
        },
        "volume": {
            "quoteVolume24h": metric.get("quoteVolume24h"),
            "futuresQuoteVolume15m": metric.get("futuresQuoteVolume15m"),
            "rvolBaseline": metric.get("rvolBaseline"),
            "rvol15m": futures_rvol,
        },
        "oi": {
            "level": metric.get("openInterest"),
            "change15mPct": metric.get("oiChange15mPct"),
            "change30mPct": metric.get("oiChange30mPct"),
            "change60mPct": metric.get("oiChange1hPct"),
        },
        "taker": {
            "buyQuote15m": metric.get("takerBuyQuote15m"),
            "sellQuote15m": metric.get("takerSellQuote15m"),
            "buyShare15mPct": metric.get("takerBuyShare15mPct"),
            "imbalance15m": metric.get("takerImbalance15m"),
        },
        "spot": {
            "quoteVolume15m": spot_metric.get("futuresQuoteVolume15m"),
            "rvol15m": spot_rvol,
            "return15m": spot_metric.get("return15mPct"),
        },
    })
    return row


def build_market_panel(
    histories: dict[str, tuple[list, list]], points: list[int],
    contract_windows: dict[
        str, tuple[int, int | None] | list[tuple[int, int | None]]
    ] | None = None,
    spot_histories: dict[str, list] | None = None,
    spot_pair_symbols: set[str] | None = None,
) -> list[dict[str, Any]]:
    per_symbol = {
        symbol: symbol_point_metrics(klines, oi, points)
        for symbol, (klines, oi) in histories.items()
    }
    per_spot = {
        symbol: symbol_point_metrics(klines, [], points)
        for symbol, klines in (spot_histories or {}).items()
    }
    panel = []
    for point in points:
        for symbol, metrics in per_symbol.items():
            window = contract_windows.get(symbol) if contract_windows else None
            windows = (
                window if isinstance(window, list) else [window]
            ) if window is not None else []
            active = window is None or any(
                value[0] <= point and (value[1] is None or point < value[1])
                for value in windows
            )
            if not active:
                continue
            metric = metrics[point]
            liquid = (
                metric.get("quoteVolume24h") is not None
                and metric["quoteVolume24h"] >= MIN_QUOTE_VOLUME_24H
            )
            panel.append(_panel_row(
                point, symbol, metric, active=True, liquid=liquid,
                spot_metric=per_spot.get(symbol, {}).get(point),
                spot_pair_available=(
                    None if spot_pair_symbols is None else symbol in spot_pair_symbols
                ),
            ))
    return panel


def _summary_for_universe(rows: list[dict[str, Any]], *, liquid: bool) -> dict[str, Any]:
    eligible = [row for row in rows if row["liquidUniverseEligible"]] if liquid else rows
    valid15 = [
        value for row in eligible
        if (value := _finite(row.get("return15mPct"))) is not None
    ]
    valid60 = [
        value for row in eligible
        if (value := _finite(row.get("return1hPct"))) is not None
    ]
    valid_rvol = [
        value for row in eligible
        if (value := _finite(row.get("rvol15m"))) is not None
    ]
    valid_oi = [
        value for row in eligible
        if (value := _finite(row.get("oiChange1hPct"))) is not None
    ]
    total = len(eligible)
    return {
        "symbolCount": total,
        "price15mValidN": len(valid15),
        "price1hValidN": len(valid60),
        "rvol15mValidN": len(valid_rvol),
        "oiChange1hValidN": len(valid_oi),
        "price15mCoveragePct": _pct(len(valid15), total),
        "price1hCoveragePct": _pct(len(valid60), total),
        "rvol15mCoveragePct": _pct(len(valid_rvol), total),
        "oiChange1hCoveragePct": _pct(len(valid_oi), total),
        "pctPositive15m": _pct(sum(value > 0 for value in valid15), len(valid15)),
        "pctPositive1h": _pct(sum(value > 0 for value in valid60), len(valid60)),
        "pctAbove1Pct1h": _pct(sum(value > 1 for value in valid60), len(valid60)),
        "medianReturn15m": _median(valid15),
        "medianReturn1h": _median(valid60),
        "medianRvol15m": _median(valid_rvol),
        "medianOiChange1h": _median(valid_oi),
        "return1hIQR": _iqr(valid60),
        "rvol15mIQR": _iqr(valid_rvol),
        "oiChange1hIQR": _iqr(valid_oi),
    }


def _benchmark_context(
    row: Mapping[str, Any] | None, *, benchmark_name: str,
) -> dict[str, Any]:
    source = row or {}
    values = {
        "return15m": source.get("return15mPct"),
        "return30m": source.get("return30mPct"),
        "return1h": source.get("return1hPct"),
        "return15mPct": source.get("return15mPct"),
        "return30mPct": source.get("return30mPct"),
        "return1hPct": source.get("return1hPct"),
        "rvol15m": source.get("rvol15m"),
        "latestClosed15mCloseTimeMs": source.get("latestClosed15mCloseTimeMs"),
    }
    valid = sum(
        _finite(values[field]) is not None
        for field in ("return15mPct", "return1hPct", "rvol15m")
    )
    quality = (
        "UNAVAILABLE" if not source or valid == 0
        else "COMPLETE" if valid == 3 and values["latestClosed15mCloseTimeMs"] is not None
        else "PARTIAL"
    )
    values["quality"] = quality
    values["qualityReasons"] = (
        [] if quality == "COMPLETE"
        else [f"{benchmark_name}_CONTEXT_{quality}"]
    )
    return values


def _validate_panel_causality(point: int, rows: Sequence[Mapping[str, Any]]) -> None:
    for source in rows:
        cutoff = source.get("featureCutoffTimeMs")
        if isinstance(cutoff, int) and cutoff > point:
            raise RuntimeError(
                f"Market panel future feature cutoff: {source.get('symbol')} {cutoff}>{point}"
            )
        close_time = source.get("latestClosed15mCloseTimeMs")
        if isinstance(close_time, int) and close_time >= point:
            raise RuntimeError(
                f"Market panel non-closed/future candle: {source.get('symbol')} {close_time}>={point}"
            )
        oi_time = source.get("openInterestTimestampMs")
        if isinstance(oi_time, int) and oi_time > point:
            raise RuntimeError(
                f"Market panel future OI: {source.get('symbol')} {oi_time}>{point}"
            )


def build_market_context_summary(
    panel: list[dict[str, Any]], *, dataset_id: str | None = None,
    scanner_point_summaries: Mapping[int, Mapping[str, Any]] | None = None,
    analysis_points: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    if analysis_points is not None:
        for point in analysis_points:
            if isinstance(point, bool) or not isinstance(point, int):
                raise RuntimeError("Canonical market-context analysis point must be int")
            grouped.setdefault(point, [])
    for source_row in panel:
        grouped.setdefault(int(source_row["effectiveTimeMs"]), []).append(source_row)
    summaries: list[dict[str, Any]] = []
    symbol_sets: dict[int, set[str]] = {}
    returns_by_time: dict[int, dict[str, float]] = {}
    identities: set[tuple[str | None, int]] = set()
    scanner_point_summaries = scanner_point_summaries or {}

    for point in sorted(grouped):
        rows = grouped[point]
        _validate_panel_causality(point, rows)
        by_symbol = {row["symbol"]: row for row in rows}
        if len(by_symbol) != len(rows):
            raise RuntimeError(f"Duplicate symbol in market panel at {point}")
        active = _summary_for_universe(rows, liquid=False)
        liquid = _summary_for_universe(rows, liquid=True)
        symbol_sets[point] = set(by_symbol)
        returns_by_time[point] = {
            symbol: value for symbol, source_row in by_symbol.items()
            if (value := _finite(source_row.get("return1hPct"))) is not None
        }
        btc = _benchmark_context(by_symbol.get("BTCUSDT"), benchmark_name="BTC")
        eth = _benchmark_context(by_symbol.get("ETHUSDT"), benchmark_name="ETH")
        for benchmark, name in ((btc, "BTC"), (eth, "ETH")):
            close_time = benchmark.get("latestClosed15mCloseTimeMs")
            if isinstance(close_time, int) and close_time >= point:
                raise RuntimeError(f"{name} source candle violates causal cutoff at {point}")

        counts = _scanner_counts(scanner_point_summaries.get(point))
        quality_by_family = {
            "scannerCounts": counts["quality"],
            "btc": btc["quality"],
            "eth": eth["quality"],
            "activeUniversePrice": _coverage_quality(active["price1hValidN"], active["symbolCount"]),
            "activeUniverseRvol": _coverage_quality(active["rvol15mValidN"], active["symbolCount"]),
            "activeUniverseOi": _coverage_quality(active["oiChange1hValidN"], active["symbolCount"]),
            "liquidUniversePrice": _coverage_quality(liquid["price1hValidN"], liquid["symbolCount"]),
            "liquidUniverseRvol": _coverage_quality(liquid["rvol15mValidN"], liquid["symbolCount"]),
            "liquidUniverseOi": _coverage_quality(liquid["oiChange1hValidN"], liquid["symbolCount"]),
        }
        reasons = [
            *counts["qualityReasons"],
            *btc["qualityReasons"],
            *eth["qualityReasons"],
        ]
        active_symbols = counts["activeSymbols"]
        volume_symbols = counts["volumeCandidateSymbols"]
        if active_symbols is not None and active_symbols != active["symbolCount"]:
            reasons.append("ACTIVE_UNIVERSE_COUNT_MISMATCH")
        if volume_symbols is not None and volume_symbols != liquid["symbolCount"]:
            reasons.append("LIQUID_UNIVERSE_SCANNER_VOLUME_COUNT_MISMATCH")
        identity = (dataset_id, point)
        if identity in identities:
            raise RuntimeError(
                f"Duplicate market-context identity datasetId={dataset_id!r} analysisTimeMs={point}"
            )
        identities.add(identity)
        row = {
            "schemaVersion": CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
            "engineVersion": CANONICAL_MARKET_CONTEXT_ENGINE_VERSION,
            "datasetId": dataset_id,
            "marketContextRowId": (
                market_context_row_id(dataset_id, point) if dataset_id is not None else None
            ),
            "analysisTimeMs": point,
            "featureCutoffTimeMs": point,
            "effectiveTimeMs": point,
            "effectiveTimeUtc": _iso_ms(point),
            "activeSymbols": counts["activeSymbols"],
            "volumeCandidateSymbols": counts["volumeCandidateSymbols"],
            "phase1PassedSymbols": counts["phase1PassedSymbols"],
            "candidateCrowdingRatePct": counts["candidateCrowdingRatePct"],
            "scannerSummarySourceAnalysisTimeMs": (
                point if counts["quality"] == "COMPLETE" else None
            ),
            "btc": btc,
            "eth": eth,
            "activeUniverse": active,
            "liquidUniverse": liquid,
            "qualityByFamily": quality_by_family,
            "qualityReasons": reasons,
            "missingFeatures": [],
        }
        summaries.append(row)

    by_time = {row["analysisTimeMs"]: row for row in summaries}
    for row in summaries:
        point = row["analysisTimeMs"]
        prior15 = by_time.get(point - FIFTEEN_MINUTES_MS)
        prior30 = by_time.get(point - 2 * FIFTEEN_MINUTES_MS)
        current_breadth = row["activeUniverse"]["pctPositive1h"]
        current_above = row["activeUniverse"]["pctAbove1Pct1h"]
        for minutes, prior in ((15, prior15), (30, prior30)):
            prior_breadth = prior["activeUniverse"]["pctPositive1h"] if prior else None
            prior_above = prior["activeUniverse"]["pctAbove1Pct1h"] if prior else None
            row[f"breadthPositive1hDelta{minutes}m"] = (
                current_breadth - prior_breadth
                if current_breadth is not None and prior_breadth is not None else None
            )
            row[f"breadthAbove1PctDelta{minutes}m"] = (
                current_above - prior_above
                if current_above is not None and prior_above is not None else None
            )
        current_rvol = row["liquidUniverse"]["medianRvol15m"]
        prior_rvol = prior30["liquidUniverse"]["medianRvol15m"] if prior30 else None
        row["marketMedianRvol15mDelta30m"] = (
            current_rvol - prior_rvol
            if current_rvol is not None and prior_rvol is not None else None
        )

        prior_point = point - 2 * FIFTEEN_MINUTES_MS
        common = symbol_sets.get(point, set()) & symbol_sets.get(prior_point, set())
        current_returns = returns_by_time.get(point, {})
        prior_returns = returns_by_time.get(prior_point, {})
        common = {symbol for symbol in common if symbol in current_returns and symbol in prior_returns}
        row["breadthCommonUniverseN"] = len(common)
        row["breadthPositive1hDelta30mCommonUniverse"] = (
            _pct(sum(current_returns[symbol] > 0 for symbol in common), len(common))
            - _pct(sum(prior_returns[symbol] > 0 for symbol in common), len(common))
            if common else None
        )
        breadth_values = (
            row["breadthPositive1hDelta15m"], row["breadthPositive1hDelta30m"],
            row["breadthAbove1PctDelta15m"], row["breadthAbove1PctDelta30m"],
        )
        row["qualityByFamily"]["breadthAcceleration"] = (
            "COMPLETE" if all(value is not None for value in breadth_values)
            else "UNAVAILABLE" if all(value is None for value in breadth_values)
            else "PARTIAL"
        )
        row["qualityByFamily"]["marketMedianRvolAcceleration"] = (
            "COMPLETE" if row["marketMedianRvol15mDelta30m"] is not None
            else "UNAVAILABLE"
        )
        required_scalar_fields = (
            "candidateCrowdingRatePct", "breadthPositive1hDelta15m",
            "breadthPositive1hDelta30m", "breadthAbove1PctDelta15m",
            "breadthAbove1PctDelta30m", "marketMedianRvol15mDelta30m",
        )
        row["missingFeatures"] = [
            field for field in required_scalar_fields if row.get(field) is None
        ]
        required_quality_families = (
            "scannerCounts", "btc", "eth",
            "activeUniversePrice", "activeUniverseRvol", "activeUniverseOi",
            "liquidUniversePrice", "liquidUniverseRvol", "liquidUniverseOi",
            "breadthAcceleration", "marketMedianRvolAcceleration",
        )
        row["dataQuality"] = (
            "COMPLETE"
            if all(
                row["qualityByFamily"].get(family) == "COMPLETE"
                for family in required_quality_families
            ) and not row["qualityReasons"]
            else "PARTIAL"
        )
    validate_canonical_market_context_rows(
        summaries, require_dataset_id=dataset_id is not None
    )
    return summaries


def build_market_timeline(
    histories: dict[str, tuple[list, list]], points: list[int],
    contract_windows: dict[
        str, tuple[int, int | None] | list[tuple[int, int | None]]
    ] | None = None,
) -> list[dict[str, Any]]:
    panel = build_market_panel(histories, points, contract_windows)
    summaries = build_market_context_summary(panel)
    panel_by_time: dict[int, list[dict[str, Any]]] = {}
    for item in panel:
        panel_by_time.setdefault(item["effectiveTimeMs"], []).append(item)
    rows = []
    for summary in summaries:
        active = summary["activeUniverse"]
        liquid = summary["liquidUniverse"]
        point_rows = panel_by_time[summary["effectiveTimeMs"]]
        rows.append({
            **summary,
            # v1 compatibility aliases. New consumers should use the nested contracts.
            "universeSymbolCount": active["symbolCount"],
            "priceCoverageCount": active["price1hValidN"],
            "rvolCoverageCount": sum(row.get("rvol15m") is not None for row in point_rows),
            "oiCoverageCount": sum(row.get("oiChange1hPct") is not None for row in point_rows),
            "btcReturn15mPct": summary["btc"]["return15mPct"],
            "btcReturn1hPct": summary["btc"]["return1hPct"],
            "ethReturn15mPct": summary["eth"]["return15mPct"],
            "ethReturn1hPct": summary["eth"]["return1hPct"],
            "breadthPositivePct": active["pctPositive1h"],
            "breadthAbove1Pct": active["pctAbove1Pct1h"],
            "medianPriceChange1hPct": liquid["medianReturn1h"],
            "medianRvol15m": liquid["medianRvol15m"],
            "marketRvolUniverseCount": liquid["symbolCount"],
            "marketRvolValidCount": sum(
                row.get("rvol15m") is not None
                for row in point_rows if row.get("liquidUniverseEligible")
            ),
            "medianOiChange1hPct": liquid["medianOiChange1h"],
            "breadthAcceleration30mPctPoints": summary["breadthPositive1hDelta30m"],
            "breadthAbove1Acceleration30mPctPoints": summary["breadthAbove1PctDelta30m"],
        })
    return rows


def enrich_candidates(
    candidates: list[dict[str, Any]], timeline: list[dict[str, Any]],
    panel: list[dict[str, Any]] | None = None,
    *, fresh_recovery_shadow_enabled: bool = True,
) -> list[dict[str, Any]]:
    by_time = {row["effectiveTimeMs"]: row for row in timeline}
    result = []
    market_fields = [
        "btcReturn15mPct", "btcReturn1hPct", "ethReturn15mPct", "ethReturn1hPct",
        "breadthPositivePct", "breadthAbove1Pct", "medianPriceChange1hPct",
        "medianRvol15m", "medianOiChange1hPct", "breadthAcceleration30mPctPoints",
        "breadthAbove1Acceleration30mPctPoints", "priceCoverageCount",
        "rvolCoverageCount", "oiCoverageCount", "universeSymbolCount",
        "marketRvolUniverseCount", "marketRvolValidCount",
    ]
    for candidate in candidates:
        row = dict(candidate)
        market = by_time.get(candidate["signalTimeMs"], {})
        row.update({field: market.get(field) for field in market_fields})
        row.update({
            "marketMedianRvol15m": market.get("medianRvol15m"),
            "marketUniverseCount": market.get("marketRvolUniverseCount"),
            "marketRvolValidCount": market.get("marketRvolValidCount"),
            "marketRvolCoveragePct": _pct(
                int(market.get("marketRvolValidCount") or 0),
                int(market.get("marketRvolUniverseCount") or 0),
            ),
        })
        candidate_return = row.get("candidatePriceChange1hPct")
        median_return = row.get("medianPriceChange1hPct")
        row["candidateExcessReturn1hPctPoints"] = (
            candidate_return - median_return
            if candidate_return is not None and median_return is not None else None
        )
        acceleration = row.get("breadthAcceleration30mPctPoints")
        row["breadthRegime"] = (
            "UNAVAILABLE" if acceleration is None else
            "EXPANDING" if acceleration > 0 else
            "CONTRACTING" if acceleration < 0 else "FLAT"
        )
        if panel is not None:
            row.update(candidate_cross_section_features(candidate, panel))
            row.update(candidate_panel_acceleration_features(candidate, panel))
            if row.get("candidatePriceChange1hPct") is None:
                row["candidatePriceChange1hPct"] = row.get("candidateReturn1h")
            row["candidateExcessReturn1hPctPoints"] = row.get("excessReturn1h")
        row["preEntryContext"] = build_pre_entry_context(row)
        row["featureCutoffTimeMs"] = row["preEntryContext"]["featureCutoffTimeMs"]
        row["decisionTimeMs"] = row.get("signalTimeMs")
        genesis_shadow = build_genesis_shadow(row)
        row.update({field: genesis_shadow[field] for field in GENESIS_OUTPUT_FIELDS})
        row["rolling1hMomentumDelta30mPctPoints"] = genesis_shadow[
            "rolling1hMomentumDelta30mPctPoints"
        ]
        row["nonOverlapping30mAccelerationPctPoints"] = genesis_shadow[
            "nonOverlapping30mAccelerationPctPoints"
        ]
        if fresh_recovery_shadow_enabled:
            fresh_shadow = build_fresh_recovery_shadow(row)
            row.update(fresh_shadow)
        # Raw candle history is an internal causal input, never an artifact field.
        row.pop(_FRESH_RECOVERY_CANDLES_KEY, None)
        result.append(row)
    return result


def build_genesis_shadow(row: dict[str, Any]) -> dict[str, Any]:
    """Build an additive GENESIS_V1 shadow from causal pre-entry fields only."""

    signal_time_ms = row.get("signalTimeMs")
    if isinstance(signal_time_ms, bool) or not isinstance(signal_time_ms, int):
        raise TypeError("Genesis shadow signalTimeMs must be an integer")
    feature_cutoff_time_ms = row.get("featureCutoffTimeMs", signal_time_ms)
    if (
        isinstance(feature_cutoff_time_ms, bool)
        or not isinstance(feature_cutoff_time_ms, int)
    ):
        raise TypeError("Genesis shadow featureCutoffTimeMs must be an integer")
    if feature_cutoff_time_ms > signal_time_ms:
        raise ValueError("Genesis feature cutoff cannot be after signal time")
    decision_time_ms = row.get("decisionTimeMs", signal_time_ms)
    if isinstance(decision_time_ms, bool) or not isinstance(decision_time_ms, int):
        raise TypeError("Genesis shadow decisionTimeMs must be an integer")

    # This explicit projection is the causal firewall.  Candidate rows may also
    # contain outcome/research labels, but no key outside the frozen classifier
    # input contract is passed through this boundary.
    classifier_input = {
        field: row.get(field) for field in GENESIS_REQUIRED_FEATURES
    }
    result = classify_genesis(classifier_input)
    non_overlapping_acceleration = result["acceleration30"]
    return {
        **result,
        "rolling1hMomentumDelta30mPctPoints": _finite(
            row.get("rolling1hMomentumDelta30mPctPoints")
        ),
        "nonOverlapping30mAccelerationPctPoints": (
            non_overlapping_acceleration
        ),
        "featureCutoffTimeMs": feature_cutoff_time_ms,
        "decisionTimeMs": decision_time_ms,
    }


def build_fresh_recovery_shadow(row: dict[str, Any]) -> dict[str, Any]:
    """Build an additive FRESH_SR_V1 shadow from causal pre-entry candles only."""

    signal_time_ms = row.get("signalTimeMs")
    if isinstance(signal_time_ms, bool) or not isinstance(signal_time_ms, int):
        raise TypeError("Fresh recovery shadow signalTimeMs must be an integer")
    decision_time_ms = row.get("decisionTimeMs", signal_time_ms)
    if isinstance(decision_time_ms, bool) or not isinstance(decision_time_ms, int):
        raise TypeError("Fresh recovery shadow decisionTimeMs must be an integer")
    feature_cutoff_time_ms = row.get("featureCutoffTimeMs", decision_time_ms)
    if (
        isinstance(feature_cutoff_time_ms, bool)
        or not isinstance(feature_cutoff_time_ms, int)
    ):
        raise TypeError("Fresh recovery shadow featureCutoffTimeMs must be an integer")
    if feature_cutoff_time_ms > decision_time_ms:
        raise ValueError("Fresh recovery feature cutoff cannot be after decision time")
    if decision_time_ms > signal_time_ms:
        raise ValueError("Fresh recovery decision time cannot be after signal time")

    # Explicitly project only frozen candle inputs visible before the signal.
    # Candidate rows and source candle dictionaries may contain research/outcome
    # labels; none cross this boundary. Post-entry candles are ignored.
    causal_candles: list[dict[str, Any]] = []
    source_candles = row.get(_FRESH_RECOVERY_CANDLES_KEY)
    if isinstance(source_candles, Sequence) and not isinstance(
        source_candles, (str, bytes)
    ):
        for candle in source_candles:
            if not isinstance(candle, Mapping):
                causal_candles.append({
                    "openTime": None,
                    "closeTime": None,
                    "low": None,
                    "close": None,
                })
                continue
            close_time = candle.get("closeTime")
            if (
                isinstance(close_time, bool)
                or not isinstance(close_time, (int, float))
                or not math.isfinite(float(close_time))
            ):
                causal_candles.append({
                    "openTime": candle.get("openTime"),
                    "closeTime": close_time,
                    "low": candle.get("low"),
                    "close": candle.get("close"),
                })
                continue
            if int(close_time) >= signal_time_ms:
                continue
            causal_candles.append({
                "openTime": candle.get("openTime"),
                "closeTime": int(close_time),
                "low": candle.get("low"),
                "close": candle.get("close"),
            })

    reconstructed = reconstruct_fresh_structural_recovery(
        causal_candles,
        signal_price=row.get("signalPrice"),
        atr14_1h=row.get("atr14_1h"),
        signal_time_ms=signal_time_ms,
    )
    return {
        "freshRecoveryVersion": reconstructed["freshRecoveryVersion"],
        "featureCutoffTimeMs": feature_cutoff_time_ms,
        "searchFresh_pattern": reconstructed["searchFresh_pattern"],
        "searchFresh_idx": reconstructed["searchFresh_idx"],
        "searchFresh_age": reconstructed["searchFresh_age"],
        "searchFresh_low": reconstructed["searchFresh_low"],
        "searchFresh_priorLow": reconstructed["searchFresh_priorlow"],
        "searchFresh_recoveryPct": reconstructed["searchFresh_recoveryPct"],
        "searchFresh_depthAtr": reconstructed["searchFresh_depthAtr"],
        "searchFresh_recoveryFraction": reconstructed[
            "searchFresh_recoveryFraction"
        ],
        "searchFresh_prePeak": reconstructed["searchFresh_prePeak"],
        "freshGeometry": reconstructed["freshGeometry"],
        "freshRecoveryDataQuality": reconstructed["freshRecoveryDataQuality"],
        "freshRecoveryMissingReason": reconstructed[
            "freshRecoveryMissingReason"
        ],
    }


def genesis_manifest_fields(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Return deterministic shadow-only manifest coverage counters."""

    complete_count = sum(
        row.get("genesisDataQuality") == "COMPLETE" for row in candidates
    )
    partial_count = sum(
        row.get("genesisDataQuality") == "PARTIAL" for row in candidates
    )
    unclassified_count = sum(
        row.get("genesisState") is None for row in candidates
    )
    state_counts: dict[str, int] = {}
    for row in candidates:
        state = row.get("genesisState")
        if isinstance(state, str):
            state_counts[state] = state_counts.get(state, 0) + 1
    return {
        "genesisClassifierVersion": GENESIS_CLASSIFIER_VERSION,
        "genesisCompleteCount": complete_count,
        "genesisPartialCount": partial_count,
        "genesisUnclassifiedCount": unclassified_count,
        "genesisStateCounts": dict(sorted(state_counts.items())),
    }


def fresh_recovery_manifest_fields(
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return deterministic Fresh SR coverage counters and enforce invariants."""

    complete_count = sum(
        row.get("freshRecoveryDataQuality") == "COMPLETE" for row in candidates
    )
    unavailable_count = sum(
        row.get("freshRecoveryDataQuality") == "UNAVAILABLE" for row in candidates
    )
    geometry_true_count = sum(
        row.get("freshGeometry") is True for row in candidates
    )
    geometry_false_count = sum(
        row.get("freshGeometry") is False for row in candidates
    )
    geometry_null_count = sum(
        row.get("freshGeometry") is None for row in candidates
    )
    candidate_count = len(candidates)
    if complete_count + unavailable_count != candidate_count:
        raise ValueError("Fresh recovery quality counts do not cover all candidates")
    if (
        geometry_true_count + geometry_false_count + geometry_null_count
        != candidate_count
    ):
        raise ValueError("Fresh geometry counts do not cover all candidates")
    return {
        "freshRecoveryVersion": FRESH_RECOVERY_VERSION,
        "freshRecoveryCompleteCount": complete_count,
        "freshRecoveryUnavailableCount": unavailable_count,
        "freshGeometryTrueCount": geometry_true_count,
        "freshGeometryFalseCount": geometry_false_count,
        "freshGeometryNullCount": geometry_null_count,
    }


def build_pre_entry_context(row: dict[str, Any]) -> dict[str, Any]:
    """Build the frozen signal-time H1-H3 feature contract."""
    oi_now = _finite(row.get("openInterestT"))
    oi_15m_ago = _finite(row.get("openInterestTMinus15"))
    oi_30m_ago = _finite(row.get("openInterestTMinus30"))
    oi_return_15m = _change_pct(oi_now, oi_15m_ago)
    oi_return_15m_prior = _change_pct(oi_15m_ago, oi_30m_ago)
    oi_acceleration_15 = (
        oi_return_15m - oi_return_15m_prior
        if oi_return_15m is not None and oi_return_15m_prior is not None else None
    )
    oi_direction = (
        None if oi_return_15m is None else
        "FLAT" if abs(oi_return_15m) <= OI_DIRECTION_FLAT_EPSILON_PCT else
        "EXPANSION" if oi_return_15m > 0 else "CONTRACTION"
    )
    spot_now = _finite(row.get("spotRvol15mT"))
    spot_15m_ago = _finite(row.get("spotRvol15mTMinus15"))
    futures_now = _finite(row.get("rvol15mT"))
    futures_15m_ago = _finite(row.get("rvol15mTMinus15"))
    spot_pair_available = row.get("spotPairAvailable")
    spot_observation_available = spot_now is not None
    spread = _finite(row.get("spotFuturesRvolSpread"))
    spread_delta = _finite(row.get("spotFuturesRvolSpreadDelta15"))
    context_state = (
        "SPOT_UNKNOWN"
        if not spot_observation_available or spread_delta is None else
        "SPOT_CONFIRMING" if spread_delta > 0 else "SPOT_NOT_CONFIRMING"
    )
    non_overlapping_30m_acceleration = _finite(
        row.get("nonOverlapping30mAccelerationPctPoints")
    )
    return {
        "preEntryContextVersion": "1.1",
        "featureCutoffTimeMs": row.get("signalTimeMs"),
        "oiNow": oi_now,
        "oi15mAgo": oi_15m_ago,
        "oi30mAgo": oi_30m_ago,
        "oiReturn15m": oi_return_15m,
        "absOiReturn15m": abs(oi_return_15m) if oi_return_15m is not None else None,
        "oiDirection": oi_direction,
        "oiAcceleration15": oi_acceleration_15,
        "spotRvol15mNow": spot_now,
        "spotRvol15m15mAgo": spot_15m_ago,
        "futuresRvol15mNow": futures_now,
        "futuresRvol15m15mAgo": futures_15m_ago,
        "spotFuturesRvolSpread": spread,
        "spotFuturesRvolSpreadDelta15": spread_delta,
        "spotPairAvailable": spot_pair_available,
        "spotObservationAvailable": spot_observation_available,
        "spotUnavailableReason": (
            None if spot_observation_available else
            "NO_SPOT_PAIR" if spot_pair_available is False else
            "SPOT_OBSERVATION_UNAVAILABLE"
        ),
        "spotContextState": context_state,
        "marketMedianRvol15m": _finite(row.get("marketMedianRvol15m")),
        "rvolPercentile": _finite(row.get("rvolPercentile")),
        "marketUniverseCount": row.get("marketUniverseCount"),
        "marketRvolValidCount": row.get("marketRvolValidCount"),
        "marketRvolCoveragePct": _finite(row.get("marketRvolCoveragePct")),
        "recent30Return": _finite(row.get("recent30Return")),
        "prior30Return": _finite(row.get("prior30Return")),
        "nonOverlapping30mAccelerationPctPoints": (
            non_overlapping_30m_acceleration
        ),
        "acceleration30": non_overlapping_30m_acceleration,
    }


def enrich_lifecycle_pre_entry_context(
    lifecycle_payload: dict[str, Any], candidates: list[dict[str, Any]],
    *, payload_store=None,
) -> tuple[dict[str, Any], int]:
    """Return an additive lifecycle copy with H1-H3 bound to initialSnapshot."""
    if payload_store is None:
        enriched = json.loads(json.dumps(lifecycle_payload, ensure_ascii=False))
    else:
        enriched = {
            key: copy.deepcopy(value)
            for key, value in lifecycle_payload.items() if key != "signals"
        }
        enriched["signals"] = [
            copy.deepcopy(signal)
            for signal in lifecycle_payload.get("signals", [])
        ]
    by_signal_id = {
        row.get("variantLifecycleId"): row
        for row in candidates if row.get("variantLifecycleId")
    }
    bound = 0
    for signal in enriched.get("signals", []):
        candidate = by_signal_id.get(signal.get("signalId"))
        if not isinstance(candidate, dict):
            continue
        context = candidate.get("preEntryContext")
        if not isinstance(context, dict):
            continue
        if payload_store is not None and is_normalized_lifecycle_record(signal):
            validate_normalized_lifecycle_record(
                signal, payload_store=payload_store, resolve_core=False
            )
            overlay = signal[INITIAL_SNAPSHOT_OVERLAY_FIELD]
            additions = {
                "preEntryContext": copy.deepcopy(context),
                **copy.deepcopy(context),
                "genesisShadow": {
                    field: candidate.get(field) for field in GENESIS_SHADOW_FIELDS
                },
                "freshStructuralRecoveryShadow": {
                    field: candidate.get(field)
                    for field in FRESH_RECOVERY_SHADOW_FIELDS
                },
            }
            unknown = set(additions).difference(PRE_ENTRY_OVERLAY_FIELDS)
            if unknown:
                raise ValueError(
                    "PRE_ENTRY overlay izinli olmayan alan içeriyor: "
                    + ", ".join(sorted(unknown))
                )
            refs_before = copy.deepcopy(signal["initialSnapshotPayloadRefs"])
            overlay.update(additions)
            if signal["initialSnapshotPayloadRefs"] != refs_before:
                raise RuntimeError("PRE_ENTRY enrichment payload ref değiştirdi.")
            validate_normalized_lifecycle_record(
                signal, payload_store=payload_store, resolve_core=False
            )
            bound += 1
            continue
        snapshot = signal.get("initialSnapshot") or {}
        if payload_store is not None:
            snapshot = payload_store.hydrate_copy(snapshot)
        signal["initialSnapshot"] = snapshot
        snapshot["preEntryContext"] = context
        snapshot.update(context)
        snapshot["genesisShadow"] = {
            field: candidate.get(field) for field in GENESIS_SHADOW_FIELDS
        }
        snapshot["freshStructuralRecoveryShadow"] = {
            field: candidate.get(field) for field in FRESH_RECOVERY_SHADOW_FIELDS
        }
        if payload_store is not None:
            signal["initialSnapshot"] = payload_store.compact_copy(snapshot)
        bound += 1
    return enriched, bound


def _rank_percentile(
    rows: list[dict[str, Any]], symbol: str, field: str,
) -> tuple[int | None, float | None, int, int, float | None]:
    universe_n = len(rows)
    valid = [(row["symbol"], _finite(row.get(field))) for row in rows]
    valid = [(name, value) for name, value in valid if value is not None]
    valid_n = len(valid)
    target = next((value for name, value in valid if name == symbol), None)
    coverage = _pct(valid_n, universe_n)
    if target is None:
        return None, None, universe_n, valid_n, coverage
    better = sum(value > target for _, value in valid)
    equal = sum(value == target for _, value in valid)
    rank = better + 1
    # Inclusive empirical percentile; the strongest observation is 100.
    percentile = (sum(value < target for _, value in valid) + equal) / valid_n * 100.0
    return rank, percentile, universe_n, valid_n, coverage


def candidate_cross_section_features(
    candidate: dict[str, Any], panel: list[dict[str, Any]],
) -> dict[str, Any]:
    point = int(candidate["signalTimeMs"])
    symbol = str(candidate.get("symbol") or "")
    universe = [
        row for row in panel
        if int(row["effectiveTimeMs"]) == point and row.get("liquidUniverseEligible")
    ]
    definitions = (
        ("return1hPct", "return1hRank", "priceChange1hPercentile"),
        ("rvol15m", "rvolRank", "rvolPercentile"),
        ("oiChange1hPct", "oiRank", "oiChange1hPercentile"),
    )
    output: dict[str, Any] = {"crossSectionN": len(universe)}
    for field, rank_name, percentile_name in definitions:
        rank, percentile, total, valid, coverage = _rank_percentile(universe, symbol, field)
        output[rank_name] = rank
        output[percentile_name] = percentile
        output[f"{field}CrossSectionValidN"] = valid
        output[f"{field}CrossSectionCoveragePct"] = coverage
    output["crossSectionValidN"] = sum(
        all(_finite(row.get(field)) is not None for field, _, _ in definitions)
        for row in universe
    )
    output["crossSectionCoveragePct"] = _pct(output["crossSectionValidN"], len(universe))
    market_return = _median(_finite(row.get("return1hPct")) for row in universe)
    candidate_row = next((row for row in universe if row["symbol"] == symbol), None)
    candidate_return = _finite(candidate_row.get("return1hPct")) if candidate_row else None
    output["candidateReturn1h"] = candidate_return
    output["excessReturn1h"] = (
        candidate_return - market_return
        if candidate_return is not None and market_return is not None else None
    )
    return output


def candidate_panel_acceleration_features(
    candidate: dict[str, Any], panel: list[dict[str, Any]],
) -> dict[str, Any]:
    point = int(candidate["signalTimeMs"])
    symbol = str(candidate.get("symbol") or "")
    by_time = {
        int(row["effectiveTimeMs"]): row for row in panel if row["symbol"] == symbol
    }
    current = by_time.get(point, {})
    prior15 = by_time.get(point - FIFTEEN_MINUTES_MS, {})
    prior30 = by_time.get(point - 2 * FIFTEEN_MINUTES_MS, {})
    prior45 = by_time.get(point - 3 * FIFTEEN_MINUTES_MS, {})
    prior60 = by_time.get(point - 4 * FIFTEEN_MINUTES_MS, {})

    def delta(field: str, prior: dict[str, Any]) -> float | None:
        now, before = _finite(current.get(field)), _finite(prior.get(field))
        return now - before if now is not None and before is not None else None

    output = {
        "rvolDelta15": delta("rvol15m", prior15),
        "rvolDelta30": delta("rvol15m", prior30),
        "rvolDelta15m": delta("rvol15m", prior15),
        "rvolDelta30m": delta("rvol15m", prior30),
        "oiDelta15m": delta("oiChange1hPct", prior15),
        "oiDelta30m": delta("oiChange1hPct", prior30),
        "takerBuyShareDelta15m": delta("takerBuyShare1hPct", prior15),
        "takerBuyShareDelta30m": delta("takerBuyShare1hPct", prior30),
        "takerAcceleration15": delta("takerImbalance15m", prior15),
        "spotDataAvailable": current.get("spotDataAvailable") is True,
        "spotPairAvailable": current.get("spotPairAvailable"),
        "spotObservationAvailable": current.get("spotObservationAvailable") is True,
        "spotUnavailableReason": current.get("spotUnavailableReason"),
        "spotFuturesRvolSpread": _finite(current.get("spotFuturesRvolSpread")),
        "spotFuturesRvolSpreadDelta15": delta("spotFuturesRvolSpread", prior15),
    }
    for field in (
        "priceChange15mPct", "priceChange30mPct", "priceChange45mPct",
        "maxAbs15mMove2hPct", "recentNewLow45m", "recentLowPrice45m",
        "priorLow75m", "recoveryFromRecentLowPct", "minutesSinceRecentLow",
        "priorLowReclaimed", "preSignalPriceCharacterQuality",
    ):
        output[field] = current.get(field)
    output["momentum1hNow"] = _finite(current.get("return1hPct"))
    output["momentum1h30mAgo"] = _finite(prior30.get("return1hPct"))
    output["rolling1hMomentumDelta30mPctPoints"] = (
        output["momentum1hNow"] - output["momentum1h30mAgo"]
        if output["momentum1hNow"] is not None
        and output["momentum1h30mAgo"] is not None else None
    )
    output["spotToFuturesRvolRatio"] = (
        _finite(current.get("spotRvol15m")) / _finite(current.get("rvol15m"))
        if _finite(current.get("spotRvol15m")) is not None
        and _finite(current.get("rvol15m")) not in (None, 0) else None
    )
    output["spotPriceChange15mPct"] = _finite(current.get("spotReturn15mPct"))
    output["spotPriceChange30mPct"] = _finite(current.get("spotReturn30mPct"))
    output["spotPriceChange1hPct"] = _finite(current.get("spotReturn1hPct"))
    signal_price = _finite(candidate.get("signalPrice"))
    atr14 = _finite(candidate.get("atr14_1h"))
    output["recoveryFromRecentLowAtr"] = (
        (signal_price - output["recentLowPrice45m"]) / atr14
        if signal_price is not None and output["recentLowPrice45m"] is not None
        and atr14 not in (None, 0) else None
    )
    output["stopDistancePct"] = SL3_STOP_DISTANCE_PCT
    output["stopDistanceAtr"] = (
        signal_price * SL3_STOP_DISTANCE_PCT / 100.0 / atr14
        if signal_price is not None and atr14 not in (None, 0) else None
    )
    output["stopReferenceType"] = "FIXED_SIGNAL_PRICE_PCT_SL3"
    # Derive non-overlapping OI returns only from exact panel levels.  A metric
    # row can contain a precomputed change whose source row is absent from the
    # eligible panel (for example at a contract's first eligible point); using
    # it would make oi15mAgo=null disagree with a populated oiReturn15m.
    oi_level_0 = _finite(current.get("openInterest"))
    oi_level_15 = _finite(prior15.get("openInterest"))
    oi_level_30 = _finite(prior30.get("openInterest"))
    oi_level_45 = _finite(prior45.get("openInterest"))
    oi_level_60 = _finite(prior60.get("openInterest"))
    oi0 = _change_pct(oi_level_0, oi_level_15)
    oi15_30 = _change_pct(oi_level_15, oi_level_30)
    oi30_45 = _change_pct(oi_level_30, oi_level_45)
    oi45_60 = _change_pct(oi_level_45, oi_level_60)
    output["oiReturn_0_15"] = oi0
    output["oiReturn_15_30"] = oi15_30
    output["oiReturn_30_45"] = oi30_45
    output["oiReturn_45_60"] = oi45_60
    output["oiAcceleration15"] = (
        oi0 - oi15_30 if oi0 is not None and oi15_30 is not None else None
    )
    output["absOiReturn15m"] = abs(oi0) if oi0 is not None else None
    output["oiDirection"] = (
        None if oi0 is None else
        "FLAT" if abs(oi0) <= OI_DIRECTION_FLAT_EPSILON_PCT else
        "EXPANSION" if oi0 > 0 else "CONTRACTION"
    )
    spread_delta = output["spotFuturesRvolSpreadDelta15"]
    output["spotConfirmation"] = (
        "SPOT_UNKNOWN"
        if not output["spotDataAvailable"] or spread_delta is None else
        "SPOT_CONFIRMING" if spread_delta > 0 else "SPOT_NOT_CONFIRMING"
    )
    # Preserve raw lag inputs in the candidate artifact for auditability.
    for field in (
        "futuresQuoteVolume15m", "rvolBaseline", "rvol15m", "openInterest",
        "takerBuyQuote15m", "takerSellQuote15m", "takerImbalance15m",
        "spotQuoteVolume15m", "spotRvol15m", "spotReturn15mPct",
        "spotReturn30mPct", "spotReturn1hPct", "takerBuyShare15mPct",
        "takerBuyShare1hPct",
        "spotFuturesRvolSpread",
    ):
        for suffix, source in (
            ("T", current), ("TMinus15", prior15), ("TMinus30", prior30),
            ("TMinus45", prior45), ("TMinus60", prior60),
        ):
            output[f"{field}{suffix}"] = source.get(field)
    return output


def _group_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    evaluated = [row for row in records if row.get("mfe1Hit") is not None]
    hits = sum(bool(row["mfe1Hit"]) for row in evaluated)
    mfes = [_finite(row.get("mfe4hPct")) for row in evaluated]
    return {
        "candidateCount": len(records),
        "evaluatedCount": len(evaluated),
        "mfe1HitCount": hits,
        "mfe1HitRatePct": _pct(hits, len(evaluated)),
        "medianMfe4hPct": _median(mfes),
        "medianCandidateExcessReturn1hPctPoints": _median(
            _finite(row.get("candidateExcessReturn1hPctPoints")) for row in evaluated
        ),
        "medianBreadthAcceleration30mPctPoints": _median(
            _finite(row.get("breadthAcceleration30mPctPoints")) for row in evaluated
        ),
    }


def _two_proportion_test(
    left: dict[str, Any], right: dict[str, Any]
) -> dict[str, Any]:
    left_n = int(left["evaluatedCount"])
    right_n = int(right["evaluatedCount"])
    left_hits = int(left["mfe1HitCount"])
    right_hits = int(right["mfe1HitCount"])
    if not left_n or not right_n:
        return {"status": "INSUFFICIENT_DATA"}
    left_rate = left_hits / left_n
    right_rate = right_hits / right_n
    pooled = (left_hits + right_hits) / (left_n + right_n)
    standard_error = math.sqrt(pooled * (1.0 - pooled) * (1.0 / left_n + 1.0 / right_n))
    z_score = (left_rate - right_rate) / standard_error if standard_error else None
    return {
        "status": "EVALUATED" if z_score is not None else "ZERO_VARIANCE",
        "leftGroup": "EXPANDING",
        "rightGroup": "CONTRACTING",
        "hitRateDifferencePctPoints": (left_rate - right_rate) * 100.0,
        "zScore": z_score,
        "pValueTwoSided": _normal_p_two_sided(z_score) if z_score is not None else None,
    }


def _normal_p_two_sided(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    n = len(vector)
    augmented = [matrix[i][:] + [vector[i]] for i in range(n)]
    for column in range(n):
        pivot = max(range(column, n), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            raise ValueError("Singular matrix")
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row in range(n):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [
                augmented[row][index] - factor * augmented[column][index]
                for index in range(n + 1)
            ]
    return [augmented[i][-1] for i in range(n)]


def _inverse(matrix: list[list[float]]) -> list[list[float]]:
    n = len(matrix)
    columns = []
    for index in range(n):
        target = [1.0 if row == index else 0.0 for row in range(n)]
        columns.append(_solve(matrix, target))
    return [[columns[column][row] for column in range(n)] for row in range(n)]


def logistic_regression(records: list[dict[str, Any]]) -> dict[str, Any]:
    predictors = [
        "candidatePriceChange1hPct", "candidateRvol15m", "candidateOiChange1hPct",
        "btcReturn1hPct", "ethReturn1hPct", "breadthAcceleration30mPctPoints",
    ]
    usable = [
        row for row in records
        if row.get("mfe1Hit") is not None
        and all(_finite(row.get(field)) is not None for field in predictors)
    ]
    if len(usable) < len(predictors) + 10:
        return {"status": "INSUFFICIENT_DATA", "observationCount": len(usable)}
    means = {field: statistics.mean(_finite(row[field]) for row in usable) for field in predictors}
    deviations = {
        field: statistics.pstdev(_finite(row[field]) for row in usable) for field in predictors
    }
    if any(value == 0 for value in deviations.values()):
        return {"status": "ZERO_VARIANCE", "observationCount": len(usable)}
    x = [[1.0] + [(_finite(row[field]) - means[field]) / deviations[field] for field in predictors]
         for row in usable]
    y = [1.0 if row["mfe1Hit"] else 0.0 for row in usable]
    beta = [0.0] * (len(predictors) + 1)
    hessian = None
    for _ in range(100):
        probabilities = []
        for values in x:
            linear = max(-30.0, min(30.0, sum(a * b for a, b in zip(values, beta))))
            probabilities.append(1.0 / (1.0 + math.exp(-linear)))
        size = len(beta)
        gradient = [0.0] * size
        hessian = [[0.0] * size for _ in range(size)]
        for values, target, probability in zip(x, y, probabilities):
            weight = max(probability * (1.0 - probability), 1e-8)
            for i in range(size):
                gradient[i] += values[i] * (target - probability)
                for j in range(size):
                    hessian[i][j] += values[i] * weight * values[j]
        for index in range(size):
            hessian[index][index] += 1e-8
        delta = _solve(hessian, gradient)
        beta = [value + change for value, change in zip(beta, delta)]
        if max(abs(change) for change in delta) < 1e-8:
            break
    covariance = _inverse(hessian)
    terms = {}
    names = ["intercept"] + predictors
    for index, name in enumerate(names):
        standard_error = math.sqrt(max(0.0, covariance[index][index]))
        z = beta[index] / standard_error if standard_error else None
        terms[name] = {
            "coefficientLogOddsPerSd": beta[index],
            "oddsRatioPerSd": math.exp(max(-30.0, min(30.0, beta[index]))),
            "standardError": standard_error,
            "zScore": z,
            "pValueTwoSided": _normal_p_two_sided(z) if z is not None else None,
        }
    return {
        "status": "EVALUATED",
        "observationCount": len(usable),
        "outcome": "mfe4hPct >= 1",
        "standardizedPredictors": predictors,
        "terms": terms,
        "caveat": "Exploratory ordinary-logit inference; overlapping signals are not cluster-adjusted.",
    }


def build_hypothesis_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    evaluated = [row for row in records if row.get("mfe1Hit") is not None]
    excess_cutoff = _median(_finite(row.get("candidateExcessReturn1hPctPoints")) for row in evaluated)
    regimes = {
        regime: _group_summary([row for row in evaluated if row.get("breadthRegime") == regime])
        for regime in ("EXPANDING", "CONTRACTING", "FLAT", "UNAVAILABLE")
    }
    high_momentum = [
        row for row in evaluated
        if excess_cutoff is not None
        and _finite(row.get("candidateExcessReturn1hPctPoints")) is not None
        and row["candidateExcessReturn1hPctPoints"] >= excess_cutoff
    ]
    intersections = {
        regime: _group_summary([row for row in high_momentum if row.get("breadthRegime") == regime])
        for regime in ("EXPANDING", "CONTRACTING", "FLAT")
    }
    expanding = regimes["EXPANDING"]["mfe1HitRatePct"]
    contracting = regimes["CONTRACTING"]["mfe1HitRatePct"]
    high_expanding = intersections["EXPANDING"]["mfe1HitRatePct"]
    high_contracting = intersections["CONTRACTING"]["mfe1HitRatePct"]
    return {
        "analysisVersion": ANALYSIS_VERSION,
        "primaryOutcome": "4h MFE >= 1%",
        "breadthDefinition": "Percent of price-covered USDT perpetual symbols with 1h return > 0",
        "breadthAccelerationDefinition": "current breadth minus breadth 30 minutes earlier, percentage points",
        "candidateMomentumDefinitionForIntersection": (
            "candidate 1h excess return at or above the sample median"
        ),
        "candidateMomentumMedianCutoffPctPoints": excess_cutoff,
        "overall": _group_summary(evaluated),
        "byBreadthRegime": regimes,
        "highMomentumByBreadthRegime": intersections,
        "expandingMinusContractingHitRatePctPoints": (
            expanding - contracting if expanding is not None and contracting is not None else None
        ),
        "highMomentumExpandingMinusContractingHitRatePctPoints": (
            high_expanding - high_contracting
            if high_expanding is not None and high_contracting is not None else None
        ),
        "expandingVsContractingTwoProportionTest": _two_proportion_test(
            regimes["EXPANDING"], regimes["CONTRACTING"]
        ),
        "highMomentumExpandingVsContractingTwoProportionTest": _two_proportion_test(
            intersections["EXPANDING"], intersections["CONTRACTING"]
        ),
        "independenceLogit": logistic_regression(evaluated),
    }


@contextmanager
def _atomic_text_file(path: Path, *, newline: str | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with temporary.open("w", encoding="utf-8", newline=newline) as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _write_json(path: Path, payload: Any) -> None:
    with _atomic_text_file(path) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with _atomic_text_file(path) as handle:
        for row in rows:
            handle.write(json.dumps(
                row, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ) + "\n")


def _write_market_panel_refs(path: Path, rows, payload_store) -> None:
    """Persist one compressed content-addressed panel chunk per effective time."""

    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["effectiveTimeMs"]), []).append(row)
    index_rows = []
    for effective_time_ms in sorted(grouped):
        chunk = sorted(grouped[effective_time_ms], key=lambda item: item["symbol"])
        index_rows.append({
            "marketPanelStorageSchemaVersion": "2.0",
            "effectiveTimeMs": effective_time_ms,
            "effectiveTimeUtc": chunk[0]["effectiveTimeUtc"],
            "rowCount": len(chunk),
            "marketPanelChunkRef": payload_store.put(
                "preEntryMarketPanelChunk", chunk
            ),
        })
    _write_jsonl(path, index_rows)


def iter_market_panel_rows(path: Path, payload_store):
    """Yield logical panel rows without hydrating more than one point chunk."""

    for index in (
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ):
        if index.get("marketPanelStorageSchemaVersion") != "2.0":
            raise RuntimeError("Market panel storage schema uyuşmuyor.")
        ref = index.get("marketPanelChunkRef")
        if not is_payload_ref(ref, payload_kind="preEntryMarketPanelChunk"):
            raise RuntimeError("Market panel chunk ref contract bozuk.")
        rows = payload_store.resolve(ref)
        if not isinstance(rows, list) or len(rows) != index.get("rowCount"):
            raise RuntimeError("Market panel chunk rowCount uyuşmuyor.")
        yield from rows


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        with _atomic_text_file(path):
            pass
        return
    with _atomic_text_file(path, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_momentum_only(run_dir: Path) -> dict[str, Any]:
    """Research #3 from saved snapshots; performs no API calls or backtest."""
    run_dir = run_dir.resolve()
    output_dir = run_dir / "research_market_context"
    output_dir.mkdir(parents=True, exist_ok=True)
    candidates = load_baseline_candidates(run_dir, run_dir / "lifecycle_history.json")
    _write_jsonl(output_dir / "candidate_momentum_features.jsonl", candidates)
    complete = sum(row.get("momentumDataQuality") == "COMPLETE" for row in candidates)
    result = {
        "analysisVersion": ANALYSIS_VERSION,
        "candidateCount": len(candidates),
        "completeMomentumCount": complete,
        "coveragePct": _pct(complete, len(candidates)),
        "source": "initialSnapshot.breakoutObservationWindow",
        "futureLeakagePolicy": "Only candles with closeTime < signalTimeMs are used",
    }
    _write_json(output_dir / "candidate_momentum_summary.json", result)
    return result


def build_data_quality_report(
    panel: list[dict[str, Any]], context: list[dict[str, Any]],
    candidates: list[dict[str, Any]], manifest: dict[str, Any],
) -> dict[str, Any]:
    liquid = [row for row in panel if row.get("liquidUniverseEligible")]

    def coverage(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> dict[str, Any]:
        return {
            field: {
                "validN": sum(_finite(row.get(field)) is not None for row in rows),
                "totalN": len(rows),
                "coveragePct": _pct(
                    sum(_finite(row.get(field)) is not None for row in rows), len(rows)
                ),
            }
            for field in fields
        }

    price_partial_count = sum(
        row.get("priceDataQuality") != "COMPLETE" for row in panel
    )
    liquid_partial_count = sum(
        row.get("dataQuality") != "COMPLETE" for row in liquid
    )
    auxiliary_failure_count = sum(
        len(values) for values in (manifest.get("auxiliaryFailures") or {}).values()
    )
    context_partial_count = sum(
        row.get("dataQuality") != "COMPLETE" for row in context
    )
    return {
        "analysisVersion": ANALYSIS_VERSION,
        "status": (
            "COMPLETE"
            if not manifest.get("failedSymbols")
            and not auxiliary_failure_count
            and not price_partial_count
            and not liquid_partial_count
            and not context_partial_count
            else "PARTIAL"
        ),
        "panelRowCount": len(panel),
        "contextRowCount": len(context),
        "candidateRowCount": len(candidates),
        "contextPartialRowCount": context_partial_count,
        "pricePartialRowCount": price_partial_count,
        "liquidPartialRowCount": liquid_partial_count,
        "activePanelCoverage": coverage(panel, (
            "return15mPct", "return30mPct", "return45mPct", "return1hPct",
            "maxAbs15mMove2hPct", "recentLowPrice45m", "priorLow75m",
            "recoveryFromRecentLowPct", "minutesSinceRecentLow",
            "quoteVolume24h", "futuresQuoteVolume15m", "rvol15m",
            "takerBuyQuote15m", "takerSellQuote15m", "takerBuyShare1hPct",
            "takerImbalance15m",
        )),
        "liquidPanelCoverage": coverage(liquid, (
            "return1hPct", "rvol15m", "openInterest", "oiChange15mPct",
            "oiChange30mPct", "oiChange1hPct", "spotRvol15m",
        )),
        "contextCoverage": coverage(context, (
            "candidateCrowdingRatePct",
            "breadthPositive1hDelta15m", "breadthPositive1hDelta30m",
            "breadthAbove1PctDelta15m", "breadthAbove1PctDelta30m",
            "breadthPositive1hDelta30mCommonUniverse",
            "marketMedianRvol15mDelta30m",
        )),
        "marketContextBuildObservability": {
            "marketContextRequestCount": manifest.get("marketContextRequestCount"),
            "cacheHitCount": manifest.get("cacheHitCount"),
            "cacheMissCount": manifest.get("cacheMissCount"),
            "requestBreakdown": copy.deepcopy(manifest.get("requestBreakdown") or {}),
            "cacheBreakdown": copy.deepcopy(manifest.get("cacheBreakdown") or {}),
        },
        "scannerCountsCompleteRowCount": sum(
            (row.get("qualityByFamily") or {}).get("scannerCounts") == "COMPLETE"
            for row in context
        ),
        "scannerCountsUnavailableRowCount": sum(
            (row.get("qualityByFamily") or {}).get("scannerCounts") == "UNAVAILABLE"
            for row in context
        ),
        "candidateCoverage": coverage(candidates, (
            "priceChange1hPercentile", "rvolPercentile", "oiChange1hPercentile",
            "return1hRank", "rvolRank", "oiRank", "excessReturn1h",
            "acceleration15", "acceleration30",
            "nonOverlapping30mAccelerationPctPoints",
            "rvolDelta15", "rvolDelta30",
            "momentum1h30mAgo", "rolling1hMomentumDelta30mPctPoints",
            "oiDelta15m", "oiDelta30m",
            "rvolDelta15m", "rvolDelta30m", "takerBuyShareDelta15m",
            "takerBuyShareDelta30m", "spotToFuturesRvolRatio",
            "recoveryFromRecentLowAtr", "stopDistanceAtr",
            "oiAcceleration15", "takerAcceleration15",
            "spotFuturesRvolSpreadDelta15",
        )),
        "noSpotPairSymbolCount": manifest.get("noSpotPairSymbolCount"),
        "failedPriceSymbolCount": manifest.get("failedSymbolCount"),
        "auxiliaryFailures": manifest.get("auxiliaryFailures"),
        "notes": [
            "OI is intentionally collected only for LIQUID_UNIVERSE symbols.",
            "Spot fields are null when no exact Binance spot pair exists.",
            "Feature coverage uses only values available at or before effectiveTimeMs.",
        ],
    }


def run_analysis(
    run_dir: Path, workers: int = 6, registry_path: Path | None = None,
    shared_cache_dir: Path | None = None, *,
    enable_pre_entry_binding: bool = False,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    output_dir = run_dir / "research_market_context"
    cache_dir = (
        shared_cache_dir.resolve() if shared_cache_dir is not None
        else output_dir / "cache"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_json(output_dir / "manifest.json", {
        "analysisVersion": ANALYSIS_VERSION,
        "canonicalMarketContextSchemaVersion": CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
        "canonicalMarketContextEngineVersion": CANONICAL_MARKET_CONTEXT_ENGINE_VERSION,
        "status": "RUNNING",
        "sourceRunDir": str(run_dir),
        "startedAtUtc": datetime.now(timezone.utc).isoformat(),
    })
    start_ms, end_ms, step_ms = load_run_bounds(run_dir)
    source_run_metadata = json.loads(
        (run_dir / "run_metadata.json").read_text(encoding="utf-8")
    )
    points = list(range(start_ms, end_ms + 1, step_ms))
    scanner_point_summaries, scanner_timeline_provenance = (
        load_scanner_point_summaries(run_dir)
    )
    source_point_count = _validate_canonical_source_point_coverage(
        source_run_metadata,
        points,
        scanner_point_summaries,
        scanner_timeline_provenance,
    )
    reader = BinanceReader()
    exchange_info = reader.get("/fapi/v1/exchangeInfo")
    registry_file = registry_path.resolve() if registry_path else output_dir / "historical_universe_registry.json"
    existing_registry = (
        json.loads(registry_file.read_text(encoding="utf-8"))
        if registry_file.exists() else []
    )
    registry = update_historical_universe_registry(exchange_info, existing_registry)
    contracts = contract_windows_from_registry(registry, start_ms, end_ms)
    symbols = list(contracts)
    histories: dict[str, tuple[list, list]] = {}
    failures: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="market-breadth") as executor:
        futures = {
            executor.submit(
                fetch_symbol_history, reader, cache_dir / "futures", symbol,
                start_ms, end_ms, fetch_oi=False,
            ): symbol
            for symbol in symbols
        }
        for completed, future in enumerate(as_completed(futures), 1):
            symbol, klines, oi, error = future.result()
            if klines:
                histories[symbol] = (klines, oi)
            else:
                histories[symbol] = ([], [])
                failures[symbol] = error or "NO_KLINES"
            if completed % 50 == 0 or completed == len(futures):
                print(f"Market price fetch: {completed}/{len(futures)}", flush=True)

    # Determine liquidity from the already-prefetched price panel. OI and spot are
    # fetched only for symbols that are liquid at least once in the run.
    price_panel = build_market_panel(histories, points, contracts)
    liquid_symbols = sorted({
        row["symbol"] for row in price_panel if row["liquidUniverseEligible"]
    })
    oi_histories: dict[str, list] = {}
    spot_histories: dict[str, list] = {}
    auxiliary_failures: dict[str, dict[str, str]] = {"oi": {}, "spot": {}}
    spot_exchange_info = reader.get("/api/v3/exchangeInfo", base_url=SPOT_BASE_URL)
    spot_catalog = {
        item.get("symbol") for item in spot_exchange_info.get("symbols", [])
        if item.get("status") == "TRADING"
    }
    spot_symbol_map = {
        symbol: (
            symbol if symbol in spot_catalog else
            symbol[4:] if symbol.startswith("1000") and symbol[4:] in spot_catalog else
            None
        )
        for symbol in liquid_symbols
    }
    no_spot_pair_symbols = sorted(
        symbol for symbol, spot_symbol in spot_symbol_map.items() if spot_symbol is None
    )
    for kind, destination, requested_symbols in (
        ("oi", oi_histories, {symbol: symbol for symbol in liquid_symbols}),
        ("spot", spot_histories, {
            symbol: spot_symbol for symbol, spot_symbol in spot_symbol_map.items()
            if spot_symbol is not None
        }),
    ):
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"market-{kind}") as executor:
            futures = {
                executor.submit(
                    fetch_aux_history, reader, cache_dir / kind, symbol,
                    start_ms, end_ms, kind=kind, request_symbol=api_symbol,
                ): symbol
                for symbol, api_symbol in requested_symbols.items()
            }
            for future in as_completed(futures):
                symbol, records, error = future.result()
                if records:
                    destination[symbol] = records
                elif error:
                    auxiliary_failures[kind][symbol] = error
    histories = {
        symbol: (klines, oi_histories.get(symbol, []))
        for symbol, (klines, _) in histories.items()
    }
    # Four pre-run points are retained internally so T=start candidates and the
    # first two breadth rows still have leak-free T-15/T-30/T-45/T-60 inputs.
    feature_points = list(range(start_ms - 4 * FIFTEEN_MINUTES_MS,
                                end_ms + 1, step_ms))
    feature_panel = build_market_panel(
        histories, feature_points, contracts, spot_histories,
        spot_pair_symbols={
            symbol for symbol, spot_symbol in spot_symbol_map.items()
            if spot_symbol is not None
        },
    )
    panel = [row for row in feature_panel if row["effectiveTimeMs"] >= start_ms]
    context_summary = [
        row for row in build_market_context_summary(
            feature_panel,
            dataset_id=source_run_metadata.get("datasetId"),
            scanner_point_summaries=scanner_point_summaries,
            analysis_points=feature_points,
        )
        if row["effectiveTimeMs"] >= start_ms
    ]
    validate_canonical_market_context_rows(
        context_summary, require_dataset_id=True
    )
    _validate_canonical_context_output_coverage(
        source_point_count=source_point_count,
        derived_points=points,
        scanner_point_summaries=scanner_point_summaries,
        context_rows=context_summary,
    )
    payload_store = _run_payload_store(run_dir)
    lifecycle_source = run_dir / "lifecycle_history.json"
    candidates: list[dict[str, Any]] = []
    enriched_lifecycle: dict[str, Any] | None = None
    bound_lifecycle_count = 0
    summary: dict[str, Any] = {
        "status": "NOT_APPLICABLE",
        "reason": "PRE_ENTRY_BINDING_ROLE_GATED",
    }
    if enable_pre_entry_binding:
        timeline = [
            row for row in build_market_timeline(histories, feature_points, contracts)
            if row["effectiveTimeMs"] >= start_ms
        ]
        candidates = enrich_candidates(
            load_baseline_candidates(run_dir, lifecycle_source), timeline, feature_panel
        )
        lifecycle_payload = _load_storage_aware_run_json(
            run_dir, lifecycle_source, hydrate=False
        )
        enriched_lifecycle, bound_lifecycle_count = enrich_lifecycle_pre_entry_context(
            lifecycle_payload, candidates, payload_store=payload_store
        )
        summary = build_hypothesis_summary(candidates)
    build_observability = (
        reader.observability_snapshot()
        if hasattr(reader, "observability_snapshot")
        else {
            "marketContextRequestCount": len(getattr(reader, "calls", [])),
            "cacheHitCount": 0, "cacheMissCount": 0,
            "requestBreakdown": {}, "cacheBreakdown": {},
        }
    )
    manifest = {
        "analysisVersion": ANALYSIS_VERSION,
        "canonicalMarketContextSchemaVersion": CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
        "canonicalMarketContextEngineVersion": CANONICAL_MARKET_CONTEXT_ENGINE_VERSION,
        "status": "RUNNING",
        "sourceRunDir": str(run_dir),
        "datasetId": source_run_metadata.get("datasetId"),
        "datasetRole": source_run_metadata.get("datasetRole"),
        "codeCommitSha": source_run_metadata.get("codeCommitSha"),
        "workingTreeDirty": source_run_metadata.get("workingTreeDirty"),
        "codeSourceHash": source_run_metadata.get("codeSourceHash"),
        "configHash": source_run_metadata.get("configHash"),
        "featureContractVersion": source_run_metadata.get("featureContractVersion"),
        "preEntryContextVersion": "1.1" if enable_pre_entry_binding else None,
        "fromUtc": _iso_ms(start_ms),
        "toUtc": _iso_ms(end_ms),
        "stepMinutes": 15,
        "pointCount": source_point_count,
        "sourceRunPointCount": source_point_count,
        "derivedAnalysisPointCount": len(points),
        "contextRowCount": len(context_summary),
        **scanner_timeline_provenance,
        **build_observability,
        "preEntryBindingEnabled": bool(enable_pre_entry_binding),
        "candidateSource": str(lifecycle_source) if enable_pre_entry_binding else None,
        "candidateCount": len(candidates) if enable_pre_entry_binding else None,
        "baselineMomentumEventCount": len(candidates) if enable_pre_entry_binding else None,
        "preEntryContextBoundLifecycleCount": bound_lifecycle_count,
        **(
            {
                **genesis_manifest_fields(candidates),
                **fresh_recovery_manifest_fields(candidates),
            }
            if enable_pre_entry_binding else {}
        ),
        "cacheSchemaVersion": CACHE_SCHEMA_VERSION,
        "cacheRoot": str(cache_dir),
        "cacheSharingPolicy": (
            "EXPLICIT_SHARED_CACHE" if shared_cache_dir is not None
            else "RUN_LOCAL_RESEARCH_CACHE"
        ),
        "catalogSymbolCount": len(symbols),
        "activeUniversePolicy": "USDT-margined perpetual active as-of effectiveTimeMs",
        "liquidUniversePolicy": "ACTIVE_UNIVERSE and trailing closed-candle quoteVolume24h >= 10,000,000 USDT",
        "liquidEverSymbolCount": len(liquid_symbols),
        "fetchedSymbolCount": len(histories) - len(failures),
        "failedSymbolCount": len(failures),
        "failedSymbols": failures,
        "auxiliaryFailures": auxiliary_failures,
        "noSpotPairSymbolCount": len(no_spot_pair_symbols),
        "noSpotPairSymbols": no_spot_pair_symbols,
        "spotSymbolAliases": {
            symbol: spot_symbol for symbol, spot_symbol in spot_symbol_map.items()
            if spot_symbol is not None and spot_symbol != symbol
        },
        "universePolicy": "Historical registry filtered point-in-time by onboardDate/deliveryDate; GAIBUSDT excluded",
        "survivorshipPolicy": "Registry records absent from today's exchangeInfo are retained; completeness still depends on prior registry capture/import",
        "timePolicy": "Exact contiguous closed-candle windows ending at point-1ms and exact OI samples at point; stale values are never carried forward",
        "canonicalMarketContextArtifact": "research_market_context/market_context_summary.jsonl",
        "activeSymbolsDefinition": "authoritative scanner timeline.summary.activeSymbols at analysisTimeMs",
        "phase1PassedSymbolsDefinition": "authoritative scanner timeline.summary.phase1PassedSymbols after analyze_symbol_phase_1 status CONTINUE; unrelated to Universal5m engineering phase",
        "candidateCrowdingRateDefinition": "100 * phase1PassedSymbols / activeSymbols; null when scanner funnel counts are unavailable or activeSymbols is zero",
        "rowIdentityDefinition": "SHA256(datasetId + '|' + analysisTimeMs)",
        "sourceTimestampPolicy": "Every market-context feature source timestamp must be <= featureCutoffTimeMs; closed 15m candle closeTime must be < cutoff; nearest-future/interpolation forbidden",
        "missingnessPolicy": "Missing market context remains null with family-specific COMPLETE/PARTIAL/UNAVAILABLE quality; no zero imputation",
        "definitions": {
            "scannerFunnelInvariant": "0 <= phase1PassedSymbols <= volumeCandidateSymbols <= activeSymbols",
            "breadthAcceleration15m": "current active-universe breadth minus exact T-15m active-universe breadth",
            "breadthAcceleration30m": "current active-universe breadth minus exact T-30m active-universe breadth",
            "rvolDispersion": "inclusive IQR of valid cross-sectional rvol15m observations",
            "oiDispersion": "inclusive IQR of valid cross-sectional oiChange1hPct observations",
            "marketMedianRvol15mDelta30m": "liquidUniverse.medianRvol15m(T) - liquidUniverse.medianRvol15m(T-30m)",
            "marketContextRequestCount": "actual Binance HTTP attempts issued by the existing market-context BinanceReader, including retries; cache-served lookups issue no HTTP request",
            "cacheHitCount": "compatible existing market-context cache lookups served without refetch",
            "cacheMissCount": "missing or incompatible existing market-context cache lookups requiring source fetch",
            "return15mPct": "latest closed 15m close / prior close - 1",
            "return30mPct": "latest closed 15m close / close two candles earlier - 1",
            "return45mPct": "latest closed 15m close / close three candles earlier - 1",
            "return1hPct": "latest closed 15m close / close four 15m candles earlier - 1",
            "maxAbs15mMove2hPct": (
                "maximum absolute close-to-close return across the latest eight "
                "fully closed 15m candles"
            ),
            "recentLowPrice45m": "minimum low of the latest three fully closed 15m candles",
            "priorLow75m": "minimum low of the preceding five fully closed 15m candles",
            "minutesSinceRecentLow": (
                "15m slot distance from candidate time; latest closed candle is zero"
            ),
            "rolling1hMomentumDelta30mPctPoints": (
                "momentum1hNow - momentum1h30mAgo"
            ),
            "nonOverlapping30mAccelerationPctPoints": (
                "recent30Return - prior30Return"
            ),
            "acceleration30": (
                "alias of nonOverlapping30mAccelerationPctPoints"
            ),
            "freshGeometry": (
                "searchFresh_pattern is true and searchFresh_age <= 120 and "
                "searchFresh_recoveryPct <= 6.0"
            ),
            "oiDelta30m": "oiChange1hPct(T) - oiChange1hPct(T-30m)",
            "rvolDelta30m": "rvol15m(T) - rvol15m(T-30m)",
            "takerBuyShareDelta30m": (
                "takerBuyShare1hPct(T) - takerBuyShare1hPct(T-30m)"
            ),
            "spotToFuturesRvolRatio": "spotRvol15m / rvol15m when denominator is positive",
            "recoveryFromRecentLowAtr": (
                "(signalPrice - recentLowPrice45m) / initialSnapshot.atr14_1h"
            ),
            "stopDistanceAtr": (
                "SL3 signal-close stop distance / initialSnapshot.atr14_1h"
            ),
            "stopReferenceType": "FIXED_SIGNAL_PRICE_PCT_SL3",
            "rvol15m": "latest closed 15m quote volume / prior 20 closed candles mean",
            "oiChange1hPct": "latest / exact sample 60m earlier - 1",
            "absOiReturn15m": "absolute value of oiReturn_0_15, in percentage points",
            "oiDirection": (
                "EXPANSION above +1e-9 pct points, CONTRACTION below -1e-9 pct "
                "points, otherwise FLAT"
            ),
            "spotDataAvailable": "true when spotRvol15m is calculable at candidate time",
            "spotFuturesRvolSpread": "spotRvol15mT - rvol15mT",
            "spotConfirmation": (
                "SPOT_UNKNOWN when spot data or T-15 spread is unavailable; otherwise "
                "SPOT_CONFIRMING when spread delta is positive, SPOT_NOT_CONFIRMING otherwise"
            ),
            "percentileUniverse": "LIQUID_UNIVERSE before price/RVOL/OI candidate thresholds",
        },
    }
    panel_path = output_dir / "market_panel.jsonl"
    context_path = output_dir / "market_context_summary.jsonl"
    candidate_jsonl_path = output_dir / "candidate_context_features.jsonl"
    candidate_csv_path = output_dir / "candidate_context_features.csv"
    summary_path = output_dir / "hypothesis_summary.json"
    quality_path = output_dir / "data_quality_report.json"
    enriched_lifecycle_path = output_dir / "lifecycle_history_pre_entry_context.json"
    if not enable_pre_entry_binding:
        for stale_binding_artifact in (
            candidate_jsonl_path,
            candidate_csv_path,
            summary_path,
            enriched_lifecycle_path,
        ):
            stale_binding_artifact.unlink(missing_ok=True)
    if payload_store is not None:
        _write_market_panel_refs(panel_path, panel, payload_store)
    else:
        _write_jsonl(panel_path, panel)
    _write_jsonl(context_path, context_summary)
    if enable_pre_entry_binding:
        _write_jsonl(candidate_jsonl_path, candidates)
        _write_csv(candidate_csv_path, candidates)
        _write_json(summary_path, summary)
    registry_file.parent.mkdir(parents=True, exist_ok=True)
    _write_json(registry_file, registry)
    quality = build_data_quality_report(panel, context_summary, candidates, manifest)
    manifest["status"] = quality["status"]
    _write_json(quality_path, quality)
    if enable_pre_entry_binding:
        _write_json(
            enriched_lifecycle_path,
            payload_store.compact_copy(enriched_lifecycle)
            if payload_store is not None else enriched_lifecycle,
        )
    if payload_store is not None:
        payload_store.checkpoint_manifest()
    artifact_rows = [
        (panel_path, len(panel)),
        (context_path, len(context_summary)),
        (quality_path, None),
    ]
    if enable_pre_entry_binding:
        artifact_rows.extend((
            (candidate_jsonl_path, len(candidates)),
            (candidate_csv_path, len(candidates)),
            (summary_path, None),
            (enriched_lifecycle_path, bound_lifecycle_count),
        ))
    manifest["artifacts"] = {
        path.name: {
            "sha256": _sha256_file(path),
            **({"rowCount": row_count} if row_count is not None else {}),
        }
        for path, row_count in artifact_rows
    }
    if payload_store is not None:
        manifest["artifacts"][panel_path.name].update({
            "physicalFormat": "EFFECTIVE_TIME_CHUNK_REFS_JSONL",
            "chunkCount": len({row["effectiveTimeMs"] for row in panel}),
            "payloadKind": "preEntryMarketPanelChunk",
        })
    manifest["marketPanelSha256"] = manifest["artifacts"][panel_path.name]["sha256"]
    manifest["marketContextSummarySha256"] = manifest["artifacts"][context_path.name]["sha256"]
    manifest["universeRegistry"] = {
        "path": str(registry_file),
        "sha256": _sha256_file(registry_file),
        "recordCount": len(registry),
    }
    # The manifest is the commit marker and is intentionally replaced last.
    _write_json(output_dir / "manifest.json", manifest)
    return {"manifest": manifest, "summary": summary}


def main() -> None:
    parser = argparse.ArgumentParser(description="Point-in-time Binance Futures market breadth analysis")
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--universe-registry", type=Path)
    parser.add_argument(
        "--shared-cache-dir", type=Path,
        help="Scanner/research süreçlerinin ortak kullandığı attested series cache kökü.",
    )
    parser.add_argument(
        "--momentum-only", action="store_true",
        help="Saved breakoutObservationWindow verisinden API/backtest olmadan momentum üretir.",
    )
    args = parser.parse_args()
    if args.momentum_only:
        print(json.dumps(run_momentum_only(args.run_dir), ensure_ascii=False, indent=2))
        return
    result = run_analysis(
        args.run_dir, workers=max(1, min(args.workers, 12)),
        registry_path=args.universe_registry,
        shared_cache_dir=args.shared_cache_dir,
    )
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
