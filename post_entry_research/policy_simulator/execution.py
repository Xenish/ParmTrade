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
    validate_policy_source_schedule, policy_execution_config_hash,
)
from .models import (
    ACTION_ENTER_SHORT, ACTION_EXIT_LONG, ACTION_EXIT_SHORT, ACTION_HOLD,
    ACTION_SET_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT, ACTION_SET_SHORT_STOP,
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
EVENT_MARKET_EXIT = "MARKET_EXIT"
EVENT_PARTIAL_EXIT = "PARTIAL_EXIT"
EVENT_TAKE_PROFIT_HIT = "TAKE_PROFIT_HIT"
EVENT_STOP_LOSS_HIT = "STOP_LOSS_HIT"
EVENT_FORCED_TRACK_END_CLOSE = "FORCED_TRACK_END_CLOSE"
EVENT_POSITION_CLOSED = "POSITION_CLOSED"
EVENT_TYPES = {
    EVENT_POSITION_OPENED, EVENT_POLICY_DECISION, EVENT_ORDER_UPDATED,
    EVENT_MARKET_EXIT, EVENT_PARTIAL_EXIT, EVENT_TAKE_PROFIT_HIT,
    EVENT_STOP_LOSS_HIT, EVENT_FORCED_TRACK_END_CLOSE, EVENT_POSITION_CLOSED,
}

EXIT_TRACK_END_FORCE_CLOSE = "TRACK_END_FORCE_CLOSE"
EXIT_POLICY_MARKET = "POLICY_MARKET_EXIT"
EXIT_POLICY_PARTIAL_COMPLETE = "POLICY_PARTIAL_COMPLETED_POSITION"
EXIT_SHORT_POLICY_MARKET = "POLICY_SHORT_MARKET_EXIT"
EXECUTION_VALIDATION_NOT_REPLAYED_1M = "NOT_REPLAYED_1M"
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


@dataclass
class _EngineState:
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
    def __init__(self, simulation_id: str) -> None:
        self.simulation_id = simulation_id
        self.events: list[dict[str, Any]] = []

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
            "schemaVersion": POST_ENTRY_POLICY_SCHEMA_VERSION,
            "engineVersion": POST_ENTRY_POLICY_ENGINE_VERSION,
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
        if action.type in (ACTION_EXIT_LONG, ACTION_SET_LONG_STOP, ACTION_SET_LONG_TAKE_PROFIT, ACTION_TAKE_PARTIAL_LONG):
            if state.position_state != POSITION_LONG:
                raise PolicySimulationError(f"{action.type} LONG_OPEN gerektirir.")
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
                            policy: ResearchPolicy, config: PolicySimulationConfig, log: _EventLog) -> bool:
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
    for action in decision.actions:
        if action.type == ACTION_SET_LONG_STOP:
            state.active_stop = _Order(float(action.price), path_id, mode)
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="LONG",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_LONG_STOP", metadata={"executionMode": mode})
        elif action.type == ACTION_SET_LONG_TAKE_PROFIT:
            state.active_take_profit = _Order(float(action.price), path_id, mode)
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="LONG",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_LONG_TAKE_PROFIT", metadata={"executionMode": mode})
        elif action.type == ACTION_SET_SHORT_STOP:
            state.active_stop = _Order(float(action.price), path_id, mode)
            log.add(EVENT_ORDER_UPDATED, open_time, path_snapshot_id=path_id,
                    decision_observed_at_ms=decision_time, execution_time_ms=open_time,
                    before=state.position_state, after=state.position_state, side="SHORT",
                    price=action.price, fraction=None, remaining_fraction=state.remaining_fraction,
                    reason="SET_SHORT_STOP", metadata={"executionMode": mode})
        elif action.type == ACTION_SET_SHORT_TAKE_PROFIT:
            state.active_take_profit = _Order(float(action.price), path_id, mode)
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


def deterministic_simulation_id(lifecycle_id: str, policy_config_hash: str, execution_config_hash: str) -> str:
    return f"SIM:{lifecycle_id}:{policy_config_hash[:16]}:{execution_config_hash[:16]}"


