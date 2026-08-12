"""Mutable lifecycle tracking state for Stage-3 post-entry research.

Only identity, schedule and completion state live here.  Mutation is deliberately
encapsulated behind ACK/incomplete APIs so callers cannot bypass schedule
invariants by editing public collections or status fields directly.
"""
from __future__ import annotations

from typing import Iterable

from .config import DEFAULT_POST_ENTRY_CONFIG, PostEntryConfig, post_entry_config_hash
from .models import PostEntryLifecyclePlan, build_lifecycle_plan, build_path_snapshot_id
from .version import POST_ENTRY_ENGINE_VERSION, POST_ENTRY_SCHEMA_VERSION

TRACKER_ACTIVE = "ACTIVE"
TRACKER_COMPLETED = "COMPLETED"
TRACKER_INCOMPLETE = "INCOMPLETE"
TRACKER_STATUSES = frozenset({TRACKER_ACTIVE, TRACKER_COMPLETED, TRACKER_INCOMPLETE})

ACK_COMPLETED = "COMPLETED"
ACK_ALREADY_COMPLETED = "ALREADY_COMPLETED"


class PostEntryTrackerError(RuntimeError):
    pass


class TrackerIdentityConflict(PostEntryTrackerError):
    pass


class InvalidSnapshotAcknowledgement(PostEntryTrackerError):
    pass


class UnknownPostEntryLifecycle(PostEntryTrackerError):
    pass


def _plain_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} int olmalıdır; bool kabul edilmez.")
    if value < 0:
        raise ValueError(f"{name} negatif olamaz.")
    return value


def _non_empty_string(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} non-empty str olmalıdır.")
    return value


