"""Causal deterministic Stage-7 policy execution replay.

Important: this module is intentionally Stage-6 independent. It consumes only Stage-4
current-time feature rows and Stage-5 causal derived rows.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
from typing import Any, Mapping, Sequence

import tp_sl

from ..collector import validate_post_entry_feature_record
from ..config import MINUTE_MS, DEFAULT_POST_ENTRY_CONFIG, planned_snapshot_times_ms
from ..derived import validate_lifecycle_derived_sequence, validate_post_entry_derived_record
from .config import (
    AMBIGUITY_CONSERVATIVE, AMBIGUITY_EXCLUDE, AMBIGUITY_OPTIMISTIC,
    DEFAULT_POLICY_SIMULATION_CONFIG, PolicySimulationConfig,
    POST_ENTRY_POLICY_ENGINE_VERSION, POST_ENTRY_POLICY_SCHEMA_VERSION,
    POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION, POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION,
    POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION, POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION,
    validate_policy_source_schedule, policy_execution_config_hash,
)
from .models import (
    ACTION_ENTER_SHORT, ACTION_EXIT_LONG, ACTION_EXIT_SHORT, ACTION_HOLD,
    ACTION_CANCEL_LONG_STOP, ACTION_SET_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT, ACTION_SET_SHORT_STOP,
    ACTION_SET_SHORT_TAKE_PROFIT, ACTION_TAKE_PARTIAL_LONG,
    CAPABILITY_LONG_ONLY, CAPABILITY_LONG_SHORT,
    POSITION_FLAT, POSITION_LONG, POSITION_SHORT,
    RESTING_GENERIC, RESTING_LEGACY_TPSL,
    PolicyAction, PolicyDecision, PolicyObservation, ResearchPolicy,
    canonical_policy_config_hash, find_policy_observation_leakage, validate_policy_decision_structure,
)

EVENT_POSITION_OPENED = "POSITION_OPENED"
EVENT_POLICY_DECISION = "POLICY_DECISION"
EVENT_ORDER_UPDATED = "ORDER_UPDATED"
EVENT_ORDER_CANCELLED = "ORDER_CANCELLED"
EVENT_MARKET_EXIT = "MARKET_EXIT"
EVENT_PARTIAL_EXIT = "PARTIAL_EXIT"
EVENT_TAKE_PROFIT_HIT = "TAKE_PROFIT_HIT"
EVENT_STOP_LOSS_HIT = "STOP_LOSS_HIT"
EVENT_FORCED_TRACK_END_CLOSE = "FORCED_TRACK_END_CLOSE"
EVENT_POSITION_CLOSED = "POSITION_CLOSED"
EVENT_TYPES = {
    EVENT_POSITION_OPENED, EVENT_POLICY_DECISION, EVENT_ORDER_UPDATED, EVENT_ORDER_CANCELLED,
    EVENT_MARKET_EXIT, EVENT_PARTIAL_EXIT, EVENT_TAKE_PROFIT_HIT,
    EVENT_STOP_LOSS_HIT, EVENT_FORCED_TRACK_END_CLOSE, EVENT_POSITION_CLOSED,
}

EXIT_TRACK_END_FORCE_CLOSE = "TRACK_END_FORCE_CLOSE"
EXIT_POLICY_MARKET = "POLICY_MARKET_EXIT"
EXIT_POLICY_PARTIAL_COMPLETE = "POLICY_PARTIAL_COMPLETED_POSITION"
EXIT_SHORT_POLICY_MARKET = "POLICY_SHORT_MARKET_EXIT"
EXECUTION_VALIDATION_NOT_REPLAYED_1M = "NOT_REPLAYED_1M"
EXECUTION_VALIDATION_MIXED_SOURCE_V3 = "MIXED_SOURCE_V3"
SOURCE_SCHEDULE_LEGACY_15M = "LEGACY_STAGE4_15M"
SOURCE_SCHEDULE_MICRO_V3 = "MICRO_EXECUTION_SCHEDULE_V3"
SIM_COMPLETE = "COMPLETE"
SIM_PARTIAL = "PARTIAL"
SIM_FAILED = "FAILED"


class PolicySimulationError(RuntimeError):
    pass


class PolicySourceIntegrityError(PolicySimulationError):
    pass


def _finite(value: object, name: str, *, positive: bool = False, non_negative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır; bool kabul edilmez.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} finite olmalıdır.")
    if positive and number <= 0:
        raise ValueError(f"{name} > 0 olmalıdır.")
    if non_negative and number < 0:
        raise ValueError(f"{name} >= 0 olmalıdır.")
    return number


def _canonical_json(value: Mapping) -> str:
    return json.dumps(dict(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _identity_match(feature: Mapping, derived: Mapping) -> None:
    keys = (
        "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection",
        "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry",
    )
    for key in keys:
        if feature.get(key) != derived.get(key):
            raise PolicySourceIntegrityError(f"Stage4/5 identity mismatch: {key}")


def validate_policy_source_lifecycle(
    feature_rows: Sequence[Mapping], derived_rows: Sequence[Mapping],
    *, config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG,
) -> None:
    validate_policy_source_schedule(config)
    if not isinstance(feature_rows, Sequence) or not isinstance(derived_rows, Sequence):
        raise TypeError("feature_rows/derived_rows sequence olmalıdır.")
    if len(feature_rows) != len(derived_rows):
        raise PolicySourceIntegrityError("Stage4/5 source row count uyuşmuyor.")
    expected_count = config.tracked_horizon_minutes // config.source_interval_minutes + 1
    if len(feature_rows) != expected_count:
        raise PolicySourceIntegrityError(
            f"UNSIMULATABLE_SOURCE_PATH: {expected_count} snapshot bekleniyordu, {len(feature_rows)} bulundu."
        )
    for feature, derived in zip(feature_rows, derived_rows):
        validate_post_entry_feature_record(feature)
        validate_post_entry_derived_record(derived)
        _identity_match(feature, derived)
    validate_lifecycle_derived_sequence(list(derived_rows))
    lifecycle_ids = {row["lifecycleId"] for row in feature_rows}
    if len(lifecycle_ids) != 1:
        raise PolicySourceIntegrityError("Tek simulation lifecycle source gerektirir.")
    times = [row["analysisTimeMs"] for row in feature_rows]
    if times != sorted(times) or len(set(times)) != len(times):
        raise PolicySourceIntegrityError("Stage7 source analysisTime unique/ascending olmalıdır.")
    entry_time = int(feature_rows[0]["entryTimeMs"])
    expected_times = list(planned_snapshot_times_ms(entry_time, DEFAULT_POST_ENTRY_CONFIG))
    if times != expected_times:
        raise PolicySourceIntegrityError("UNSIMULATABLE_SOURCE_PATH: Stage4 schedule eksik/farklı.")
    if int(feature_rows[0]["analysisTimeMs"]) != entry_time or int(feature_rows[0]["minutesSinceEntry"]) != 0:
        raise PolicySourceIntegrityError("İlk Stage7 source row T0 entry anchor olmalıdır.")
    for index in range(1, len(feature_rows)):
        row = feature_rows[index]
        prev = feature_rows[index - 1]
        bar = row.get("latestClosed15mBar")
        if not isinstance(bar, Mapping):
            raise PolicySourceIntegrityError("Post-entry source bar yok.")
        for key in ("openTimeMs", "closeTimeMs", "open", "high", "low", "close"):
            if bar.get(key) is None:
                raise PolicySourceIntegrityError(f"UNSIMULATABLE_SOURCE_PATH: post-entry bar {key} eksik.")
        if int(bar["openTimeMs"]) != int(prev["analysisTimeMs"]):
            raise PolicySourceIntegrityError("Post-entry bar openTime previous analysisTime ile eşleşmiyor.")
        if int(bar["closeTimeMs"]) + 1 != int(row["analysisTimeMs"]):
            raise PolicySourceIntegrityError("Post-entry bar closeTime current analysisTime ile eşleşmiyor.")
        for key in ("open", "high", "low", "close"):
            _finite(bar[key], f"bar.{key}", positive=True)


@dataclass
class _Order:
    price: float
    origin_path_snapshot_id: str
    execution_mode: str
    order_id: str
    origin_decision_id: str
    action_id: str


def deterministic_action_id(decision_id: str, action_index: int) -> str:
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise ValueError("decision_id non-empty str olmalıdır.")
    if isinstance(action_index, bool) or not isinstance(action_index, int) or action_index < 0:
        raise ValueError("action_index non-negative int olmalıdır.")
    return f"{decision_id}:A{action_index:02d}"


def deterministic_order_id(lifecycle_id: str, decision_id: str, action_index: int, order_type: str,
                           *, simulation_id: str | None = None) -> str:
    """Deterministic resting-order identity.

    Phase-6 extended identity is simulation-scoped so distinct policy/config simulations
    can never share a bare order ID.  The optional legacy branch preserves the historical
    helper contract for callers that explicitly omit ``simulation_id``; authoritative
    producer/replay paths always pass the durable simulation ID.
    """
    import hashlib
    if not isinstance(lifecycle_id, str) or not lifecycle_id.strip():
        raise ValueError("lifecycle_id non-empty str olmalıdır.")
    if not isinstance(order_type, str) or not order_type.strip():
        raise ValueError("order_type non-empty str olmalıdır.")
    action_id = deterministic_action_id(decision_id, action_index)
    if simulation_id is None:
        raw = f"{lifecycle_id}|{action_id}|{order_type}".encode("utf-8")
    else:
        if not isinstance(simulation_id, str) or not simulation_id.strip():
            raise ValueError("simulation_id non-empty str olmalıdır.")
        raw = f"{simulation_id}|{lifecycle_id}|{action_id}|{order_type}".encode("utf-8")
    return "ORD:" + hashlib.sha256(raw).hexdigest()[:24]


def _effective_source_provenance(source_observation_id: str | None, source_resolution: str | None) -> dict[str, str]:
    """Canonical source identity used by activation-time durable events."""
    if not isinstance(source_observation_id, str) or not source_observation_id.strip():
        raise PolicySimulationError("effective source observation identity non-empty str olmalıdır.")
    if source_resolution not in {"1m", "5m", "15m"}:
        raise PolicySimulationError("effective source resolution 1m/5m/15m olmalıdır.")
    return {
        "effectiveSourceObservationId": source_observation_id,
        "sourceResolution": source_resolution,
    }


def _execution_state_projection(state: "_EngineState") -> dict[str, Any]:
    stop = state.active_stop if state.position_state == POSITION_LONG else None
    return {
        "positionState": state.position_state,
        "activeLongStopOrderId": None if stop is None else stop.order_id,
        "activeLongStopPrice": None if stop is None else float(stop.price),
        "activeLongStopOriginDecisionId": None if stop is None else stop.origin_decision_id,
    }


@dataclass
class _EngineState:
    lifecycle_id: str = ""
    position_state: str = POSITION_LONG
    remaining_fraction: float = 1.0
    long_entry_price: float = 0.0
    long_entry_time_ms: int = 0
    short_entry_price: float | None = None
    short_entry_time_ms: int | None = None
    active_stop: _Order | None = None
    active_take_profit: _Order | None = None
    realized_gross: float = 0.0
    execution_cost_pct: float = 0.0
    max_position_fraction: float = 1.0
    last_execution_at_ms: int | None = None
    exit_time_ms: int | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    raw_exit_reason: str | None = None
    ambiguous_both_hit: bool = False
    evaluation_anchor_path_snapshot_id: str | None = None
    long_closed: bool = False
    short_opened: bool = False
    short_closed: bool = False
    excluded_from_statistics: bool = False
    leg_summaries: list[dict[str, Any]] = field(default_factory=list)
    current_leg_realized: float = 0.0


class _EventLog:
    def __init__(self, simulation_id: str, *, extended_contract: bool = False) -> None:
        self.simulation_id = simulation_id
        self.schema_version = POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION if extended_contract else POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION
        self.engine_version = POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION if extended_contract else POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION
        self.events: list[dict[str, Any]] = []

    @property
    def extended_contract(self) -> bool:
        return self.schema_version == POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION

    def upgrade_contract(self) -> None:
        if self.extended_contract:
            return
        self.schema_version = POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION
        self.engine_version = POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION
        for event in self.events:
            event["schemaVersion"] = self.schema_version
            event["engineVersion"] = self.engine_version
            if event.get("eventType") == EVENT_POLICY_DECISION and isinstance(event.get("metadata"), Mapping):
                meta = dict(event["metadata"])
                meta.setdefault("sourceObservationId", event.get("pathSnapshotId"))
                meta.setdefault("sourceResolution", "15m")
                meta.setdefault("featureCutoffTimeMs", event.get("decisionObservedAtMs"))
                event["metadata"] = meta

    def add(self, event_type: str, event_time_ms: int, *, path_snapshot_id: str | None,
            decision_observed_at_ms: int | None = None, execution_time_ms: int | None = None,
            before: str | None = None, after: str | None = None, side: str | None = None,
            price: float | None = None, fraction: float | None = None,
            remaining_fraction: float | None = None, reason: str | None = None,
            metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"Geçersiz Stage7 event type: {event_type}")
        seq = len(self.events)
        event = {
            "schemaVersion": self.schema_version,
            "engineVersion": self.engine_version,
            "eventId": f"{self.simulation_id}:{seq:04d}",
            "simulationId": self.simulation_id,
            "sequence": seq,
            "eventType": event_type,
            "eventTimeMs": int(event_time_ms),
            "pathSnapshotId": path_snapshot_id,
            "decisionObservedAtMs": decision_observed_at_ms,
            "executionTimeMs": execution_time_ms,
            "positionStateBefore": before,
            "positionStateAfter": after,
            "side": side,
            "price": float(price) if price is not None else None,
            "fraction": float(fraction) if fraction is not None else None,
            "remainingFraction": float(remaining_fraction) if remaining_fraction is not None else None,
            "reason": reason,
            "metadata": deepcopy(dict(metadata or {})),
        }
        validate_policy_event_record(event)
        self.events.append(event)
        return event


def _return_pct(entry: float, exit_price: float, side: str) -> float:
    if side == "LONG":
        return (exit_price / entry - 1.0) * 100.0
    return (entry - exit_price) / entry * 100.0


def _exit_cost(config: PolicySimulationConfig, fraction: float) -> float:
    if config.cost_model == "ZERO":
        return 0.0
    return float(config.exit_bps) / 100.0 * fraction


def _entry_cost(config: PolicySimulationConfig, fraction: float) -> float:
    if config.cost_model == "ZERO":
        return 0.0
    return float(config.entry_bps) / 100.0 * fraction


def _close_fraction(state: _EngineState, *, side: str, fraction: float, price: float,
                    execution_time_ms: int, reason: str, anchor_path_id: str,
                    config: PolicySimulationConfig) -> float:
    if fraction <= 0 or fraction > state.remaining_fraction + 1e-12:
        raise PolicySimulationError("Close fraction remaining position ile uyumsuz.")
    entry = state.long_entry_price if side == "LONG" else state.short_entry_price
    if entry is None:
        raise PolicySimulationError("Position entry price yok.")
    component = fraction * _return_pct(float(entry), price, side)
    state.realized_gross += component
    state.current_leg_realized += component
    state.execution_cost_pct += _exit_cost(config, fraction)
    state.remaining_fraction = max(0.0, state.remaining_fraction - fraction)
    state.last_execution_at_ms = execution_time_ms
    state.exit_time_ms = execution_time_ms
    state.exit_price = price
    state.exit_reason = reason
    if state.raw_exit_reason is None:
        state.raw_exit_reason = reason
    state.evaluation_anchor_path_snapshot_id = anchor_path_id
    if state.remaining_fraction <= 1e-12:
        state.remaining_fraction = 0.0
        state.position_state = POSITION_FLAT
        state.active_stop = None
        state.active_take_profit = None
        state.leg_summaries.append({
            "side": side,
            "entryPrice": float(entry),
            "entryTimeMs": state.long_entry_time_ms if side == "LONG" else state.short_entry_time_ms,
            "exitPrice": float(price),
            "exitTimeMs": int(execution_time_ms),
            "exitReason": reason,
            "grossReturnContributionPct": state.current_leg_realized,
        })
        state.current_leg_realized = 0.0
        if side == "LONG":
            state.long_closed = True
        else:
            state.short_closed = True
    return component


def _decision_valid_for_state(decision: PolicyDecision, state: _EngineState, policy: ResearchPolicy,
                              config: PolicySimulationConfig) -> None:
    try:
        validate_policy_decision_structure(decision)
    except (TypeError, ValueError) as error:
        raise PolicySimulationError(str(error)) from error
    types = [action.type for action in decision.actions]
    if getattr(policy, "capability", None) not in (CAPABILITY_LONG_ONLY, CAPABILITY_LONG_SHORT):
        raise PolicySimulationError("Policy capability geçersiz.")
    short_types = {ACTION_ENTER_SHORT, ACTION_EXIT_SHORT, ACTION_SET_SHORT_STOP, ACTION_SET_SHORT_TAKE_PROFIT}
    if any(t in short_types for t in types):
        if policy.capability != CAPABILITY_LONG_SHORT or not config.allow_short:
            raise PolicySimulationError("UNSUPPORTED_STAGE7_V1: SHORT action için LONG_SHORT + allow_short gerekir.")
    for action in decision.actions:
        if action.type == ACTION_HOLD:
            continue
        if action.type in (ACTION_EXIT_LONG, ACTION_SET_LONG_STOP, ACTION_CANCEL_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT, ACTION_TAKE_PARTIAL_LONG):
            if state.position_state != POSITION_LONG:
                raise PolicySimulationError(f"{action.type} LONG_OPEN gerektirir.")
        if action.type == ACTION_CANCEL_LONG_STOP:
            if state.active_stop is None:
                raise PolicySimulationError("CANCEL_LONG_STOP active LONG stop gerektirir.")
            if action.requested_order_id != state.active_stop.order_id:
                raise PolicySimulationError("CANCEL_LONG_STOP requestedOrderId activeStop.orderId ile uyuşmuyor.")
        if action.type == ACTION_TAKE_PARTIAL_LONG:
            if not config.allow_partials:
                raise PolicySimulationError("Partial action execution config tarafından disabled.")
            if action.fraction is None or action.fraction > state.remaining_fraction + 1e-12:
                raise PolicySimulationError("Partial fraction remaining position'ı aşamaz.")
        if action.type == ACTION_ENTER_SHORT:
            if state.position_state != POSITION_FLAT:
                raise PolicySimulationError("ENTER_SHORT FLAT state gerektirir.")
            if not state.long_closed:
                raise PolicySimulationError("ENTER_SHORT için önce LONG leg kapanmış olmalıdır.")
            if state.short_opened:
                raise PolicySimulationError("Stage7 v1 SHORT re-entry desteklemez.")
        if action.type in (ACTION_EXIT_SHORT, ACTION_SET_SHORT_STOP, ACTION_SET_SHORT_TAKE_PROFIT):
            if state.position_state != POSITION_SHORT:
                raise PolicySimulationError(f"{action.type} SHORT_OPEN gerektirir.")


def _order_execution_mode(policy: ResearchPolicy) -> str:
    mode = getattr(policy, "resting_execution_mode", RESTING_GENERIC)
    if mode not in {RESTING_GENERIC, RESTING_LEGACY_TPSL}:
        raise PolicySimulationError("Policy resting execution mode geçersiz.")
    return mode


def _resolve_ambiguous(config: PolicySimulationConfig, policy: ResearchPolicy) -> str:
    policy_value = getattr(policy, "ambiguous_policy", None)
    return policy_value if policy_value in tp_sl.AMBIGUOUS_POLICIES else config.ambiguity_policy


def _close_event(log: _EventLog, state: _EngineState, *, event_type: str, side: str, price: float,
                 fraction: float, reason: str, path_id: str, decision_time: int | None,
                 execution_time: int, config: PolicySimulationConfig, metadata: Mapping[str, Any] | None = None) -> None:
    before = state.position_state
    _close_fraction(state, side=side, fraction=fraction, price=price,
                    execution_time_ms=execution_time, reason=reason,
                    anchor_path_id=path_id, config=config)
    log.add(event_type, execution_time, path_snapshot_id=path_id,
            decision_observed_at_ms=decision_time, execution_time_ms=execution_time,
            before=before, after=state.position_state, side=side, price=price,
            fraction=fraction, remaining_fraction=state.remaining_fraction, reason=reason, metadata=metadata)
    if state.position_state == POSITION_FLAT:
        log.add(EVENT_POSITION_CLOSED, execution_time, path_snapshot_id=path_id,
                decision_observed_at_ms=decision_time, execution_time_ms=execution_time,
                before=before, after=POSITION_FLAT, side=side, price=price,
                fraction=0.0, remaining_fraction=0.0, reason=reason)


def _execute_queued_actions(decision: PolicyDecision | None, *, bar: Mapping, state: _EngineState,
                            policy: ResearchPolicy, config: PolicySimulationConfig, log: _EventLog,
                            effective_source_observation_id: str | None = None,
                            source_resolution: str | None = None) -> bool:
    """Execute previous decision at current bar open. Returns True if position closed by market action."""
    if decision is None:
        return False
    open_price = _finite(bar["open"], "bar.open", positive=True)
    open_time = int(bar["openTimeMs"])
    path_id = decision.path_snapshot_id
    decision_time = decision.analysis_time_ms
    types = [a.type for a in decision.actions]
    # Market-size executions first.
    for action in decision.actions:
        if action.type == ACTION_EXIT_LONG:
            fraction = state.remaining_fraction
            _close_event(log, state, event_type=EVENT_MARKET_EXIT, side="LONG", price=open_price,
                         fraction=fraction, reason=EXIT_POLICY_MARKET, path_id=path_id,
                         decision_time=decision_time, execution_time=open_time, config=config)
            return True
        if action.type == ACTION_TAKE_PARTIAL_LONG:
            fraction = float(action.fraction)
            closes = abs(fraction - state.remaining_fraction) <= 1e-12
            reason = EXIT_POLICY_PARTIAL_COMPLETE if closes else "POLICY_PARTIAL_EXIT"
            before = state.position_state
            _close_fraction(state, side="LONG", fraction=fraction, price=open_price,
                            execution_time_ms=open_time, reason=reason,
                            anchor_path_id=path_id, config=config)
            log.add(EVENT_PARTIAL_EXIT, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=before, after=state.position_state, side="LONG", price=open_price,
                    fraction=fraction, remaining_fraction=state.remaining_fraction, reason=reason)
            if state.position_state == POSITION_FLAT:
                log.add(EVENT_POSITION_CLOSED, open_time, path_snapshot_id=path_id,
                        decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                        before=before, after=POSITION_FLAT, side="LONG", price=open_price,
                        fraction=0.0, remaining_fraction=0.0, reason=reason)
                return True
        if action.type == ACTION_ENTER_SHORT:
            before = state.position_state
            state.position_state = POSITION_SHORT
            state.remaining_fraction = 1.0
            state.short_entry_price = open_price
            state.short_entry_time_ms = open_time
            state.short_opened = True
            state.current_leg_realized = 0.0
            state.execution_cost_pct += _entry_cost(config, 1.0)
            state.last_execution_at_ms = open_time
            state.active_stop = None; state.active_take_profit = None
            log.add(EVENT_POSITION_OPENED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=before, after=POSITION_SHORT, side="SHORT", price=open_price,
                    fraction=1.0, remaining_fraction=1.0, reason="POLICY_SHORT_ENTRY")
        if action.type == ACTION_EXIT_SHORT:
            fraction = state.remaining_fraction
            _close_event(log, state, event_type=EVENT_MARKET_EXIT, side="SHORT", price=open_price,
                         fraction=fraction, reason=EXIT_SHORT_POLICY_MARKET, path_id=path_id,
                         decision_time=decision_time, execution_time=open_time, config=config)
            return True
    # Resting-order updates become active at this open.
    mode = _order_execution_mode(policy)
    for action_index, action in enumerate(decision.actions):
        action_id = deterministic_action_id(decision.decision_id, action_index)
        if action.type == ACTION_SET_LONG_STOP:
            state.active_stop = _Order(
                float(action.price), path_id, mode,
                deterministic_order_id(state.lifecycle_id, decision.decision_id, action_index, "LONG_STOP", simulation_id=log.simulation_id),
                decision.decision_id, action_id,
            )
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="LONG",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_LONG_STOP", metadata={"executionMode": mode})
        elif action.type == ACTION_CANCEL_LONG_STOP:
            if state.active_stop is None:
                raise PolicySimulationError("CANCEL_LONG_STOP activation anında active stop yok.")
            if action.requested_order_id != state.active_stop.order_id:
                raise PolicySimulationError("CANCEL_LONG_STOP stale/mismatched requestedOrderId.")
            cancelled = state.active_stop
            log.add(
                EVENT_ORDER_CANCELLED, open_time, path_snapshot_id=path_id,
                decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                before=state.position_state, after=state.position_state, side="LONG",
                price=cancelled.price, fraction=None, remaining_fraction=state.remaining_fraction,
                reason="CANCEL_LONG_STOP",
                metadata={
                    "actionId": action_id,
                    "orderId": cancelled.order_id,
                    "requestedOrderId": action.requested_order_id,
                    "originDecisionId": cancelled.origin_decision_id,
                    "cancelledOrderType": "LONG_STOP",
                    "cancelledStopPrice": float(cancelled.price),
                    "executionMode": cancelled.execution_mode,
                    **_effective_source_provenance(effective_source_observation_id, source_resolution),
                },
            )
            state.active_stop = None
        elif action.type == ACTION_SET_LONG_TAKE_PROFIT:
            state.active_take_profit = _Order(
                float(action.price), path_id, mode,
                deterministic_order_id(state.lifecycle_id, decision.decision_id, action_index, "LONG_TAKE_PROFIT", simulation_id=log.simulation_id),
                decision.decision_id, action_id,
            )
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="LONG",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_LONG_TAKE_PROFIT", metadata={"executionMode": mode})
        elif action.type == ACTION_SET_SHORT_STOP:
            state.active_stop = _Order(
                float(action.price), path_id, mode,
                deterministic_order_id(state.lifecycle_id, decision.decision_id, action_index, "SHORT_STOP", simulation_id=log.simulation_id),
                decision.decision_id, action_id,
            )
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="SHORT",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_SHORT_STOP", metadata={"executionMode": mode})
        elif action.type == ACTION_SET_SHORT_TAKE_PROFIT:
            state.active_take_profit = _Order(
                float(action.price), path_id, mode,
                deterministic_order_id(state.lifecycle_id, decision.decision_id, action_index, "SHORT_TAKE_PROFIT", simulation_id=log.simulation_id),
                decision.decision_id, action_id,
            )
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="SHORT",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_SHORT_TAKE_PROFIT", metadata={"executionMode": mode})
    return False


def _maybe_marketable_at_open(*, bar: Mapping, state: _EngineState, policy: ResearchPolicy,
                              config: PolicySimulationConfig, log: _EventLog) -> bool:
    if state.position_state not in (POSITION_LONG, POSITION_SHORT):
        return False
    orders = [order for order in (state.active_stop, state.active_take_profit) if order is not None]
    if not orders or any(order.execution_mode == RESTING_LEGACY_TPSL for order in orders):
        return False
    open_price = float(bar["open"]); open_time = int(bar["openTimeMs"])
    if state.position_state == POSITION_LONG:
        stop_hit = state.active_stop is not None and open_price <= state.active_stop.price
        tp_hit = state.active_take_profit is not None and open_price >= state.active_take_profit.price
        side = "LONG"
    else:
        stop_hit = state.active_stop is not None and open_price >= state.active_stop.price
        tp_hit = state.active_take_profit is not None and open_price <= state.active_take_profit.price
        side = "SHORT"
    if not stop_hit and not tp_hit:
        return False
    ambiguity = _resolve_ambiguous(config, policy)
    if stop_hit and tp_hit:
        state.ambiguous_both_hit = True
        state.raw_exit_reason = tp_sl.EXIT_AMBIGUOUS_BOTH_HIT
        if ambiguity == AMBIGUITY_EXCLUDE:
            state.excluded_from_statistics = True
            raise PolicySimulationError("AMBIGUOUS_BOTH_HIT_EXCLUDED")
        choose_stop = ambiguity == AMBIGUITY_CONSERVATIVE
    else:
        choose_stop = stop_hit
    order = state.active_stop if choose_stop else state.active_take_profit
    assert order is not None
    event_type = EVENT_STOP_LOSS_HIT if choose_stop else EVENT_TAKE_PROFIT_HIT
    reason = tp_sl.EXIT_STOP_LOSS if choose_stop else tp_sl.EXIT_TAKE_PROFIT
    _close_event(log, state, event_type=event_type, side=side, price=open_price,
                 fraction=state.remaining_fraction, reason=reason,
                 path_id=order.origin_path_snapshot_id, decision_time=None,
                 execution_time=open_time, config=config, metadata={"executionPhase": "BAR_OPEN"})
    return True


def _simulate_intrabar_orders(*, bar: Mapping, state: _EngineState, policy: ResearchPolicy,
                              config: PolicySimulationConfig, log: _EventLog) -> bool:
    if state.position_state not in (POSITION_LONG, POSITION_SHORT):
        return False
    stop, take = state.active_stop, state.active_take_profit
    if stop is None and take is None:
        return False
    high = float(bar["high"]); low = float(bar["low"]); close_time = int(bar["closeTimeMs"]) + 1
    side = "LONG" if state.position_state == POSITION_LONG else "SHORT"
    if side == "LONG":
        stop_hit = stop is not None and low <= stop.price
        tp_hit = take is not None and high >= take.price
    else:
        stop_hit = stop is not None and high >= stop.price
        tp_hit = take is not None and low <= take.price
    if not stop_hit and not tp_hit:
        return False
    ambiguity = _resolve_ambiguous(config, policy)
    if stop_hit and tp_hit:
        state.ambiguous_both_hit = True
        state.raw_exit_reason = tp_sl.EXIT_AMBIGUOUS_BOTH_HIT
        if ambiguity == AMBIGUITY_EXCLUDE:
            state.excluded_from_statistics = True
            raise PolicySimulationError("AMBIGUOUS_BOTH_HIT_EXCLUDED")
        choose_stop = ambiguity == AMBIGUITY_CONSERVATIVE
    else:
        choose_stop = stop_hit
    order = stop if choose_stop else take
    assert order is not None
    event_type = EVENT_STOP_LOSS_HIT if choose_stop else EVENT_TAKE_PROFIT_HIT
    reason = tp_sl.EXIT_STOP_LOSS if choose_stop else tp_sl.EXIT_TAKE_PROFIT
    _close_event(log, state, event_type=event_type, side=side, price=order.price,
                 fraction=state.remaining_fraction, reason=reason,
                 path_id=order.origin_path_snapshot_id, decision_time=None,
                 execution_time=close_time, config=config, metadata={"executionPhase": "INTRABAR"})
    return True


def _process_execution_source_interval(*, bar: Mapping | None, queued: PolicyDecision | None,
                                       state: _EngineState, policy: ResearchPolicy,
                                       config: PolicySimulationConfig, log: _EventLog,
                                       effective_source_observation_id: str | None = None,
                                       source_resolution: str | None = None) -> tuple[PolicyDecision | None, str | None]:
    """One authoritative Stage7 source-interval chronology step.

    Missing intervals are never interpolated.  If a resting order is active, exact
    execution becomes unknowable at the start of the missing interval and replay must
    terminate PARTIAL.  With no active resting risk, a queued action simply remains
    pending until the next actual source-bar open.
    """
    if bar is None:
        if state.active_stop is not None or state.active_take_profit is not None:
            return queued, "ACTIVE_RESTING_RISK_MISSING_INTERVAL"
        return queued, None
    _execute_queued_actions(
        queued, bar=bar, state=state, policy=policy, config=config, log=log,
        effective_source_observation_id=effective_source_observation_id, source_resolution=source_resolution,
    )
    queued = None
    if state.position_state in (POSITION_LONG, POSITION_SHORT):
        _maybe_marketable_at_open(bar=bar, state=state, policy=policy, config=config, log=log)
    if state.position_state in (POSITION_LONG, POSITION_SHORT):
        _simulate_intrabar_orders(bar=bar, state=state, policy=policy, config=config, log=log)
    return queued, None


def _legacy_time_stop_if_due(*, current_row: Mapping, state: _EngineState, policy: ResearchPolicy,
                             config: PolicySimulationConfig, log: _EventLog) -> bool:
    if state.position_state != POSITION_LONG or _order_execution_mode(policy) != RESTING_LEGACY_TPSL:
        return False
    holding = (int(current_row["analysisTimeMs"]) - state.long_entry_time_ms) / MINUTE_MS
    time_stop = getattr(policy, "legacy_time_stop_minutes", None)
    max_hold = getattr(policy, "legacy_max_holding_minutes", None)
    reason = None
    if time_stop is not None and holding >= int(time_stop):
        reason = tp_sl.EXIT_TIME_STOP
    elif max_hold is not None and holding >= int(max_hold):
        reason = tp_sl.EXIT_MAX_HOLD_REACHED
    if reason is None:
        return False
    price = float(current_row["features"]["analysisPrice"])
    _close_event(log, state, event_type=EVENT_MARKET_EXIT, side="LONG", price=price,
                 fraction=state.remaining_fraction, reason=reason,
                 path_id=current_row["pathSnapshotId"], decision_time=None,
                 execution_time=int(current_row["analysisTimeMs"]), config=config)
    return True


def _force_close_at_track_end(*, current_row: Mapping, state: _EngineState, policy: ResearchPolicy,
                              config: PolicySimulationConfig, log: _EventLog) -> None:
    if state.position_state not in (POSITION_LONG, POSITION_SHORT):
        return
    side = "LONG" if state.position_state == POSITION_LONG else "SHORT"
    reason = getattr(policy, "track_end_exit_reason", EXIT_TRACK_END_FORCE_CLOSE)
    price = float(current_row["features"]["analysisPrice"])
    path_id = current_row["pathSnapshotId"]
    before = state.position_state
    closing_fraction = state.remaining_fraction
    _close_fraction(state, side=side, fraction=closing_fraction, price=price,
                    execution_time_ms=int(current_row["analysisTimeMs"]), reason=reason,
                    anchor_path_id=path_id, config=config)
    log.add(EVENT_FORCED_TRACK_END_CLOSE, int(current_row["analysisTimeMs"]), path_snapshot_id=path_id,
            execution_time_ms=int(current_row["analysisTimeMs"]), before=before, after=state.position_state,
            side=side, price=price, fraction=closing_fraction, remaining_fraction=0.0, reason=reason)
    log.add(EVENT_POSITION_CLOSED, int(current_row["analysisTimeMs"]), path_snapshot_id=path_id,
            execution_time_ms=int(current_row["analysisTimeMs"]), before=before, after=POSITION_FLAT,
            side=side, price=price, fraction=0.0, remaining_fraction=0.0, reason=reason)


def _should_call_policy(state: _EngineState, policy: ResearchPolicy) -> bool:
    if state.position_state == POSITION_LONG:
        return True
    if state.position_state == POSITION_SHORT:
        return getattr(policy, "capability", None) == CAPABILITY_LONG_SHORT
    if state.position_state == POSITION_FLAT:
        return getattr(policy, "capability", None) == CAPABILITY_LONG_SHORT and state.long_closed and not state.short_closed
    return False


def deterministic_simulation_id(lifecycle_id: str, policy_config_hash: str, execution_config_hash: str,
                                source_schedule_type: str = SOURCE_SCHEDULE_LEGACY_15M) -> str:
    base = f"SIM:{lifecycle_id}:{policy_config_hash[:16]}:{execution_config_hash[:16]}"
    if source_schedule_type == SOURCE_SCHEDULE_LEGACY_15M:
        return base
    import hashlib
    return base + ":" + hashlib.sha256(source_schedule_type.encode("utf-8")).hexdigest()[:10]


def _force_close_at_observation(*, observation: PolicyObservation, analysis_price: float, state: _EngineState,
                                policy: ResearchPolicy, config: PolicySimulationConfig, log: _EventLog) -> None:
    if state.position_state not in (POSITION_LONG, POSITION_SHORT):
        return
    side = "LONG" if state.position_state == POSITION_LONG else "SHORT"
    reason = getattr(policy, "track_end_exit_reason", EXIT_TRACK_END_FORCE_CLOSE)
    price = _finite(analysis_price, "trackEnd.analysisPrice", positive=True)
    path_id = observation.path_snapshot_id
    before = state.position_state
    closing_fraction = state.remaining_fraction
    _close_fraction(
        state, side=side, fraction=closing_fraction, price=price,
        execution_time_ms=observation.analysis_time_ms, reason=reason,
        anchor_path_id=path_id, config=config,
    )
    log.add(
        EVENT_FORCED_TRACK_END_CLOSE, observation.analysis_time_ms, path_snapshot_id=path_id,
        execution_time_ms=observation.analysis_time_ms, before=before, after=state.position_state,
        side=side, price=price, fraction=closing_fraction, remaining_fraction=0.0, reason=reason,
    )
    log.add(
        EVENT_POSITION_CLOSED, observation.analysis_time_ms, path_snapshot_id=path_id,
        execution_time_ms=observation.analysis_time_ms, before=before, after=POSITION_FLAT,
        side=side, price=price, fraction=0.0, remaining_fraction=0.0, reason=reason,
    )


def _policy_decision_at_observation(*, base_observation: PolicyObservation, state: _EngineState,
                                    policy: ResearchPolicy, policy_state: Any,
                                    config: PolicySimulationConfig, log: _EventLog) -> PolicyDecision | None:
    if not _should_call_policy(state, policy):
        return None
    observation = base_observation.with_execution_state(_execution_state_projection(state))
    decision = policy.decide(observation, policy_state)
    if not isinstance(decision, PolicyDecision):
        raise PolicySimulationError("policy.decide PolicyDecision döndürmelidir.")
    if (
        decision.policy_id != policy.policy_id
        or decision.path_snapshot_id != observation.path_snapshot_id
        or decision.analysis_time_ms != observation.analysis_time_ms
    ):
        raise PolicySimulationError("PolicyDecision identity observation/policy ile uyuşmuyor.")
    _decision_valid_for_state(decision, state, policy, config)
    if any(action.type == ACTION_CANCEL_LONG_STOP for action in decision.actions):
        log.upgrade_contract()
    decision_metadata = decision.to_dict()
    if log.extended_contract:
        decision_metadata = dict(decision_metadata)
        decision_metadata.update({
            "sourceObservationId": observation.path_snapshot_id,
            "sourceResolution": observation.source_resolution,
            "featureCutoffTimeMs": int(observation.feature_cutoff_time_ms if observation.feature_cutoff_time_ms is not None else observation.analysis_time_ms),
        })
    log.add(
        EVENT_POLICY_DECISION, observation.analysis_time_ms, path_snapshot_id=observation.path_snapshot_id,
        decision_observed_at_ms=observation.analysis_time_ms, execution_time_ms=None,
        before=state.position_state, after=state.position_state,
        side="LONG" if state.position_state == POSITION_LONG else "SHORT" if state.position_state == POSITION_SHORT else None,
        remaining_fraction=state.remaining_fraction, reason="POLICY_DECISION", metadata=decision_metadata,
    )
    return decision


def _simulation_record(*, log: _EventLog, state: _EngineState, policy: ResearchPolicy,
                       config: PolicySimulationConfig, policy_hash: str, execution_hash: str,
                       simulation_id: str, lifecycle_id: str, symbol: str, source_direction: str,
                       entry_time_ms: int, entry_price: float, decision_count: int,
                       input_feature_sha256: str, input_derived_sha256: str,
                       source_schedule_type: str, execution_resolved_through_ms: int,
                       unresolved_reason: str | None, execution_validation_status: str) -> dict[str, Any]:
    quality = SIM_PARTIAL if unresolved_reason is not None else SIM_COMPLETE
    if quality == SIM_COMPLETE and state.position_state != POSITION_FLAT:
        raise PolicySimulationError("Complete simulation final state FLAT olmalıdır.")
    gross = state.realized_gross
    net = gross - state.execution_cost_pct
    sim = {
        "schemaVersion": log.schema_version,
        "engineVersion": log.engine_version,
        "simulationId": simulation_id,
        "policyId": policy.policy_id,
        "policyVersion": policy.policy_version,
        "policyCapability": policy.capability,
        "policyConfig": deepcopy(dict(policy.policy_config)),
        "policyConfigHash": policy_hash,
        "executionConfig": config.to_dict(),
        "executionConfigHash": execution_hash,
        "lifecycleId": lifecycle_id,
        "symbol": symbol,
        "sourceDirection": source_direction,
        "entryTimeMs": int(entry_time_ms),
        "entryPrice": float(entry_price),
        "finalPositionState": state.position_state,
        "exitTimeMs": state.exit_time_ms,
        "exitPrice": state.exit_price,
        "exitReason": state.exit_reason,
        "rawExitReason": state.raw_exit_reason,
        "ambiguousBothHit": state.ambiguous_both_hit,
        "grossReturnPct": gross,
        "realizedGrossReturnPct": gross,
        "executionCostPct": state.execution_cost_pct,
        "netReturnPct": net,
        "maxPositionFraction": state.max_position_fraction,
        "finalPositionFraction": state.remaining_fraction,
        "eventCount": len(log.events),
        "decisionCount": decision_count,
        "simulationQuality": quality,
        "error": unresolved_reason,
        "inputFeatureArtifactSha256": str(input_feature_sha256),
        "inputDerivedArtifactSha256": str(input_derived_sha256),
        "fundingCostIncluded": False,
        "executionValidationStatus": execution_validation_status,
        "evaluationAnchorPathSnapshotId": state.evaluation_anchor_path_snapshot_id,
        "excludedFromStatistics": state.excluded_from_statistics or quality != SIM_COMPLETE,
        "legSummaries": deepcopy(state.leg_summaries),
    }
    if log.extended_contract:
        sim.update({
            "sourceScheduleType": source_schedule_type,
            "executionResolvedThroughMs": int(execution_resolved_through_ms),
            "unresolvedReason": unresolved_reason,
        })
    validate_policy_simulation_record(sim)
    if len(log.events) != sim["eventCount"]:
        raise PolicySimulationError("Event count mismatch.")
    return sim


def _simulate_policy_core(*, initial_observation: PolicyObservation, entry_source_observation_id: str,
                          steps: Sequence[Mapping[str, Any]], policy: ResearchPolicy,
                          config: PolicySimulationConfig, source_schedule_type: str,
                          force_extended_contract: bool, evaluation_end_ms: int,
                          input_feature_sha256: str, input_derived_sha256: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    policy_hash = canonical_policy_config_hash(policy)
    execution_hash = policy_execution_config_hash(config)
    lifecycle_id = initial_observation.lifecycle_id
    simulation_id = deterministic_simulation_id(lifecycle_id, policy_hash, execution_hash, source_schedule_type)
    log = _EventLog(simulation_id, extended_contract=force_extended_contract)
    state = _EngineState(
        lifecycle_id=lifecycle_id, position_state=POSITION_LONG, remaining_fraction=1.0,
        long_entry_price=initial_observation.entry_price, long_entry_time_ms=initial_observation.entry_time_ms,
        execution_cost_pct=_entry_cost(config, 1.0),
    )
    log.add(
        EVENT_POSITION_OPENED, initial_observation.entry_time_ms, path_snapshot_id=entry_source_observation_id,
        execution_time_ms=initial_observation.entry_time_ms, before=POSITION_FLAT, after=POSITION_LONG,
        side="LONG", price=initial_observation.entry_price, fraction=1.0, remaining_fraction=1.0,
        reason="LIFECYCLE_ENTRY",
    )
    init_obs = initial_observation.with_execution_state(_execution_state_projection(state))
    policy_state = policy.initialize(init_obs)
    queued: PolicyDecision | None = _policy_decision_at_observation(
        base_observation=initial_observation, state=state, policy=policy,
        policy_state=policy_state, config=config, log=log,
    ) if initial_observation.analysis_time_ms < evaluation_end_ms else None
    decision_count = 1 if queued is not None else 0
    resolved_through = initial_observation.analysis_time_ms
    unresolved_reason: str | None = None
    last_observation = initial_observation
    last_analysis_price: float | None = None
    if initial_observation.causal_payload:
        value = initial_observation.causal_payload.get("analysisPrice")
        last_analysis_price = None if value is None else float(value)

    for index, step in enumerate(steps):
        base_observation = step["observation"]
        if not isinstance(base_observation, PolicyObservation):
            raise PolicySimulationError("execution step observation PolicyObservation olmalıdır.")
        bar = step.get("bar")
        open_time = int(step["openTimeMs"])
        close_boundary = int(step["closeBoundaryMs"])
        if close_boundary != base_observation.analysis_time_ms:
            raise PolicySimulationError("execution step close boundary observation time ile uyuşmuyor.")
        if bar is not None:
            bar_boundary = (
                int(bar["closeBoundaryMs"]) if bar.get("closeBoundaryMs") is not None
                else int(bar["closeTimeMs"]) + 1
            )
            if int(bar["openTimeMs"]) != open_time or bar_boundary != close_boundary:
                raise PolicySimulationError("execution source bar timestamp contract bozuk.")
        queued, unresolved = _process_execution_source_interval(
            bar=bar, queued=queued, state=state, policy=policy, config=config, log=log,
            effective_source_observation_id=base_observation.path_snapshot_id,
            source_resolution=str(step["sourceResolution"]),
        )
        if unresolved is not None:
            unresolved_reason = unresolved
            resolved_through = open_time
            break
        if bar is not None:
            resolved_through = close_boundary
        legacy_feature = step.get("legacyFeatureRow")
        if legacy_feature is not None and state.position_state == POSITION_LONG:
            _legacy_time_stop_if_due(current_row=legacy_feature, state=state, policy=policy, config=config, log=log)
        last_observation = base_observation
        last_analysis_price = step.get("analysisPrice")
        is_final = close_boundary >= evaluation_end_ms or index == len(steps) - 1 and close_boundary == evaluation_end_ms
        if is_final:
            if state.position_state in (POSITION_LONG, POSITION_SHORT):
                if last_analysis_price is None:
                    unresolved_reason = "TRACK_END_ENDPOINT_UNAVAILABLE"
                else:
                    _force_close_at_observation(
                        observation=base_observation, analysis_price=float(last_analysis_price), state=state,
                        policy=policy, config=config, log=log,
                    )
            break
        # A queued action waiting for the next *actual* bar remains authoritative across
        # missing no-risk intervals; do not overwrite it with a newer decision.
        if queued is None:
            decision = _policy_decision_at_observation(
                base_observation=base_observation, state=state, policy=policy,
                policy_state=policy_state, config=config, log=log,
            )
            if decision is not None:
                queued = decision
                decision_count += 1

    if unresolved_reason is None and not steps and initial_observation.analysis_time_ms >= evaluation_end_ms:
        if last_analysis_price is None:
            unresolved_reason = "TRACK_END_ENDPOINT_UNAVAILABLE"
        else:
            _force_close_at_observation(
                observation=initial_observation, analysis_price=last_analysis_price,
                state=state, policy=policy, config=config, log=log,
            )
    if unresolved_reason is None and state.position_state != POSITION_FLAT:
        # A schedule ending before the frozen evaluation endpoint is not exact.
        unresolved_reason = "EXECUTION_SCHEDULE_ENDED_BEFORE_TRACK_END"
        resolved_through = last_observation.analysis_time_ms

    sim = _simulation_record(
        log=log, state=state, policy=policy, config=config, policy_hash=policy_hash,
        execution_hash=execution_hash, simulation_id=simulation_id, lifecycle_id=lifecycle_id,
        symbol=initial_observation.symbol, source_direction=initial_observation.source_direction,
        entry_time_ms=initial_observation.entry_time_ms, entry_price=initial_observation.entry_price,
        decision_count=decision_count, input_feature_sha256=input_feature_sha256,
        input_derived_sha256=input_derived_sha256, source_schedule_type=source_schedule_type,
        execution_resolved_through_ms=resolved_through, unresolved_reason=unresolved_reason,
        execution_validation_status=(
            EXECUTION_VALIDATION_MIXED_SOURCE_V3 if source_schedule_type == SOURCE_SCHEDULE_MICRO_V3
            else EXECUTION_VALIDATION_NOT_REPLAYED_1M
        ),
    )
    return sim, deepcopy(log.events)


def simulate_policy_for_lifecycle(
    feature_rows: Sequence[Mapping], derived_rows: Sequence[Mapping], policy: ResearchPolicy,
    *, config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG,
    input_feature_sha256: str = "UNBOUND", input_derived_sha256: str = "UNBOUND",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Replay one legacy Stage4/5 lifecycle through the sole Stage7 execution core."""
    validate_policy_source_lifecycle(feature_rows, derived_rows, config=config)
    feature_rows = list(feature_rows); derived_rows = list(derived_rows)
    initial = PolicyObservation.from_source_rows(feature_rows[0], derived_rows[0])
    steps: list[dict[str, Any]] = []
    for feature, derived in zip(feature_rows[1:], derived_rows[1:]):
        observation = PolicyObservation.from_source_rows(feature, derived)
        bar = feature["latestClosed15mBar"]
        steps.append({
            "observation": observation,
            "bar": bar,
            "openTimeMs": int(bar["openTimeMs"]),
            "closeBoundaryMs": int(feature["analysisTimeMs"]),
            "sourceResolution": "15m",
            "analysisPrice": float(feature["features"]["analysisPrice"]),
            "legacyFeatureRow": feature,
        })
    return _simulate_policy_core(
        initial_observation=initial, entry_source_observation_id=str(feature_rows[0]["pathSnapshotId"]),
        steps=steps, policy=policy, config=config, source_schedule_type=SOURCE_SCHEDULE_LEGACY_15M,
        force_extended_contract=False, evaluation_end_ms=int(feature_rows[-1]["analysisTimeMs"]),
        input_feature_sha256=input_feature_sha256, input_derived_sha256=input_derived_sha256,
    )


