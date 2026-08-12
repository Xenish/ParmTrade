"""Versioned deterministic configuration for Stage-5 derived post-entry research."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

POST_ENTRY_DERIVED_SCHEMA_VERSION = "1.3"
POST_ENTRY_DERIVED_ENGINE_VERSION = "1.3-shadow"
DEFAULT_DELTA_WINDOWS_MINUTES = (15, 30, 60)


@dataclass(frozen=True, slots=True)
class PostEntryDerivedConfig:
    interval_minutes: int = 15
    delta_windows_minutes: tuple[int, ...] = DEFAULT_DELTA_WINDOWS_MINUTES

    def __post_init__(self) -> None:
        if isinstance(self.interval_minutes, bool) or not isinstance(self.interval_minutes, int):
            raise TypeError("interval_minutes int olmalıdır; bool kabul edilmez.")
        if self.interval_minutes <= 0:
            raise ValueError("interval_minutes > 0 olmalıdır.")
        windows = self.delta_windows_minutes
        if not isinstance(windows, tuple) or not windows:
            raise TypeError("delta_windows_minutes non-empty tuple olmalıdır.")
        if len(set(windows)) != len(windows):
            raise ValueError("delta_windows_minutes duplicate içeremez.")
        if tuple(sorted(windows)) != windows:
            raise ValueError("delta_windows_minutes artan sırada olmalıdır.")
        for value in windows:
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError("delta window int olmalıdır; bool kabul edilmez.")
            if value <= 0 or value % self.interval_minutes != 0:
                raise ValueError("delta window pozitif ve interval_minutes katı olmalıdır.")

    def to_dict(self) -> dict[str, object]:
        return {
            "intervalMinutes": self.interval_minutes,
            "deltaWindowsMinutes": list(self.delta_windows_minutes),
        }


DEFAULT_POST_ENTRY_DERIVED_CONFIG = PostEntryDerivedConfig()


def post_entry_derived_config_hash(config: PostEntryDerivedConfig) -> str:
    if not isinstance(config, PostEntryDerivedConfig):
        raise TypeError("config PostEntryDerivedConfig olmalıdır.")
    canonical = json.dumps(
        config.to_dict(), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
