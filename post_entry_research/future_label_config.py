"""Versioned deterministic configuration for Stage-6 future research labels."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math

from .config import DEFAULT_POST_ENTRY_CONFIG, PostEntryConfig

POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION = "1.1"
POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION = "1.1-research"
DEFAULT_FUTURE_LABEL_HORIZONS_MINUTES = (15, 30, 60, 120, 240)
DEFAULT_FUTURE_LABEL_THRESHOLDS_PCT = (1.0, 2.0, 3.0)


class PostEntryFutureLabelSourceScheduleMismatch(ValueError):
    """Raised when Stage-6 config would resample/misinterpret the Stage-4/5 source schedule."""


def validate_future_label_source_schedule(
    config: "PostEntryFutureLabelConfig",
    source_config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> None:
    """Bind Stage-6 label math to the current Stage-4/5 observation schedule.

    Stage-6 interval/tracked horizon are source metadata, not resampling knobs.
    Until schedule/version metadata is persisted explicitly in Stage-4/5 artifacts,
    only the project's frozen default schedule is supported.
    """
    if not isinstance(config, PostEntryFutureLabelConfig):
        raise TypeError("config PostEntryFutureLabelConfig olmalıdır.")
    if not isinstance(source_config, PostEntryConfig):
        raise TypeError("source_config PostEntryConfig olmalıdır.")
    if (
        config.interval_minutes != source_config.interval_minutes
        or config.tracked_horizon_minutes != source_config.horizon_minutes
    ):
        raise PostEntryFutureLabelSourceScheduleMismatch(
            "Stage6 source schedule uyuşmuyor: "
            f"label={config.interval_minutes}m/{config.tracked_horizon_minutes}m, "
            f"source={source_config.interval_minutes}m/{source_config.horizon_minutes}m. "
            "Sessiz resampling desteklenmiyor."
        )


@dataclass(frozen=True, slots=True)
class PostEntryFutureLabelConfig:
    interval_minutes: int = 15
    tracked_horizon_minutes: int = 240
    horizons_minutes: tuple[int, ...] = DEFAULT_FUTURE_LABEL_HORIZONS_MINUTES
    thresholds_pct: tuple[float, ...] = DEFAULT_FUTURE_LABEL_THRESHOLDS_PCT

    def __post_init__(self) -> None:
        if isinstance(self.interval_minutes, bool) or not isinstance(self.interval_minutes, int):
            raise TypeError("interval_minutes int olmalıdır; bool kabul edilmez.")
        if isinstance(self.tracked_horizon_minutes, bool) or not isinstance(self.tracked_horizon_minutes, int):
            raise TypeError("tracked_horizon_minutes int olmalıdır; bool kabul edilmez.")
        if self.interval_minutes <= 0 or self.tracked_horizon_minutes <= 0:
            raise ValueError("interval/tracked horizon pozitif olmalıdır.")
        if self.tracked_horizon_minutes % self.interval_minutes != 0:
            raise ValueError("tracked_horizon_minutes interval_minutes katı olmalıdır.")
        if not isinstance(self.horizons_minutes, tuple) or not self.horizons_minutes:
            raise TypeError("horizons_minutes non-empty tuple olmalıdır.")
        if tuple(sorted(self.horizons_minutes)) != self.horizons_minutes or len(set(self.horizons_minutes)) != len(self.horizons_minutes):
            raise ValueError("horizons_minutes unique ve artan olmalıdır.")
        for value in self.horizons_minutes:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise TypeError("future horizon pozitif int olmalıdır.")
            if value % self.interval_minutes != 0:
                raise ValueError("future horizon interval_minutes katı olmalıdır.")
        if not isinstance(self.thresholds_pct, tuple) or not self.thresholds_pct:
            raise TypeError("thresholds_pct non-empty tuple olmalıdır.")
        normalized: list[float] = []
        for value in self.thresholds_pct:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError("future threshold numeric olmalıdır; bool kabul edilmez.")
            numeric = float(value)
            if not math.isfinite(numeric) or not (numeric > 0.0):
                raise ValueError("future threshold finite ve > 0 olmalıdır.")
            normalized.append(numeric)
        if normalized != sorted(normalized) or len(set(normalized)) != len(normalized):
            raise ValueError("thresholds_pct unique ve artan olmalıdır.")

    def to_dict(self) -> dict[str, object]:
        return {
            "intervalMinutes": self.interval_minutes,
            "trackedHorizonMinutes": self.tracked_horizon_minutes,
            "horizonsMinutes": list(self.horizons_minutes),
            "thresholdsPct": [float(x) for x in self.thresholds_pct],
        }


DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG = PostEntryFutureLabelConfig()


def post_entry_future_label_config_hash(config: PostEntryFutureLabelConfig) -> str:
    if not isinstance(config, PostEntryFutureLabelConfig):
        raise TypeError("config PostEntryFutureLabelConfig olmalıdır.")
    canonical = json.dumps(
        config.to_dict(), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()

# PHASE 3 canonical lifecycle outcome contract. These are research-only Y labels
# and deliberately do not alter the frozen Stage-6 per-snapshot defaults above.
CANONICAL_OUTCOME_SCHEMA_VERSION = "1.0"
CANONICAL_OUTCOME_ENGINE_VERSION = "1.0-research"
CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION = "1.0"
CANONICAL_OUTCOME_HORIZONS_MINUTES = (15, 30, 60, 120, 180, 240)
CANONICAL_OUTCOME_MFE_THRESHOLDS_PCT = (1.0, 2.0, 3.0, 5.0)
CANONICAL_OUTCOME_MAE_THRESHOLDS_PCT = (1.0, 2.0, 3.0, 5.0, 10.0)
CANONICAL_OUTCOME_BARRIER_FAMILIES = (
    ("TP2_SL2", 2.0, 2.0, "TP2_FIRST", "SL2_FIRST"),
    ("TP3_SL3", 3.0, 3.0, "TP3_FIRST", "SL3_FIRST"),
)
