"""Parallel execution profiles and safe profile transitions for Stage 20."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any, Mapping

PARALLEL_PROFILE_VERSION = "1.3"
PROFILE_TRANSITION_POINTS = 2
PROFILE_ORDER = ("P0", "P1", "P2", "P3")
MAX_PROFILE_WORKERS = 16
MAX_POST_ENTRY_WORKERS = 8
MIN_LATENCY_DEGRADATION_BASELINE_MS = 25.0
MIN_POINT_DURATION_DEGRADATION_BASELINE_SECONDS = 0.25


@dataclass(frozen=True)
class ParallelExecutionConfig:
    profile_name: str
    ticker_workers: int
    phase1_workers: int
    funding_workers: int
    phase2_workers: int
    outcome_workers: int
    tp_sl_workers: int
    kline_concurrency: int
    funding_concurrency: int
    oi_concurrency: int
    spot_concurrency: int
    outcome_kline_concurrency: int
    post_entry_workers: int = 4

    def to_dict(self) -> dict[str, int]:
        raw = asdict(self)
        mapping = {
            "profile_name": "profileName",
            "ticker_workers": "tickerWorkers",
            "phase1_workers": "phase1Workers",
            "funding_workers": "fundingWorkers",
            "phase2_workers": "phase2Workers",
            "outcome_workers": "outcomeWorkers",
            "tp_sl_workers": "tpSlWorkers",
            "kline_concurrency": "klineConcurrency",
            "funding_concurrency": "fundingConcurrency",
            "oi_concurrency": "oiConcurrency",
            "spot_concurrency": "spotConcurrency",
            "outcome_kline_concurrency": "outcomeKlineConcurrency",
            "post_entry_workers": "postEntryWorkers",
        }
        return {mapping[key]: value for key, value in raw.items()}


PARALLEL_PROFILES: dict[str, ParallelExecutionConfig] = {
    "P0": ParallelExecutionConfig("P0", 8, 8, 4, 8, 1, 1, 8, 4, 6, 4, 4, 4),
    "P1": ParallelExecutionConfig("P1", 10, 10, 5, 10, 4, 4, 10, 5, 7, 5, 6, 5),
    "P2": ParallelExecutionConfig("P2", 12, 12, 6, 12, 6, 6, 12, 6, 8, 6, 8, 6),
    "P3": ParallelExecutionConfig("P3", 16, 16, 8, 16, 8, 8, 16, 8, 10, 8, 10, 8),
}


def normalize_profile_name(value: str | None) -> str:
    value = (value or "P0").strip().upper()
    if value not in PARALLEL_PROFILES:
        raise ValueError(f"Geçersiz parallel profile: {value}")
    return value


def profile_config(name: str | None) -> ParallelExecutionConfig:
    return PARALLEL_PROFILES[normalize_profile_name(name)]


def validate_parallel_config(config: ParallelExecutionConfig) -> ParallelExecutionConfig:
    for field, value in asdict(config).items():
        if field == "profile_name":
            if not isinstance(value, str) or not value:
                raise ValueError("profile_name boş olamaz.")
            continue
        maximum = (
            MAX_POST_ENTRY_WORKERS
            if field == "post_entry_workers"
            else MAX_PROFILE_WORKERS
        )
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise ValueError(f"{field} 1 ile {maximum} arasında olmalıdır.")
    return config


class EndpointConcurrencyRegistry:
    """Run-local, dynamically replaceable endpoint limiters."""

    def __init__(self, config: ParallelExecutionConfig):
        self._lock = threading.RLock()
        self._config = validate_parallel_config(config)
        self._generation = 0
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}
        self._active_requests = 0
        self._max_active_requests = 0
        self._rebuild_locked()

    def _rebuild_locked(self) -> None:
        config = self._config
        self._semaphores = {
            "KLINE": threading.BoundedSemaphore(config.kline_concurrency),
            "OUTCOME_KLINE": threading.BoundedSemaphore(config.outcome_kline_concurrency),
            "FUNDING": threading.BoundedSemaphore(config.funding_concurrency),
            "OI": threading.BoundedSemaphore(config.oi_concurrency),
            "SPOT": threading.BoundedSemaphore(config.spot_concurrency),
        }
        self._generation += 1

    @property
    def config(self) -> ParallelExecutionConfig:
        with self._lock:
            return self._config

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def apply_config(self, config: ParallelExecutionConfig) -> None:
        config = validate_parallel_config(config)
        with self._lock:
            if config == self._config:
                return
            self._config = config
            self._rebuild_locked()

    def semaphore(self, base_url: str, path: str, *, stage: str | None = None):
        key = None
        if "fapi.binance.com" in base_url and path == "/fapi/v1/klines":
            key = "OUTCOME_KLINE" if stage in {"OUTCOME_EVALUATION", "TP_SL_EVALUATION"} else "KLINE"
        elif "fapi.binance.com" in base_url and path in {"/fapi/v1/fundingRate", "/fapi/v1/fundingInfo"}:
            key = "FUNDING"
        elif "fapi.binance.com" in base_url and path == "/futures/data/openInterestHist":
            key = "OI"
        elif "api.binance.com" in base_url and path == "/api/v3/klines":
            key = "SPOT"
        if key is None:
            return None
        with self._lock:
            return self._semaphores[key]

    @dataclass(frozen=True)
    class SlotInfo:
        queue_wait_ms: float
        concurrency_at_request: int

    @contextmanager
    def slot(self, *, base_url: str, path: str, request_stage: str | None = None):
        limiter = self.semaphore(base_url, path, stage=request_stage)
        started = time.monotonic()
        if limiter is not None:
            limiter.acquire()
        queue_wait_ms = max(0.0, (time.monotonic() - started) * 1000.0)
        with self._lock:
            self._active_requests += 1
            self._max_active_requests = max(self._max_active_requests, self._active_requests)
            active = self._active_requests
        try:
            yield self.SlotInfo(queue_wait_ms, active)
        finally:
            with self._lock:
                self._active_requests = max(0, self._active_requests - 1)
            if limiter is not None:
                limiter.release()

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._config.to_dict(),
                "generation": self._generation,
                "maxActiveRequests": self._max_active_requests,
            }


@dataclass(frozen=True)
class ProfileDecision:
    previous_profile: str
    next_profile: str
    action: str
    reasons: tuple[str, ...]
    completed_points_since_transition: int
    emergency_stop: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "previousProfile": self.previous_profile,
            "nextProfile": self.next_profile,
            "action": self.action,
            "reasons": list(self.reasons),
            "completedPointsSinceTransition": self.completed_points_since_transition,
            "emergencyStop": self.emergency_stop,
        }


class AdaptiveProfileController:
    """Promote after two healthy completed points; fallback one level on an issue.

    Promotion decisions use the complete two-point observation window. A quota
    header missing from either point blocks promotion rather than treating the
    unknown utilization as zero. Fallback is immediate and always moves at most
    one profile level, as required by the Stage-20 safety contract.
    """

    def __init__(
        self,
        initial_profile: str = "P0",
        *,
        transition_points: int = PROFILE_TRANSITION_POINTS,
    ):
        if transition_points != PROFILE_TRANSITION_POINTS:
            raise ValueError(
                f"Profil geçiş aralığı sabittir: {PROFILE_TRANSITION_POINTS} point."
            )
        self.current_profile = normalize_profile_name(initial_profile)
        self.transition_points = transition_points
        self.completed_since_transition = 0
        self.history: list[dict[str, Any]] = []
        self._last_healthy_latency: float | None = None
        self._last_healthy_point_duration: float | None = None
        self._window_peak_utilization: float | None = None
        self._window_demand_present = False
        self._window_quota_telemetry_complete = True

    @property
    def config(self) -> ParallelExecutionConfig:
        return profile_config(self.current_profile)

    def _previous_profile(self) -> str:
        index = PROFILE_ORDER.index(self.current_profile)
        return PROFILE_ORDER[max(0, index - 1)]

    def _next_profile(self) -> str:
        index = PROFILE_ORDER.index(self.current_profile)
        return PROFILE_ORDER[min(len(PROFILE_ORDER) - 1, index + 1)]

    def _reset_evaluation_window(self) -> None:
        self.completed_since_transition = 0
        self._window_peak_utilization = None
        self._window_demand_present = False
        self._window_quota_telemetry_complete = True

    def _issue_reasons(self, metrics: Mapping[str, Any]) -> list[str]:
        reasons: list[str] = []
        if metrics.get("status") not in {None, "COMPLETED"}:
            reasons.append("POINT_FAILED")
        if int(metrics.get("http418Count") or 0) > 0:
            reasons.append("HTTP_418")
        if int(metrics.get("http429Count") or 0) > 0:
            reasons.append("HTTP_429")
        peak = metrics.get("peakUtilizationPct")
        if isinstance(peak, (int, float)) and peak >= 90:
            reasons.append("GENERAL_QUOTA_HARD_CEILING")
        if int(metrics.get("fundingRequestsRolling5m") or 0) >= 450:
            reasons.append("FUNDING_QUOTA_PRESSURE")
        if int(metrics.get("oiRequestsRolling5m") or 0) >= 900:
            reasons.append("OI_QUOTA_PRESSURE")
        if int(metrics.get("timeoutCount") or 0) > 0:
            reasons.append("TIMEOUT")
        if int(metrics.get("connectionErrorCount") or 0) > 0:
            reasons.append("CONNECTION_ERROR")
        if int(metrics.get("http5xxCount") or 0) >= 3:
            reasons.append("REPEATED_HTTP_5XX")
        latency = metrics.get("p95LatencyMs")
        if (
            isinstance(latency, (int, float))
            and self._last_healthy_latency is not None
            and self._last_healthy_latency >= MIN_LATENCY_DEGRADATION_BASELINE_MS
            and latency > self._last_healthy_latency * 1.75
        ):
            reasons.append("LATENCY_DEGRADED")
        duration = metrics.get("pointDurationSeconds")
        if (
            isinstance(duration, (int, float))
            and self._last_healthy_point_duration is not None
            and self._last_healthy_point_duration >= MIN_POINT_DURATION_DEGRADATION_BASELINE_SECONDS
            and duration > self._last_healthy_point_duration * 1.75
        ):
            reasons.append("POINT_DURATION_DEGRADED")
        return reasons

    def issue_reasons(self, metrics: Mapping[str, Any]) -> tuple[str, ...]:
        """Expose issue detection for non-point stages such as catalog startup."""
        return tuple(self._issue_reasons(metrics))

    def _observe_healthy_point(self, metrics: Mapping[str, Any]) -> None:
        self.completed_since_transition += 1
        latency = metrics.get("p95LatencyMs")
        duration = metrics.get("pointDurationSeconds")
        if isinstance(latency, (int, float)):
            self._last_healthy_latency = float(latency)
        if isinstance(duration, (int, float)):
            self._last_healthy_point_duration = float(duration)

        peak = metrics.get("peakUtilizationPct")
        if isinstance(peak, (int, float)):
            self._window_peak_utilization = max(
                float(peak), float(self._window_peak_utilization or 0.0)
            )
        telemetry_available = metrics.get("quotaTelemetryAvailable")
        if telemetry_available is None:
            telemetry_available = isinstance(peak, (int, float))
        self._window_quota_telemetry_complete = (
            self._window_quota_telemetry_complete
            and bool(telemetry_available)
        )
        self._window_demand_present = (
            self._window_demand_present
            or bool(metrics.get("demandPresent", True))
        )

    def record_point(self, metrics: Mapping[str, Any]) -> ProfileDecision:
        previous = self.current_profile
        reasons = self._issue_reasons(metrics)
        emergency = "HTTP_418" in reasons

        if reasons:
            next_profile = self._previous_profile()
            action = "FALLBACK" if next_profile != previous else "HOLD_AT_MINIMUM"
            self.current_profile = next_profile
            self._reset_evaluation_window()
        else:
            if metrics.get("status", "COMPLETED") == "COMPLETED":
                self._observe_healthy_point(metrics)
            action = "HOLD"
            if self.completed_since_transition >= self.transition_points:
                candidate = self._next_profile()
                threshold = {
                    "P0": 90.0,
                    "P1": 75.0,
                    "P2": 80.0,
                    "P3": 0.0,
                }[previous]
                if candidate == previous:
                    reasons = ["PROFILE_REEVALUATED", "MAXIMUM_PROFILE_REACHED"]
                elif (
                    not self._window_quota_telemetry_complete
                    or self._window_peak_utilization is None
                ):
                    reasons = [
                        "PROFILE_REEVALUATED",
                        "QUOTA_USAGE_UNKNOWN",
                        "PROMOTION_BLOCKED_QUOTA_TELEMETRY_UNAVAILABLE",
                    ]
                elif not self._window_demand_present:
                    reasons = [
                        "PROFILE_REEVALUATED",
                        "PROMOTION_BLOCKED_NO_DEMAND",
                    ]
                elif self._window_peak_utilization < threshold:
                    self.current_profile = candidate
                    action = "PROMOTE"
                    reasons = [
                        f"{self.transition_points}_HEALTHY_POINTS",
                        "SAFE_QUOTA_HEADROOM",
                    ]
                else:
                    reasons = [
                        "PROFILE_REEVALUATED",
                        "PROMOTION_CRITERIA_NOT_MET",
                    ]
                self._reset_evaluation_window()

        decision = ProfileDecision(
            previous_profile=previous,
            next_profile=self.current_profile,
            action=action,
            reasons=tuple(reasons),
            completed_points_since_transition=self.completed_since_transition,
            emergency_stop=emergency,
        )
        self.history.append(decision.to_dict())
        return decision

    def restore(self, metadata: Mapping[str, Any] | None) -> None:
        if not metadata:
            return
        profile = metadata.get("currentProfile")
        if profile:
            self.current_profile = normalize_profile_name(profile)
        self.completed_since_transition = int(
            metadata.get("completedPointsSinceTransition") or 0
        )
        window = metadata.get("healthyEvaluationWindow") or {}
        peak = window.get("peakUtilizationPct")
        self._window_peak_utilization = (
            float(peak) if isinstance(peak, (int, float)) else None
        )
        self._window_demand_present = bool(window.get("demandPresent", False))
        self._window_quota_telemetry_complete = bool(
            window.get("quotaTelemetryComplete", True)
        )
        latency = metadata.get("lastHealthyP95LatencyMs")
        duration = metadata.get("lastHealthyPointDurationSeconds")
        self._last_healthy_latency = (
            float(latency) if isinstance(latency, (int, float)) else None
        )
        self._last_healthy_point_duration = (
            float(duration) if isinstance(duration, (int, float)) else None
        )
        history = metadata.get("profileTransitions")
        if isinstance(history, list):
            self.history = list(history)

    def to_dict(self) -> dict[str, Any]:
        return {
            "currentProfile": self.current_profile,
            "transitionPoints": self.transition_points,
            "completedPointsSinceTransition": self.completed_since_transition,
            "healthyEvaluationWindow": {
                "peakUtilizationPct": self._window_peak_utilization,
                "demandPresent": self._window_demand_present,
                "quotaTelemetryComplete": self._window_quota_telemetry_complete,
            },
            "lastHealthyP95LatencyMs": self._last_healthy_latency,
            "lastHealthyPointDurationSeconds": self._last_healthy_point_duration,
            "profileTransitions": list(self.history),
        }