class PostEntryTrackerState:
    __slots__ = (
        "_plan", "_completed_snapshot_times_ms", "_status", "_config_hash",
        "_schema_version", "_engine_version", "_incomplete_reason",
    )

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise TypeError("PostEntryTrackerState doğrudan oluşturulamaz; factory kullanın.")

    @classmethod
    def from_plan(
        cls,
        plan: PostEntryLifecyclePlan,
        config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
    ) -> "PostEntryTrackerState":
        if not isinstance(plan, PostEntryLifecyclePlan):
            raise TypeError("plan PostEntryLifecyclePlan olmalıdır.")
        if not isinstance(config, PostEntryConfig):
            raise TypeError("config PostEntryConfig olmalıdır.")
        tracker = object.__new__(cls)
        object.__setattr__(tracker, "_plan", plan)
        object.__setattr__(tracker, "_completed_snapshot_times_ms", set())
        object.__setattr__(tracker, "_status", TRACKER_ACTIVE)
        object.__setattr__(tracker, "_config_hash", post_entry_config_hash(config))
        object.__setattr__(tracker, "_schema_version", POST_ENTRY_SCHEMA_VERSION)
        object.__setattr__(tracker, "_engine_version", POST_ENTRY_ENGINE_VERSION)
        object.__setattr__(tracker, "_incomplete_reason", None)
        tracker._validate(config)
        return tracker

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, object],
        config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
    ) -> "PostEntryTrackerState":
        if not isinstance(payload, dict):
            raise TypeError("tracker payload dict olmalıdır.")
        allowed = {
            "lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice",
            "endTimeMs", "plannedSnapshotCount", "plannedSnapshotTimesMs",
            "completedSnapshotTimesMs", "pendingSnapshotTimesMs",
            "nextPendingSnapshotTimeMs", "status", "configHash", "schemaVersion",
            "engineVersion", "incompleteReason",
        }
        unknown = set(payload) - allowed
        if unknown:
            raise ValueError(f"Tracker state bilinmeyen alan içeriyor: {sorted(unknown)}")
        required = allowed - {"incompleteReason"}
        missing = required - set(payload)
        if missing:
            raise ValueError(f"Tracker state zorunlu alan eksik: {sorted(missing)}")

        plan = build_lifecycle_plan(
            payload["lifecycleId"], payload["symbol"], payload["sourceDirection"],
            payload["entryTimeMs"], payload["entryPrice"], config,
        )
        if payload["endTimeMs"] != plan.end_time_ms:
            raise ValueError("Persisted endTimeMs config-derived plan ile uyuşmuyor.")
        if payload["plannedSnapshotCount"] != plan.planned_snapshot_count:
            raise ValueError("Persisted plannedSnapshotCount plan ile uyuşmuyor.")
        if payload["plannedSnapshotTimesMs"] != list(plan.planned_snapshot_times_ms):
            raise ValueError("Persisted plannedSnapshotTimesMs plan ile uyuşmuyor.")

        completed_raw = payload["completedSnapshotTimesMs"]
        if not isinstance(completed_raw, list):
            raise TypeError("completedSnapshotTimesMs list olmalıdır.")
        completed = {
            _plain_non_negative_int("completed snapshot time", value)
            for value in completed_raw
        }
        if len(completed) != len(completed_raw):
            raise ValueError("completedSnapshotTimesMs duplicate içeremez.")

        tracker = object.__new__(cls)
        object.__setattr__(tracker, "_plan", plan)
        object.__setattr__(tracker, "_completed_snapshot_times_ms", completed)
        object.__setattr__(tracker, "_status", payload["status"])
        object.__setattr__(tracker, "_config_hash", payload["configHash"])
        object.__setattr__(tracker, "_schema_version", payload["schemaVersion"])
        object.__setattr__(tracker, "_engine_version", payload["engineVersion"])
        object.__setattr__(tracker, "_incomplete_reason", payload.get("incompleteReason"))
        tracker._validate(config)

        if payload["pendingSnapshotTimesMs"] != list(tracker.pending_snapshot_times_ms):
            raise ValueError("Persisted pendingSnapshotTimesMs derived state ile uyuşmuyor.")
        if payload["nextPendingSnapshotTimeMs"] != tracker.next_pending_snapshot_time_ms:
            raise ValueError("Persisted nextPendingSnapshotTimeMs derived state ile uyuşmuyor.")
        return tracker

    @property
    def plan(self) -> PostEntryLifecyclePlan:
        return self._plan

    @property
    def completed_snapshot_times_ms(self) -> tuple[int, ...]:
        return tuple(sorted(self._completed_snapshot_times_ms))

    @property
    def status(self) -> str:
        return self._status

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def schema_version(self) -> str:
        return self._schema_version

    @property
    def engine_version(self) -> str:
        return self._engine_version

    @property
    def incomplete_reason(self) -> str | None:
        return self._incomplete_reason

    @property
    def lifecycle_id(self) -> str:
        return self.plan.lifecycle_id

    @property
    def symbol(self) -> str:
        return self.plan.symbol

    @property
    def source_direction(self) -> str:
        return self.plan.source_direction

    @property
    def entry_time_ms(self) -> int:
        return self.plan.entry_time_ms

    @property
    def entry_price(self) -> float:
        return self.plan.entry_price

    @property
    def end_time_ms(self) -> int:
        return self.plan.end_time_ms

    @property
    def pending_snapshot_times_ms(self) -> tuple[int, ...]:
        if self.status in {TRACKER_COMPLETED, TRACKER_INCOMPLETE}:
            return ()
        return tuple(
            value for value in self.plan.planned_snapshot_times_ms
            if value not in self._completed_snapshot_times_ms
        )

    @property
    def next_pending_snapshot_time_ms(self) -> int | None:
        pending = self.pending_snapshot_times_ms
        return pending[0] if pending else None

    def _validate(self, config: PostEntryConfig) -> None:
        if self.config_hash != post_entry_config_hash(config):
            raise ValueError("Tracker configHash aktif config ile uyuşmuyor.")
        if self.schema_version != POST_ENTRY_SCHEMA_VERSION:
            raise ValueError("Tracker schemaVersion desteklenmiyor.")
        if self.engine_version != POST_ENTRY_ENGINE_VERSION:
            raise ValueError("Tracker engineVersion desteklenmiyor.")
        self._validate_configless()

    def _validate_configless(self) -> None:
        if self.status not in TRACKER_STATUSES:
            raise ValueError("Geçersiz tracker status.")
        planned = set(self.plan.planned_snapshot_times_ms)
        if not self._completed_snapshot_times_ms.issubset(planned):
            raise ValueError("Completed snapshot schedule dışında zaman içeriyor.")
        if self.status == TRACKER_COMPLETED and self._completed_snapshot_times_ms != planned:
            raise ValueError("COMPLETED tracker tüm snapshot'ları tamamlamış olmalıdır.")
        if self.status == TRACKER_ACTIVE and self._completed_snapshot_times_ms == planned:
            raise ValueError("Tüm snapshot'ları tamamlanan tracker ACTIVE kalamaz.")
        if self.status == TRACKER_INCOMPLETE and self._completed_snapshot_times_ms == planned:
            raise ValueError("Tüm snapshot'ları tamamlanan tracker INCOMPLETE olamaz.")
        if self.status == TRACKER_INCOMPLETE:
            _non_empty_string("incomplete_reason", self.incomplete_reason)
        elif self.incomplete_reason is not None:
            raise ValueError("incompleteReason yalnız INCOMPLETE state için kullanılabilir.")

    def identity_signature(self) -> tuple[object, ...]:
        return (
            self.plan.lifecycle_id, self.plan.symbol, self.plan.source_direction,
            self.plan.entry_time_ms, float(self.plan.entry_price), self.plan.end_time_ms,
            self.plan.planned_snapshot_times_ms, self.config_hash,
            self.schema_version, self.engine_version,
        )

    def acknowledge(self, analysis_time_ms: int, *, path_snapshot_id: str | None = None) -> str:
        _plain_non_negative_int("analysis_time_ms", analysis_time_ms)
        if analysis_time_ms not in self.plan.planned_snapshot_times_ms:
            raise InvalidSnapshotAcknowledgement(
                "ACK zamanı lifecycle planned snapshot zamanlarından biri değil."
            )
        expected_path_id = build_path_snapshot_id(self.lifecycle_id, analysis_time_ms)
        if path_snapshot_id is not None and path_snapshot_id != expected_path_id:
            raise InvalidSnapshotAcknowledgement("pathSnapshotId lifecycle/time ile uyuşmuyor.")
        if analysis_time_ms in self._completed_snapshot_times_ms:
            return ACK_ALREADY_COMPLETED
        if self.status == TRACKER_INCOMPLETE:
            raise InvalidSnapshotAcknowledgement("INCOMPLETE tracker ACK kabul etmez.")
        self._completed_snapshot_times_ms.add(analysis_time_ms)
        if len(self._completed_snapshot_times_ms) == self.plan.planned_snapshot_count:
            object.__setattr__(self, "_status", TRACKER_COMPLETED)
        self._validate_configless()
        return ACK_COMPLETED

    def mark_incomplete(self, reason: str) -> None:
        _non_empty_string("reason", reason)
        if self.status == TRACKER_COMPLETED:
            raise PostEntryTrackerError("COMPLETED tracker INCOMPLETE yapılamaz.")
        object.__setattr__(self, "_status", TRACKER_INCOMPLETE)
        object.__setattr__(self, "_incomplete_reason", reason)
        self._validate_configless()

    def to_dict(self) -> dict[str, object]:
        self._validate_configless()
        return {
            **self.plan.to_dict(),
            "completedSnapshotTimesMs": list(self.completed_snapshot_times_ms),
            "pendingSnapshotTimesMs": list(self.pending_snapshot_times_ms),
            "nextPendingSnapshotTimeMs": self.next_pending_snapshot_time_ms,
            "status": self.status,
            "configHash": self.config_hash,
            "schemaVersion": self.schema_version,
            "engineVersion": self.engine_version,
            "incompleteReason": self.incomplete_reason,
        }


