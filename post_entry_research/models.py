"""Immutable Stage-1 domain models for Post-Entry Research identity/planning.

The public domain types are factory-only: callers receive instances from the
public builders and cannot construct a potentially inconsistent derived-state
record through the dataclass constructor.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from .config import (
    DEFAULT_POST_ENTRY_CONFIG,
    MINUTE_MS,
    PostEntryConfig,
    planned_snapshot_times_ms,
)

_VALID_DIRECTIONS = frozenset({"LONG", "SHORT"})


def _non_empty_string(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} non-empty str olmalıdır.")
    return value


def _plain_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} int olmalıdır; bool kabul edilmez.")
    if value < 0:
        raise ValueError(f"{name} negatif olamaz.")
    return value


def _positive_finite_number(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır; bool kabul edilmez.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} finite ve > 0 olmalıdır.")
    return numeric


def _valid_direction(value: object) -> str:
    if not isinstance(value, str) or value not in _VALID_DIRECTIONS:
        raise ValueError("source_direction yalnız LONG veya SHORT olabilir.")
    return value


@dataclass(frozen=True, slots=True, init=False)
class PostEntryLifecyclePlan:
    """Derived lifecycle scheduling contract.

    Construction is intentionally factory-only. Use ``build_lifecycle_plan``.
    ``init=False`` prevents a caller from supplying derived fields such as
    ``end_time_ms`` or ``planned_snapshot_count`` directly.
    """

    lifecycle_id: str
    symbol: str
    source_direction: str
    entry_time_ms: int
    entry_price: float
    end_time_ms: int
    planned_snapshot_count: int
    planned_snapshot_times_ms: tuple[int, ...]

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise TypeError("PostEntryLifecyclePlan doğrudan oluşturulamaz; build_lifecycle_plan() kullanın.")

    def _validate(self) -> None:
        _non_empty_string("lifecycle_id", self.lifecycle_id)
        _non_empty_string("symbol", self.symbol)
        _valid_direction(self.source_direction)
        _plain_non_negative_int("entry_time_ms", self.entry_time_ms)
        _positive_finite_number("entry_price", self.entry_price)
        _plain_non_negative_int("end_time_ms", self.end_time_ms)
        _plain_non_negative_int("planned_snapshot_count", self.planned_snapshot_count)
        if not isinstance(self.planned_snapshot_times_ms, tuple):
            raise TypeError("planned_snapshot_times_ms tuple olmalıdır.")
        if not self.planned_snapshot_times_ms:
            raise ValueError("planned_snapshot_times_ms boş olamaz.")
        for item in self.planned_snapshot_times_ms:
            _plain_non_negative_int("planned snapshot time", item)
            if (item - self.entry_time_ms) % MINUTE_MS != 0:
                raise ValueError("planned snapshot time dakika çözünürlüğüne hizalı olmalıdır.")
        if len(set(self.planned_snapshot_times_ms)) != len(self.planned_snapshot_times_ms):
            raise ValueError("planned snapshot time duplicate içeremez.")
        if tuple(sorted(self.planned_snapshot_times_ms)) != self.planned_snapshot_times_ms:
            raise ValueError("planned snapshot times artan sırada olmalıdır.")
        if self.planned_snapshot_count != len(self.planned_snapshot_times_ms):
            raise ValueError("planned_snapshot_count planned times ile uyuşmuyor.")
        if self.planned_snapshot_times_ms[0] < self.entry_time_ms:
            raise ValueError("planned snapshot entry time öncesinde olamaz.")
        if self.end_time_ms != self.planned_snapshot_times_ms[-1]:
            raise ValueError("end_time_ms son planned snapshot time ile aynı olmalıdır.")

    def to_dict(self) -> dict[str, object]:
        return {
            "lifecycleId": self.lifecycle_id,
            "symbol": self.symbol,
            "sourceDirection": self.source_direction,
            "entryTimeMs": self.entry_time_ms,
            "entryPrice": float(self.entry_price),
            "endTimeMs": self.end_time_ms,
            "plannedSnapshotCount": self.planned_snapshot_count,
            "plannedSnapshotTimesMs": list(self.planned_snapshot_times_ms),
        }


@dataclass(frozen=True, slots=True, init=False)
class PostEntrySnapshotIdentity:
    """Derived path-snapshot identity contract.

    Construction is intentionally factory-only. Use ``build_snapshot_identity``.
    Derived identity/time fields cannot be supplied by normal callers.
    """

    path_snapshot_id: str
    lifecycle_id: str
    symbol: str
    source_direction: str
    entry_time_ms: int
    entry_price: float
    analysis_time_ms: int
    minutes_since_entry: int
    bars_since_entry: int
    is_entry_snapshot: bool

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise TypeError("PostEntrySnapshotIdentity doğrudan oluşturulamaz; build_snapshot_identity() kullanın.")

    def _validate(self) -> None:
        _non_empty_string("path_snapshot_id", self.path_snapshot_id)
        _non_empty_string("lifecycle_id", self.lifecycle_id)
        _non_empty_string("symbol", self.symbol)
        _valid_direction(self.source_direction)
        _plain_non_negative_int("entry_time_ms", self.entry_time_ms)
        _positive_finite_number("entry_price", self.entry_price)
        _plain_non_negative_int("analysis_time_ms", self.analysis_time_ms)
        _plain_non_negative_int("minutes_since_entry", self.minutes_since_entry)
        _plain_non_negative_int("bars_since_entry", self.bars_since_entry)
        if type(self.is_entry_snapshot) is not bool:
            raise TypeError("is_entry_snapshot bool olmalıdır.")

        expected_path_id = f"{self.lifecycle_id}:{self.analysis_time_ms}"
        if self.path_snapshot_id != expected_path_id:
            raise ValueError("path_snapshot_id lifecycle/time contract ile uyuşmuyor.")

        elapsed_ms = self.analysis_time_ms - self.entry_time_ms
        if elapsed_ms < 0:
            raise ValueError("analysis_time_ms entry_time_ms öncesinde olamaz.")
        if elapsed_ms % MINUTE_MS != 0:
            raise ValueError("analysis_time_ms-entry_time_ms dakika çözünürlüğüne hizalı olmalıdır.")
        expected_minutes = elapsed_ms // MINUTE_MS
        if self.minutes_since_entry != expected_minutes:
            raise ValueError("minutes_since_entry elapsed time ile uyuşmuyor.")

        expected_is_entry = self.analysis_time_ms == self.entry_time_ms
        if self.is_entry_snapshot != expected_is_entry:
            raise ValueError("is_entry_snapshot analysis/entry time contract ile uyuşmuyor.")
        if expected_is_entry and self.bars_since_entry != 0:
            raise ValueError("Entry snapshot bars_since_entry=0 olmalıdır.")
        if not expected_is_entry and self.bars_since_entry <= 0:
            raise ValueError("Post-entry snapshot bars_since_entry > 0 olmalıdır.")

    def to_dict(self) -> dict[str, object]:
        return {
            "pathSnapshotId": self.path_snapshot_id,
            "lifecycleId": self.lifecycle_id,
            "symbol": self.symbol,
            "sourceDirection": self.source_direction,
            "entryTimeMs": self.entry_time_ms,
            "entryPrice": float(self.entry_price),
            "analysisTimeMs": self.analysis_time_ms,
            "minutesSinceEntry": self.minutes_since_entry,
            "barsSinceEntry": self.bars_since_entry,
            "isEntrySnapshot": self.is_entry_snapshot,
        }


def _construct_lifecycle_plan(
    *,
    lifecycle_id: str,
    symbol: str,
    source_direction: str,
    entry_time_ms: int,
    entry_price: float,
    end_time_ms: int,
    planned_snapshot_count: int,
    planned_snapshot_times_ms: tuple[int, ...],
) -> PostEntryLifecyclePlan:
    """Internal constructor used only after builder-derived values exist."""
    plan = object.__new__(PostEntryLifecyclePlan)
    object.__setattr__(plan, "lifecycle_id", lifecycle_id)
    object.__setattr__(plan, "symbol", symbol)
    object.__setattr__(plan, "source_direction", source_direction)
    object.__setattr__(plan, "entry_time_ms", entry_time_ms)
    object.__setattr__(plan, "entry_price", entry_price)
    object.__setattr__(plan, "end_time_ms", end_time_ms)
    object.__setattr__(plan, "planned_snapshot_count", planned_snapshot_count)
    object.__setattr__(plan, "planned_snapshot_times_ms", planned_snapshot_times_ms)
    plan._validate()
    return plan


def _construct_snapshot_identity(
    *,
    path_snapshot_id: str,
    lifecycle_id: str,
    symbol: str,
    source_direction: str,
    entry_time_ms: int,
    entry_price: float,
    analysis_time_ms: int,
    minutes_since_entry: int,
    bars_since_entry: int,
    is_entry_snapshot: bool,
) -> PostEntrySnapshotIdentity:
    """Internal constructor used only after builder-derived values exist."""
    identity = object.__new__(PostEntrySnapshotIdentity)
    object.__setattr__(identity, "path_snapshot_id", path_snapshot_id)
    object.__setattr__(identity, "lifecycle_id", lifecycle_id)
    object.__setattr__(identity, "symbol", symbol)
    object.__setattr__(identity, "source_direction", source_direction)
    object.__setattr__(identity, "entry_time_ms", entry_time_ms)
    object.__setattr__(identity, "entry_price", entry_price)
    object.__setattr__(identity, "analysis_time_ms", analysis_time_ms)
    object.__setattr__(identity, "minutes_since_entry", minutes_since_entry)
    object.__setattr__(identity, "bars_since_entry", bars_since_entry)
    object.__setattr__(identity, "is_entry_snapshot", is_entry_snapshot)
    identity._validate()
    return identity


def build_lifecycle_plan(
    lifecycle_id: str,
    symbol: str,
    source_direction: str,
    entry_time_ms: int,
    entry_price: float,
    config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> PostEntryLifecyclePlan:
    if not isinstance(config, PostEntryConfig):
        raise TypeError("config PostEntryConfig olmalıdır.")
    _non_empty_string("lifecycle_id", lifecycle_id)
    _non_empty_string("symbol", symbol)
    _valid_direction(source_direction)
    if source_direction not in config.source_directions:
        raise ValueError("source_direction config.source_directions içinde olmalıdır.")
    _plain_non_negative_int("entry_time_ms", entry_time_ms)
    price = _positive_finite_number("entry_price", entry_price)
    times = planned_snapshot_times_ms(entry_time_ms, config)
    if not times:
        raise ValueError("Config en az bir planned snapshot üretmelidir.")
    expected_end = entry_time_ms + config.horizon_minutes * MINUTE_MS
    if times[-1] != expected_end:
        raise ValueError("Planned snapshot horizon contract bozuk.")
    return _construct_lifecycle_plan(
        lifecycle_id=lifecycle_id,
        symbol=symbol,
        source_direction=source_direction,
        entry_time_ms=entry_time_ms,
        entry_price=price,
        end_time_ms=expected_end,
        planned_snapshot_count=len(times),
        planned_snapshot_times_ms=times,
    )


def build_path_snapshot_id(lifecycle_id: str, analysis_time_ms: int) -> str:
    _non_empty_string("lifecycle_id", lifecycle_id)
    _plain_non_negative_int("analysis_time_ms", analysis_time_ms)
    return f"{lifecycle_id}:{analysis_time_ms}"


def build_snapshot_identity(
    plan: PostEntryLifecyclePlan,
    analysis_time_ms: int,
    config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> PostEntrySnapshotIdentity:
    if not isinstance(plan, PostEntryLifecyclePlan):
        raise TypeError("plan PostEntryLifecyclePlan olmalıdır.")
    if not isinstance(config, PostEntryConfig):
        raise TypeError("config PostEntryConfig olmalıdır.")
    _plain_non_negative_int("analysis_time_ms", analysis_time_ms)
    expected_times = planned_snapshot_times_ms(plan.entry_time_ms, config)
    if plan.source_direction not in config.source_directions:
        raise ValueError("Plan source direction config ile uyumlu değil.")
    if plan.planned_snapshot_times_ms != expected_times or plan.end_time_ms != expected_times[-1]:
        raise ValueError("Plan schedule verilen config ile uyumlu değil.")
    if analysis_time_ms not in plan.planned_snapshot_times_ms:
        raise ValueError("analysis_time_ms planlanmış snapshot zamanlarından biri olmalıdır.")
    elapsed_ms = analysis_time_ms - plan.entry_time_ms
    if elapsed_ms % MINUTE_MS != 0:
        raise ValueError("analysis_time_ms dakika çözünürlüğüne hizalı olmalıdır.")
    minutes = elapsed_ms // MINUTE_MS
    if minutes % config.interval_minutes != 0:
        raise ValueError("analysis_time_ms config interval değerine hizalı değil.")
    bars = minutes // config.interval_minutes
    return _construct_snapshot_identity(
        path_snapshot_id=build_path_snapshot_id(plan.lifecycle_id, analysis_time_ms),
        lifecycle_id=plan.lifecycle_id,
        symbol=plan.symbol,
        source_direction=plan.source_direction,
        entry_time_ms=plan.entry_time_ms,
        entry_price=plan.entry_price,
        analysis_time_ms=analysis_time_ms,
        minutes_since_entry=minutes,
        bars_since_entry=bars,
        is_entry_snapshot=(analysis_time_ms == plan.entry_time_ms),
    )
