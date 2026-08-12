from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class TimeframeConfig:
    """Research defaults, not trading truths."""

    required_history_bars: int
    atr_period: int = 14
    pivot_left: int = 2
    pivot_right: int = 2
    zone_half_width_atr: float = 0.10
    merge_distance_atr: float = 0.25
    break_clearance_atr: float = 0.0
    reaction_min_atr: float = 0.50
    fvg_min_width_atr: float = 0.10
    fvg_rvol_lookback: int = 20
    # Operational proximity radius for RELEVANT vs DORMANT. This is not a
    # quality score and does not invalidate old imbalances.
    imbalance_relevance_distance_atr: float = 3.0

    def __post_init__(self) -> None:
        positive_ints = {
            "required_history_bars": self.required_history_bars,
            "atr_period": self.atr_period,
            "pivot_left": self.pivot_left,
            "pivot_right": self.pivot_right,
            "fvg_rvol_lookback": self.fvg_rvol_lookback,
        }
        for name, value in positive_ints.items():
            if value <= 0:
                raise ValueError(f"{name} pozitif olmalıdır.")
        non_negative = {
            "zone_half_width_atr": self.zone_half_width_atr,
            "merge_distance_atr": self.merge_distance_atr,
            "break_clearance_atr": self.break_clearance_atr,
            "reaction_min_atr": self.reaction_min_atr,
            "fvg_min_width_atr": self.fvg_min_width_atr,
            "imbalance_relevance_distance_atr": self.imbalance_relevance_distance_atr,
        }
        for name, value in non_negative.items():
            if value < 0:
                raise ValueError(f"{name} negatif olamaz.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TimeframeConfig":
        return cls(**data)


@dataclass(frozen=True, slots=True)
class MarketStructureConfig:
    timeframe_15m: TimeframeConfig = field(
        default_factory=lambda: TimeframeConfig(required_history_bars=192)
    )
    timeframe_1h: TimeframeConfig = field(
        default_factory=lambda: TimeframeConfig(required_history_bars=168)
    )

    def for_timeframe(self, timeframe: str) -> TimeframeConfig:
        if timeframe == "15m":
            return self.timeframe_15m
        if timeframe == "1h":
            return self.timeframe_1h
        raise ValueError(f"Desteklenmeyen timeframe: {timeframe}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "15m": self.timeframe_15m.to_dict(),
            "1h": self.timeframe_1h.to_dict(),
        }

    def config_hash(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MarketStructureConfig":
        tf15 = data.get("15m") or data.get("timeframe_15m") or data.get("timeframe15m")
        tf1h = data.get("1h") or data.get("timeframe_1h") or data.get("timeframe1h")
        return cls(
            timeframe_15m=TimeframeConfig.from_dict(tf15) if tf15 else TimeframeConfig(required_history_bars=192),
            timeframe_1h=TimeframeConfig.from_dict(tf1h) if tf1h else TimeframeConfig(required_history_bars=168),
        )
