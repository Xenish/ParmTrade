"""Stage-7 deterministic policy-simulation configuration."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math

from ..config import DEFAULT_POST_ENTRY_CONFIG, PostEntryConfig

POST_ENTRY_POLICY_SCHEMA_VERSION = "1.0"
POST_ENTRY_POLICY_ENGINE_VERSION = "1.0-research"
POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION = POST_ENTRY_POLICY_SCHEMA_VERSION
POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION = POST_ENTRY_POLICY_ENGINE_VERSION
POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION = "1.1"
POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION = "1.1-research"
POLICY_EXECUTION_CONFIG_VERSION = "1.0"

EXECUTION_NEXT_BAR_OPEN = "NEXT_BAR_OPEN_V1"
AMBIGUITY_CONSERVATIVE = "CONSERVATIVE"
AMBIGUITY_OPTIMISTIC = "OPTIMISTIC"
AMBIGUITY_EXCLUDE = "EXCLUDE"
AMBIGUITY_POLICIES = (
    AMBIGUITY_CONSERVATIVE,
    AMBIGUITY_OPTIMISTIC,
    AMBIGUITY_EXCLUDE,
)
COST_ZERO = "ZERO"
COST_FIXED_BPS = "FIXED_BPS"
COST_MODELS = (COST_ZERO, COST_FIXED_BPS)


class PostEntryPolicySourceScheduleMismatch(ValueError):
    """Raised when Stage-7 would resample the frozen Stage-4 source schedule."""


def _plain_int(value: object, name: str, *, positive: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} int olmalıdır; bool kabul edilmez.")
    if positive and value <= 0:
        raise ValueError(f"{name} pozitif olmalıdır.")
    return value


def _finite_non_negative(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır; bool kabul edilmez.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} finite ve >= 0 olmalıdır.")
    return numeric


@dataclass(frozen=True, slots=True)
class PolicySimulationConfig:
    source_interval_minutes: int = 15
    tracked_horizon_minutes: int = 240
    execution_mode: str = EXECUTION_NEXT_BAR_OPEN
    ambiguity_policy: str = AMBIGUITY_CONSERVATIVE
    allow_partials: bool = True
    allow_short: bool = False
    cost_model: str = COST_ZERO
    entry_bps: float = 0.0
    exit_bps: float = 0.0

    def __post_init__(self) -> None:
        _plain_int(self.source_interval_minutes, "source_interval_minutes", positive=True)
        _plain_int(self.tracked_horizon_minutes, "tracked_horizon_minutes", positive=True)
        if self.tracked_horizon_minutes % self.source_interval_minutes != 0:
            raise ValueError("tracked_horizon_minutes source_interval_minutes katı olmalıdır.")
        if self.execution_mode != EXECUTION_NEXT_BAR_OPEN:
            raise ValueError(f"Desteklenmeyen execution_mode: {self.execution_mode}")
        if self.ambiguity_policy not in AMBIGUITY_POLICIES:
            raise ValueError(f"Geçersiz ambiguity_policy: {self.ambiguity_policy}")
        if type(self.allow_partials) is not bool or type(self.allow_short) is not bool:
            raise TypeError("allow_partials/allow_short bool olmalıdır.")
        if self.cost_model not in COST_MODELS:
            raise ValueError(f"Geçersiz cost_model: {self.cost_model}")
        _finite_non_negative(self.entry_bps, "entry_bps")
        _finite_non_negative(self.exit_bps, "exit_bps")
        if self.cost_model == COST_ZERO and (float(self.entry_bps) != 0.0 or float(self.exit_bps) != 0.0):
            raise ValueError("ZERO cost model entry_bps/exit_bps = 0 gerektirir.")

    def to_dict(self) -> dict[str, object]:
        return {
            "sourceIntervalMinutes": self.source_interval_minutes,
            "trackedHorizonMinutes": self.tracked_horizon_minutes,
            "executionMode": self.execution_mode,
            "ambiguityPolicy": self.ambiguity_policy,
            "allowPartials": self.allow_partials,
            "allowShort": self.allow_short,
            "costModel": self.cost_model,
            "entryBps": float(self.entry_bps),
            "exitBps": float(self.exit_bps),
            "executionConfigVersion": POLICY_EXECUTION_CONFIG_VERSION,
        }


DEFAULT_POLICY_SIMULATION_CONFIG = PolicySimulationConfig()


def validate_policy_source_schedule(
    config: PolicySimulationConfig,
    source_config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> None:
    if not isinstance(config, PolicySimulationConfig):
        raise TypeError("config PolicySimulationConfig olmalıdır.")
    if not isinstance(source_config, PostEntryConfig):
        raise TypeError("source_config PostEntryConfig olmalıdır.")
    if (
        config.source_interval_minutes != source_config.interval_minutes
        or config.tracked_horizon_minutes != source_config.horizon_minutes
    ):
        raise PostEntryPolicySourceScheduleMismatch(
            "Stage7 source schedule uyuşmuyor: "
            f"sim={config.source_interval_minutes}m/{config.tracked_horizon_minutes}m, "
            f"source={source_config.interval_minutes}m/{source_config.horizon_minutes}m. "
            "Sessiz resampling desteklenmiyor."
        )


def policy_execution_config_hash(config: PolicySimulationConfig) -> str:
    if not isinstance(config, PolicySimulationConfig):
        raise TypeError("config PolicySimulationConfig olmalıdır.")
    payload = json.dumps(
        config.to_dict(), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "POST_ENTRY_POLICY_SCHEMA_VERSION", "POST_ENTRY_POLICY_ENGINE_VERSION",
    "POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION", "POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION",
    "POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION", "POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION",
    "POLICY_EXECUTION_CONFIG_VERSION", "EXECUTION_NEXT_BAR_OPEN",
    "AMBIGUITY_CONSERVATIVE", "AMBIGUITY_OPTIMISTIC", "AMBIGUITY_EXCLUDE",
    "COST_ZERO", "COST_FIXED_BPS", "PolicySimulationConfig",
    "DEFAULT_POLICY_SIMULATION_CONFIG", "PostEntryPolicySourceScheduleMismatch",
    "validate_policy_source_schedule", "policy_execution_config_hash",
]
