"""Frozen defaults and canonical serialization for Stage-8."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping

POST_ENTRY_ANALYSIS_SCHEMA_VERSION = "1.0"
POST_ENTRY_ANALYSIS_ENGINE_VERSION = "1.0-research"
STAGE7B_RECONCILIATION_VERSION = "1.0"
DEFAULT_EMBARGO_MINUTES = 240
DEFAULT_MIN_LIFECYCLE_SUPPORT = 30
DEFAULT_MIN_POSITIVE_COUNT = 10
DEFAULT_MIN_NEGATIVE_COUNT = 10
DEFAULT_BOOTSTRAP_RESAMPLES = 2000
DEFAULT_CONFIDENCE_LEVEL = 0.95


def canonical_json(value: Mapping[str, Any] | list[Any] | tuple[Any, ...]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def stable_hash(value: Mapping[str, Any] | list[Any] | tuple[Any, ...]) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class AnalysisConfig:
    embargo_minutes: int = DEFAULT_EMBARGO_MINUTES
    min_lifecycle_support: int = DEFAULT_MIN_LIFECYCLE_SUPPORT
    min_positive_count: int = DEFAULT_MIN_POSITIVE_COUNT
    min_negative_count: int = DEFAULT_MIN_NEGATIVE_COUNT
    bootstrap_resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES
    confidence_level: float = DEFAULT_CONFIDENCE_LEVEL
    weighting: str = "LIFECYCLE_EQUAL"

    def __post_init__(self) -> None:
        if any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in (
            self.embargo_minutes, self.min_lifecycle_support, self.min_positive_count,
            self.min_negative_count, self.bootstrap_resamples,
        )):
            raise ValueError("Analysis integer limits positive int olmalıdır.")
        if self.weighting not in {"LIFECYCLE_EQUAL", "SNAPSHOT_EQUAL", "SYMBOL_EQUAL"}:
            raise ValueError("Geçersiz Stage8 weighting.")
        if not 0.0 < float(self.confidence_level) < 1.0:
            raise ValueError("confidence_level (0,1) olmalıdır.")

    def to_dict(self) -> dict[str, object]:
        return {
            "embargoMinutes": self.embargo_minutes,
            "minLifecycleSupport": self.min_lifecycle_support,
            "minPositiveCount": self.min_positive_count,
            "minNegativeCount": self.min_negative_count,
            "bootstrapResamples": self.bootstrap_resamples,
            "confidenceLevel": self.confidence_level,
            "weighting": self.weighting,
        }
