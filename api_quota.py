"""Binance quota telemetry and quota-aware request admission for ParmTrade.

The module intentionally does not contain scanner rules.  It observes HTTP usage,
discovers exchange limits, maintains local special-quota rolling windows and can
pause submissions at configured safety ceilings.
"""
from __future__ import annotations

import json
import pickle
import math
import queue
import statistics
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from contextlib import contextmanager

API_QUOTA_TELEMETRY_VERSION = "1.1"

# Every field read by historical aggregates, grouping and window assignment.
_STAT_FIELDS = (
    "latencyMs", "queueWaitMs", "quotaScope", "weightUtilizationPct",
    "usedWeight1m", "fundingRequestsLast5m", "oiRequestsLast5m",
    "estimatedWeight", "httpStatus", "concurrencyAtRequest", "errorType",
    "httpAttempt", "responseBytes", "stage", "endpointFamily", "completedAtUtc",
)
_STAT_SCALAR_TYPES = frozenset((str, int, float, bool, type(None)))


def _stat_projection(events):
    rows = tuple(tuple(map(event.get, _STAT_FIELDS)) for event in events)
    if any(
        type(value) not in _STAT_SCALAR_TYPES
        or (type(value) is float and not math.isfinite(value))
        for row in rows for value in row
    ):
        return None
    return rows


def _stat_signature(rows):
    # Serialization only, never unpickled or persisted. Preserve scalar types
    # and IEEE signed zero; list length or object identity cannot detect edits.
    return pickle.dumps(rows, protocol=5)

TELEMETRY_OFF = "OFF"
TELEMETRY_SUMMARY = "SUMMARY"
TELEMETRY_FULL_TRACE = "FULL_TRACE"
TELEMETRY_MODES = frozenset({TELEMETRY_OFF, TELEMETRY_SUMMARY, TELEMETRY_FULL_TRACE})

QUOTA_OBSERVE_ONLY = "OBSERVE_ONLY"
QUOTA_FIXED_PROFILE = "FIXED_PROFILE"
QUOTA_ADAPTIVE_PROBE = "ADAPTIVE_PROBE"
QUOTA_MODES = frozenset({QUOTA_OBSERVE_ONLY, QUOTA_FIXED_PROFILE, QUOTA_ADAPTIVE_PROBE})

TARGET_UTILIZATION_MIN_PCT = 80.0
TARGET_UTILIZATION_MAX_PCT = 85.0
CONTROLLED_TEST_MAX_PCT = 90.0
HARD_CEILING_PCT = 90.0
EMERGENCY_CEILING_PCT = 92.0

SAFE_PARAM_KEYS = ("symbol", "interval", "limit", "startTime", "endTime")

ENDPOINT_QUOTA_REGISTRY: dict[str, dict[str, Any]] = {
    "FUTURES_REQUEST_WEIGHT": {
        "source": "EXCHANGE_INFO",
        "scope": "IP",
    },
    "FUNDING_HISTORY_5M": {
        "paths": ("/fapi/v1/fundingRate", "/fapi/v1/fundingInfo"),
        "limit": 500,
        "windowSeconds": 300,
        "scope": "IP",
    },
    "OPEN_INTEREST_HISTORY_5M": {
        "paths": ("/futures/data/openInterestHist",),
        "limit": 1000,
        "windowSeconds": 300,
        "scope": "IP",
    },
}


class QuotaProbeStopped(RuntimeError):
    """Raised when Binance bans/throttles the IP or the emergency ceiling is hit."""


# Compatibility alias used by some integration code.
QuotaEmergencyError = QuotaProbeStopped


_REQUEST_STAGE_LOCAL = threading.local()
_RUNTIME_CONTEXT_UNSET = object()


@contextmanager
def request_stage(stage: str):
    """Thread-local logical-stage context used by main.py worker wrappers."""
    previous = getattr(_REQUEST_STAGE_LOCAL, "stage", None)
    _REQUEST_STAGE_LOCAL.stage = str(stage)
    try:
        yield
    finally:
        if previous is None:
            try:
                delattr(_REQUEST_STAGE_LOCAL, "stage")
            except AttributeError:
                pass
        else:
            _REQUEST_STAGE_LOCAL.stage = previous


def normalize_telemetry_mode(value: str | None) -> str:
    value = (value or TELEMETRY_SUMMARY).strip().upper().replace("-", "_")
    aliases = {"FULL": TELEMETRY_FULL_TRACE, "TRACE": TELEMETRY_FULL_TRACE}
    value = aliases.get(value, value)
    if value not in TELEMETRY_MODES:
        raise ValueError(f"Geçersiz telemetry mode: {value}")
    return value


def normalize_quota_mode(value: str | None) -> str:
    value = (value or QUOTA_OBSERVE_ONLY).strip().upper().replace("-", "_")
    aliases = {
        "OBSERVE": QUOTA_OBSERVE_ONLY,
        "FIXED": QUOTA_FIXED_PROFILE,
        "ADAPTIVE": QUOTA_ADAPTIVE_PROBE,
    }
    value = aliases.get(value, value)
    if value not in QUOTA_MODES:
        raise ValueError(f"Geçersiz quota mode: {value}")
    return value


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _header_items(headers: Mapping[str, Any] | None) -> Iterable[tuple[str, str]]:
    if not headers:
        return ()
    return ((str(key), str(value)) for key, value in headers.items())


def parse_weight_headers(headers: Mapping[str, Any] | None) -> dict[str, float]:
    """Return every X-MBX-USED-WEIGHT-* header using canonical upper-case keys."""
    result: dict[str, float] = {}
    for key, value in _header_items(headers):
        canonical = key.upper()
        if not canonical.startswith("X-MBX-USED-WEIGHT-"):
            continue
        try:
            result[canonical] = float(value)
        except (TypeError, ValueError):
            continue
    return result


def parse_retry_after(headers: Mapping[str, Any] | None) -> float | None:
    for key, value in _header_items(headers):
        if key.lower() != "retry-after":
            continue
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return None
    return None


def discover_futures_weight_limit(exchange_info: Mapping[str, Any]) -> int:
    """Discover the one-minute REQUEST_WEIGHT limit from exchangeInfo."""
    candidates: list[tuple[int, int]] = []
    for item in exchange_info.get("rateLimits", []) if isinstance(exchange_info, Mapping) else []:
        if not isinstance(item, Mapping) or item.get("rateLimitType") != "REQUEST_WEIGHT":
            continue
        interval = str(item.get("interval", "")).upper()
        try:
            interval_num = int(item.get("intervalNum", 1))
            limit = int(item["limit"])
        except (KeyError, TypeError, ValueError):
            continue
        if interval == "MINUTE":
            candidates.append((interval_num, limit))
    exact = [limit for interval_num, limit in candidates if interval_num == 1]
    if exact:
        return exact[0]
    if candidates:
        interval_num, limit = min(candidates)
        return max(1, int(limit / interval_num))
    raise ValueError("exchangeInfo içinde REQUEST_WEIGHT dakika limiti bulunamadı.")


def _kline_weight(limit: int) -> int:
    if limit < 1:
        return 1
    if limit < 100:
        return 1
    if limit < 500:
        return 2
    if limit <= 1000:
        return 5
    return 10