def simulate_policy_for_lifecycle(
    feature_rows: Sequence[Mapping], derived_rows: Sequence[Mapping], policy: ResearchPolicy,
    *, config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG,
    input_feature_sha256: str = "UNBOUND", input_derived_sha256: str = "UNBOUND",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Replay one lifecycle causally. Stage-6 is deliberately absent from this API."""
    validate_policy_source_lifecycle(feature_rows, derived_rows, config=config)
    feature_rows = list(feature_rows); derived_rows = list(derived_rows)
    policy_hash = canonical_policy_config_hash(policy)
    execution_hash = policy_execution_config_hash(config)
    lifecycle_id = str(feature_rows[0]["lifecycleId"])
    simulation_id = deterministic_simulation_id(lifecycle_id, policy_hash, execution_hash)
    log = _EventLog(simulation_id)
    entry = feature_rows[0]
    entry_price = _finite(entry["entryPrice"], "entryPrice", positive=True)
    state = _EngineState(
        position_state=POSITION_LONG, remaining_fraction=1.0,
        long_entry_price=entry_price, long_entry_time_ms=int(entry["entryTimeMs"]),
        execution_cost_pct=_entry_cost(config, 1.0),
    )
    log.add(EVENT_POSITION_OPENED, int(entry["entryTimeMs"]), path_snapshot_id=entry["pathSnapshotId"],
            execution_time_ms=int(entry["entryTimeMs"]), before=POSITION_FLAT, after=POSITION_LONG,
            side="LONG", price=entry_price, fraction=1.0, remaining_fraction=1.0, reason="LIFECYCLE_ENTRY")
    entry_obs = PolicyObservation.from_source_rows(entry, derived_rows[0])
    policy_state = policy.initialize(entry_obs)
    queued: PolicyDecision | None = None
    decision_count = 0

    for index, (feature, derived) in enumerate(zip(feature_rows, derived_rows)):
        is_final = index == len(feature_rows) - 1
        if index > 0:
            bar = feature["latestClosed15mBar"]
            _execute_queued_actions(queued, bar=bar, state=state, policy=policy, config=config, log=log)
            queued = None
            if state.position_state in (POSITION_LONG, POSITION_SHORT):
                _maybe_marketable_at_open(bar=bar, state=state, policy=policy, config=config, log=log)
            if state.position_state in (POSITION_LONG, POSITION_SHORT):
                _simulate_intrabar_orders(bar=bar, state=state, policy=policy, config=config, log=log)
            if state.position_state == POSITION_LONG:
                _legacy_time_stop_if_due(current_row=feature, state=state, policy=policy, config=config, log=log)
        if is_final:
            _force_close_at_track_end(current_row=feature, state=state, policy=policy, config=config, log=log)
            break
        if _should_call_policy(state, policy):
            obs = PolicyObservation.from_source_rows(feature, derived)
            decision = policy.decide(obs, policy_state)
            if not isinstance(decision, PolicyDecision):
                raise PolicySimulationError("policy.decide PolicyDecision döndürmelidir.")
            if decision.policy_id != policy.policy_id or decision.path_snapshot_id != obs.path_snapshot_id or decision.analysis_time_ms != obs.analysis_time_ms:
                raise PolicySimulationError("PolicyDecision identity observation/policy ile uyuşmuyor.")
            _decision_valid_for_state(decision, state, policy, config)
            decision_count += 1
            log.add(EVENT_POLICY_DECISION, obs.analysis_time_ms, path_snapshot_id=obs.path_snapshot_id,
                    decision_observed_at_ms=obs.analysis_time_ms, execution_time_ms=None,
                    before=state.position_state, after=state.position_state,
                    side="LONG" if state.position_state == POSITION_LONG else "SHORT" if state.position_state == POSITION_SHORT else None,
                    remaining_fraction=state.remaining_fraction, reason="POLICY_DECISION",
                    metadata=decision.to_dict())
            queued = decision

    if state.position_state != POSITION_FLAT:
        raise PolicySimulationError("Simulation track end sonrası FLAT olmalıdır.")
    gross = state.realized_gross
    net = gross - state.execution_cost_pct
    sim = {
        "schemaVersion": POST_ENTRY_POLICY_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_POLICY_ENGINE_VERSION,
        "simulationId": simulation_id,
        "policyId": policy.policy_id,
        "policyVersion": policy.policy_version,
        "policyCapability": policy.capability,
        "policyConfig": deepcopy(dict(policy.policy_config)),
        "policyConfigHash": policy_hash,
        "executionConfig": config.to_dict(),
        "executionConfigHash": execution_hash,
        "lifecycleId": lifecycle_id,
        "symbol": entry["symbol"],
        "sourceDirection": entry["sourceDirection"],
        "entryTimeMs": int(entry["entryTimeMs"]),
        "entryPrice": entry_price,
        "finalPositionState": POSITION_FLAT,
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
        "finalPositionFraction": 0.0,
        "eventCount": len(log.events),
        "decisionCount": decision_count,
        "simulationQuality": SIM_COMPLETE,
        "error": None,
        "inputFeatureArtifactSha256": str(input_feature_sha256),
        "inputDerivedArtifactSha256": str(input_derived_sha256),
        "fundingCostIncluded": False,
        "executionValidationStatus": EXECUTION_VALIDATION_NOT_REPLAYED_1M,
        "evaluationAnchorPathSnapshotId": state.evaluation_anchor_path_snapshot_id,
        "excludedFromStatistics": state.excluded_from_statistics,
        "legSummaries": deepcopy(state.leg_summaries),
    }
    validate_policy_simulation_record(sim)
    if len(log.events) != sim["eventCount"]:
        raise PolicySimulationError("Event count mismatch.")
    return sim, deepcopy(log.events)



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
                       fraction: float | None = None, event: Mapping | None = None) -> None:
        actions, decision_time = decision_for(path_id)
        matches = [a for a in actions if a.get("type") == action_type]
        if len(matches) != 1:
            raise PolicySourceIntegrityError(f"Execution event {action_type} decision action ile uyuşmuyor.")
        action = matches[0]
        if price is not None and abs(float(action.get("price")) - float(price)) > 1e-12:
            raise PolicySourceIntegrityError(f"{action_type} action/event price mismatch.")
        if fraction is not None and abs(float(action.get("fraction")) - float(fraction)) > 1e-12:
            raise PolicySourceIntegrityError(f"{action_type} action/event fraction mismatch.")
        if event is not None and event.get("decisionObservedAtMs") != decision_time:
            raise PolicySourceIntegrityError(f"{action_type} decisionObservedAtMs source decision ile uyuşmuyor.")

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
            expected_meta = {"decisionId", "policyId", "pathSnapshotId", "analysisTimeMs", "actions", "reasonCodes", "policyMetadata"}
            if not isinstance(meta, Mapping) or set(meta) != expected_meta:
                raise PolicySourceIntegrityError("POLICY_DECISION metadata exact schema mismatch.")
            if meta.get("pathSnapshotId") != event["pathSnapshotId"] or meta.get("analysisTimeMs") != source_time or meta.get("policyId") != sim["policyId"]:
                raise PolicySourceIntegrityError("POLICY_DECISION metadata identity mismatch.")
            if not isinstance(meta.get("actions"), list) or not meta["actions"]:
                raise PolicySourceIntegrityError("POLICY_DECISION actions non-empty list olmalıdır.")
            if not isinstance(meta.get("reasonCodes"), list) or any(not isinstance(code, str) or not code.strip() for code in meta["reasonCodes"]):
                raise PolicySourceIntegrityError("POLICY_DECISION reasonCodes list[non-empty str] olmalıdır.")
            if not isinstance(meta.get("policyMetadata"), Mapping):
                raise PolicySourceIntegrityError("POLICY_DECISION policyMetadata mapping olmalıdır.")
            try:
                actions = tuple(PolicyAction(**dict(action)) for action in meta["actions"])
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
            if rebuilt.to_dict() != dict(meta):
                raise PolicySourceIntegrityError("POLICY_DECISION deterministic identity/payload mismatch.")
            validate_policy_decision_structure(rebuilt)
            path_id = str(event["pathSnapshotId"])
            if path_id in decision_actions:
                raise PolicySourceIntegrityError("Aynı pathSnapshotId için duplicate POLICY_DECISION.")
            decision_actions[path_id] = [a.to_dict() for a in actions]
            decision_times[path_id] = source_time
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
            order = {"price": float(event["price"]), "mode": mode, "side": event["side"]}
            reason = str(event["reason"])
            if reason == "SET_LONG_STOP": action_type = ACTION_SET_LONG_STOP; active_stop = order
            elif reason == "SET_LONG_TAKE_PROFIT": action_type = ACTION_SET_LONG_TAKE_PROFIT; active_tp = order
            elif reason == "SET_SHORT_STOP": action_type = ACTION_SET_SHORT_STOP; active_stop = order
            elif reason == "SET_SHORT_TAKE_PROFIT": action_type = ACTION_SET_SHORT_TAKE_PROFIT; active_tp = order
            else: raise PolicySourceIntegrityError("ORDER_UPDATED reason unknown.")
            require_action(str(event["pathSnapshotId"]), action_type, price=float(event["price"]), event=event)
            if event["side"] != current_side:
                raise PolicySourceIntegrityError("ORDER_UPDATED side current position ile uyuşmuyor.")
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
    if event["schemaVersion"] != POST_ENTRY_POLICY_SCHEMA_VERSION or event["engineVersion"] != POST_ENTRY_POLICY_ENGINE_VERSION:
        raise ValueError("Stage7 event version uyuşmuyor.")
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
    expected = {
        "schemaVersion", "engineVersion", "simulationId", "policyId", "policyVersion",
        "policyCapability", "policyConfig", "policyConfigHash", "executionConfig", "executionConfigHash", "lifecycleId", "symbol",
        "sourceDirection", "entryTimeMs", "entryPrice", "finalPositionState", "exitTimeMs",
        "exitPrice", "exitReason", "rawExitReason", "ambiguousBothHit", "grossReturnPct", "realizedGrossReturnPct", "executionCostPct",
        "netReturnPct", "maxPositionFraction", "finalPositionFraction", "eventCount", "decisionCount",
        "simulationQuality", "error", "inputFeatureArtifactSha256", "inputDerivedArtifactSha256",
        "fundingCostIncluded", "executionValidationStatus", "evaluationAnchorPathSnapshotId",
        "excludedFromStatistics", "legSummaries",
    }
    if set(sim) != expected:
        raise ValueError("Stage7 simulation exact schema uyuşmuyor.")
    if sim["schemaVersion"] != POST_ENTRY_POLICY_SCHEMA_VERSION or sim["engineVersion"] != POST_ENTRY_POLICY_ENGINE_VERSION:
        raise ValueError("Stage7 simulation version uyuşmuyor.")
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
        str(sim["lifecycleId"]), str(sim["policyConfigHash"]), str(sim["executionConfigHash"])
    )
    if sim["simulationId"] != expected_simulation_id:
        raise ValueError("simulationId deterministic lifecycle/policy/execution hash ile uyuşmuyor.")
    if sim["sourceDirection"] != "LONG":
        raise ValueError("Stage7 v1 sourceDirection LONG olmalıdır.")
    if sim["finalPositionState"] != POSITION_FLAT:
        raise ValueError("Completed simulation finalPositionState FLAT olmalıdır.")
    for key in ("entryTimeMs", "exitTimeMs", "eventCount", "decisionCount"):
        if isinstance(sim[key], bool) or not isinstance(sim[key], int):
            raise ValueError(f"simulation.{key} int olmalıdır.")
    if sim["eventCount"] < 2 or sim["decisionCount"] < 0:
        raise ValueError("event/decision count geçersiz.")
    _finite(sim["entryPrice"], "entryPrice", positive=True)
    _finite(sim["exitPrice"], "exitPrice", positive=True)
    for key in ("grossReturnPct", "realizedGrossReturnPct", "executionCostPct", "netReturnPct", "maxPositionFraction", "finalPositionFraction"):
        _finite(sim[key], key, non_negative=(key in {"executionCostPct", "maxPositionFraction", "finalPositionFraction"}))
    if abs(float(sim["grossReturnPct"]) - float(sim["realizedGrossReturnPct"])) > 1e-9:
        raise ValueError("Final simulation gross == realized gross olmalıdır.")
    if abs(float(sim["netReturnPct"]) - (float(sim["grossReturnPct"]) - float(sim["executionCostPct"]))) > 1e-9:
        raise ValueError("netReturnPct gross-cost ile eşleşmiyor.")
    if float(sim["finalPositionFraction"]) != 0.0:
        raise ValueError("Completed simulation final fraction 0 olmalıdır.")
    if not isinstance(sim["rawExitReason"], str) or not sim["rawExitReason"].strip():
        raise ValueError("rawExitReason non-empty str olmalıdır.")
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
    if sim["executionValidationStatus"] != EXECUTION_VALIDATION_NOT_REPLAYED_1M:
        raise ValueError("executionValidationStatus geçersiz.")
    if sim["evaluationAnchorPathSnapshotId"] is not None and not isinstance(sim["evaluationAnchorPathSnapshotId"], str):
        raise ValueError("evaluationAnchorPathSnapshotId str/null olmalıdır.")
    if type(sim["excludedFromStatistics"]) is not bool:
        raise ValueError("excludedFromStatistics bool olmalıdır.")
    if not isinstance(sim["legSummaries"], list) or not sim["legSummaries"]:
        raise ValueError("legSummaries non-empty list olmalıdır.")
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
    _canonical_json(sim)


__all__ = [
    "PolicySimulationError", "PolicySourceIntegrityError", "validate_policy_source_lifecycle",
    "simulate_policy_for_lifecycle", "validate_policy_event_record", "validate_policy_event_sequence",
    "validate_simulation_against_source_events",
    "validate_policy_simulation_record", "deterministic_simulation_id",
    "EXIT_TRACK_END_FORCE_CLOSE", "EXIT_POLICY_MARKET", "EXIT_POLICY_PARTIAL_COMPLETE",
    "EVENT_POSITION_OPENED", "EVENT_POLICY_DECISION", "EVENT_ORDER_UPDATED", "EVENT_MARKET_EXIT",
    "EVENT_PARTIAL_EXIT", "EVENT_TAKE_PROFIT_HIT", "EVENT_STOP_LOSS_HIT",
    "EVENT_FORCED_TRACK_END_CLOSE", "EVENT_POSITION_CLOSED",
]
