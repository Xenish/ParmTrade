from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True, slots=True)
class MarketStructureResearchConfig:
    """Versioned, decision-neutral Market Structure research settings."""

    historical_structure_context_enabled: bool = True
    macro_structure_memory_enabled: bool = True
    role_lifecycle_research_enabled: bool = True
    shadow_directional_v2_enabled: bool = True
    historical_level_registry_enabled: bool = True

    # V0 keeps 15m local structure recent-only.  The extended historical
    # registry below is deliberately 1h-only; this horizon must not be read as
    # extended 15m S/R coverage.
    recent_structure_lookback_days: int = 30
    macro_1h_max_lookback_days: int = 180
    historical_level_registry_1h_lookback_days: int = 180
    macro_4h_history_policy: str = (
        "FROM_LISTING_WHEN_KNOWN_ELSE_LONGEST_AVAILABLE_POSITIVE_ONLY"
    )
    historical_min_coverage_days: int = 180
    suppressed_level_max_distance_pct: float = 3.0

    def __post_init__(self) -> None:
        for name in (
            "recent_structure_lookback_days",
            "macro_1h_max_lookback_days",
            "historical_level_registry_1h_lookback_days",
            "historical_min_coverage_days",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} pozitif olmalıdır.")
        if self.suppressed_level_max_distance_pct < 0:
            raise ValueError("suppressed_level_max_distance_pct negatif olamaz.")

    @property
    def any_enabled(self) -> bool:
        return any((
            self.historical_structure_context_enabled,
            self.macro_structure_memory_enabled,
            self.role_lifecycle_research_enabled,
            self.shadow_directional_v2_enabled,
            self.historical_level_registry_enabled,
        ))

    @property
    def extended_history_enabled(self) -> bool:
        return bool(
            self.historical_structure_context_enabled
            or self.macro_structure_memory_enabled
            or self.historical_level_registry_enabled
        )

    @property
    def extended_1h_lookback_days(self) -> int:
        """Largest enabled 1h research horizon.

        Macro coverage and the Historical Level Registry are independent
        consumers.  Acquisition must satisfy both without allowing either
        policy to shorten the other's point-in-time input.
        """

        horizons: list[int] = []
        if (
            self.historical_structure_context_enabled
            or self.macro_structure_memory_enabled
        ):
            horizons.append(self.macro_1h_max_lookback_days)
        if self.historical_level_registry_enabled:
            horizons.append(self.historical_level_registry_1h_lookback_days)
        return max(horizons, default=self.macro_1h_max_lookback_days)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def config_hash(self) -> str:
        payload = json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


DEFAULT_RESEARCH_CONFIG = MarketStructureResearchConfig()
DISABLED_RESEARCH_CONFIG = MarketStructureResearchConfig(
    historical_structure_context_enabled=False,
    macro_structure_memory_enabled=False,
    role_lifecycle_research_enabled=False,
    shadow_directional_v2_enabled=False,
    historical_level_registry_enabled=False,
)
