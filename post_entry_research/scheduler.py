"""Pure Stage-3 due-obligation and tail-planning helpers."""
from __future__ import annotations

from dataclasses import dataclass

from .models import PostEntrySnapshotIdentity, build_snapshot_identity
from .tracker import (
    PostEntryTrackerRepository, PostEntryTrackerState,
    TRACKER_ACTIVE, TRACKER_COMPLETED, TRACKER_INCOMPLETE,
)


def _plain_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} int olmalıdır; bool kabul edilmez.")
    if value < 0:
        raise ValueError(f"{name} negatif olamaz.")
    return value


@dataclass(frozen=True, slots=True, init=False)
class PostEntryDueSnapshot:
    identity: PostEntrySnapshotIdentity

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise TypeError("PostEntryDueSnapshot doğrudan oluşturulamaz; scheduler kullanın.")

    @classmethod
    def from_identity(cls, identity: PostEntrySnapshotIdentity) -> "PostEntryDueSnapshot":
        if not isinstance(identity, PostEntrySnapshotIdentity):
            raise TypeError("identity PostEntrySnapshotIdentity olmalıdır.")
        obj = object.__new__(cls)
        object.__setattr__(obj, "identity", identity)
        return obj

    @property
    def lifecycle_id(self) -> str: return self.identity.lifecycle_id
    @property
    def symbol(self) -> str: return self.identity.symbol
    @property
    def source_direction(self) -> str: return self.identity.source_direction
    @property
    def analysis_time_ms(self) -> int: return self.identity.analysis_time_ms
    @property
    def path_snapshot_id(self) -> str: return self.identity.path_snapshot_id
    @property
    def entry_time_ms(self) -> int: return self.identity.entry_time_ms
    @property
    def entry_price(self) -> float: return self.identity.entry_price
    @property
    def minutes_since_entry(self) -> int: return self.identity.minutes_since_entry
    @property
    def bars_since_entry(self) -> int: return self.identity.bars_since_entry

    def to_dict(self) -> dict[str, object]:
        return self.identity.to_dict()


def get_due_snapshot_obligations(
    repository: PostEntryTrackerRepository,
    as_of_time_ms: int,
) -> tuple[PostEntryDueSnapshot, ...]:
    if not isinstance(repository, PostEntryTrackerRepository):
        raise TypeError("repository PostEntryTrackerRepository olmalıdır.")
    _plain_non_negative_int("as_of_time_ms", as_of_time_ms)
    obligations: list[PostEntryDueSnapshot] = []
    for tracker in repository.all():
        if tracker.status != TRACKER_ACTIVE:
            continue
        for planned_time in tracker.pending_snapshot_times_ms:
            if planned_time > as_of_time_ms:
                break
            identity = build_snapshot_identity(
                tracker.plan, planned_time, repository.config
            )
            obligations.append(PostEntryDueSnapshot.from_identity(identity))
    obligations.sort(key=lambda item: (
        item.analysis_time_ms, item.symbol, item.lifecycle_id
    ))
    return tuple(obligations)


def group_due_obligations_by_symbol_and_time(
    obligations: tuple[PostEntryDueSnapshot, ...] | list[PostEntryDueSnapshot],
) -> tuple[tuple[str, int, tuple[PostEntryDueSnapshot, ...]], ...]:
    grouped: dict[tuple[str, int], list[PostEntryDueSnapshot]] = {}
    for obligation in obligations:
        if not isinstance(obligation, PostEntryDueSnapshot):
            raise TypeError("obligations yalnız PostEntryDueSnapshot içermelidir.")
        grouped.setdefault((obligation.symbol, obligation.analysis_time_ms), []).append(obligation)
    output = []
    for (symbol, analysis_time), items in sorted(grouped.items(), key=lambda item: (item[0][1], item[0][0])):
        items.sort(key=lambda item: item.lifecycle_id)
        output.append((symbol, analysis_time, tuple(items)))
    return tuple(output)


def required_tail_replay_end_ms(
    repository: PostEntryTrackerRepository,
    scan_end_ms: int,
) -> int | None:
    if not isinstance(repository, PostEntryTrackerRepository):
        raise TypeError("repository PostEntryTrackerRepository olmalıdır.")
    _plain_non_negative_int("scan_end_ms", scan_end_ms)
    ends = [
        tracker.end_time_ms for tracker in repository.all()
        if tracker.status == TRACKER_ACTIVE and tracker.end_time_ms > scan_end_ms
    ]
    return max(ends) if ends else None


def get_tracking_summary(
    repository: PostEntryTrackerRepository,
    *,
    as_of_time_ms: int | None = None,
    scan_end_ms: int | None = None,
) -> dict[str, object]:
    trackers = repository.all()
    active = sum(item.status == TRACKER_ACTIVE for item in trackers)
    completed = sum(item.status == TRACKER_COMPLETED for item in trackers)
    incomplete = sum(item.status == TRACKER_INCOMPLETE for item in trackers)
    due = () if as_of_time_ms is None else get_due_snapshot_obligations(repository, as_of_time_ms)
    tail_end = None if scan_end_ms is None else required_tail_replay_end_ms(repository, scan_end_ms)
    return {
        "trackerCount": len(trackers),
        "active": active,
        "completed": completed,
        "incomplete": incomplete,
        "dueObligationCount": len(due),
        "tailReplayRequired": tail_end is not None,
        "tailReplayUntilMs": tail_end,
    }