def estimate_request_weight(base_url: str, path: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Estimate request weight and endpoint family without silently using zero."""
    params = params or {}
    is_futures = "fapi.binance.com" in str(base_url)
    is_spot = "api.binance.com" in str(base_url) and not is_futures
    family = "UNKNOWN"
    weight: int | None = None
    quality = "UNKNOWN"
    special_quota = None

    if is_futures and path == "/fapi/v1/klines":
        family = "FUTURES_KLINE"
        try:
            weight = _kline_weight(int(params.get("limit", 500)))
        except (TypeError, ValueError):
            weight = None
        quality = "REGISTRY" if weight is not None else "UNKNOWN"
    elif is_futures and path in {"/fapi/v1/time", "/fapi/v1/exchangeInfo"}:
        family = "FUTURES_METADATA"
        weight, quality = 1, "REGISTRY"
    elif is_futures and path == "/fapi/v1/ticker/24hr":
        family = "FUTURES_TICKER"
        weight, quality = (1 if params.get("symbol") else 40), "REGISTRY"
    elif is_futures and path == "/fapi/v1/premiumIndex":
        family = "FUTURES_PREMIUM_INDEX"
        weight, quality = (1 if params.get("symbol") else 10), "REGISTRY"
    elif is_futures and path in ENDPOINT_QUOTA_REGISTRY["FUNDING_HISTORY_5M"]["paths"]:
        family = "FUNDING_HISTORY"
        weight, quality = 1, "REGISTRY"
        special_quota = "FUNDING_HISTORY_5M"
    elif is_futures and path in ENDPOINT_QUOTA_REGISTRY["OPEN_INTEREST_HISTORY_5M"]["paths"]:
        family = "OPEN_INTEREST_HISTORY"
        # Binance's data endpoint has a special IP quota.  Keep a conservative
        # non-zero general-weight estimate instead of pretending it is free.
        weight, quality = 1, "CONSERVATIVE_ESTIMATE"
        special_quota = "OPEN_INTEREST_HISTORY_5M"
    elif is_spot and path == "/api/v3/klines":
        family = "SPOT_KLINE"
        weight, quality = 2, "REGISTRY"
    elif is_spot and path == "/api/v3/exchangeInfo":
        family = "SPOT_METADATA"
        weight, quality = 20, "REGISTRY"

    return {
        "estimatedWeight": weight,
        "weightEstimationQuality": quality,
        "endpointFamily": family,
        "specialQuota": special_quota,
    }


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    return _percentile_ordered(sorted(values), percentile)


def _percentile_ordered(ordered: list[float], percentile: float) -> float | None:
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _median_ordered(ordered: list[float]) -> float | None:
    if not ordered:
        return None
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


@dataclass
class LogicalRequestTrace:
    logical_request_id: str
    base_url: str
    path: str
    params: dict[str, Any]
    stage: str
    profile: str
    point_index: int | None
    estimated_weight_per_attempt: int | None
    weight_estimation_quality: str
    endpoint_family: str
    special_quota: str | None
    started_monotonic: float
    current_token: "RequestToken | None" = None
    current_reservation: "AdmissionReservation | None" = None
    attempt_sent: bool = False
    attempt_count: int = 0
    finished: bool = False


@dataclass(frozen=True)
class AdmissionReservation:
    reservation_id: str
    futures_weight: int
    special_quota: str | None
    queue_wait_ms: float
    acquired_at_epoch: float
    acquired_at_utc: str


@dataclass(frozen=True)
class RequestToken:
    request_id: str
    logical_request_id: str
    base_url: str
    path: str
    safe_params: dict[str, Any]
    stage: str
    profile: str
    point_index: int | None
    attempt: int
    endpoint_family: str
    estimated_weight: int | None
    weight_estimation_quality: str
    special_quota: str | None
    started_monotonic: float
    started_at_utc: str
    queue_wait_ms: float
    concurrency_at_request: int
    reservation_id: str | None
    reserved_futures_weight: int


class RateLimitTelemetry:
    """Thread-safe request telemetry and quota-aware request admission."""

    def __init__(
        self,
        *,
        telemetry_mode: str = TELEMETRY_SUMMARY,
        quota_mode: str = QUOTA_OBSERVE_ONLY,
        run_id: str | None = None,
        now_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        hard_ceiling_pct: float = HARD_CEILING_PCT,
        emergency_ceiling_pct: float = EMERGENCY_CEILING_PCT,
    ):
        self.telemetry_mode = normalize_telemetry_mode(telemetry_mode)
        self.quota_mode = normalize_quota_mode(quota_mode)
        self.run_id = run_id or f"quota-{uuid.uuid4().hex[:12]}"
        self._now = now_fn
        self._monotonic = monotonic_fn
        self._sleep = sleep_fn
        self.hard_ceiling_pct = float(hard_ceiling_pct)
        self.emergency_ceiling_pct = float(emergency_ceiling_pct)
        self._lock = threading.RLock()
        self._logical_sequence = 0
        self._attempt_sequence = 0
        self._reservation_sequence = 0
        self._active_requests = 0
        self._max_active_requests = 0
        self._current_profile = "P0"
        self._current_point_index: int | None = None
        self._current_stage = "UNSPECIFIED"
        self._general_limit_1m: int | None = None
        self._reported_usage: dict[str, tuple[float, float]] = {}
        self._special_windows: dict[str, deque[float]] = {
            name: deque()
            for name in ("FUNDING_HISTORY_5M", "OPEN_INTEREST_HISTORY_5M")
        }
        self._pending_special_reservations: dict[str, int] = {
            name: 0 for name in self._special_windows
        }
        self._inflight_estimated_futures_weight = 0
        self._peak_inflight_estimated_futures_weight = 0
        self._reservations: dict[str, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._stats_cache_lock = threading.RLock()
        self._historical_cache = None
        self._window_cache = OrderedDict()
        self._point_events: dict[int, list[dict[str, Any]]] = defaultdict(list)
        self._status_counts: dict[int, int] = defaultdict(int)
        self._error_type_counts: dict[str, int] = defaultdict(int)
        self._retry_count = 0
        self._rate_limit_count = 0
        self._pause_count = 0
        self._pause_seconds = 0.0
        self._trace_dropped_count = 0
        self._run_dir: Path | None = None
        self._writer_queue: queue.Queue[dict[str, Any] | None] | None = None
        self._writer_thread: threading.Thread | None = None
        self._trace_path: Path | None = None
        self._previous_windows: list[dict[str, Any]] = []
        self._restored_summary: dict[str, Any] = {}
        self._restored_special_counts: dict[str, int] = {}
        self._restored_summary_generated_at: float | None = None
        self._closed = False

    @property
    def general_weight_limit_1m(self) -> int | None:
        with self._lock:
            return self._general_limit_1m

    def set_runtime_context(
        self,
        *,
        profile_name: str | None = None,
        point_index: Any = _RUNTIME_CONTEXT_UNSET,
        stage: str | None = None,
    ) -> None:
        with self._lock:
            if profile_name is not None:
                self._current_profile = profile_name
            # Stage-only updates happen inside worker request scopes. Preserve
            # the active point unless the caller explicitly supplies
            # point_index (including None, which intentionally clears it).
            if point_index is not _RUNTIME_CONTEXT_UNSET:
                self._current_point_index = point_index
            if stage is not None:
                self._current_stage = stage

    def next_logical_request_id(self) -> str:
        with self._lock:
            self._logical_sequence += 1
            return f"{self.run_id}-L{self._logical_sequence:08d}"

    def discover_exchange_info(self, exchange_info: Mapping[str, Any]) -> int:
        limit = discover_futures_weight_limit(exchange_info)
        self.set_general_weight_limit_1m(limit)
        return limit

    def set_general_weight_limit_1m(self, limit: int | float) -> None:
        """Configure admission control from an already-discovered exchange limit."""
        if isinstance(limit, bool) or not isinstance(limit, (int, float)):
            raise TypeError("General request-weight limit must be numeric.")
        normalized = int(limit)
        if normalized <= 0:
            raise ValueError("General request-weight limit must be positive.")
        with self._lock:
            self._general_limit_1m = normalized

    def restore_safety_state(self, summary: Mapping[str, Any] | None) -> None:
        """Restore only live quota state, without importing aggregate counters."""
        if not summary:
            return
        now = self._now()
        with self._lock:
            self._restore_safety_state_locked(summary, now)

    def _restore_safety_state_locked(
        self, summary: Mapping[str, Any], now: float
    ) -> None:
        limit = (summary.get("generalWeight") or {}).get("limit")
        if isinstance(limit, (int, float)) and not isinstance(limit, bool) and int(limit) > 0:
            self._general_limit_1m = int(limit)
        resume_state = summary.get("resumeState") or {}
        for key, value in (resume_state.get("reportedUsage") or {}).items():
            if not isinstance(value, Mapping):
                continue
            used = value.get("value")
            observed_at = value.get("observedAtEpoch")
            if (
                isinstance(used, (int, float))
                and isinstance(observed_at, (int, float))
                and 0 <= now - float(observed_at) < 60
            ):
                normalized_key = str(key).upper()
                existing = self._reported_usage.get(normalized_key)
                if existing is None or float(observed_at) >= existing[1]:
                    self._reported_usage[normalized_key] = (
                        float(used), float(observed_at)
                    )
        for quota_name, timestamps in (
            resume_state.get("specialQuotaTimestamps") or {}
        ).items():
            if quota_name not in self._special_windows or not isinstance(timestamps, list):
                continue
            registry = ENDPOINT_QUOTA_REGISTRY[quota_name]
            window_seconds = float(registry["windowSeconds"])
            restored = sorted(
                float(timestamp)
                for timestamp in timestamps
                if isinstance(timestamp, (int, float))
                and 0 <= now - float(timestamp) < window_seconds
            )
            self._special_windows[quota_name].extend(restored)

    def restore_summary(self, summary: Mapping[str, Any] | None) -> None:
        if not summary:
            return
        self._invalidate_statistics_cache()
        now = self._now()
        with self._lock:
            self._restored_summary = dict(summary)
            self._restore_safety_state_locked(summary, now)
            generated_at = summary.get("generatedAtUtc")
            try:
                self._restored_summary_generated_at = datetime.fromisoformat(
                    str(generated_at)
                ).timestamp()
            except (TypeError, ValueError):
                self._restored_summary_generated_at = None
            self._restored_special_counts = {
                "FUNDING_HISTORY_5M": int(
                    (summary.get("funding5m") or {}).get("peakOwnRequests") or 0
                ),
                "OPEN_INTEREST_HISTORY_5M": int(
                    (summary.get("openInterest5m") or {}).get("peakOwnRequests") or 0
                ),
            }

    def attach_run_directory(self, run_dir: Path | str, *, resume: bool = False) -> None:
        self._invalidate_statistics_cache()
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        self._run_dir = run_dir
        self._trace_path = run_dir / "api_quota_telemetry.jsonl"
        windows_path = run_dir / "api_quota_windows.jsonl"
        if resume and windows_path.exists():
            previous: list[dict[str, Any]] = []
            for line in windows_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        previous.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            self._previous_windows = previous
        trace_exists = bool(resume and self._trace_path.exists())
        if trace_exists:
            # Keep request/logical IDs unique across interrupted + resumed sessions
            # and restore only still-live special-quota attempts. Old events are not
            # copied into _events, so global request totals remain controlled by the
            # restored summary and cannot be double-counted.
            now = self._now()
            for line in self._trace_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for field, marker, attribute in (
                    ("requestId", "-R", "_attempt_sequence"),
                    ("logicalRequestId", "-L", "_logical_sequence"),
                ):
                    value = str(event.get(field) or "")
                    if marker not in value:
                        continue
                    try:
                        sequence = int(value.rsplit(marker, 1)[1])
                    except (IndexError, ValueError):
                        continue
                    setattr(self, attribute, max(getattr(self, attribute), sequence))
                path_value = event.get("path")
                completed_at = event.get("completedAtUtc")
                try:
                    completed_ts = datetime.fromisoformat(str(completed_at)).timestamp()
                except (TypeError, ValueError):
                    continue
                for quota_name in ("FUNDING_HISTORY_5M", "OPEN_INTEREST_HISTORY_5M"):
                    registry = ENDPOINT_QUOTA_REGISTRY[quota_name]
                    if (
                        path_value in registry["paths"]
                        and 0 <= now - completed_ts < float(registry["windowSeconds"])
                    ):
                        if completed_ts not in self._special_windows[quota_name]:
                            self._special_windows[quota_name].append(completed_ts)
        if resume and not trace_exists and self._restored_special_counts:
            # SUMMARY mode has no request-level timestamps. Conservatively carry
            # the previous peak as live usage only when the summary itself is
            # still inside the five-minute window. FULL_TRACE uses exact events
            # above and therefore never applies this synthetic fallback.
            now = self._now()
            observed_at = self._restored_summary_generated_at
            if observed_at is not None and 0 <= now - observed_at < 300:
                for quota_name, count in self._restored_special_counts.items():
                    registry = ENDPOINT_QUOTA_REGISTRY[quota_name]
                    bounded = min(max(0, int(count)), int(registry["limit"]))
                    self._special_windows[quota_name].extend(
                        [float(observed_at)] * bounded
                    )

        if self.telemetry_mode != TELEMETRY_FULL_TRACE:
            return
        self._writer_queue = queue.Queue(maxsize=20_000)
        path = self._trace_path
        mode = "a" if resume and path.exists() else "w"

        def writer() -> None:
            assert self._writer_queue is not None
            with path.open(mode, encoding="utf-8", buffering=256 * 1024) as handle:
                while True:
                    item = self._writer_queue.get()
                    try:
                        if item is None:
                            return
                        handle.write(json.dumps(item, ensure_ascii=False) + "\n")
                    finally:
                        self._writer_queue.task_done()

        self._writer_thread = threading.Thread(
            target=writer, name="quota-telemetry-writer", daemon=True
        )
        self._writer_thread.start()
        # Requests made during catalog initialization are buffered in memory
        # before the run directory exists. Flush them once the writer attaches.
        with self._lock:
            buffered_events = list(self._events)
        for event in buffered_events:
            try:
                self._writer_queue.put_nowait(event)
            except queue.Full:
                with self._lock:
                    self._trace_dropped_count += 1

    def _prune_special_locked(self, quota_name: str, now: float) -> None:
        registry = ENDPOINT_QUOTA_REGISTRY[quota_name]
        cutoff = now - float(registry["windowSeconds"])
        window = self._special_windows[quota_name]
        while window and window[0] <= cutoff:
            window.popleft()

    def rolling_count(self, quota_name: str, *, now: float | None = None) -> int:
        now = self._now() if now is None else now
        with self._lock:
            self._prune_special_locked(quota_name, now)
            return len(self._special_windows[quota_name])

    def _current_reported_usage_locked(self, now: float) -> tuple[float | None, float | None]:
        # Prefer 1M.  A stale observation is ignored after its window elapsed.
        entry = self._reported_usage.get("X-MBX-USED-WEIGHT-1M")
        if entry is None:
            return None, None
        used, observed_at = entry
        if now - observed_at >= 60:
            return 0.0, 0.0 if self._general_limit_1m else None
        limit = self._general_limit_1m
        pct = used / limit * 100 if limit else None
        return used, pct

    def _reservation_projection_locked(
        self, trace: LogicalRequestTrace, now: float
    ) -> dict[str, Any]:
        is_futures = "fapi.binance.com" in str(trace.base_url)
        futures_weight = (
            int(trace.estimated_weight_per_attempt)
            if is_futures
            and isinstance(trace.estimated_weight_per_attempt, (int, float))
            else 0
        )
        used, current_pct = self._current_reported_usage_locked(now)
        limit = self._general_limit_1m
        projected_used = None
        projected_pct = current_pct
        if isinstance(used, (int, float)):
            projected_used = (
                float(used)
                + float(self._inflight_estimated_futures_weight)
                + float(futures_weight)
            )
            if isinstance(limit, (int, float)) and limit > 0:
                projected_pct = projected_used / float(limit) * 100.0

        special_quota = trace.special_quota
        special_sent = 0
        special_pending = 0
        special_projected = 0
        special_projected_pct = None
        if special_quota:
            self._prune_special_locked(special_quota, now)
            special_sent = len(self._special_windows[special_quota])
            special_pending = int(
                self._pending_special_reservations.get(special_quota, 0)
            )
            special_projected = special_sent + special_pending + 1
            special_limit = int(ENDPOINT_QUOTA_REGISTRY[special_quota]["limit"])
            special_projected_pct = special_projected / special_limit * 100.0

        pause_seconds = 0.0
        if self.quota_mode != QUOTA_OBSERVE_ONLY:
            if (
                projected_pct is not None
                and projected_pct >= self.emergency_ceiling_pct
            ):
                pause_seconds = 1.0
            elif (
                projected_pct is not None
                and projected_pct >= self.hard_ceiling_pct
            ):
                pause_seconds = 0.5
            if special_projected_pct is not None:
                if special_projected_pct >= self.emergency_ceiling_pct:
                    pause_seconds = max(pause_seconds, 1.0)
                elif special_projected_pct >= self.hard_ceiling_pct:
                    pause_seconds = max(pause_seconds, 0.5)

        return {
            "isFutures": is_futures,
            "futuresWeight": futures_weight,
            "reportedUsedWeight": used,
            "currentUtilizationPct": current_pct,
            "inflightEstimatedFuturesWeight": self._inflight_estimated_futures_weight,
            "projectedFuturesUsedWeight": projected_used,
            "projectedFuturesUtilizationPct": projected_pct,
            "specialQuota": special_quota,
            "specialSentCount": special_sent,
            "specialPendingReservations": special_pending,
            "specialProjectedCount": special_projected,
            "specialProjectedUtilizationPct": special_projected_pct,
            "pauseSeconds": pause_seconds,
        }

    def _create_reservation_locked(
        self, trace: LogicalRequestTrace, *, now: float, queue_wait_ms: float
    ) -> AdmissionReservation:
        projection = self._reservation_projection_locked(trace, now)
        self._reservation_sequence += 1
        reservation_id = f"{self.run_id}-Q{self._reservation_sequence:09d}"
        futures_weight = int(projection["futuresWeight"] or 0)
        special_quota = projection["specialQuota"]
        if futures_weight:
            self._inflight_estimated_futures_weight += futures_weight
            self._peak_inflight_estimated_futures_weight = max(
                self._peak_inflight_estimated_futures_weight,
                self._inflight_estimated_futures_weight,
            )
        if special_quota:
            self._pending_special_reservations[special_quota] += 1
        self._reservations[reservation_id] = {
            "futuresWeight": futures_weight,
            "specialQuota": special_quota,
            "sent": False,
            "released": False,
            "acquiredAtEpoch": now,
        }
        return AdmissionReservation(
            reservation_id=reservation_id,
            futures_weight=futures_weight,
            special_quota=special_quota,
            queue_wait_ms=float(queue_wait_ms),
            acquired_at_epoch=float(now),
            acquired_at_utc=utc_now_iso(),
        )

    def try_acquire_capacity_reservation(
        self, trace: LogicalRequestTrace
    ) -> AdmissionReservation | None:
        """Atomically reserve general and special-quota capacity without waiting."""
        now = self._now()
        with self._lock:
            projection = self._reservation_projection_locked(trace, now)
            if projection["pauseSeconds"] > 0:
                return None
            reservation = self._create_reservation_locked(
                trace, now=now, queue_wait_ms=0.0
            )
            trace.current_reservation = reservation
            return reservation

    def acquire_capacity_reservation(
        self, trace: LogicalRequestTrace,
        cancellation_check: Callable[[], None] | None = None,
    ) -> AdmissionReservation:
        """Atomically wait for and reserve capacity for one HTTP attempt."""
        started = self._monotonic()
        loops = 0
        while True:
            if cancellation_check is not None:
                cancellation_check()
            loops += 1
            now = self._now()
            with self._lock:
                projection = self._reservation_projection_locked(trace, now)
                pause = float(projection["pauseSeconds"] or 0.0)
                if pause <= 0:
                    waited_ms = (self._monotonic() - started) * 1000.0
                    reservation = self._create_reservation_locked(
                        trace, now=now, queue_wait_ms=waited_ms
                    )
                    trace.current_reservation = reservation
                    return reservation
                self._pause_count += 1
                self._pause_seconds += pause
            self._sleep(pause)
            if cancellation_check is not None:
                cancellation_check()
            if loops >= 600:
                raise QuotaProbeStopped(
                    "Kota güvenlik beklemesi 10 dakikayı aştı."
                )

    def _acquire_unchecked_reservation(
        self, trace: LogicalRequestTrace
    ) -> AdmissionReservation:
        """Reserve capacity without ceiling enforcement for compatibility/tests."""
        now = self._now()
        with self._lock:
            reservation = self._create_reservation_locked(
                trace, now=now, queue_wait_ms=0.0
            )
            trace.current_reservation = reservation
            return reservation

    def mark_reservation_sent(
        self, reservation: AdmissionReservation | None
    ) -> None:
        if reservation is None:
            return
        with self._lock:
            state = self._reservations.get(reservation.reservation_id)
            if not state or state.get("released") or state.get("sent"):
                return
            special_quota = state.get("specialQuota")
            if special_quota:
                self._pending_special_reservations[special_quota] = max(
                    0,
                    self._pending_special_reservations[special_quota] - 1,
                )
                now = self._now()
                self._prune_special_locked(special_quota, now)
                self._special_windows[special_quota].append(now)
            state["sent"] = True

    def _release_reservation_locked(self, reservation_id: str | None) -> None:
        if not reservation_id:
            return
        state = self._reservations.pop(reservation_id, None)
        if not state or state.get("released"):
            return
        futures_weight = int(state.get("futuresWeight") or 0)
        if futures_weight:
            self._inflight_estimated_futures_weight = max(
                0,
                self._inflight_estimated_futures_weight - futures_weight,
            )
        special_quota = state.get("specialQuota")
        if special_quota and not state.get("sent"):
            self._pending_special_reservations[special_quota] = max(
                0,
                self._pending_special_reservations[special_quota] - 1,
            )
        state["released"] = True

    def cancel_capacity_reservation(
        self, reservation: AdmissionReservation | None
    ) -> None:
        """Release an unsent/cancelled reservation; idempotent on completed calls."""
        if reservation is None:
            return
        with self._lock:
            self._release_reservation_locked(reservation.reservation_id)

    def current_safety_snapshot(self) -> dict[str, Any]:
        now = self._now()
        with self._lock:
            used, pct = self._current_reported_usage_locked(now)
            for quota_name in self._special_windows:
                self._prune_special_locked(quota_name, now)
            funding_count = len(self._special_windows["FUNDING_HISTORY_5M"])
            oi_count = len(self._special_windows["OPEN_INTEREST_HISTORY_5M"])
            funding_pending = self._pending_special_reservations[
                "FUNDING_HISTORY_5M"
            ]
            oi_pending = self._pending_special_reservations[
                "OPEN_INTEREST_HISTORY_5M"
            ]
            projected_used = (
                float(used) + self._inflight_estimated_futures_weight
                if isinstance(used, (int, float)) else None
            )
            projected_pct = (
                projected_used / self._general_limit_1m * 100.0
                if projected_used is not None and self._general_limit_1m
                else None
            )
            return {
                "futuresUsedWeight1m": used,
                "futuresWeightLimit1m": self._general_limit_1m,
                "futuresWeight1mPct": pct,
                "inflightEstimatedFuturesWeight": (
                    self._inflight_estimated_futures_weight
                ),
                "peakInflightEstimatedFuturesWeight": (
                    self._peak_inflight_estimated_futures_weight
                ),
                "projectedFuturesUsedWeight1m": projected_used,
                "projectedFuturesWeight1mPct": projected_pct,
                "fundingRequestsLast5m": funding_count,
                "pendingFundingReservations": funding_pending,
                "fundingProjectedRequestsLast5m": (
                    funding_count + funding_pending
                ),
                "fundingUtilizationPct": funding_count / 500 * 100,
                "fundingProjectedUtilizationPct": (
                    funding_count + funding_pending
                ) / 500 * 100,
                "oiRequestsLast5m": oi_count,
                "pendingOiReservations": oi_pending,
                "oiProjectedRequestsLast5m": oi_count + oi_pending,
                "oiUtilizationPct": oi_count / 1000 * 100,
                "oiProjectedUtilizationPct": (
                    oi_count + oi_pending
                ) / 1000 * 100,
            }

    def wait_for_capacity(self, token_or_weight, *, path: str | None = None) -> float:
        """Backward-compatible wait helper using the atomic reservation ledger."""
        if isinstance(token_or_weight, RequestToken):
            base_url = token_or_weight.base_url
            estimated_weight = token_or_weight.estimated_weight
            special_quota = token_or_weight.special_quota
        else:
            base_url = "https://fapi.binance.com"
            estimated_weight = (
                int(token_or_weight)
                if isinstance(token_or_weight, (int, float)) else None
            )
            estimate = estimate_request_weight(base_url, path or "", {})
            special_quota = estimate.get("specialQuota")
        trace = LogicalRequestTrace(
            logical_request_id=self.next_logical_request_id(),
            base_url=base_url,
            path=path or "",
            params={},
            stage="ADMISSION_WAIT_COMPAT",
            profile=self._current_profile,
            point_index=self._current_point_index,
            estimated_weight_per_attempt=estimated_weight,
            weight_estimation_quality="COMPATIBILITY",
            endpoint_family="COMPATIBILITY",
            special_quota=special_quota,
            started_monotonic=self._monotonic(),
        )
        reservation = self.acquire_capacity_reservation(trace)
        waited = reservation.queue_wait_ms
        self.cancel_capacity_reservation(reservation)
        return waited

    def begin_request(
        self,
        base_url: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        stage: str | None = None,
        profile: str | None = None,
        attempt: int = 1,
        logical_request_id: str | None = None,
    ) -> LogicalRequestTrace:
        estimate = estimate_request_weight(base_url, path, params)
        return LogicalRequestTrace(
            logical_request_id=logical_request_id or self.next_logical_request_id(),
            base_url=str(base_url),
            path=path,
            params=dict(params or {}),
            stage=stage or self._current_stage,
            profile=profile or self._current_profile,
            point_index=self._current_point_index,
            estimated_weight_per_attempt=estimate["estimatedWeight"],
            weight_estimation_quality=estimate["weightEstimationQuality"],
            endpoint_family=estimate["endpointFamily"],
            special_quota=estimate["specialQuota"],
            started_monotonic=self._monotonic(),
        )

    def begin_attempt(
        self,
        trace: LogicalRequestTrace,
        *,
        admission_wait: bool = True,
        reservation: AdmissionReservation | None = None,
        mark_sent: bool = True,
    ) -> RequestToken:
        # Main integration reserves before waiting for an endpoint slot so all
        # concurrent workers see projected usage. Compatibility tests may bypass
        # ceiling enforcement with admission_wait=False.
        if reservation is None:
            reservation = (
                self.acquire_capacity_reservation(trace)
                if admission_wait else self._acquire_unchecked_reservation(trace)
            )
        trace.current_reservation = reservation
        trace.attempt_sent = False
        trace.attempt_count += 1
        token = self._begin_attempt_token(
            trace.base_url,
            trace.path,
            trace.params,
            stage=trace.stage,
            profile=trace.profile,
            attempt=trace.attempt_count,
            logical_request_id=trace.logical_request_id,
            reservation=reservation,
        )
        trace.current_token = token
        if mark_sent:
            self.mark_attempt_sent(trace)
        return token

    def mark_attempt_sent(self, trace: LogicalRequestTrace) -> None:
        self.mark_reservation_sent(trace.current_reservation)
        trace.attempt_sent = True

    def cancel_current_attempt(self, trace: LogicalRequestTrace) -> None:
        """Release active/general capacity when an attempt never reached result."""
        with self._lock:
            if trace.current_token is not None:
                self._active_requests = max(0, self._active_requests - 1)
            reservation = trace.current_reservation
            if reservation is not None:
                self._release_reservation_locked(reservation.reservation_id)
        trace.current_token = None
        trace.current_reservation = None
        trace.attempt_sent = False

    def _begin_attempt_token(
        self,
        base_url: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        stage: str | None = None,
        profile: str | None = None,
        attempt: int = 1,
        logical_request_id: str | None = None,
        reservation: AdmissionReservation | None = None,
    ) -> RequestToken:
        estimate = estimate_request_weight(base_url, path, params)
        logical_request_id = logical_request_id or self.next_logical_request_id()
        with self._lock:
            self._attempt_sequence += 1
            request_id = f"{self.run_id}-R{self._attempt_sequence:09d}"
            self._active_requests += 1
            self._max_active_requests = max(
                self._max_active_requests, self._active_requests
            )
            point_index = self._current_point_index
            stage_name = stage or self._current_stage
            profile_name = profile or self._current_profile
            concurrency = self._active_requests
        return RequestToken(
            request_id=request_id,
            logical_request_id=logical_request_id,
            base_url=str(base_url),
            path=path,
            safe_params={
                key: params[key]
                for key in SAFE_PARAM_KEYS
                if params and key in params
            },
            stage=stage_name,
            profile=profile_name,
            point_index=point_index,
            attempt=int(attempt),
            endpoint_family=estimate["endpointFamily"],
            estimated_weight=estimate["estimatedWeight"],
            weight_estimation_quality=estimate["weightEstimationQuality"],
            special_quota=estimate["specialQuota"],
            started_monotonic=self._monotonic(),
            started_at_utc=utc_now_iso(),
            queue_wait_ms=(reservation.queue_wait_ms if reservation else 0.0),
            concurrency_at_request=concurrency,
            reservation_id=(reservation.reservation_id if reservation else None),
            reserved_futures_weight=(reservation.futures_weight if reservation else 0),
        )

    def _finish_attempt_event(
        self,
        token: RequestToken,
        *,
        http_status: int | None = None,
        headers: Mapping[str, Any] | None = None,
        response_bytes: int | None = None,
        queue_wait_ms: float | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        completed_monotonic = self._monotonic()
        completed_at = utc_now_iso()
        used_headers = parse_weight_headers(headers)
        retry_after = parse_retry_after(headers)
        now = self._now()
        is_futures_response = "fapi.binance.com" in token.base_url
        with self._lock:
            self._active_requests = max(0, self._active_requests - 1)
            previous_1m_entry = (
                self._reported_usage.get("X-MBX-USED-WEIGHT-1M")
                if is_futures_response else None
            )
            # Spot and Futures expose similarly named MBX headers, but they are
            # different quota domains. Only Futures responses update Futures state.
            if is_futures_response:
                for key, value in used_headers.items():
                    self._reported_usage[key] = (value, now)
            if http_status is not None:
                self._status_counts[int(http_status)] += 1
            if http_status == 429:
                self._rate_limit_count += 1
            if error_type:
                self._error_type_counts[error_type] += 1

            global_used_1m, global_utilization_pct = (
                self._current_reported_usage_locked(now)
            )
            for quota_name in self._special_windows:
                self._prune_special_locked(quota_name, now)
            funding_count = len(self._special_windows["FUNDING_HISTORY_5M"])
            oi_count = len(self._special_windows["OPEN_INTEREST_HISTORY_5M"])
            inflight_before_release = self._inflight_estimated_futures_weight

            reported_weight_delta = None
            if (
                is_futures_response
                and previous_1m_entry is not None
                and "X-MBX-USED-WEIGHT-1M" in used_headers
            ):
                previous_used, previous_observed_at = previous_1m_entry
                current_used = used_headers["X-MBX-USED-WEIGHT-1M"]
                if now - previous_observed_at < 60 and current_used >= previous_used:
                    reported_weight_delta = current_used - previous_used
            unexplained_weight_delta = None
            if (
                reported_weight_delta is not None
                and isinstance(token.estimated_weight, (int, float))
            ):
                unexplained_weight_delta = (
                    reported_weight_delta - float(token.estimated_weight)
                )

            self._release_reservation_locked(token.reservation_id)
            inflight_after_release = self._inflight_estimated_futures_weight

        # Domain-local aliases intentionally become null on Spot events. This
        # prevents byEndpointFamily.SPOT_* aggregates from inheriting Futures
        # quota utilization observed by an unrelated request.
        event_used_1m = global_used_1m if is_futures_response else None
        event_utilization_pct = (
            global_utilization_pct if is_futures_response else None
        )
        event_limit = self._general_limit_1m if is_futures_response else None
        event_funding_count = funding_count if is_futures_response else None
        event_oi_count = oi_count if is_futures_response else None

        event = {
            "requestId": token.request_id,
            "logicalRequestId": token.logical_request_id,
            "stage": token.stage,
            "parallelProfile": token.profile,
            "pointIndex": token.point_index,
            "endpointFamily": token.endpoint_family,
            "quotaScope": "FUTURES" if is_futures_response else "SPOT",
            "path": token.path,
            **token.safe_params,
            "estimatedWeight": token.estimated_weight,
            "weightEstimationQuality": token.weight_estimation_quality,
            "reservedFuturesWeight": token.reserved_futures_weight,
            "inflightEstimatedFuturesWeightBeforeRelease": (
                inflight_before_release if is_futures_response else None
            ),
            "inflightEstimatedFuturesWeightAfterRelease": (
                inflight_after_release if is_futures_response else None
            ),
            "httpAttempt": token.attempt,
            "httpAttemptCount": token.attempt,
            "httpStatus": http_status,
            "latencyMs": round(
                (completed_monotonic - token.started_monotonic) * 1000, 3
            ),
            "queueWaitMs": round(
                queue_wait_ms
                if queue_wait_ms is not None
                else token.queue_wait_ms,
                3,
            ),
            "responseBytes": response_bytes,
            "responseBodyBytes": response_bytes,
            "usedWeightHeaders": used_headers,
            "futuresUsedWeightHeaders": (
                used_headers if is_futures_response else {}
            ),
            "spotUsedWeightHeaders": (
                used_headers if not is_futures_response else {}
            ),
            "usedWeight1m": event_used_1m,
            "reportedUsedWeight": event_used_1m,
            "weightLimit1m": event_limit,
            "reportedWeightLimit": event_limit,
            "weightUtilizationPct": event_utilization_pct,
            "futuresUsedWeight1m": event_used_1m,
            "futuresWeightLimit1m": event_limit,
            "futuresWeightUtilizationPct": event_utilization_pct,
            "reportedWeightDelta": reported_weight_delta,
            "unexplainedWeightDelta": unexplained_weight_delta,
            "fundingRequestsLast5m": event_funding_count,
            "oiRequestsLast5m": event_oi_count,
            "concurrencyAtRequest": token.concurrency_at_request,
            "retryAfterSeconds": retry_after,
            "errorType": error_type,
            "errorMessage": error_message,
            "startedAtUtc": token.started_at_utc,
            "completedAtUtc": completed_at,
            "requestStartedAtUtc": token.started_at_utc,
            "requestCompletedAtUtc": completed_at,
        }
        with self._lock:
            self._events.append(event)
            if token.point_index is not None:
                self._point_events[int(token.point_index)].append(event)
        if (
            self.telemetry_mode == TELEMETRY_FULL_TRACE
            and self._writer_queue is not None
        ):
            try:
                self._writer_queue.put_nowait(event)
            except queue.Full:
                # HTTP workers must not become blocked by telemetry IO.
                with self._lock:
                    self._trace_dropped_count += 1
        return event

    def record_attempt_result(
        self,
        trace: LogicalRequestTrace,
        *,
        http_status: int | None = None,
        headers: Mapping[str, Any] | None = None,
        latency_ms: float | None = None,
        queue_wait_ms: float = 0.0,
        concurrency_at_request: int = 0,
        response_bytes: int | None = None,
        error: BaseException | None = None,
    ) -> dict[str, Any]:
        token = trace.current_token
        if token is None:
            token = self.begin_attempt(trace)
        # Preserve caller-measured timing/concurrency in the immutable token.
        if latency_ms is not None:
            started = self._monotonic() - max(0.0, float(latency_ms)) / 1000.0
        else:
            started = token.started_monotonic
        token = RequestToken(**{
            **token.__dict__,
            "started_monotonic": started,
            "queue_wait_ms": float(queue_wait_ms),
            "concurrency_at_request": int(concurrency_at_request or token.concurrency_at_request),
        })
        if error is None:
            error_type = None
            error_message = None
        else:
            name = type(error).__name__.upper()
            error_type = (
                "TIMEOUT" if "TIMEOUT" in name
                else "CONNECTION_ERROR" if "CONNECTION" in name
                else name
            )
            error_message = str(error)
        event = self._finish_attempt_event(
            token, http_status=http_status, headers=headers,
            response_bytes=response_bytes, queue_wait_ms=queue_wait_ms,
            error_type=error_type, error_message=error_message,
        )
        trace.current_token = None
        trace.current_reservation = None
        trace.attempt_sent = False
        return event

    def finish_request(self, trace: LogicalRequestTrace) -> None:
        # Defensive cleanup covers cancellation between reservation and send.
        if trace.current_token is not None or trace.current_reservation is not None:
            self.cancel_current_attempt(trace)
        trace.finished = True

    def record_retry(self, trace: LogicalRequestTrace | None = None, retry_after_seconds: float | None = None) -> None:
        with self._lock:
            self._retry_count += 1

    def point_summary(self, point_index: int) -> dict[str, Any]:
        with self._lock:
            events = list(self._point_events.get(int(point_index), ()))
        return self._aggregate_events(events)

    def stage_summary(self, stage: str) -> dict[str, Any]:
        with self._lock:
            events = [
                event for event in self._events
                if str(event.get("stage") or "") == str(stage)
            ]
        return self._aggregate_events(events)

    def _aggregate_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        latencies = [float(item["latencyMs"]) for item in events if item.get("latencyMs") is not None]
        ordered_latencies = sorted(latencies)
        queues = [float(item["queueWaitMs"]) for item in events if item.get("queueWaitMs") is not None]
        utilizations = [
            float(item["weightUtilizationPct"])
            for item in events
            if item.get("quotaScope") == "FUTURES"
            and item.get("weightUtilizationPct") is not None
        ]
        futures_used_weights = [
            float(item["usedWeight1m"])
            for item in events
            if item.get("quotaScope") == "FUTURES"
            and item.get("usedWeight1m") is not None
        ]
        funding_rolling_values = [
            int(item["fundingRequestsLast5m"])
            for item in events
            if item.get("quotaScope") == "FUTURES"
            and item.get("fundingRequestsLast5m") is not None
        ]
        oi_rolling_values = [
            int(item["oiRequestsLast5m"])
            for item in events
            if item.get("quotaScope") == "FUTURES"
            and item.get("oiRequestsLast5m") is not None
        ]
        weights = [item.get("estimatedWeight") for item in events]
        known_weights = [int(value) for value in weights if isinstance(value, (int, float))]
        statuses = defaultdict(int)
        for item in events:
            if item.get("httpStatus") is not None:
                statuses[int(item["httpStatus"])] += 1
        return {
            "requestCount": len(events),
            "estimatedWeight": sum(known_weights),
            "unknownWeightRequestCount": len(weights) - len(known_weights),
            "peakUsedWeight1m": (
                max(futures_used_weights) if futures_used_weights else None
            ),
            "peakUtilizationPct": max(utilizations) if utilizations else None,
            "p95UtilizationPct": _percentile(utilizations, 0.95),
            "averageLatencyMs": statistics.mean(latencies) if latencies else None,
            "medianLatencyMs": _median_ordered(ordered_latencies),
            "p95LatencyMs": _percentile_ordered(ordered_latencies, 0.95),
            "p99LatencyMs": _percentile_ordered(ordered_latencies, 0.99),
            "averageQueueWaitMs": statistics.mean(queues) if queues else None,
            "p95QueueWaitMs": _percentile(queues, 0.95),
            "maxActiveRequests": max((item.get("concurrencyAtRequest") or 0 for item in events), default=0),
            "averageActiveRequests": (
                statistics.mean(
                    float(item.get("concurrencyAtRequest") or 0) for item in events
                ) if events else 0.0
            ),
            "http429Count": statuses[429],
            "http418Count": statuses[418],
            "http5xxCount": sum(count for status, count in statuses.items() if 500 <= status < 600),
            "timeoutCount": sum(item.get("errorType") == "TIMEOUT" for item in events),
            "connectionErrorCount": sum(item.get("errorType") == "CONNECTION_ERROR" for item in events),
            "retryCount": sum(int(item.get("httpAttempt") or 1) > 1 for item in events),
            "fundingRequestsRolling5m": (
                max(funding_rolling_values) if funding_rolling_values else None
            ),
            "oiRequestsRolling5m": (
                max(oi_rolling_values) if oi_rolling_values else None
            ),
            "responseBytes": sum(int(item.get("responseBytes") or 0) for item in events),
        }

    def _invalidate_statistics_cache(self):
        with self._stats_cache_lock:
            self._historical_cache = None
            self._window_cache.clear()

    def _historical_statistics(self, events, projection):
        if projection is None:
            raw = self._aggregate_events(events)
            return raw, {
                name: dict(raw) if len(group) == len(events) else self._aggregate_events(group)
                for name, group in self._group_events(events, "stage").items()
            }, {
                name: dict(raw) if len(group) == len(events) else self._aggregate_events(group)
                for name, group in self._group_events(events, "endpointFamily").items()
            }
        signature = _stat_signature(projection)
        with self._stats_cache_lock:
            previous = self._historical_cache
            if previous is not None and previous[0] == signature:
                return previous[1]
            frozen = [dict(zip(_STAT_FIELDS, row)) for row in projection]
            raw = self._aggregate_events(frozen)
            groups_out, group_cache = [], {}
            old_groups = previous[2] if previous is not None else {}
            for field in ("stage", "endpointFamily"):
                grouped = defaultdict(list)
                for row, event in zip(projection, frozen):
                    grouped[str(event.get(field) or "UNKNOWN")].append(row)
                result = {}
                for name, rows in grouped.items():
                    key = (field, name)
                    group_signature = _stat_signature(rows)
                    old = old_groups.get(key)
                    if len(rows) == len(frozen):
                        aggregate = dict(raw)
                    elif old is not None and old[0] == group_signature:
                        aggregate = old[1]
                    else:
                        aggregate = self._aggregate_events([dict(zip(_STAT_FIELDS, row)) for row in rows])
                    result[name] = aggregate
                    group_cache[key] = (group_signature, aggregate)
                groups_out.append(result)
            result = (raw, *groups_out)
            self._historical_cache = (signature, result, group_cache)
            return result

    def _build_windows(
        self, window_seconds: int = 5, *, utilization_only: bool = False,
        _snapshot=None, _projection=None,
    ) -> list[dict[str, Any]]:
        if _snapshot is None:
            with self._lock:
                events = list(self._events)
            projection = _stat_projection(events)
        else:
            events, projection = _snapshot, _projection
        if projection is None:
            return self._build_windows_uncached(window_seconds, utilization_only=utilization_only, events=events)
        signature = _stat_signature(projection)
        duration_key = (type(window_seconds), window_seconds)
        with self._stats_cache_lock:
            duration = self._window_cache.get(duration_key, {})
            old = duration.get(utilization_only)
            if old is not None and old[0] == signature:
                current = old[1]
            else:
                buckets = defaultdict(list)
                time_index = _STAT_FIELDS.index("completedAtUtc")
                for row in projection:
                    try:
                        parsed = datetime.fromisoformat(row[time_index])
                        timestamp = parsed.timestamp()
                    except (TypeError, ValueError):
                        continue
                    # Naive timestamps depend on mutable host timezone settings.
                    if parsed.tzinfo is None:
                        return self._build_windows_uncached(window_seconds, utilization_only=utilization_only, events=events)
                    buckets[int(timestamp // window_seconds) * window_seconds].append(row)
                current, bucket_cache = [], {}
                for bucket in sorted(buckets):
                    rows = buckets[bucket]
                    fingerprint = _stat_signature(rows)
                    previous = old[2].get(bucket) if old is not None else None
                    if previous is not None and previous[0] == fingerprint:
                        aggregate = previous[1]
                    elif utilization_only:
                        values = [float(row[3]) for row in rows if row[2] == "FUTURES" and row[3] is not None]
                        aggregate = {"peakUtilizationPct": max(values) if values else None}
                    else:
                        aggregate = self._aggregate_events([dict(zip(_STAT_FIELDS, row)) for row in rows])
                    bucket_cache[bucket] = (fingerprint, aggregate)
                    current.append({
                        "windowStartedAtUtc": datetime.fromtimestamp(bucket, timezone.utc).isoformat(timespec="seconds"),
                        "windowSeconds": window_seconds, **aggregate,
                    })
                duration[utilization_only] = (signature, current, bucket_cache)
                self._window_cache[duration_key] = duration
            if duration_key in self._window_cache:
                self._window_cache.move_to_end(duration_key)
            while len(self._window_cache) > 4:
                self._window_cache.popitem(last=False)
            # Restored windows are deliberately merged afresh, not cached.
            by_key = {(row.get("windowStartedAtUtc"), row.get("windowSeconds")): dict(row)
                      for row in self._previous_windows}
            by_key.update({(row["windowStartedAtUtc"], row["windowSeconds"]): dict(row) for row in current})
            return [by_key[key] for key in sorted(by_key)]

    def _build_windows_uncached(self, window_seconds, *, utilization_only, events):
        buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for event in events:
            try:
                timestamp = datetime.fromisoformat(event["completedAtUtc"]).timestamp()
            except (KeyError, TypeError, ValueError):
                continue
            bucket = int(timestamp // window_seconds) * window_seconds
            buckets[bucket].append(event)
        windows = list(self._previous_windows)
        for bucket in sorted(buckets):
            if utilization_only:
                utilizations = [
                    float(event["weightUtilizationPct"])
                    for event in buckets[bucket]
                    if event.get("quotaScope") == "FUTURES"
                    and event.get("weightUtilizationPct") is not None
                ]
                aggregate = {
                    "peakUtilizationPct": max(utilizations) if utilizations else None,
                }
            else:
                aggregate = self._aggregate_events(buckets[bucket])
            windows.append({
                "windowStartedAtUtc": datetime.fromtimestamp(bucket, timezone.utc).isoformat(timespec="seconds"),
                "windowSeconds": window_seconds,
                **aggregate,
            })
        # Deterministic dedupe on resume.
        by_key = {
            (item.get("windowStartedAtUtc"), item.get("windowSeconds")): item
            for item in windows
        }
        return [by_key[key] for key in sorted(by_key)]

    @staticmethod
    def _group_events(events: list[dict[str, Any]], field: str) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for event in events:
            grouped[str(event.get(field) or "UNKNOWN")].append(event)
        return grouped

    @staticmethod
    def _merge_aggregate(previous: Mapping[str, Any] | None, current: Mapping[str, Any]) -> dict[str, Any]:
        previous = dict(previous or {})
        current = dict(current)
        result = dict(current)
        additive = (
            "requestCount", "estimatedWeight", "unknownWeightRequestCount",
            "http429Count", "http418Count", "http5xxCount", "timeoutCount",
            "connectionErrorCount", "retryCount", "responseBytes",
        )
        maxima = (
            "peakUsedWeight1m", "peakUtilizationPct", "p95UtilizationPct",
            "p95LatencyMs", "p99LatencyMs", "p95QueueWaitMs",
            "maxActiveRequests", "fundingRequestsRolling5m",
            "oiRequestsRolling5m",
        )
        for field in additive:
            result[field] = (previous.get(field) or 0) + (current.get(field) or 0)
        previous_count = int(previous.get("requestCount") or 0)
        current_count = int(current.get("requestCount") or 0)
        total_count = previous_count + current_count
        for field in (
            "averageLatencyMs", "averageQueueWaitMs", "averageActiveRequests",
        ):
            values = []
            if previous.get(field) is not None and previous_count:
                values.append((float(previous[field]), previous_count))
            if current.get(field) is not None and current_count:
                values.append((float(current[field]), current_count))
            result[field] = (
                sum(value * count for value, count in values) / sum(count for _, count in values)
                if values else None
            )
        # Exact cross-session medians/percentiles require retaining all old
        # events. In SUMMARY mode use a conservative max; FULL_TRACE users can
        # inspect api_quota_windows.jsonl for exact time-window history.
        for field in maxima:
            values = [
                float(value) for value in (previous.get(field), current.get(field))
                if isinstance(value, (int, float))
            ]
            result[field] = max(values) if values else None
        median_values = [
            float(value) for value in (
                previous.get("medianLatencyMs"), current.get("medianLatencyMs")
            ) if isinstance(value, (int, float))
        ]
        result["medianLatencyMs"] = (
            sum(median_values) / len(median_values) if median_values else None
        )
        return result

    def _build_resume_state(self) -> dict[str, Any]:
        now = self._now()
        with self._lock:
            for quota_name in self._special_windows:
                self._prune_special_locked(quota_name, now)
            reported_usage = {
                key: {"value": value, "observedAtEpoch": observed_at}
                for key, (value, observed_at) in self._reported_usage.items()
                if 0 <= now - observed_at < 60
            }
            special_timestamps = {
                quota_name: list(window)
                for quota_name, window in self._special_windows.items()
            }
        return {
            "reportedUsage": reported_usage,
            "specialQuotaTimestamps": special_timestamps,
        }

    def summary(self) -> dict[str, Any]:
        with self._lock:
            events = list(self._events)
            max_active = self._max_active_requests
            restored = dict(self._restored_summary)
            inflight_weight = self._inflight_estimated_futures_weight
            peak_inflight_weight = self._peak_inflight_estimated_futures_weight
            pending_funding = self._pending_special_reservations[
                "FUNDING_HISTORY_5M"
            ]
            pending_oi = self._pending_special_reservations[
                "OPEN_INTEREST_HISTORY_5M"
            ]
            active_reservations = len(self._reservations)
        projection = _stat_projection(events)
        raw_aggregate, current_by_stage, current_by_endpoint = self._historical_statistics(events, projection)
        aggregate = dict(raw_aggregate)
        aggregate["retryCount"] = max(
            self._retry_count, int(aggregate.get("retryCount") or 0)
        )
        restored_by_stage = restored.get("byStage") or {}
        restored_by_endpoint = restored.get("byEndpointFamily") or {}
        by_stage = {
            key: self._merge_aggregate(
                restored_by_stage.get(key), current_by_stage.get(key, {})
            )
            for key in sorted(set(restored_by_stage) | set(current_by_stage))
        }
        by_endpoint = {
            key: self._merge_aggregate(
                restored_by_endpoint.get(key), current_by_endpoint.get(key, {})
            )
            for key in sorted(set(restored_by_endpoint) | set(current_by_endpoint))
        }
        # Stage 20 v1.0 summaries could have copied the last Futures quota
        # utilization into restored SPOT_* aggregates.  Normalize the quota
        # domain on read/merge so resume cannot reintroduce that contamination.
        for endpoint_family, endpoint_summary in by_endpoint.items():
            if endpoint_family.startswith("SPOT_"):
                endpoint_summary["quotaScope"] = "SPOT"
                for field in (
                    "peakUsedWeight1m",
                    "peakUtilizationPct",
                    "p95UtilizationPct",
                    "fundingRequestsRolling5m",
                    "oiRequestsRolling5m",
                ):
                    endpoint_summary[field] = None
            elif endpoint_family != "UNKNOWN":
                endpoint_summary["quotaScope"] = "FUTURES"
        restored_general = restored.get("generalWeight", {})
        restored_network = restored.get("network") or {}
        restored_parallelism = restored.get("parallelism") or {}
        restored_errors = restored.get("errors") or {}
        aggregate = self._merge_aggregate({
            "requestCount": restored.get("requestCount"),
            "estimatedWeight": restored.get("estimatedWeight"),
            "unknownWeightRequestCount": restored.get(
                "unknownWeightRequestCount"
            ),
            "peakUsedWeight1m": restored_general.get("peakUsed"),
            "peakUtilizationPct": restored_general.get("peakUtilizationPct"),
            "p95UtilizationPct": restored_general.get("p95UtilizationPct"),
            "fundingRequestsRolling5m": (
                (restored.get("funding5m") or {}).get("peakOwnRequests")
            ),
            "oiRequestsRolling5m": (
                (restored.get("openInterest5m") or {}).get("peakOwnRequests")
            ),
            "averageLatencyMs": restored_network.get("averageLatencyMs"),
            "medianLatencyMs": restored_network.get("medianLatencyMs"),
            "p95LatencyMs": restored_network.get("p95LatencyMs"),
            "p99LatencyMs": restored_network.get("p99LatencyMs"),
            "responseBytes": restored_network.get("responseBytes"),
            "timeoutCount": restored_network.get("timeoutCount"),
            "connectionErrorCount": restored_network.get(
                "connectionErrorCount"
            ),
            "maxActiveRequests": restored_parallelism.get("maxActiveRequests"),
            "averageActiveRequests": restored_parallelism.get(
                "averageActiveRequests"
            ),
            "averageQueueWaitMs": restored_parallelism.get(
                "averageQueueWaitMs"
            ),
            "p95QueueWaitMs": restored_parallelism.get("p95QueueWaitMs"),
            "http429Count": restored_errors.get("http429"),
            "http418Count": restored_errors.get("http418"),
            "http5xxCount": restored_errors.get("http5xx"),
            "retryCount": restored_errors.get("retryCount"),
        }, aggregate)
        snapshot = self.current_safety_snapshot()
        peak = aggregate.get("peakUtilizationPct")
        funding_peak = max(
            int((restored.get("funding5m") or {}).get("peakOwnRequests") or 0),
            int(aggregate.get("fundingRequestsRolling5m") or 0),
        )
        oi_peak = max(
            int((restored.get("openInterest5m") or {}).get("peakOwnRequests") or 0),
            int(aggregate.get("oiRequestsRolling5m") or 0),
        )
        funding_pct = funding_peak / 500 * 100
        oi_pct = oi_peak / 1000 * 100
        windows = self._build_windows(utilization_only=True, _snapshot=events, _projection=projection)
        seconds_in_target_band = int(
            restored_general.get("secondsInTargetBand") or 0
        ) + sum(
            int(window.get("windowSeconds") or 0)
            for window in windows
            if isinstance(window.get("peakUtilizationPct"), (int, float))
            and TARGET_UTILIZATION_MIN_PCT
            <= float(window["peakUtilizationPct"])
            <= CONTROLLED_TEST_MAX_PCT
        )
        if aggregate["http418Count"] or aggregate["http429Count"]:
            classification = "UNSTABLE"
        elif peak is not None and peak >= TARGET_UTILIZATION_MIN_PCT:
            classification = "QUOTA_LIMITED"
        elif aggregate.get("requestCount", 0) == 0:
            classification = "DEMAND_LIMITED"
        elif aggregate.get("averageQueueWaitMs") and aggregate["averageQueueWaitMs"] > 200:
            classification = "NETWORK_LIMITED"
        else:
            classification = "DEMAND_LIMITED"
        return {
            "telemetryVersion": API_QUOTA_TELEMETRY_VERSION,
            "telemetryMode": self.telemetry_mode,
            "quotaMode": self.quota_mode,
            "classification": classification,
            "generatedAtUtc": utc_now_iso(),
            "requestCount": aggregate["requestCount"],
            "estimatedWeight": aggregate["estimatedWeight"],
            "unknownWeightRequestCount": aggregate["unknownWeightRequestCount"],
            "generalWeight": {
                "limit": self._general_limit_1m,
                "peakUsed": aggregate["peakUsedWeight1m"],
                "peakUtilizationPct": peak,
                "p95UtilizationPct": aggregate["p95UtilizationPct"],
                "secondsInTargetBand": seconds_in_target_band,
                "targetBandPct": [TARGET_UTILIZATION_MIN_PCT, CONTROLLED_TEST_MAX_PCT],
                "current": snapshot,
            },
            "funding5m": {
                "limit": 500,
                "peakOwnRequests": funding_peak,
                "peakUtilizationPct": funding_pct,
                "classification": "QUOTA_LIMITED" if funding_pct >= 80 else "DEMAND_LIMITED",
            },
            "openInterest5m": {
                "limit": 1000,
                "peakOwnRequests": oi_peak,
                "peakUtilizationPct": oi_pct,
                "classification": "QUOTA_LIMITED" if oi_pct >= 80 else "DEMAND_LIMITED",
            },
            "network": {
                key: aggregate[key]
                for key in (
                    "averageLatencyMs", "medianLatencyMs", "p95LatencyMs", "p99LatencyMs",
                    "responseBytes", "timeoutCount", "connectionErrorCount",
                )
            },
            "parallelism": {
                "maxActiveRequests": max(max_active, aggregate["maxActiveRequests"]),
                "averageActiveRequests": aggregate["averageActiveRequests"],
                "averageQueueWaitMs": aggregate["averageQueueWaitMs"],
                "p95QueueWaitMs": aggregate["p95QueueWaitMs"],
            },
            "byStage": by_stage,
            "byEndpointFamily": by_endpoint,
            "resumeAggregateQuality": (
                "APPROXIMATE_PERCENTILES_EXACT_COUNTS"
                if restored else "EXACT_CURRENT_SESSION"
            ),
            "errors": {
                "http429": aggregate["http429Count"],
                "http418": aggregate["http418Count"],
                "http5xx": aggregate["http5xxCount"],
                "retryCount": aggregate["retryCount"],
                "traceDroppedCount": int(restored.get("errors", {}).get("traceDroppedCount") or 0) + self._trace_dropped_count,
            },
            "quotaPauses": {
                "count": int(
                    (restored.get("quotaPauses") or {}).get("count") or 0
                ) + self._pause_count,
                "seconds": round(
                    float(
                        (restored.get("quotaPauses") or {}).get("seconds") or 0
                    ) + self._pause_seconds,
                    3,
                ),
            },
            "quotaAdmission": {
                "inflightEstimatedFuturesWeight": inflight_weight,
                "peakInflightEstimatedFuturesWeight": peak_inflight_weight,
                "pendingFundingReservations": pending_funding,
                "pendingOiReservations": pending_oi,
                "activeReservationCount": active_reservations,
                "generalProjectionPolicy": (
                    "REPORTED_PLUS_INFLIGHT_PLUS_NEW_ESTIMATE_ATOMIC"
                ),
                "specialProjectionPolicy": (
                    "ROLLING_SENT_PLUS_PENDING_PLUS_NEW_ATOMIC"
                ),
            },
            "resumeState": self._build_resume_state(),
            "sameIpOtherBinanceClientPolicy": "MUST_NOT_RUN_DURING_QUOTA_PROBE",
        }

    def snapshot(self) -> dict[str, Any]:
        return self.summary()

    def checkpoint(self, run_dir: Path | str | None = None) -> dict[str, Any]:
        """Persist summary/windows without closing the full-trace writer."""
        if run_dir is not None and self._run_dir is None:
            self.attach_run_directory(run_dir)
        if self._writer_queue is not None:
            self._writer_queue.join()
        summary = self.summary()
        if self._run_dir is not None and self.telemetry_mode != TELEMETRY_OFF:
            windows = self._build_windows()
            _write_text_atomic(
                self._run_dir / "api_quota_windows.jsonl",
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in windows),
            )
            _write_text_atomic(
                self._run_dir / "api_quota_summary.json",
                json.dumps(summary, ensure_ascii=False, indent=2),
            )
        return summary

    def finalize(self, run_dir: Path | str | None = None) -> dict[str, Any]:
        if self._closed:
            return self.summary()
        if run_dir is not None and self._run_dir is None:
            self.attach_run_directory(run_dir)
        if self._writer_queue is not None:
            self._writer_queue.put(None)
            self._writer_queue.join()
        if self._writer_thread is not None:
            self._writer_thread.join(timeout=10)
        summary = self.checkpoint()
        self._closed = True
        return summary


# Backward-compatible public name used by the scanner integration.
discover_futures_request_weight_limit = discover_futures_weight_limit
