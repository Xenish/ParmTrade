"""Stage-7 baseline and scripted research policies.

This module MUST remain future-label independent. Policies only receive PolicyObservation
(Stage4+Stage5 current/causal data) and opaque policy state.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from types import MappingProxyType
from typing import Any, Mapping

import tp_sl

from .models import (
    ACTION_HOLD, ACTION_SET_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT,
    CAPABILITY_LONG_ONLY, CAPABILITY_LONG_SHORT,
    PolicyAction, PolicyDecision, PolicyObservation,
)


def _decision(policy_id: str, observation: PolicyObservation, actions: tuple[PolicyAction, ...], *reasons: str, metadata=None) -> PolicyDecision:
    return PolicyDecision(
        policy_id=policy_id,
        path_snapshot_id=observation.path_snapshot_id,
        analysis_time_ms=observation.analysis_time_ms,
        actions=actions,
        reason_codes=tuple(reasons),
        policy_metadata=deepcopy(dict(metadata or {})),
    )


@dataclass(frozen=True, slots=True)
class NoOpPolicy:
    policy_id: str = "NO_OP_V1"
    policy_version: str = "1.0"
    capability: str = CAPABILITY_LONG_ONLY

    @property
    def policy_config(self) -> Mapping[str, Any]:
        return {}

    def initialize(self, entry_observation: PolicyObservation) -> dict[str, Any]:
        return {"initializedAtMs": entry_observation.analysis_time_ms}

    def decide(self, observation: PolicyObservation, state: Any) -> PolicyDecision:
        return _decision(self.policy_id, observation, (PolicyAction(ACTION_HOLD),), "NO_OP")


@dataclass(frozen=True, slots=True)
class FixedTpSlPolicyAdapter:
    """Adapter that initializes legacy TP/SL levels without reading future candles."""
    scenario: Mapping[str, Any]
    ambiguous_policy: str = tp_sl.DEFAULT_AMBIGUOUS_POLICY
    policy_id: str = "FIXED_TPSL_PARITY_V1"
    policy_version: str = "1.0"
    capability: str = CAPABILITY_LONG_ONLY

    def __post_init__(self) -> None:
        scenario = deepcopy(dict(self.scenario))
        allowed = {"scenarioId", "basis", "takeProfitValue", "stopLossValue", "timeStopMinutes", "maxHoldingMinutes"}
        unknown = set(scenario) - allowed
        if unknown:
            raise ValueError(f"Fixed TP/SL scenario unknown key: {sorted(unknown)}")
        required = {"basis", "takeProfitValue", "stopLossValue", "maxHoldingMinutes"}
        if not required.issubset(scenario):
            raise ValueError(f"Fixed TP/SL scenario missing: {sorted(required-set(scenario))}")
        if self.ambiguous_policy not in tp_sl.AMBIGUOUS_POLICIES:
            raise ValueError("Geçersiz legacy ambiguous policy.")
        # Validate scenario numerics through the existing pure level helper at dummy entry.
        atr = 1.0 if scenario.get("basis") == tp_sl.SCENARIO_BASIS_ATR else None
        tp_sl.price_levels_for_scenario(100.0, tp_sl.LONG, scenario, atr_value=atr)
        max_hold = scenario.get("maxHoldingMinutes")
        if isinstance(max_hold, bool) or not isinstance(max_hold, int) or max_hold <= 0:
            raise ValueError("maxHoldingMinutes pozitif int olmalıdır.")
        time_stop = scenario.get("timeStopMinutes")
        if time_stop is not None:
            if isinstance(time_stop, bool) or not isinstance(time_stop, int) or time_stop <= 0 or time_stop > max_hold:
                raise ValueError("timeStopMinutes geçersiz.")
        # JSON contract / no NaN.
        json.dumps(scenario, sort_keys=True, allow_nan=False)
        # Frozen dataclass alone does not freeze a caller-owned dict. Detach and
        # expose an immutable mapping so config/hash/levels cannot drift later.
        object.__setattr__(self, "scenario", MappingProxyType(scenario))

    @property
    def policy_config(self) -> Mapping[str, Any]:
        return {"scenario": deepcopy(dict(self.scenario)), "ambiguousPolicy": self.ambiguous_policy}

    @property
    def resting_execution_mode(self) -> str:
        return "FIXED_TPSL_LEGACY"

    @property
    def legacy_max_holding_minutes(self) -> int:
        return int(self.scenario["maxHoldingMinutes"])

    @property
    def legacy_time_stop_minutes(self) -> int | None:
        value = self.scenario.get("timeStopMinutes")
        return None if value is None else int(value)

    @property
    def track_end_exit_reason(self) -> str:
        # Legacy simulate_tp_sl max-hold behavior at 240m.
        return tp_sl.EXIT_MAX_HOLD_REACHED

    def initialize(self, entry_observation: PolicyObservation) -> dict[str, Any]:
        features = entry_observation.stage4["features"]
        atr = features.get("smaAtr14_1h") if isinstance(features, Mapping) else None
        tp_price, sl_price = tp_sl.price_levels_for_scenario(
            entry_observation.entry_price, tp_sl.LONG, dict(self.scenario), atr_value=atr,
        )
        return {
            "takeProfitPrice": tp_price,
            "stopLossPrice": sl_price,
            "initialOrdersQueued": False,
        }

    def decide(self, observation: PolicyObservation, state: Any) -> PolicyDecision:
        if not state.get("initialOrdersQueued"):
            state["initialOrdersQueued"] = True
            return _decision(
                self.policy_id, observation,
                (
                    PolicyAction(ACTION_SET_LONG_STOP, price=float(state["stopLossPrice"])),
                    PolicyAction(ACTION_SET_LONG_TAKE_PROFIT, price=float(state["takeProfitPrice"])),
                ),
                "FIXED_TPSL_INITIALIZATION",
                metadata={"basis": self.scenario.get("basis")},
            )
        return _decision(self.policy_id, observation, (PolicyAction(ACTION_HOLD),), "FIXED_TPSL_HOLD")


class ScriptedPolicy:
    """Deterministic execution-semantic test helper."""
    policy_version = "1.0-test"

    def __init__(self, actions_by_analysis_time: Mapping[int, tuple[PolicyAction, ...] | list[PolicyAction]], *,
                 policy_id: str = "SCRIPTED_TEST_POLICY", capability: str = CAPABILITY_LONG_ONLY) -> None:
        if capability not in (CAPABILITY_LONG_ONLY, CAPABILITY_LONG_SHORT):
            raise ValueError("Geçersiz scripted policy capability.")
        self.policy_id = policy_id
        self.capability = capability
        normalized: dict[int, tuple[PolicyAction, ...]] = {}
        for key, actions in actions_by_analysis_time.items():
            if isinstance(key, bool) or not isinstance(key, int):
                raise TypeError("Scripted action time int olmalıdır.")
            if not isinstance(actions, (tuple, list)) or not actions:
                raise ValueError("Scripted action list non-empty olmalıdır.")
            normalized[int(key)] = tuple(actions)
        self._actions = normalized

    @property
    def policy_config(self) -> Mapping[str, Any]:
        return {
            "actionsByAnalysisTime": {
                str(key): [action.to_dict() for action in actions]
                for key, actions in sorted(self._actions.items())
            }
        }

    def initialize(self, entry_observation: PolicyObservation) -> dict[str, Any]:
        return {"decisionCount": 0}

    def decide(self, observation: PolicyObservation, state: Any) -> PolicyDecision:
        state["decisionCount"] = int(state.get("decisionCount", 0)) + 1
        actions = self._actions.get(observation.analysis_time_ms, (PolicyAction(ACTION_HOLD),))
        reason = "TEST_SCRIPTED_ACTION" if observation.analysis_time_ms in self._actions else "TEST_SCRIPTED_HOLD"
        return _decision(self.policy_id, observation, actions, reason)


__all__ = ["NoOpPolicy", "FixedTpSlPolicyAdapter", "ScriptedPolicy"]