class PostEntryTrackerRepository:
    __slots__ = ("_config", "_config_hash", "_trackers")

    def __init__(
        self,
        config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
        trackers: Iterable[PostEntryTrackerState] = (),
    ) -> None:
        if not isinstance(config, PostEntryConfig):
            raise TypeError("config PostEntryConfig olmalıdır.")
        self._config = config
        self._config_hash = post_entry_config_hash(config)
        self._trackers: dict[str, PostEntryTrackerState] = {}
        for tracker in trackers:
            self._insert_loaded(tracker)

    @property
    def config(self) -> PostEntryConfig:
        return self._config

    @property
    def config_hash(self) -> str:
        return self._config_hash

    def _insert_loaded(self, tracker: PostEntryTrackerState) -> None:
        if not isinstance(tracker, PostEntryTrackerState):
            raise TypeError("tracker PostEntryTrackerState olmalıdır.")
        tracker._validate(self.config)
        if tracker.lifecycle_id in self._trackers:
            raise TrackerIdentityConflict(f"Duplicate lifecycleId: {tracker.lifecycle_id}")
        self._trackers[tracker.lifecycle_id] = tracker

    def register_plan(self, plan: PostEntryLifecyclePlan) -> str:
        candidate = PostEntryTrackerState.from_plan(plan, self.config)
        existing = self._trackers.get(plan.lifecycle_id)
        if existing is None:
            self._trackers[plan.lifecycle_id] = candidate
            return "REGISTERED"
        if existing.identity_signature() != candidate.identity_signature():
            raise TrackerIdentityConflict(
                f"Aynı lifecycleId farklı immutable kimlikle geldi: {plan.lifecycle_id}"
            )
        return "ALREADY_REGISTERED"

    def get(self, lifecycle_id: str) -> PostEntryTrackerState:
        _non_empty_string("lifecycle_id", lifecycle_id)
        try:
            return self._trackers[lifecycle_id]
        except KeyError as error:
            raise UnknownPostEntryLifecycle(lifecycle_id) from error

    def all(self) -> tuple[PostEntryTrackerState, ...]:
        return tuple(self._trackers[key] for key in sorted(self._trackers))

    def acknowledge_snapshot(
        self,
        lifecycle_id: str,
        analysis_time_ms: int,
        *,
        path_snapshot_id: str | None = None,
    ) -> str:
        try:
            tracker = self.get(lifecycle_id)
        except UnknownPostEntryLifecycle as error:
            raise InvalidSnapshotAcknowledgement(
                f"Bilinmeyen lifecycleId: {lifecycle_id}"
            ) from error
        return tracker.acknowledge(analysis_time_ms, path_snapshot_id=path_snapshot_id)

    def mark_tracker_incomplete(self, lifecycle_id: str, reason: str) -> None:
        self.get(lifecycle_id).mark_incomplete(reason)

    def __len__(self) -> int:
        return len(self._trackers)