def simulate_policy_for_micro_schedule(schedule, policy: ResearchPolicy, *,
                                       config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG,
                                       input_feature_sha256: str = "UNBOUND",
                                       input_derived_sha256: str = "UNBOUND") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run a validated Phase4->Universal mixed schedule through the same Stage7 core.

    This API never opens Phase5 Y artifacts and performs no network requests.
    """
    from .micro_source import MICRO_EXECUTION_SCHEDULE_TYPE, MicroExecutionSchedule
    if not isinstance(schedule, MicroExecutionSchedule) or schedule.schedule_type != MICRO_EXECUTION_SCHEDULE_TYPE:
        raise TypeError("schedule canonical MicroExecutionSchedule olmalıdır.")
    initial = PolicyObservation.from_causal_payload(
        schedule.initial_payload, source_resolution=schedule.initial_source_resolution,
        source_observation_id=schedule.initial_source_observation_id,
    )
    steps: list[dict[str, Any]] = []
    for step in schedule.steps:
        observation = PolicyObservation.from_causal_payload(
            step.causal_payload, source_resolution=step.source_resolution,
            source_observation_id=step.source_observation_id,
        )
        analysis_price = step.causal_payload.get("analysisPrice")
        steps.append({
            "observation": observation,
            "bar": step.bar,
            "openTimeMs": step.open_time_ms,
            "closeBoundaryMs": step.close_boundary_ms,
            "sourceResolution": step.source_resolution,
            "analysisPrice": analysis_price,
            "legacyFeatureRow": None,
        })
    return _simulate_policy_core(
        initial_observation=initial, entry_source_observation_id=schedule.entry_source_observation_id,
        steps=steps, policy=policy, config=config, source_schedule_type=SOURCE_SCHEDULE_MICRO_V3,
        force_extended_contract=True, evaluation_end_ms=schedule.evaluation_end_ms,
        input_feature_sha256=input_feature_sha256, input_derived_sha256=input_derived_sha256,
    )



class _PersistedDecisionReplayPolicy:
    """Deterministic replay-only policy reconstructed from durable POLICY_DECISION events.

    This is not a second execution engine or a trading policy.  It only returns the exact
    already-persisted causal decisions so the sole Stage7 execution core can re-run them.
    """
    def __init__(self, sim: Mapping, events: Sequence[Mapping]) -> None:
        self.policy_id = str(sim["policyId"])
        self.policy_version = str(sim["policyVersion"])
        self.capability = str(sim["policyCapability"])
        self._policy_config = deepcopy(dict(sim["policyConfig"]))
        self._decisions: dict[tuple[str, int], PolicyDecision] = {}
        for event in events:
            if event.get("eventType") != EVENT_POLICY_DECISION:
                continue
            meta = event.get("metadata")
            if not isinstance(meta, Mapping):
                raise PolicySourceIntegrityError("Persisted POLICY_DECISION metadata mapping olmalıdır.")
            try:
                decision = PolicyDecision(
                    policy_id=str(meta["policyId"]),
                    path_snapshot_id=str(meta["pathSnapshotId"]),
                    analysis_time_ms=int(meta["analysisTimeMs"]),
                    actions=tuple(PolicyAction.from_dict(action) for action in meta["actions"]),
                    reason_codes=tuple(meta.get("reasonCodes", ())),
                    policy_metadata=dict(meta.get("policyMetadata", {})),
                )
            except (KeyError, TypeError, ValueError) as error:
                raise PolicySourceIntegrityError(f"Persisted POLICY_DECISION replay contract bozuk: {error}") from error
            core_meta = {k: v for k, v in meta.items() if k not in {"sourceObservationId", "sourceResolution", "featureCutoffTimeMs"}}
            if decision.to_dict() != core_meta:
                raise PolicySourceIntegrityError("Persisted POLICY_DECISION deterministic payload mismatch.")
            if "featureCutoffTimeMs" in meta:
                cutoff = meta["featureCutoffTimeMs"]
                if isinstance(cutoff, bool) or not isinstance(cutoff, int) or cutoff > decision.analysis_time_ms:
                    raise PolicySourceIntegrityError("Persisted POLICY_DECISION feature cutoff causality bozuk.")
            key = (decision.path_snapshot_id, decision.analysis_time_ms)
            if key in self._decisions:
                raise PolicySourceIntegrityError("Persisted duplicate POLICY_DECISION observation identity.")
            self._decisions[key] = decision

    @property
    def policy_config(self) -> Mapping[str, Any]:
        return deepcopy(self._policy_config)

    def initialize(self, entry_observation: PolicyObservation) -> dict[str, Any]:
        return {}

    def decide(self, observation: PolicyObservation, state: Any) -> PolicyDecision:
        key = (observation.path_snapshot_id, observation.analysis_time_ms)
        decision = self._decisions.get(key)
        if decision is None:
            raise PolicySourceIntegrityError(
                "Durable replay expected POLICY_DECISION missing for causal observation: "
                f"{observation.path_snapshot_id}@{observation.analysis_time_ms}"
            )
        return decision


def _execution_config_from_simulation(sim: Mapping) -> PolicySimulationConfig:
    payload = dict(sim["executionConfig"])
    payload.pop("executionConfigVersion", None)
    try:
        return PolicySimulationConfig(
            source_interval_minutes=payload["sourceIntervalMinutes"],
            tracked_horizon_minutes=payload["trackedHorizonMinutes"],
            execution_mode=payload["executionMode"],
            ambiguity_policy=payload["ambiguityPolicy"],
            allow_partials=payload["allowPartials"],
            allow_short=payload["allowShort"],
            cost_model=payload["costModel"],
            entry_bps=payload["entryBps"],
            exit_bps=payload["exitBps"],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise PolicySourceIntegrityError(f"Persisted executionConfig replay için geçersiz: {error}") from error


def validate_micro_simulation_against_schedule(sim: Mapping, events: Sequence[Mapping], schedule) -> None:
    """Re-run durable micro decisions through the sole Stage7 core and require exact parity.

    A2: order/action identities are reconstructed exclusively from persisted causal
    decision provenance and source identity.  No hidden in-memory identity is trusted.
    A3: any gap under active resting risk deterministically replays the same terminal
    PARTIAL boundary and therefore forbids later exact execution events.
    """
    from .micro_source import MICRO_EXECUTION_SCHEDULE_TYPE, MicroExecutionSchedule
    if not isinstance(schedule, MicroExecutionSchedule) or schedule.schedule_type != MICRO_EXECUTION_SCHEDULE_TYPE:
        raise TypeError("schedule canonical MicroExecutionSchedule olmalıdır.")
    validate_policy_simulation_record(sim)
    validate_policy_event_sequence(events, str(sim["simulationId"]))
    if sim.get("sourceScheduleType") != SOURCE_SCHEDULE_MICRO_V3:
        raise PolicySourceIntegrityError("Micro durable replay sourceScheduleType uyuşmuyor.")
    if str(sim["lifecycleId"]) != str(schedule.initial_payload["lifecycleId"]):
        raise PolicySourceIntegrityError("Micro durable replay lifecycleId schedule ile uyuşmuyor.")
    policy = _PersistedDecisionReplayPolicy(sim, events)
    config = _execution_config_from_simulation(sim)
    replay_sim, replay_events = simulate_policy_for_micro_schedule(
        schedule, policy, config=config,
        input_feature_sha256=str(sim["inputFeatureArtifactSha256"]),
        input_derived_sha256=str(sim["inputDerivedArtifactSha256"]),
    )
    if _canonical_json(replay_sim) != _canonical_json(sim):
        raise PolicySourceIntegrityError("Micro durable replay simulation canonical mismatch.")
    if len(replay_events) != len(events):
        raise PolicySourceIntegrityError("Micro durable replay event count mismatch.")
    for index, (actual, expected) in enumerate(zip(events, replay_events)):
        if _canonical_json(actual) != _canonical_json(expected):
            raise PolicySourceIntegrityError(f"Micro durable replay event mismatch at sequence {index}.")


def reconstruct_order_id_from_decision_event(*, lifecycle_id: str, decision_event: Mapping,
                                             action_index: int, order_type: str) -> str:
    """Public audit helper: reconstruct a resting-order ID from persisted decision provenance."""
    if decision_event.get("eventType") != EVENT_POLICY_DECISION:
        raise ValueError("decision_event POLICY_DECISION olmalıdır.")
    meta = decision_event.get("metadata")
    if not isinstance(meta, Mapping):
        raise ValueError("decision_event metadata mapping olmalıdır.")
    decision_id = meta.get("decisionId")
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise ValueError("Persisted decisionId non-empty str olmalıdır.")
    simulation_id = decision_event.get("simulationId")
    if not isinstance(simulation_id, str) or not simulation_id.strip():
        raise ValueError("Persisted simulationId non-empty str olmalıdır.")
    return deterministic_order_id(
        lifecycle_id, decision_id, action_index, order_type, simulation_id=simulation_id
    )


def validate_simulation_against_source_events(sim: Mapping, events: Sequence[Mapping], feature_rows: Sequence[Mapping]) -> None:
    """Cross-check durable Stage-7 audit state against immutable Stage-4 source bars.

    This is deliberately stricter than record-shape validation.  A persisted simulation
    must remain reproducible from its Stage-4 lifecycle identity, deterministic policy /
    execution identities, policy decisions and fill events.  Stage-6 is never consulted.
    """
    validate_policy_simulation_record(sim)
    validate_policy_event_sequence(events, sim["simulationId"])
    rows = sorted(feature_rows, key=lambda r: int(r["analysisTimeMs"]))
    if not rows:
        raise PolicySourceIntegrityError("Stage7 source lifecycle boş olamaz.")
    by_path = {r["pathSnapshotId"]: r for r in rows}
    by_analysis = {int(r["analysisTimeMs"]): r for r in rows}
    by_bar_open = {int(r["latestClosed15mBar"]["openTimeMs"]): r for r in rows[1:]}
    t0 = rows[0]

    # Durable simulation identity is anchored to Stage-4 T0, not merely to its events.
    identity_pairs = (
        ("lifecycleId", sim["lifecycleId"], t0["lifecycleId"]),
        ("symbol", sim["symbol"], t0["symbol"]),
        ("sourceDirection", sim["sourceDirection"], t0["sourceDirection"]),
        ("entryTimeMs", sim["entryTimeMs"], t0["entryTimeMs"]),
    )
    for name, actual, expected in identity_pairs:
        if actual != expected:
            raise PolicySourceIntegrityError(f"Simulation Stage4 T0 identity mismatch: {name}")
    if abs(float(sim["entryPrice"]) - float(t0["entryPrice"])) > 1e-12:
        raise PolicySourceIntegrityError("Simulation Stage4 T0 identity mismatch: entryPrice")

    if not events or events[0]["eventType"] != EVENT_POSITION_OPENED or events[0]["side"] != "LONG":
        raise PolicySourceIntegrityError("Stage7 event log initial LONG POSITION_OPENED gerektirir.")
    first = events[0]
    expected_first = {
        "pathSnapshotId": t0["pathSnapshotId"],
        "eventTimeMs": int(t0["entryTimeMs"]),
        "decisionObservedAtMs": None,
        "executionTimeMs": int(t0["entryTimeMs"]),
        "positionStateBefore": POSITION_FLAT,
        "positionStateAfter": POSITION_LONG,
        "side": "LONG",
        "reason": "LIFECYCLE_ENTRY",
        "metadata": {},
    }
    for key, expected in expected_first.items():
        if first.get(key) != expected:
            raise PolicySourceIntegrityError(f"Initial POSITION_OPENED contract mismatch: {key}")
    if abs(float(first["price"]) - float(t0["entryPrice"])) > 1e-12:
        raise PolicySourceIntegrityError("Initial POSITION_OPENED price Stage4 entryPrice ile uyuşmuyor.")
    if abs(float(first["fraction"]) - 1.0) > 1e-12 or abs(float(first["remainingFraction"]) - 1.0) > 1e-12:
        raise PolicySourceIntegrityError("Initial POSITION_OPENED fraction contract bozuk.")

    cfg = dict(sim["executionConfig"])
    try:
        execution_config = PolicySimulationConfig(
            source_interval_minutes=cfg["sourceIntervalMinutes"],
            tracked_horizon_minutes=cfg["trackedHorizonMinutes"],
            execution_mode=cfg["executionMode"],
            ambiguity_policy=cfg["ambiguityPolicy"],
            allow_partials=cfg["allowPartials"],
            allow_short=cfg["allowShort"],
            cost_model=cfg["costModel"],
            entry_bps=cfg["entryBps"],
            exit_bps=cfg["exitBps"],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise PolicySourceIntegrityError(f"Simulation execution config canonical replay için geçersiz: {error}") from error
    policy_cfg = sim.get("policyConfig")
    policy_ambiguity = policy_cfg.get("ambiguousPolicy") if isinstance(policy_cfg, Mapping) else None
    ambiguity = policy_ambiguity if policy_ambiguity in tp_sl.AMBIGUOUS_POLICIES else cfg["ambiguityPolicy"]

    current_side: str | None = "LONG"
    current_entry = float(sim["entryPrice"])
    remaining = 1.0
    active_stop: dict[str, Any] | None = None
    active_tp: dict[str, Any] | None = None
    gross = 0.0
    last_exit_event: Mapping | None = None
    decision_actions: dict[str, list[Mapping[str, Any]]] = {}
    decision_times: dict[str, int] = {}
    decision_ids: dict[str, str] = {}
    decision_count = 0
    # Stage 7B: simulation satırındaki bütün türetilmiş özet alanlarını durable
    # event log'dan yeniden kur.  Bu policy'yi yeniden çalıştırmaz; event/source
    # binding kontrolü geçtikten sonra yalnız fill accounting'i projekte eder.
    canonical_cost = _entry_cost(execution_config, 1.0)
    canonical_legs: list[dict[str, Any]] = []
    canonical_leg_entry_price = float(first["price"])
    canonical_leg_entry_time = int(first["executionTimeMs"])
    canonical_leg_side = "LONG"
    canonical_leg_gross = 0.0
    canonical_first_close_reason: str | None = None
    canonical_ambiguous = False
    canonical_exit_event: Mapping | None = None

    def record_canonical_close(event: Mapping, *, side: str, price: float, fraction: float,
                               remaining_before: float) -> None:
        """Project one already-validated durable fill into the canonical summary."""
        nonlocal canonical_cost, canonical_leg_gross, canonical_first_close_reason
        nonlocal canonical_exit_event, canonical_leg_entry_price, canonical_leg_entry_time
        nonlocal canonical_leg_side
        if canonical_leg_side != side:
            raise PolicySourceIntegrityError("Canonical leg side durable replay ile uyuşmuyor.")
        contribution = fraction * _return_pct(canonical_leg_entry_price, price, side)
        canonical_leg_gross += contribution
        canonical_cost += _exit_cost(execution_config, fraction)
        if canonical_first_close_reason is None:
            canonical_first_close_reason = str(event["reason"])
        canonical_exit_event = event
        if remaining_before - fraction <= 1e-12:
            canonical_legs.append({
                "side": side,
                "entryPrice": canonical_leg_entry_price,
                "entryTimeMs": canonical_leg_entry_time,
                "exitPrice": price,
                "exitTimeMs": int(event["executionTimeMs"]),
                "exitReason": str(event["reason"]),
                "grossReturnContributionPct": canonical_leg_gross,
            })
            canonical_leg_gross = 0.0

    def position_state() -> str:
        if current_side == "LONG":
            return POSITION_LONG
        if current_side == "SHORT":
            return POSITION_SHORT
        return POSITION_FLAT

    def require_event_clock(event: Mapping) -> None:
        if event.get("executionTimeMs") is None or event["eventTimeMs"] != event["executionTimeMs"]:
            raise PolicySourceIntegrityError(f"{event['eventType']} eventTimeMs == executionTimeMs gerektirir.")

    def decision_for(path_id: str) -> tuple[list[Mapping[str, Any]], int]:
        actions = decision_actions.get(path_id)
        decision_time = decision_times.get(path_id)
        if actions is None or decision_time is None:
            raise PolicySourceIntegrityError("Execution event için matching POLICY_DECISION yok.")
        return actions, decision_time

    def require_action(path_id: str, action_type: str, *, price: float | None = None,
                       fraction: float | None = None, event: Mapping | None = None) -> tuple[Mapping[str, Any], int, int]:
        actions, decision_time = decision_for(path_id)
        matches = [(index, a) for index, a in enumerate(actions) if a.get("type") == action_type]
        if len(matches) != 1:
            raise PolicySourceIntegrityError(f"Execution event {action_type} decision action ile uyuşmuyor.")
        action_index, action = matches[0]
        if price is not None and abs(float(action.get("price")) - float(price)) > 1e-12:
            raise PolicySourceIntegrityError(f"{action_type} action/event price mismatch.")
        if fraction is not None and abs(float(action.get("fraction")) - float(fraction)) > 1e-12:
            raise PolicySourceIntegrityError(f"{action_type} action/event fraction mismatch.")
        if event is not None and event.get("decisionObservedAtMs") != decision_time:
            raise PolicySourceIntegrityError(f"{action_type} decisionObservedAtMs source decision ile uyuşmuyor.")
        return action, action_index, decision_time

    def next_bar_for_decision(path_id: str) -> Mapping:
        row = by_path.get(path_id)
        if row is None:
            raise PolicySourceIntegrityError("Event decision pathSnapshotId source'da yok.")
        next_time = int(row["analysisTimeMs"]) + int(cfg["sourceIntervalMinutes"]) * MINUTE_MS
        nxt = by_analysis.get(next_time)
        if nxt is None:
            raise PolicySourceIntegrityError("Event decision için next source bar yok.")
        return nxt

    for event in events[1:]:
        et = event["eventType"]
        if find_policy_observation_leakage(event.get("metadata", {})):
            raise PolicySourceIntegrityError(f"{et} metadata future/result key içeremez.")

        if et == EVENT_POLICY_DECISION:
            row = by_path.get(event["pathSnapshotId"])
            meta = event["metadata"]
            if row is None:
                raise PolicySourceIntegrityError("POLICY_DECISION source path bulunamadı.")
            source_time = int(row["analysisTimeMs"])
            if not (event["eventTimeMs"] == event["decisionObservedAtMs"] == source_time):
                raise PolicySourceIntegrityError("POLICY_DECISION event/decision/source time mismatch.")
            if event["executionTimeMs"] is not None:
                raise PolicySourceIntegrityError("POLICY_DECISION executionTimeMs null olmalıdır.")
            if event["positionStateBefore"] != position_state() or event["positionStateAfter"] != position_state():
                raise PolicySourceIntegrityError("POLICY_DECISION position state replay ile uyuşmuyor.")
            expected_side = current_side
            if event["side"] != expected_side:
                raise PolicySourceIntegrityError("POLICY_DECISION side replay ile uyuşmuyor.")
            if event["price"] is not None or event["fraction"] is not None:
                raise PolicySourceIntegrityError("POLICY_DECISION price/fraction null olmalıdır.")
            if abs(float(event["remainingFraction"]) - remaining) > 1e-12:
                raise PolicySourceIntegrityError("POLICY_DECISION remainingFraction replay ile uyuşmuyor.")
            if event["reason"] != "POLICY_DECISION":
                raise PolicySourceIntegrityError("POLICY_DECISION reason uyuşmuyor.")
            base_meta = {"decisionId", "policyId", "pathSnapshotId", "analysisTimeMs", "actions", "reasonCodes", "policyMetadata"}
            extended_meta = base_meta | {"sourceObservationId", "sourceResolution", "featureCutoffTimeMs"}
            if not isinstance(meta, Mapping) or set(meta) not in {frozenset(base_meta), frozenset(extended_meta)}:
                raise PolicySourceIntegrityError("POLICY_DECISION metadata exact schema mismatch.")
            if meta.get("pathSnapshotId") != event["pathSnapshotId"] or meta.get("analysisTimeMs") != source_time or meta.get("policyId") != sim["policyId"]:
                raise PolicySourceIntegrityError("POLICY_DECISION metadata identity mismatch.")
            if set(meta) == extended_meta:
                if meta.get("sourceObservationId") != event["pathSnapshotId"] or meta.get("sourceResolution") != "15m":
                    raise PolicySourceIntegrityError("POLICY_DECISION extended source provenance mismatch.")
                cutoff = meta.get("featureCutoffTimeMs")
                if isinstance(cutoff, bool) or not isinstance(cutoff, int) or cutoff > source_time:
                    raise PolicySourceIntegrityError("POLICY_DECISION extended feature cutoff causality bozuk.")
            if not isinstance(meta.get("actions"), list) or not meta["actions"]:
                raise PolicySourceIntegrityError("POLICY_DECISION actions non-empty list olmalıdır.")
            if not isinstance(meta.get("reasonCodes"), list) or any(not isinstance(code, str) or not code.strip() for code in meta["reasonCodes"]):
                raise PolicySourceIntegrityError("POLICY_DECISION reasonCodes list[non-empty str] olmalıdır.")
            if not isinstance(meta.get("policyMetadata"), Mapping):
                raise PolicySourceIntegrityError("POLICY_DECISION policyMetadata mapping olmalıdır.")
            try:
                actions = tuple(PolicyAction.from_dict(dict(action)) for action in meta["actions"])
                rebuilt = PolicyDecision(
                    policy_id=str(meta["policyId"]),
                    path_snapshot_id=str(meta["pathSnapshotId"]),
                    analysis_time_ms=int(meta["analysisTimeMs"]),
                    actions=actions,
                    reason_codes=tuple(meta["reasonCodes"]),
                    policy_metadata=dict(meta["policyMetadata"]),
                )
            except (TypeError, ValueError) as error:
                raise PolicySourceIntegrityError(f"POLICY_DECISION canonical contract bozuk: {error}") from error
            core_meta = {k: v for k, v in meta.items() if k not in {"sourceObservationId", "sourceResolution", "featureCutoffTimeMs"}}
            if rebuilt.to_dict() != core_meta:
                raise PolicySourceIntegrityError("POLICY_DECISION deterministic identity/payload mismatch.")
            validate_policy_decision_structure(rebuilt)
            path_id = str(event["pathSnapshotId"])
            if path_id in decision_actions:
                raise PolicySourceIntegrityError("Aynı pathSnapshotId için duplicate POLICY_DECISION.")
            decision_actions[path_id] = [a.to_dict() for a in actions]
            decision_times[path_id] = source_time
            decision_ids[path_id] = str(meta["decisionId"])
            decision_count += 1
            continue

        if et == EVENT_ORDER_UPDATED:
            require_event_clock(event)
            if set(event["metadata"]) != {"executionMode"}:
                raise PolicySourceIntegrityError("ORDER_UPDATED metadata exact schema uyuşmuyor.")
            nxt = next_bar_for_decision(event["pathSnapshotId"])
            bar = nxt["latestClosed15mBar"]
            if event["executionTimeMs"] != bar["openTimeMs"]:
                raise PolicySourceIntegrityError("ORDER_UPDATED execution time invalid.")
            if event["positionStateBefore"] != position_state() or event["positionStateAfter"] != position_state():
                raise PolicySourceIntegrityError("ORDER_UPDATED position state mismatch.")
            if event["fraction"] is not None or abs(float(event["remainingFraction"]) - remaining) > 1e-12:
                raise PolicySourceIntegrityError("ORDER_UPDATED fraction state mismatch.")
            mode = event["metadata"].get("executionMode")
            if mode not in {RESTING_GENERIC, RESTING_LEGACY_TPSL}:
                raise PolicySourceIntegrityError("ORDER_UPDATED executionMode geçersiz.")
            reason = str(event["reason"])
            if reason == "SET_LONG_STOP": action_type = ACTION_SET_LONG_STOP; order_type = "LONG_STOP"
            elif reason == "SET_LONG_TAKE_PROFIT": action_type = ACTION_SET_LONG_TAKE_PROFIT; order_type = "LONG_TAKE_PROFIT"
            elif reason == "SET_SHORT_STOP": action_type = ACTION_SET_SHORT_STOP; order_type = "SHORT_STOP"
            elif reason == "SET_SHORT_TAKE_PROFIT": action_type = ACTION_SET_SHORT_TAKE_PROFIT; order_type = "SHORT_TAKE_PROFIT"
            else: raise PolicySourceIntegrityError("ORDER_UPDATED reason unknown.")
            _, action_index, _ = require_action(str(event["pathSnapshotId"]), action_type, price=float(event["price"]), event=event)
            decision_id = decision_ids[str(event["pathSnapshotId"])]
            order = {
                "price": float(event["price"]), "mode": mode, "side": event["side"],
                "orderId": deterministic_order_id(
                    str(sim["lifecycleId"]), decision_id, action_index, order_type,
                    simulation_id=str(sim["simulationId"]),
                ),
                "originDecisionId": decision_id,
            }
            if action_type in {ACTION_SET_LONG_STOP, ACTION_SET_SHORT_STOP}: active_stop = order
            else: active_tp = order
            if event["side"] != current_side:
                raise PolicySourceIntegrityError("ORDER_UPDATED side current position ile uyuşmuyor.")
            continue

        if et == EVENT_ORDER_CANCELLED:
            require_event_clock(event)
            if event["positionStateBefore"] != POSITION_LONG or event["positionStateAfter"] != POSITION_LONG or current_side != "LONG":
                raise PolicySourceIntegrityError("ORDER_CANCELLED LONG_OPEN state gerektirir.")
            if event["fraction"] is not None or abs(float(event["remainingFraction"]) - remaining) > 1e-12:
                raise PolicySourceIntegrityError("ORDER_CANCELLED fraction state mismatch.")
            if event["reason"] != "CANCEL_LONG_STOP":
                raise PolicySourceIntegrityError("ORDER_CANCELLED reason mismatch.")
            meta = event["metadata"]
            expected_cancel_meta = {
                "actionId", "orderId", "requestedOrderId", "originDecisionId",
                "cancelledOrderType", "cancelledStopPrice", "executionMode",
                "effectiveSourceObservationId", "sourceResolution",
            }
            if not isinstance(meta, Mapping) or set(meta) != expected_cancel_meta:
                raise PolicySourceIntegrityError("ORDER_CANCELLED metadata exact schema mismatch.")
            action, action_index, decision_time = require_action(str(event["pathSnapshotId"]), ACTION_CANCEL_LONG_STOP, event=event)
            if active_stop is None:
                raise PolicySourceIntegrityError("ORDER_CANCELLED active stop yok.")
            requested = action.get("requestedOrderId")
            if requested != active_stop.get("orderId"):
                raise PolicySourceIntegrityError("ORDER_CANCELLED requestedOrderId stale/mismatch.")
            decision_id = decision_ids[str(event["pathSnapshotId"])]
            expected_action_id = deterministic_action_id(decision_id, action_index)
            if meta["actionId"] != expected_action_id or meta["orderId"] != active_stop["orderId"] or meta["requestedOrderId"] != requested:
                raise PolicySourceIntegrityError("ORDER_CANCELLED durable order/action identity mismatch.")
            if meta["originDecisionId"] != active_stop["originDecisionId"] or meta["cancelledOrderType"] != "LONG_STOP":
                raise PolicySourceIntegrityError("ORDER_CANCELLED origin/type mismatch.")
            if abs(float(meta["cancelledStopPrice"]) - float(active_stop["price"])) > 1e-12 or abs(float(event["price"]) - float(active_stop["price"])) > 1e-12:
                raise PolicySourceIntegrityError("ORDER_CANCELLED stop price mismatch.")
            if meta["executionMode"] != active_stop["mode"]:
                raise PolicySourceIntegrityError("ORDER_CANCELLED execution mode mismatch.")
            nxt = next_bar_for_decision(str(event["pathSnapshotId"])); bar = nxt["latestClosed15mBar"]
            if event["executionTimeMs"] != bar["openTimeMs"]:
                raise PolicySourceIntegrityError("ORDER_CANCELLED next-bar-open activation mismatch.")
            try:
                expected_source = _effective_source_provenance(str(nxt["pathSnapshotId"]), "15m")
            except PolicySimulationError as error:
                raise PolicySourceIntegrityError(str(error)) from error
            if (
                meta["effectiveSourceObservationId"] != expected_source["effectiveSourceObservationId"]
                or meta["sourceResolution"] != expected_source["sourceResolution"]
            ):
                raise PolicySourceIntegrityError("ORDER_CANCELLED effective source provenance mismatch.")
            active_stop = None
            continue

        if et == EVENT_POSITION_OPENED and event["side"] == "SHORT":
            require_event_clock(event)
            if event["positionStateBefore"] != POSITION_FLAT or event["positionStateAfter"] != POSITION_SHORT:
                raise PolicySourceIntegrityError("SHORT POSITION_OPENED state contract bozuk.")
            if event["reason"] != "POLICY_SHORT_ENTRY" or event["metadata"] != {}:
                raise PolicySourceIntegrityError("SHORT POSITION_OPENED reason/metadata contract bozuk.")
            if abs(float(event["fraction"]) - 1.0) > 1e-12 or abs(float(event["remainingFraction"]) - 1.0) > 1e-12:
                raise PolicySourceIntegrityError("SHORT POSITION_OPENED fraction contract bozuk.")
            nxt = next_bar_for_decision(event["pathSnapshotId"]); bar = nxt["latestClosed15mBar"]
            if event["executionTimeMs"] != bar["openTimeMs"] or abs(float(event["price"]) - float(bar["open"])) > 1e-12:
                raise PolicySourceIntegrityError("SHORT entry next-bar-open contract bozuk.")
            require_action(str(event["pathSnapshotId"]), ACTION_ENTER_SHORT, event=event)
            if current_side is not None or remaining != 0.0:
                raise PolicySourceIntegrityError("SHORT entry yalnız FLAT state'te olabilir.")
            current_side = "SHORT"; current_entry = float(event["price"]); remaining = 1.0
            active_stop = None; active_tp = None
            canonical_cost += _entry_cost(execution_config, 1.0)
            canonical_leg_entry_price = float(event["price"])
            canonical_leg_entry_time = int(event["executionTimeMs"])
            canonical_leg_side = "SHORT"
            continue

        if et in {EVENT_MARKET_EXIT, EVENT_PARTIAL_EXIT}:
            require_event_clock(event)
            if event["metadata"] != {}:
                raise PolicySourceIntegrityError(f"{et} metadata boş olmalıdır.")
            price = float(event["price"]); fraction = float(event["fraction"]); side = event["side"]
            before_state = position_state()
            if side != current_side or fraction <= 0 or fraction > remaining + 1e-12:
                raise PolicySourceIntegrityError("Exit event side/fraction state ile uyuşmuyor.")
            if event["positionStateBefore"] != before_state:
                raise PolicySourceIntegrityError("Exit event positionStateBefore mismatch.")
            if event["decisionObservedAtMs"] is not None:
                nxt = next_bar_for_decision(event["pathSnapshotId"]); bar = nxt["latestClosed15mBar"]
                if event["executionTimeMs"] != bar["openTimeMs"] or abs(price - float(bar["open"])) > 1e-12:
                    raise PolicySourceIntegrityError("Policy market/partial fill next-bar-open contract bozuk.")
                if et == EVENT_PARTIAL_EXIT:
                    require_action(str(event["pathSnapshotId"]), ACTION_TAKE_PARTIAL_LONG, fraction=fraction, event=event)
                elif side == "LONG":
                    require_action(str(event["pathSnapshotId"]), ACTION_EXIT_LONG, event=event)
                else:
                    require_action(str(event["pathSnapshotId"]), ACTION_EXIT_SHORT, event=event)
            else:
                if et == EVENT_PARTIAL_EXIT or event["reason"] not in {tp_sl.EXIT_TIME_STOP, tp_sl.EXIT_MAX_HOLD_REACHED}:
                    raise PolicySourceIntegrityError("Policy-derived market/partial event decisionObservedAtMs gerektirir.")
                row = by_analysis.get(int(event["executionTimeMs"]))
                if row is None or event["pathSnapshotId"] != row["pathSnapshotId"] or abs(price - float(row["features"]["analysisPrice"])) > 1e-12:
                    raise PolicySourceIntegrityError("Time/max-hold close source close ile uyuşmuyor.")
            gross += fraction * _return_pct(current_entry, price, side)
            record_canonical_close(event, side=str(side), price=price, fraction=fraction,
                                   remaining_before=remaining)
            remaining_after = remaining - fraction
            if abs(float(event["remainingFraction"]) - max(0.0, remaining_after)) > 1e-12:
                raise PolicySourceIntegrityError("Exit event remainingFraction mismatch.")
            expected_after = before_state if remaining_after > 1e-12 else POSITION_FLAT
            if event["positionStateAfter"] != expected_after:
                raise PolicySourceIntegrityError("Exit event positionStateAfter mismatch.")
            remaining = max(0.0, remaining_after)
            if remaining <= 1e-12:
                current_side = None; active_stop = None; active_tp = None; last_exit_event = event
            continue

        if et in {EVENT_STOP_LOSS_HIT, EVENT_TAKE_PROFIT_HIT}:
            require_event_clock(event)
            if event["decisionObservedAtMs"] is not None:
                raise PolicySourceIntegrityError("TP/SL hit decisionObservedAtMs null olmalıdır.")
            if set(event.get("metadata", {})) != {"executionPhase"}:
                raise PolicySourceIntegrityError("TP/SL hit metadata exact schema uyuşmuyor.")
            order = active_stop if et == EVENT_STOP_LOSS_HIT else active_tp
            if order is None or event["side"] != current_side:
                raise PolicySourceIntegrityError("TP/SL hit active order/state olmadan oluşmuş.")
            before_state = position_state()
            if event["positionStateBefore"] != before_state or event["positionStateAfter"] != POSITION_FLAT:
                raise PolicySourceIntegrityError("TP/SL hit position state mismatch.")
            price = float(event["price"]); execution_time = int(event["executionTimeMs"]); fraction = float(event["fraction"])
            if abs(fraction - remaining) > 1e-12 or abs(float(event["remainingFraction"])) > 1e-12:
                raise PolicySourceIntegrityError("TP/SL hit full remaining fraction kapatmalıdır.")
            phase = event["metadata"].get("executionPhase")
            both_hit = False
            if phase == "BAR_OPEN":
                bar_row = by_bar_open.get(execution_time)
                if bar_row is None:
                    raise PolicySourceIntegrityError("Gap TP/SL execution open source bar'a bağlanamadı.")
                bar = bar_row["latestClosed15mBar"]
                if order["mode"] == RESTING_LEGACY_TPSL or abs(price - float(bar["open"])) > 1e-12:
                    raise PolicySourceIntegrityError("Gap TP/SL fill generic next-open rule ile uyuşmuyor.")
                open_price = float(bar["open"])
                if current_side == "LONG":
                    stop_cross = active_stop is not None and open_price <= float(active_stop["price"])
                    tp_cross = active_tp is not None and open_price >= float(active_tp["price"])
                else:
                    stop_cross = active_stop is not None and open_price >= float(active_stop["price"])
                    tp_cross = active_tp is not None and open_price <= float(active_tp["price"])
                both_hit = bool(stop_cross and tp_cross)
            elif phase == "INTRABAR":
                bar_row = by_analysis.get(execution_time)
                if bar_row is None:
                    raise PolicySourceIntegrityError("TP/SL execution time source bar'a bağlanamadı.")
                bar = bar_row["latestClosed15mBar"]
                if abs(price - float(order["price"])) > 1e-12:
                    raise PolicySourceIntegrityError("Intrabar TP/SL fill active order price ile uyuşmuyor.")
                if current_side == "LONG":
                    stop_cross = active_stop is not None and float(bar["low"]) <= float(active_stop["price"])
                    tp_cross = active_tp is not None and float(bar["high"]) >= float(active_tp["price"])
                else:
                    stop_cross = active_stop is not None and float(bar["high"]) >= float(active_stop["price"])
                    tp_cross = active_tp is not None and float(bar["low"]) <= float(active_tp["price"])
                crossed = stop_cross if et == EVENT_STOP_LOSS_HIT else tp_cross
                if not crossed:
                    raise PolicySourceIntegrityError("TP/SL source bar order levelini geçmiyor.")
                both_hit = bool(stop_cross and tp_cross)
            else:
                raise PolicySourceIntegrityError("TP/SL event executionPhase BAR_OPEN/INTRABAR olmalıdır.")
            if both_hit:
                canonical_ambiguous = True
                if ambiguity == AMBIGUITY_EXCLUDE:
                    raise PolicySourceIntegrityError("EXCLUDE ambiguity completed simulation üretemez.")
                expected_event = EVENT_STOP_LOSS_HIT if ambiguity == AMBIGUITY_CONSERVATIVE else EVENT_TAKE_PROFIT_HIT
                if et != expected_event:
                    raise PolicySourceIntegrityError("Same-bar TP/SL event configured ambiguity policy ile uyuşmuyor.")
                if not sim["ambiguousBothHit"] or sim["rawExitReason"] != tp_sl.EXIT_AMBIGUOUS_BOTH_HIT:
                    raise PolicySourceIntegrityError("Same-bar ambiguity metadata simulation ile uyuşmuyor.")
            else:
                if sim["ambiguousBothHit"] or sim["rawExitReason"] == tp_sl.EXIT_AMBIGUOUS_BOTH_HIT:
                    raise PolicySourceIntegrityError("Non-ambiguous TP/SL exit ambiguous metadata taşıyamaz.")
            gross += fraction * _return_pct(current_entry, price, str(current_side))
            record_canonical_close(event, side=str(current_side), price=price, fraction=fraction,
                                   remaining_before=remaining)
            remaining = 0.0; current_side = None; active_stop = None; active_tp = None; last_exit_event = event
            continue

        if et == EVENT_FORCED_TRACK_END_CLOSE:
            require_event_clock(event)
            if event["decisionObservedAtMs"] is not None or event["metadata"] != {}:
                raise PolicySourceIntegrityError("Track-end close decision=null ve metadata={} gerektirir.")
            final = rows[-1]; price = float(event["price"]); fraction = float(event["fraction"]); side = event["side"]
            if event["pathSnapshotId"] != final["pathSnapshotId"] or event["executionTimeMs"] != final["analysisTimeMs"] or abs(price - float(final["features"]["analysisPrice"])) > 1e-12:
                raise PolicySourceIntegrityError("Track-end fill final Stage4 analysisPrice/time ile uyuşmuyor.")
            before_state = position_state()
            if side != current_side or fraction <= 0 or abs(fraction - remaining) > 1e-12:
                raise PolicySourceIntegrityError("Track-end side/fraction state mismatch.")
            if event["positionStateBefore"] != before_state or event["positionStateAfter"] != POSITION_FLAT or abs(float(event["remainingFraction"])) > 1e-12:
                raise PolicySourceIntegrityError("Track-end position state mismatch.")
            gross += fraction * _return_pct(current_entry, price, side)
            record_canonical_close(event, side=str(side), price=price, fraction=fraction,
                                   remaining_before=remaining)
            remaining = 0.0; current_side = None; active_stop = None; active_tp = None; last_exit_event = event
            continue

        if et == EVENT_POSITION_CLOSED:
            require_event_clock(event)
            if event["metadata"] != {}:
                raise PolicySourceIntegrityError("POSITION_CLOSED metadata boş olmalıdır.")
            if last_exit_event is None:
                raise PolicySourceIntegrityError("POSITION_CLOSED preceding full-close event gerektirir.")
            for key in ("eventTimeMs", "executionTimeMs", "pathSnapshotId", "decisionObservedAtMs", "side", "price", "reason", "positionStateBefore"):
                if event.get(key) != last_exit_event.get(key):
                    raise PolicySourceIntegrityError(f"POSITION_CLOSED preceding fill mismatch: {key}")
            if event["positionStateAfter"] != POSITION_FLAT or abs(float(event["fraction"])) > 1e-12 or abs(float(event["remainingFraction"])) > 1e-12:
                raise PolicySourceIntegrityError("POSITION_CLOSED final state/fraction contract bozuk.")
            last_exit_event = None
            continue

        raise PolicySourceIntegrityError(f"Unhandled Stage7 event semantics: {et}")

    if last_exit_event is not None:
        raise PolicySourceIntegrityError("Full-close event sonrası POSITION_CLOSED eksik.")
    if current_side is not None or remaining != 0.0:
        raise PolicySourceIntegrityError("Durable event replay final FLAT değil.")
    if decision_count != int(sim["decisionCount"]):
        raise PolicySourceIntegrityError("Simulation decisionCount durable POLICY_DECISION eventlerinden türetilemiyor.")
    if abs(gross - float(sim["grossReturnPct"])) > 1e-8:
        raise PolicySourceIntegrityError("Simulation grossReturnPct durable fill eventlerinden yeniden türetilemiyor.")
    if canonical_exit_event is None or canonical_first_close_reason is None:
        raise PolicySourceIntegrityError("Canonical simulation replay close fill üretemedi.")
    expected_summary = {
        "entryTimeMs": int(first["executionTimeMs"]),
        "entryPrice": float(first["price"]),
        "exitTimeMs": int(canonical_exit_event["executionTimeMs"]),
        "exitPrice": float(canonical_exit_event["price"]),
        "exitReason": str(canonical_exit_event["reason"]),
        "rawExitReason": (
            tp_sl.EXIT_AMBIGUOUS_BOTH_HIT if canonical_ambiguous
            else canonical_first_close_reason
        ),
        "ambiguousBothHit": canonical_ambiguous,
        "excludedFromStatistics": False,
        "grossReturnPct": gross,
        "realizedGrossReturnPct": gross,
        "executionCostPct": canonical_cost,
        "netReturnPct": gross - canonical_cost,
        "maxPositionFraction": 1.0,
        "finalPositionFraction": 0.0,
        "eventCount": len(events),
        "decisionCount": decision_count,
        "evaluationAnchorPathSnapshotId": canonical_exit_event["pathSnapshotId"],
        "legSummaries": canonical_legs,
        "finalPositionState": POSITION_FLAT,
    }
    for key, expected in expected_summary.items():
        actual = sim[key]
        if isinstance(expected, float):
            if abs(float(actual) - expected) > 1e-8:
                raise PolicySourceIntegrityError(f"Simulation canonical summary mismatch: {key}")
        elif key == "legSummaries":
            if len(actual) != len(expected):
                raise PolicySourceIntegrityError("Simulation canonical summary mismatch: legSummaries length")
            for index, (actual_leg, expected_leg) in enumerate(zip(actual, expected)):
                for leg_key, leg_expected in expected_leg.items():
                    leg_actual = actual_leg.get(leg_key)
                    if isinstance(leg_expected, float):
                        if abs(float(leg_actual) - leg_expected) > 1e-8:
                            raise PolicySourceIntegrityError(
                                f"Simulation canonical summary mismatch: legSummaries[{index}].{leg_key}"
                            )
                    elif leg_actual != leg_expected:
                        raise PolicySourceIntegrityError(
                            f"Simulation canonical summary mismatch: legSummaries[{index}].{leg_key}"
                        )
        elif actual != expected:
            raise PolicySourceIntegrityError(f"Simulation canonical summary mismatch: {key}")


def validate_policy_event_record(event: Mapping) -> None:
    expected = {
        "schemaVersion", "engineVersion", "eventId", "simulationId", "sequence", "eventType",
        "eventTimeMs", "pathSnapshotId", "decisionObservedAtMs", "executionTimeMs",
        "positionStateBefore", "positionStateAfter", "side", "price", "fraction",
        "remainingFraction", "reason", "metadata",
    }
    if set(event) != expected:
        raise ValueError("Stage7 event exact schema uyuşmuyor.")
    version_pair = (event["schemaVersion"], event["engineVersion"])
    if version_pair not in {
        (POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION),
        (POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION),
    }:
        raise ValueError("Stage7 event version uyuşmuyor.")
    legacy_pair = (POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION)
    extended_pair = (POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION)
    event_type = event.get("eventType")
    metadata = event.get("metadata")
    if event_type == EVENT_ORDER_CANCELLED and version_pair != extended_pair:
        raise ValueError("ORDER_CANCELLED yalnız Stage7 extended 1.1 contract altında geçerlidir.")
    if event_type == EVENT_POLICY_DECISION:
        if not isinstance(metadata, Mapping):
            raise ValueError("POLICY_DECISION metadata mapping olmalıdır.")
        base_meta = {
            "decisionId", "policyId", "pathSnapshotId", "analysisTimeMs",
            "actions", "reasonCodes", "policyMetadata",
        }
        extended_meta = base_meta | {"sourceObservationId", "sourceResolution", "featureCutoffTimeMs"}
        if version_pair == legacy_pair:
            if set(metadata) != base_meta:
                raise ValueError("Legacy 1.0 POLICY_DECISION extended provenance taşıyamaz.")
        elif version_pair == extended_pair:
            if set(metadata) != extended_meta:
                raise ValueError("Extended 1.1 POLICY_DECISION source provenance zorunludur.")
            source_observation_id = metadata.get("sourceObservationId")
            if not isinstance(source_observation_id, str) or not source_observation_id.strip():
                raise ValueError("Extended POLICY_DECISION sourceObservationId non-empty str olmalıdır.")
            if metadata.get("sourceResolution") not in {"1m", "5m", "15m"}:
                raise ValueError("Extended POLICY_DECISION sourceResolution 1m/5m/15m olmalıdır.")
            cutoff = metadata.get("featureCutoffTimeMs")
            decision_time = event.get("decisionObservedAtMs")
            if isinstance(cutoff, bool) or not isinstance(cutoff, int):
                raise ValueError("Extended POLICY_DECISION featureCutoffTimeMs int olmalıdır.")
            if decision_time is not None and cutoff > int(decision_time):
                raise ValueError("Extended POLICY_DECISION featureCutoffTimeMs gelecekte olamaz.")
    for key in ("eventId", "simulationId", "eventType"):
        if not isinstance(event[key], str) or not event[key].strip():
            raise ValueError(f"event.{key} non-empty str olmalıdır.")
    if event["eventType"] not in EVENT_TYPES:
        raise ValueError("eventType geçersiz.")
    if isinstance(event["sequence"], bool) or not isinstance(event["sequence"], int) or event["sequence"] < 0:
        raise ValueError("event.sequence non-negative int olmalıdır.")
    if isinstance(event["eventTimeMs"], bool) or not isinstance(event["eventTimeMs"], int):
        raise ValueError("eventTimeMs int olmalıdır.")
    for key in ("decisionObservedAtMs", "executionTimeMs"):
        if event[key] is not None and (isinstance(event[key], bool) or not isinstance(event[key], int)):
            raise ValueError(f"{key} int/null olmalıdır.")
    if event["pathSnapshotId"] is not None and (not isinstance(event["pathSnapshotId"], str) or not event["pathSnapshotId"].strip()):
        raise ValueError("pathSnapshotId str/null olmalıdır.")
    for key in ("positionStateBefore", "positionStateAfter"):
        if event[key] is not None and event[key] not in {POSITION_LONG, POSITION_SHORT, POSITION_FLAT}:
            raise ValueError(f"{key} geçersiz.")
    if event["side"] is not None and event["side"] not in {"LONG", "SHORT"}:
        raise ValueError("event.side LONG/SHORT/null olmalıdır.")
    for key in ("price", "fraction", "remainingFraction"):
        if event[key] is not None:
            _finite(event[key], f"event.{key}", positive=(key == "price"), non_negative=(key != "price"))
    if event["remainingFraction"] is not None and float(event["remainingFraction"]) > 1.0 + 1e-12:
        raise ValueError("remainingFraction <= 1 olmalıdır.")
    if event["reason"] is not None and not isinstance(event["reason"], str):
        raise ValueError("event.reason str/null olmalıdır.")
    if not isinstance(event["metadata"], Mapping):
        raise ValueError("event.metadata mapping olmalıdır.")
    leakage = find_policy_observation_leakage(event["metadata"])
    if leakage:
        raise ValueError("Stage7 causal event metadata future/result leakage içeremez: " + ", ".join(leakage))
    _canonical_json(event)


def validate_policy_event_sequence(events: Sequence[Mapping], simulation_id: str) -> None:
    for index, event in enumerate(events):
        validate_policy_event_record(event)
        if event["simulationId"] != simulation_id or event["sequence"] != index or event["eventId"] != f"{simulation_id}:{index:04d}":
            raise ValueError("Stage7 event deterministic identity/order bozuk.")
    times = [event["eventTimeMs"] for event in events]
    if times != sorted(times):
        raise ValueError("Stage7 event times non-decreasing olmalıdır.")


def validate_policy_simulation_record(sim: Mapping) -> None:
    base_expected = {
        "schemaVersion", "engineVersion", "simulationId", "policyId", "policyVersion",
        "policyCapability", "policyConfig", "policyConfigHash", "executionConfig", "executionConfigHash", "lifecycleId", "symbol",
        "sourceDirection", "entryTimeMs", "entryPrice", "finalPositionState", "exitTimeMs",
        "exitPrice", "exitReason", "rawExitReason", "ambiguousBothHit", "grossReturnPct", "realizedGrossReturnPct", "executionCostPct",
        "netReturnPct", "maxPositionFraction", "finalPositionFraction", "eventCount", "decisionCount",
        "simulationQuality", "error", "inputFeatureArtifactSha256", "inputDerivedArtifactSha256",
        "fundingCostIncluded", "executionValidationStatus", "evaluationAnchorPathSnapshotId",
        "excludedFromStatistics", "legSummaries",
    }
    version_pair = (sim.get("schemaVersion"), sim.get("engineVersion"))
    if version_pair == (POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION):
        expected = base_expected
        extended = False
    elif version_pair == (POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION):
        expected = base_expected | {"sourceScheduleType", "executionResolvedThroughMs", "unresolvedReason"}
        extended = True
    else:
        raise ValueError("Stage7 simulation version uyuşmuyor.")
    if set(sim) != expected:
        raise ValueError("Stage7 simulation exact schema uyuşmuyor.")
    for key in ("simulationId", "policyId", "policyVersion", "policyConfigHash", "executionConfigHash", "lifecycleId", "symbol", "sourceDirection", "inputFeatureArtifactSha256", "inputDerivedArtifactSha256"):
        if not isinstance(sim[key], str) or not sim[key].strip():
            raise ValueError(f"simulation.{key} non-empty str olmalıdır.")
    if sim["policyCapability"] not in (CAPABILITY_LONG_ONLY, CAPABILITY_LONG_SHORT):
        raise ValueError("policyCapability geçersiz.")
    if not isinstance(sim["policyConfig"], Mapping) or not isinstance(sim["executionConfig"], Mapping):
        raise ValueError("policyConfig/executionConfig mapping olmalıdır.")
    expected_policy_hash = canonical_policy_config_hash(type("_P", (), {
        "policy_id": sim["policyId"], "policy_version": sim["policyVersion"],
        "capability": sim["policyCapability"], "policy_config": sim["policyConfig"],
    })())
    if sim["policyConfigHash"] != expected_policy_hash:
        raise ValueError("policyConfigHash payload ile uyuşmuyor.")
    try:
        cfg_payload = dict(sim["executionConfig"]); cfg_payload.pop("executionConfigVersion", None)
        cfg = PolicySimulationConfig(
            source_interval_minutes=cfg_payload["sourceIntervalMinutes"],
            tracked_horizon_minutes=cfg_payload["trackedHorizonMinutes"],
            execution_mode=cfg_payload["executionMode"],
            ambiguity_policy=cfg_payload["ambiguityPolicy"],
            allow_partials=cfg_payload["allowPartials"],
            allow_short=cfg_payload["allowShort"],
            cost_model=cfg_payload["costModel"],
            entry_bps=cfg_payload["entryBps"],
            exit_bps=cfg_payload["exitBps"],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"executionConfig geçersiz: {error}") from error
    if sim["executionConfigHash"] != policy_execution_config_hash(cfg):
        raise ValueError("executionConfigHash payload ile uyuşmuyor.")
    expected_simulation_id = deterministic_simulation_id(
        str(sim["lifecycleId"]), str(sim["policyConfigHash"]), str(sim["executionConfigHash"]),
        str(sim.get("sourceScheduleType", SOURCE_SCHEDULE_LEGACY_15M)),
    )
    if sim["simulationId"] != expected_simulation_id:
        raise ValueError("simulationId deterministic lifecycle/policy/execution hash ile uyuşmuyor.")
    if sim["sourceDirection"] != "LONG":
        raise ValueError("Stage7 v1 sourceDirection LONG olmalıdır.")
    quality = sim.get("simulationQuality")
    if quality == SIM_COMPLETE and sim["finalPositionState"] != POSITION_FLAT:
        raise ValueError("Completed simulation finalPositionState FLAT olmalıdır.")
    if quality == SIM_PARTIAL and sim["finalPositionState"] not in {POSITION_LONG, POSITION_SHORT, POSITION_FLAT}:
        raise ValueError("PARTIAL simulation finalPositionState geçersiz.")
    for key in ("entryTimeMs", "eventCount", "decisionCount"):
        if isinstance(sim[key], bool) or not isinstance(sim[key], int):
            raise ValueError(f"simulation.{key} int olmalıdır.")
    for key in ("exitTimeMs",):
        if sim[key] is not None and (isinstance(sim[key], bool) or not isinstance(sim[key], int)):
            raise ValueError(f"simulation.{key} int/null olmalıdır.")
    if sim["eventCount"] < 1 or sim["decisionCount"] < 0:
        raise ValueError("event/decision count geçersiz.")
    _finite(sim["entryPrice"], "entryPrice", positive=True)
    if sim["exitPrice"] is not None:
        _finite(sim["exitPrice"], "exitPrice", positive=True)
    for key in ("grossReturnPct", "realizedGrossReturnPct", "executionCostPct", "netReturnPct", "maxPositionFraction", "finalPositionFraction"):
        _finite(sim[key], key, non_negative=(key in {"executionCostPct", "maxPositionFraction", "finalPositionFraction"}))
    if abs(float(sim["grossReturnPct"]) - float(sim["realizedGrossReturnPct"])) > 1e-9:
        raise ValueError("Final simulation gross == realized gross olmalıdır.")
    if abs(float(sim["netReturnPct"]) - (float(sim["grossReturnPct"]) - float(sim["executionCostPct"]))) > 1e-9:
        raise ValueError("netReturnPct gross-cost ile eşleşmiyor.")
    if float(sim["finalPositionFraction"]) > 1.0 + 1e-12:
        raise ValueError("finalPositionFraction <= 1 olmalıdır.")
    if quality == SIM_COMPLETE and float(sim["finalPositionFraction"]) != 0.0:
        raise ValueError("Completed simulation final fraction 0 olmalıdır.")
    if quality == SIM_COMPLETE:
        if not isinstance(sim["rawExitReason"], str) or not sim["rawExitReason"].strip():
            raise ValueError("rawExitReason non-empty str olmalıdır.")
    elif sim["rawExitReason"] is not None and not isinstance(sim["rawExitReason"], str):
        raise ValueError("PARTIAL rawExitReason str/null olmalıdır.")
    if type(sim["ambiguousBothHit"]) is not bool:
        raise ValueError("ambiguousBothHit bool olmalıdır.")
    if sim["simulationQuality"] not in {SIM_COMPLETE, SIM_PARTIAL, SIM_FAILED}:
        raise ValueError("simulationQuality geçersiz.")
    if sim["simulationQuality"] == SIM_COMPLETE and sim["error"] is not None:
        raise ValueError("COMPLETE simulation error=null gerektirir.")
    if sim["error"] is not None and not isinstance(sim["error"], str):
        raise ValueError("simulation.error str/null olmalıdır.")
    if type(sim["fundingCostIncluded"]) is not bool or sim["fundingCostIncluded"]:
        raise ValueError("Stage7 fundingCostIncluded false olmalıdır.")
    if sim["executionValidationStatus"] not in {EXECUTION_VALIDATION_NOT_REPLAYED_1M, EXECUTION_VALIDATION_MIXED_SOURCE_V3}:
        raise ValueError("executionValidationStatus geçersiz.")
    if extended:
        if sim["sourceScheduleType"] not in {SOURCE_SCHEDULE_LEGACY_15M, SOURCE_SCHEDULE_MICRO_V3}:
            raise ValueError("sourceScheduleType geçersiz.")
        if isinstance(sim["executionResolvedThroughMs"], bool) or not isinstance(sim["executionResolvedThroughMs"], int):
            raise ValueError("executionResolvedThroughMs int olmalıdır.")
        if sim["simulationQuality"] == SIM_COMPLETE and sim["unresolvedReason"] is not None:
            raise ValueError("COMPLETE unresolvedReason=null gerektirir.")
        if sim["simulationQuality"] == SIM_PARTIAL and (not isinstance(sim["unresolvedReason"], str) or not sim["unresolvedReason"].strip()):
            raise ValueError("PARTIAL unresolvedReason non-empty str gerektirir.")
    if sim["evaluationAnchorPathSnapshotId"] is not None and not isinstance(sim["evaluationAnchorPathSnapshotId"], str):
        raise ValueError("evaluationAnchorPathSnapshotId str/null olmalıdır.")
    if type(sim["excludedFromStatistics"]) is not bool:
        raise ValueError("excludedFromStatistics bool olmalıdır.")
    if not isinstance(sim["legSummaries"], list) or (quality == SIM_COMPLETE and not sim["legSummaries"]):
        raise ValueError("COMPLETE legSummaries non-empty list olmalıdır.")
    sides: list[str] = []
    leg_gross = 0.0
    previous_exit_time: int | None = None
    for leg in sim["legSummaries"]:
        if not isinstance(leg, Mapping) or set(leg) != {"side", "entryPrice", "entryTimeMs", "exitPrice", "exitTimeMs", "exitReason", "grossReturnContributionPct"}:
            raise ValueError("leg summary shape geçersiz.")
        if leg["side"] not in {"LONG", "SHORT"}:
            raise ValueError("leg side geçersiz.")
        sides.append(str(leg["side"]))
        _finite(leg["entryPrice"], "leg.entryPrice", positive=True)
        _finite(leg["exitPrice"], "leg.exitPrice", positive=True)
        _finite(leg["grossReturnContributionPct"], "leg.gross")
        for time_key in ("entryTimeMs", "exitTimeMs"):
            if isinstance(leg[time_key], bool) or not isinstance(leg[time_key], int):
                raise ValueError(f"leg.{time_key} int olmalıdır.")
        if int(leg["entryTimeMs"]) > int(leg["exitTimeMs"]):
            raise ValueError("leg entryTimeMs <= exitTimeMs olmalıdır.")
        if previous_exit_time is not None and int(leg["entryTimeMs"]) < previous_exit_time:
            raise ValueError("Leg chronology overlap edemez.")
        previous_exit_time = int(leg["exitTimeMs"])
        if not isinstance(leg["exitReason"], str) or not leg["exitReason"].strip():
            raise ValueError("leg.exitReason non-empty str olmalıdır.")
        leg_gross += float(leg["grossReturnContributionPct"])
    if quality == SIM_COMPLETE:
        if sides not in (["LONG"], ["LONG", "SHORT"]):
            raise ValueError("Stage7 v1 leg sequence LONG veya LONG->SHORT olmalıdır.")
        if abs(leg_gross - float(sim["grossReturnPct"])) > 1e-8:
            raise ValueError("legSummaries gross toplamı simulation gross ile uyuşmuyor.")
        last_leg = sim["legSummaries"][-1]
        if int(last_leg["exitTimeMs"]) != int(sim["exitTimeMs"]):
            raise ValueError("Final leg exitTime simulation exitTime ile uyuşmuyor.")
        if abs(float(last_leg["exitPrice"]) - float(sim["exitPrice"])) > 1e-12:
            raise ValueError("Final leg exitPrice simulation exitPrice ile uyuşmuyor.")
        if str(last_leg["exitReason"]) != str(sim["exitReason"]):
            raise ValueError("Final leg exitReason simulation exitReason ile uyuşmuyor.")
    else:
        if sides not in ([], ["LONG"], ["LONG", "SHORT"]):
            raise ValueError("PARTIAL leg sequence geçersiz.")
        if abs(leg_gross - float(sim["grossReturnPct"])) > 1e-8 and sim["legSummaries"]:
            # A partially closed current leg may have realized PnL not yet materialized as a completed leg summary.
            if sim["finalPositionState"] == POSITION_FLAT:
                raise ValueError("PARTIAL FLAT leg gross mismatch.")
    _canonical_json(sim)


__all__ = [
    "PolicySimulationError", "PolicySourceIntegrityError", "validate_policy_source_lifecycle",
    "simulate_policy_for_lifecycle", "simulate_policy_for_micro_schedule",
    "validate_policy_event_record", "validate_policy_event_sequence",
    "validate_simulation_against_source_events", "validate_micro_simulation_against_schedule",
    "validate_policy_simulation_record", "deterministic_simulation_id",
    "deterministic_action_id", "deterministic_order_id", "reconstruct_order_id_from_decision_event",
    "EXIT_TRACK_END_FORCE_CLOSE", "EXIT_POLICY_MARKET", "EXIT_POLICY_PARTIAL_COMPLETE",
    "EVENT_POSITION_OPENED", "EVENT_POLICY_DECISION", "EVENT_ORDER_UPDATED", "EVENT_ORDER_CANCELLED",
    "EVENT_MARKET_EXIT", "EVENT_PARTIAL_EXIT", "EVENT_TAKE_PROFIT_HIT", "EVENT_STOP_LOSS_HIT",
    "EVENT_FORCED_TRACK_END_CLOSE", "EVENT_POSITION_CLOSED",
    "SOURCE_SCHEDULE_LEGACY_15M", "SOURCE_SCHEDULE_MICRO_V3",
]
