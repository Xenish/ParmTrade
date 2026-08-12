"""Pure configuration and schedule-planning helpers for post-entry research."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

MINUTE_MS = 60_000
_VALID_DIRECTIONS = frozenset({"LONG", "SHORT"})


def _require_plain_int(name: str, value: object, *, positive: bool = False, non_negative: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} int olmalıdır; bool kabul edilmez.")
    if positive and value <= 0:
        raise ValueError(f"{name} pozitif olmalıdır.")
    if non_negative and value < 0:
        raise ValueError(f"{name} negatif olamaz.")
    return value


@dataclass(frozen=True, slots=True)
class PostEntryConfig:
    """Immutable Stage-1 contract for a post-entry snapshot schedule."""

    enabled: bool = True
    interval_minutes: int = 15
    horizon_minutes: int = 240
    include_entry_snapshot: bool = True
    source_directions: tuple[str, ...] = ("LONG",)

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise TypeError("enabled bool olmalıdır.")
        if type(self.include_entry_snapshot) is not bool:
            raise TypeError("include_entry_snapshot bool olmalıdır.")
        _require_plain_int("interval_minutes", self.interval_minutes, positive=True)
        _require_plain_int("horizon_minutes", self.horizon_minutes, positive=True)
        if self.horizon_minutes % self.interval_minutes != 0:
            raise ValueError("horizon_minutes interval_minutes değerine tam bölünmelidir.")
        if not isinstance(self.source_directions, tuple):
            raise TypeError("source_directions immutable tuple olmalıdır.")
        if not self.source_directions:
            raise ValueError("source_directions boş olamaz.")
        if any(not isinstance(direction, str) or not direction for direction in self.source_directions):
            raise TypeError("source_directions yalnız non-empty string içermelidir.")
        if len(set(self.source_directions)) != len(self.source_directions):
            raise ValueError("source_directions duplicate içeremez.")
        unknown = [direction for direction in self.source_directions if direction not in _VALID_DIRECTIONS]
        if unknown:
            raise ValueError(f"Geçersiz source direction: {', '.join(unknown)}")

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "intervalMinutes": self.interval_minutes,
            "horizonMinutes": self.horizon_minutes,
            "includeEntrySnapshot": self.include_entry_snapshot,
            "sourceDirections": list(self.source_directions),
        }


DEFAULT_POST_ENTRY_CONFIG = PostEntryConfig()


def post_entry_config_hash(config: PostEntryConfig) -> str:
    if not isinstance(config, PostEntryConfig):
        raise TypeError("config PostEntryConfig olmalıdır.")
    canonical = json.dumps(
        config.to_dict(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def planned_snapshot_offsets_minutes(config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG) -> tuple[int, ...]:
    if not isinstance(config, PostEntryConfig):
        raise TypeError("config PostEntryConfig olmalıdır.")
    start = 0 if config.include_entry_snapshot else config.interval_minutes
    return tuple(range(start, config.horizon_minutes + 1, config.interval_minutes))


def planned_snapshot_times_ms(
    entry_time_ms: int,
    config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> tuple[int, ...]:
    _require_plain_int("entry_time_ms", entry_time_ms, non_negative=True)
    return tuple(
        entry_time_ms + offset * MINUTE_MS
        for offset in planned_snapshot_offsets_minutes(config)
    )
