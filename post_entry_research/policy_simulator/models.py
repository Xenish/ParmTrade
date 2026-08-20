"""Stage-7 immutable policy observation and decision domain models."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import re
from types import MappingProxyType
from typing import Any, Mapping, Protocol

ACTION_HOLD = "HOLD"
ACTION_EXIT_LONG = "EXIT_LONG"
ACTION_SET_LONG_STOP = "SET_LONG_STOP"
ACTION_CANCEL_LONG_STOP = "CANCEL_LONG_STOP"
ACTION_SET_LONG_TAKE_PROFIT = "SET_LONG_TAKE_PROFIT"
ACTION_TAKE_PARTIAL_LONG = "TAKE_PARTIAL_LONG"
ACTION_ENTER_SHORT = "ENTER_SHORT"
ACTION_EXIT_SHORT = "EXIT_SHORT"
ACTION_SET_SHORT_STOP = "SET_SHORT_STOP"
ACTION_SET_SHORT_TAKE_PROFIT = "SET_SHORT_TAKE_PROFIT"
ACTION_TYPES = (
    ACTION_HOLD, ACTION_EXIT_LONG, ACTION_SET_LONG_STOP, ACTION_CANCEL_LONG_STOP,
    ACTION_SET_LONG_TAKE_PROFIT, ACTION_TAKE_PARTIAL_LONG,
    ACTION_ENTER_SHORT, ACTION_EXIT_SHORT, ACTION_SET_SHORT_STOP,
    ACTION_SET_SHORT_TAKE_PROFIT,
)

CAPABILITY_LONG_ONLY = "LONG_ONLY"
CAPABILITY_LONG_SHORT = "LONG_SHORT"
POLICY_CAPABILITIES = (CAPABILITY_LONG_ONLY, CAPABILITY_LONG_SHORT)

POSITION_LONG = "LONG_OPEN"
POSITION_SHORT = "SHORT_OPEN"
POSITION_FLAT = "FLAT"

RESTING_GENERIC = "NEXT_BAR_OPEN_V1"
RESTING_LEGACY_TPSL = "FIXED_TPSL_LEGACY"


def _finite(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır; bool kabul edilmez.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} finite olmalıdır.")
    if positive and number <= 0:
        raise ValueError(f"{name} > 0 olmalıdır.")
    return number


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, tuple):
        return tuple(_freeze(v) for v in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return deepcopy(value)


def _camel_tokens(key: str) -> list[str]:
    import re
    return [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+", key.replace("_", " "))]


def _forbidden_policy_key(key: str) -> bool:
    tokens = _camel_tokens(key)
    compact = "".join(tokens)
    # Keep legitimate Binance ``futures*`` fields without accidentally allowing
    # futureShort*/futureSomething* label families.  Token-aware distinction:
    # futuresRvol -> ["futures", "rvol"], futureShortMfe -> ["future", "short", ...].
    if tokens and tokens[0] == "futures":
        return False
    forbidden_prefixes = (
        # Generic future/Y families are forbidden regardless of capitalization.
        "future", "remaining", "final", "posttouch", "pretouch", "peaklock", "eventual",
        # Historical Stage6/evaluation families retained for compatibility.
        "shortmfe", "shortmae", "longexitlabel", "fliplabel",
        "shortopportunity", "flipopportunity",
    )
    return any(compact.startswith(prefix) for prefix in forbidden_prefixes)


_CAUSAL_TARGET_GEOMETRY_PATH_RE = re.compile(
    r"^\$\.stage4\.features\."
    r"(?:targetAwareStructure\.targets\.(?:1pct|2pct|3pct|5pct)\.(?:bearishFvg|bearishLiquidityVoid)"
    r"|downsideTargetAwareStructure\.targets\.minus(?:1|2|3|5)pct\.(?:bullishFvg|bullishLiquidityVoid))"
    r"\.levels\[\d+\]\.(?:remainingLower|remainingUpper|remainingDistancePct|remainingDistanceAtr)$"
)
_CAUSAL_MARKET_STRUCTURE_FVG_GEOMETRY_PATH_RE = re.compile(
    r"^\$\.stage4\.marketStructureSummary\.semantic\.(?:15m|1h)\.imbalance\."
    r"nearest(?:Bullish|Bearish)Fvg\."
    r"(?:remainingLower|remainingUpper|remainingPct|remainingDistancePct|remainingDistanceAtr)$"
)


def _is_allowed_causal_target_geometry_path(path: str) -> bool:
    return (
        _CAUSAL_TARGET_GEOMETRY_PATH_RE.fullmatch(path) is not None
        or _CAUSAL_MARKET_STRUCTURE_FVG_GEOMETRY_PATH_RE.fullmatch(path) is not None
    )


def find_policy_observation_leakage(value: Any, path: str = "$") -> tuple[str, ...]:
    bad: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_s = str(key)
            child_path = f"{path}.{key_s}"
            if _forbidden_policy_key(key_s) and not _is_allowed_causal_target_geometry_path(child_path):
                bad.append(child_path)
            bad.extend(find_policy_observation_leakage(child, child_path))
    elif isinstance(value, (list, tuple)):
        for i, child in enumerate(value):
            bad.extend(find_policy_observation_leakage(child, f"{path}[{i}]"))
    return tuple(bad)


@dataclass(frozen=True, slots=True)
class PolicyObservation:
    path_snapshot_id: str
    lifecycle_id: str
    symbol: str
    source_direction: str
    entry_time_ms: int
    entry_price: float
    analysis_time_ms: int
    minutes_since_entry: int
    stage4: Mapping[str, Any]
    stage5: Mapping[str, Any]
    source_resolution: str = "15m"
    feature_cutoff_time_ms: int | None = None
    causal_payload: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    execution_state: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    @classmethod
    def from_source_rows(cls, feature: Mapping, derived: Mapping, *, execution_state: Mapping[str, Any] | None = None) -> "PolicyObservation":
        identity_fields = (
            "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection",
            "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry",
        )
        for field_name in identity_fields:
            if feature.get(field_name) != derived.get(field_name):
                raise ValueError(f"PolicyObservation Stage4/5 identity mismatch: {field_name}")
        stage4 = {
            "latestClosed15mBar": deepcopy(feature.get("latestClosed15mBar")),
            "features": deepcopy(feature.get("features")),
            "thresholdMembership": deepcopy(feature.get("thresholdMembership")),
            "scannerEligibilityAtTime": deepcopy(feature.get("scannerEligibilityAtTime")),
            "marketStructureSummary": deepcopy(feature.get("marketStructureSummary")),
            "dataQuality": feature.get("dataQuality"),
            "qualityByFamily": deepcopy(feature.get("qualityByFamily")),
            "missingFeatures": deepcopy(feature.get("missingFeatures")),
            "qualityReasons": deepcopy(feature.get("qualityReasons")),
        }
        stage5 = {
            "currentReturnPct": derived.get("currentReturnPct"),
            "runningState": deepcopy(derived.get("runningState")),
            "deltas": deepcopy(derived.get("deltas")),
            "transitions": deepcopy(derived.get("transitions")),
            "temporalMarketPhase": deepcopy(derived.get("temporalMarketPhase")),
            "derivedQuality": deepcopy(derived.get("derivedQuality")),
            "dataQuality": derived.get("dataQuality"),
            "missingDerivedFeatures": deepcopy(derived.get("missingDerivedFeatures")),
        }
        execution = deepcopy(dict(execution_state or {}))
        leakage = find_policy_observation_leakage({"stage4": stage4, "stage5": stage5, "executionState": execution})
        if leakage:
            raise ValueError("PolicyObservation future-label leakage: " + ", ".join(leakage))
        cutoff = int(feature.get("featureCutoffTimeMs", feature["analysisTimeMs"]))
        if cutoff > int(feature["analysisTimeMs"]):
            raise ValueError("PolicyObservation featureCutoffTimeMs gelecekte olamaz.")
        return cls(
            path_snapshot_id=str(feature["pathSnapshotId"]),
            lifecycle_id=str(feature["lifecycleId"]),
            symbol=str(feature["symbol"]),
            source_direction=str(feature["sourceDirection"]),
            entry_time_ms=int(feature["entryTimeMs"]),
            entry_price=_finite(feature["entryPrice"], "entryPrice", positive=True),
            analysis_time_ms=int(feature["analysisTimeMs"]),
            minutes_since_entry=int(feature["minutesSinceEntry"]),
            stage4=_freeze(stage4), stage5=_freeze(stage5), source_resolution="15m",
            feature_cutoff_time_ms=cutoff,
            causal_payload=_freeze({}), execution_state=_freeze(execution),
        )

    @classmethod
    def from_causal_payload(cls, payload: Mapping[str, Any], *, source_resolution: str,
                            source_observation_id: str, execution_state: Mapping[str, Any] | None = None) -> "PolicyObservation":
        if not isinstance(payload, Mapping):
            raise TypeError("causal payload mapping olmalıdır.")
        for key in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice", "analysisTimeMs"):
            if payload.get(key) is None:
                raise ValueError(f"causal payload {key} zorunludur.")
        if not isinstance(source_resolution, str) or not source_resolution.strip():
            raise ValueError("source_resolution non-empty str olmalıdır.")
        if not isinstance(source_observation_id, str) or not source_observation_id.strip():
            raise ValueError("source_observation_id non-empty str olmalıdır.")
        minutes = payload.get("minutesSinceEntry")
        if minutes is None:
            minutes = (int(payload["analysisTimeMs"]) - int(payload["entryTimeMs"])) // 60_000
        execution = deepcopy(dict(execution_state or {}))
        causal = deepcopy(dict(payload))
        cutoff = int(payload.get("featureCutoffTimeMs", payload["analysisTimeMs"]))
        if cutoff > int(payload["analysisTimeMs"]):
            raise ValueError("causal payload featureCutoffTimeMs gelecekte olamaz.")
        leakage = find_policy_observation_leakage({"causalPayload": causal, "executionState": execution})
        if leakage:
            raise ValueError("PolicyObservation future-label leakage: " + ", ".join(leakage))
        return cls(
            path_snapshot_id=source_observation_id, lifecycle_id=str(payload["lifecycleId"]),
            symbol=str(payload["symbol"]), source_direction=str(payload["sourceDirection"]),
            entry_time_ms=int(payload["entryTimeMs"]), entry_price=_finite(payload["entryPrice"], "entryPrice", positive=True),
            analysis_time_ms=int(payload["analysisTimeMs"]), minutes_since_entry=int(minutes),
            stage4=_freeze({}), stage5=_freeze({}), source_resolution=source_resolution,
            feature_cutoff_time_ms=cutoff, causal_payload=_freeze(causal), execution_state=_freeze(execution),
        )

    def with_execution_state(self, execution_state: Mapping[str, Any]) -> "PolicyObservation":
        execution = deepcopy(dict(execution_state))
        leakage = find_policy_observation_leakage(execution)
        if leakage:
            raise ValueError("PolicyObservation execution-state leakage: " + ", ".join(leakage))
        return replace(self, execution_state=_freeze(execution))

    def to_dict(self) -> dict[str, Any]:
        return {
            "pathSnapshotId": self.path_snapshot_id,
            "lifecycleId": self.lifecycle_id,
            "symbol": self.symbol,
            "sourceDirection": self.source_direction,
            "entryTimeMs": self.entry_time_ms,
            "entryPrice": self.entry_price,
            "analysisTimeMs": self.analysis_time_ms,
            "minutesSinceEntry": self.minutes_since_entry,
            "sourceResolution": self.source_resolution,
            "featureCutoffTimeMs": self.feature_cutoff_time_ms,
            "stage4": _thaw(self.stage4),
            "stage5": _thaw(self.stage5),
            "causalPayload": _thaw(self.causal_payload),
            "executionState": _thaw(self.execution_state),
        }


@dataclass(frozen=True, slots=True)
class PolicyAction:
    type: str
    price: float | None = None
    fraction: float | None = None
    requested_order_id: str | None = None

    def __post_init__(self) -> None:
        if self.type not in ACTION_TYPES:
            raise ValueError(f"Geçersiz policy action type: {self.type}")
        needs_price = self.type in {
            ACTION_SET_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT,
            ACTION_SET_SHORT_STOP, ACTION_SET_SHORT_TAKE_PROFIT,
        }
        needs_fraction = self.type == ACTION_TAKE_PARTIAL_LONG
        needs_order_id = self.type == ACTION_CANCEL_LONG_STOP
        if needs_price:
            _finite(self.price, "action.price", positive=True)
        elif self.price is not None:
            raise ValueError(f"{self.type} price kabul etmez.")
        if needs_fraction:
            value = _finite(self.fraction, "action.fraction", positive=True)
            if value > 1.0:
                raise ValueError("partial fraction <= 1 olmalıdır.")
        elif self.fraction is not None:
            raise ValueError(f"{self.type} fraction kabul etmez.")
        if needs_order_id:
            if not isinstance(self.requested_order_id, str) or not self.requested_order_id.strip():
                raise ValueError("CANCEL_LONG_STOP requested_order_id non-empty str gerektirir.")
        elif self.requested_order_id is not None:
            raise ValueError(f"{self.type} requested_order_id kabul etmez.")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PolicyAction":
        if not isinstance(value, Mapping):
            raise TypeError("PolicyAction payload mapping olmalıdır.")
        allowed = {"type", "price", "fraction", "requestedOrderId"}
        if set(value) - allowed:
            raise ValueError("PolicyAction unknown field içeriyor.")
        return cls(
            type=value.get("type"), price=value.get("price"), fraction=value.get("fraction"),
            requested_order_id=value.get("requestedOrderId"),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = {"type": self.type}
        if self.price is not None:
            payload["price"] = float(self.price)
        if self.fraction is not None:
            payload["fraction"] = float(self.fraction)
        if self.requested_order_id is not None:
            payload["requestedOrderId"] = self.requested_order_id
        return payload


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    policy_id: str
    path_snapshot_id: str
    analysis_time_ms: int
    actions: tuple[PolicyAction, ...]
    reason_codes: tuple[str, ...] = ()
    policy_metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.policy_id, str) or not self.policy_id.strip():
            raise ValueError("policy_id non-empty str olmalıdır.")
        if not isinstance(self.path_snapshot_id, str) or not self.path_snapshot_id.strip():
            raise ValueError("path_snapshot_id non-empty str olmalıdır.")
        if isinstance(self.analysis_time_ms, bool) or not isinstance(self.analysis_time_ms, int):
            raise TypeError("analysis_time_ms int olmalıdır.")
        if not isinstance(self.actions, tuple) or not self.actions:
            raise ValueError("actions non-empty tuple olmalıdır.")
        if any(not isinstance(action, PolicyAction) for action in self.actions):
            raise TypeError("actions yalnız PolicyAction içermelidir.")
        if any(not isinstance(code, str) or not code.strip() for code in self.reason_codes):
            raise ValueError("reason_codes non-empty str olmalıdır.")
        if self.policy_metadata is not None and not isinstance(self.policy_metadata, Mapping):
            raise TypeError("policy_metadata mapping/null olmalıdır.")
        json.dumps(self.to_dict(), sort_keys=True, allow_nan=False)

    @property
    def decision_id(self) -> str:
        raw = f"{self.policy_id}|{self.path_snapshot_id}|{self.analysis_time_ms}".encode()
        return "DEC:" + hashlib.sha256(raw).hexdigest()[:24]

    def to_dict(self) -> dict[str, Any]:
        return {
            "decisionId": self.decision_id,
            "policyId": self.policy_id,
            "pathSnapshotId": self.path_snapshot_id,
            "analysisTimeMs": self.analysis_time_ms,
            "actions": [action.to_dict() for action in self.actions],
            "reasonCodes": list(self.reason_codes),
            "policyMetadata": deepcopy(dict(self.policy_metadata or {})),
        }


class ResearchPolicy(Protocol):
    policy_id: str
    policy_version: str
    capability: str

    @property
    def policy_config(self) -> Mapping[str, Any]: ...

    def initialize(self, entry_observation: PolicyObservation) -> Any: ...

    def decide(self, observation: PolicyObservation, state: Any) -> PolicyDecision: ...


def validate_policy_decision_structure(decision: PolicyDecision) -> None:
    actions = list(decision.actions)
    types = [a.type for a in actions]
    if ACTION_HOLD in types and len(types) != 1:
        raise ValueError("HOLD başka action ile birlikte kullanılamaz.")
    if len([x for x in types if x == ACTION_SET_LONG_STOP]) > 1:
        raise ValueError("Aynı decision'da duplicate SET_LONG_STOP yasak.")
    if len([x for x in types if x == ACTION_CANCEL_LONG_STOP]) > 1:
        raise ValueError("Aynı decision'da duplicate CANCEL_LONG_STOP yasak.")
    if ACTION_CANCEL_LONG_STOP in types and len(types) != 1:
        raise ValueError("CANCEL_LONG_STOP Phase6 V1'de tek action olmalıdır.")
    if len([x for x in types if x == ACTION_SET_LONG_TAKE_PROFIT]) > 1:
        raise ValueError("Aynı decision'da duplicate SET_LONG_TAKE_PROFIT yasak.")
    if len([x for x in types if x == ACTION_SET_SHORT_STOP]) > 1:
        raise ValueError("Aynı decision'da duplicate SET_SHORT_STOP yasak.")
    if len([x for x in types if x == ACTION_SET_SHORT_TAKE_PROFIT]) > 1:
        raise ValueError("Aynı decision'da duplicate SET_SHORT_TAKE_PROFIT yasak.")
    if ACTION_EXIT_LONG in types and ACTION_TAKE_PARTIAL_LONG in types:
        raise ValueError("EXIT_LONG + TAKE_PARTIAL_LONG aynı decision'da yasak.")
    if ACTION_EXIT_LONG in types and ACTION_ENTER_SHORT in types:
        raise ValueError("Same-decision LONG→SHORT instant flip yasak.")
    if ACTION_EXIT_LONG in types and any(t in types for t in (ACTION_SET_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT)):
        raise ValueError("Full LONG exit ile LONG resting-order update aynı decision'da yasak.")
    if ACTION_EXIT_SHORT in types and any(t in types for t in (ACTION_SET_SHORT_STOP, ACTION_SET_SHORT_TAKE_PROFIT)):
        raise ValueError("Full SHORT exit ile SHORT resting-order update aynı decision'da yasak.")


def canonical_policy_config_hash(policy: ResearchPolicy) -> str:
    payload = {
        "policyId": policy.policy_id,
        "policyVersion": policy.policy_version,
        "capability": policy.capability,
        "config": dict(policy.policy_config),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


__all__ = [name for name in globals() if name.startswith("ACTION_") or name.startswith("CAPABILITY_") or name.startswith("POSITION_")]
__all__ += [
    "RESTING_GENERIC", "RESTING_LEGACY_TPSL", "PolicyObservation", "PolicyAction",
    "PolicyDecision", "ResearchPolicy", "validate_policy_decision_structure",
    "canonical_policy_config_hash", "find_policy_observation_leakage",
]
