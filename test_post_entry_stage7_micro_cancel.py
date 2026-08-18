import copy
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from post_entry_research.policy_simulator.config import (
    POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION,
    POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION,
    POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION,
    POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION,
)
from post_entry_research.policy_simulator.execution import (
    EVENT_ORDER_CANCELLED,
    EVENT_ORDER_UPDATED,
    EVENT_POLICY_DECISION,
    EVENT_STOP_LOSS_HIT,
    PolicySimulationError,
    SOURCE_SCHEDULE_MICRO_V3,
    deterministic_order_id,
    reconstruct_order_id_from_decision_event,
    simulate_policy_for_lifecycle,
    simulate_policy_for_micro_schedule,
    validate_micro_simulation_against_schedule,
    validate_simulation_against_source_events,
    validate_policy_event_record,
    validate_policy_simulation_record,
)
from post_entry_research.policy_simulator.micro_source import (
    ExecutionSourceStep,
    MicroExecutionSchedule,
    MICRO_EXECUTION_SCHEDULE_TYPE,
    MICRO_EXECUTION_SCHEDULE_VERSION,
    RESOLUTION_MICRO_1M,
    RESOLUTION_STAGE5,
    RESOLUTION_UNIVERSAL_5M,
    build_micro_execution_schedule,
)
from post_entry_research.policy_simulator.models import (
    ACTION_CANCEL_LONG_STOP,
    ACTION_HOLD,
    ACTION_SET_LONG_STOP,
    ACTION_SET_LONG_TAKE_PROFIT,
    CAPABILITY_LONG_ONLY,
    CAPABILITY_LONG_SHORT,
    PolicyAction,
    PolicyDecision,
)
from post_entry_research.policy_simulator.policies import NoOpPolicy
from post_entry_stage7_test_helpers import load_sources

MINUTE_MS = 60_000
ENTRY = 9_000_000
TSTAR = ENTRY + 30 * MINUTE_MS
EVAL_END = ENTRY + 240 * MINUTE_MS
LIFECYCLE = "L-PH6-001"
SYMBOL = "TESTUSDT"


def _payload(analysis_time_ms, *, analysis_price=100.0):
    return {
        "datasetId": "PHASE6-FIXTURE",
        "lifecycleId": LIFECYCLE,
        "symbol": SYMBOL,
        "sourceDirection": "LONG",
        "entryTimeMs": ENTRY,
        "entryPrice": 100.0,
        "analysisTimeMs": int(analysis_time_ms),
        "minutesSinceEntry": (int(analysis_time_ms) - ENTRY) // MINUTE_MS,
        "analysisPrice": float(analysis_price),
    }


def _bar(open_time_ms, close_boundary_ms, *, open_price=100.0, high=100.5, low=99.5, close=100.0):
    return {
        "openTimeMs": int(open_time_ms),
        "closeTimeMs": int(close_boundary_ms) - 1,
        "closeBoundaryMs": int(close_boundary_ms),
        "open": float(open_price),
        "high": float(high),
        "low": float(low),
        "close": float(close),
    }


def make_schedule():
    steps = []
    # Phase4 exact T*+1..T*+15 1m burst.
    for i in range(1, 16):
        analysis = TSTAR + i * MINUTE_MS
        steps.append(ExecutionSourceStep(
            source_observation_id=f"MICRO:{i:02d}",
            source_resolution=RESOLUTION_MICRO_1M,
            analysis_time_ms=analysis,
            open_time_ms=analysis - MINUTE_MS,
            close_boundary_ms=analysis,
            bar=_bar(analysis - MINUTE_MS, analysis),
            causal_payload=_payload(analysis),
        ))
    # Universal5m begins with [T*+15,T*+20), not the overlapping T*+15 row.
    analysis = TSTAR + 20 * MINUTE_MS
    while analysis <= EVAL_END:
        steps.append(ExecutionSourceStep(
            source_observation_id=f"U5:{analysis}",
            source_resolution=RESOLUTION_UNIVERSAL_5M,
            analysis_time_ms=analysis,
            open_time_ms=analysis - 5 * MINUTE_MS,
            close_boundary_ms=analysis,
            bar=_bar(analysis - 5 * MINUTE_MS, analysis),
            causal_payload=_payload(analysis),
        ))
        analysis += 5 * MINUTE_MS
    return MicroExecutionSchedule(
        schedule_type=MICRO_EXECUTION_SCHEDULE_TYPE,
        schedule_version=MICRO_EXECUTION_SCHEDULE_VERSION,
        entry_source_observation_id="U5:T0",
        initial_source_observation_id="STAGE5:TSTAR",
        initial_source_resolution=RESOLUTION_STAGE5,
        initial_analysis_time_ms=TSTAR,
        initial_payload=_payload(TSTAR),
        steps=tuple(steps),
        evaluation_end_ms=EVAL_END,
    )


def mutate_step(schedule, index, *, bar):
    steps = list(schedule.steps)
    steps[index] = replace(steps[index], bar=bar)
    return replace(schedule, steps=tuple(steps))


class StatefulOrderPolicy:
    policy_version = "1.0"
    capability = CAPABILITY_LONG_ONLY

    def __init__(self, scenario="replace_cancel", *, stop_a=90.0, stop_b=80.0):
        self.scenario = scenario
        self.stop_a = float(stop_a)
        self.stop_b = float(stop_b)
        self.policy_id = "PH6_" + scenario.upper()
        self.seen = {}
        self.order_a = None
        self.order_b = None

    @property
    def policy_config(self):
        return {"scenario": self.scenario, "stopA": self.stop_a, "stopB": self.stop_b}

    def initialize(self, entry_observation):
        self.seen[entry_observation.analysis_time_ms] = dict(entry_observation.execution_state)
        return {}

    def _decision(self, observation, action):
        return PolicyDecision(
            policy_id=self.policy_id,
            path_snapshot_id=observation.path_snapshot_id,
            analysis_time_ms=observation.analysis_time_ms,
            actions=(action,),
            reason_codes=(self.scenario,),
        )

    def decide(self, observation, state):
        self.seen[observation.analysis_time_ms] = dict(observation.execution_state)
        now = observation.analysis_time_ms
        active = observation.execution_state.get("activeLongStopOrderId")
        if now == TSTAR:
            if self.scenario in {"cancel_no_active"}:
                return self._decision(observation, PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id="ORD:missing"))
            return self._decision(observation, PolicyAction(ACTION_SET_LONG_STOP, price=self.stop_a))
        if now == TSTAR + MINUTE_MS:
            self.order_a = active
            if self.scenario in {"set_then_cancel", "cancel_boundary", "active_gap_cancel"}:
                return self._decision(observation, PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id=active))
            if self.scenario in {"replace_cancel", "stale_cancel"}:
                return self._decision(observation, PolicyAction(ACTION_SET_LONG_STOP, price=self.stop_b))
        if now == TSTAR + 2 * MINUTE_MS:
            self.order_b = active
            if self.scenario == "replace_cancel":
                return self._decision(observation, PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id=active))
            if self.scenario == "stale_cancel":
                return self._decision(observation, PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id=self.order_a))
        return self._decision(observation, PolicyAction(ACTION_HOLD))


class SetOnlyPolicy(StatefulOrderPolicy):
    def __init__(self):
        super().__init__("pending_set")

    def decide(self, observation, state):
        self.seen[observation.analysis_time_ms] = dict(observation.execution_state)
        if observation.analysis_time_ms == TSTAR:
            return self._decision(observation, PolicyAction(ACTION_SET_LONG_STOP, price=self.stop_a))
        return self._decision(observation, PolicyAction(ACTION_HOLD))


class ExitThenCancelPolicy(StatefulOrderPolicy):
    capability = CAPABILITY_LONG_SHORT

    def __init__(self):
        super().__init__("exit_then_cancel")
        from post_entry_research.policy_simulator.models import ACTION_EXIT_LONG
        self._exit = ACTION_EXIT_LONG

    def decide(self, observation, state):
        self.seen[observation.analysis_time_ms] = dict(observation.execution_state)
        if observation.analysis_time_ms == TSTAR:
            return self._decision(observation, PolicyAction(self._exit))
        return self._decision(observation, PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id="ORD:any"))




class LegacyCancelPolicy:
    policy_id = "PH6_LEGACY_CANCEL"
    policy_version = "1.0"
    capability = CAPABILITY_LONG_ONLY

    def __init__(self, t0, t15):
        self.t0 = t0; self.t15 = t15; self.active_id = None

    @property
    def policy_config(self):
        return {"stopPrice": 1.0}

    def initialize(self, observation):
        return {}

    def decide(self, observation, state):
        if observation.analysis_time_ms == self.t0:
            action = PolicyAction(ACTION_SET_LONG_STOP, price=1.0)
        elif observation.analysis_time_ms == self.t15:
            self.active_id = observation.execution_state.get("activeLongStopOrderId")
            action = PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id=self.active_id)
        else:
            action = PolicyAction(ACTION_HOLD)
        return PolicyDecision(
            policy_id=self.policy_id, path_snapshot_id=observation.path_snapshot_id,
            analysis_time_ms=observation.analysis_time_ms, actions=(action,), reason_codes=("LEGACY_CANCEL",),
        )

class SimulationScopedOrderPolicy:
    policy_id = "PH6_SIM_SCOPE"
    capability = CAPABILITY_LONG_ONLY

    def __init__(self, *, policy_version: str, config_tag: str, foreign_cancel_order_id: str | None = None):
        self.policy_version = policy_version
        self.config_tag = config_tag
        self.foreign_cancel_order_id = foreign_cancel_order_id
        self.active_id = None

    @property
    def policy_config(self):
        return {"configTag": self.config_tag, "stopPrice": 90.0}

    def initialize(self, observation):
        return {}

    def decide(self, observation, state):
        if observation.analysis_time_ms == TSTAR:
            action = PolicyAction(ACTION_SET_LONG_STOP, price=90.0)
        elif observation.analysis_time_ms == TSTAR + MINUTE_MS:
            self.active_id = observation.execution_state.get("activeLongStopOrderId")
            if self.foreign_cancel_order_id is not None:
                action = PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id=self.foreign_cancel_order_id)
            else:
                action = PolicyAction(ACTION_HOLD)
        else:
            action = PolicyAction(ACTION_HOLD)
        return PolicyDecision(
            policy_id=self.policy_id, path_snapshot_id=observation.path_snapshot_id,
            analysis_time_ms=observation.analysis_time_ms, actions=(action,),
            reason_codes=("SIM_SCOPE",),
        )

class ActiveTpThenSetStopPolicy(StatefulOrderPolicy):
    def __init__(self):
        super().__init__("active_tp_then_set")

    def decide(self, observation, state):
        self.seen[observation.analysis_time_ms] = dict(observation.execution_state)
        if observation.analysis_time_ms == TSTAR:
            return self._decision(observation, PolicyAction(ACTION_SET_LONG_TAKE_PROFIT, price=110.0))
        if observation.analysis_time_ms == TSTAR + MINUTE_MS:
            return self._decision(observation, PolicyAction(ACTION_SET_LONG_STOP, price=90.0))
        return self._decision(observation, PolicyAction(ACTION_HOLD))


class Phase6A1A2OrderIdentityTest(unittest.TestCase):
    def test_a1_active_order_identity_observable_replace_stale_and_valid_cancel(self):
        schedule = make_schedule()
        policy = StatefulOrderPolicy("replace_cancel")
        sim, events = simulate_policy_for_micro_schedule(schedule, policy)
        self.assertEqual(sim["simulationQuality"], "COMPLETE")
        a_state = policy.seen[TSTAR + MINUTE_MS]
        b_state = policy.seen[TSTAR + 2 * MINUTE_MS]
        self.assertTrue(a_state["activeLongStopOrderId"].startswith("ORD:"))
        self.assertEqual(a_state["activeLongStopPrice"], 90.0)
        self.assertTrue(a_state["activeLongStopOriginDecisionId"].startswith("DEC:"))
        self.assertTrue(b_state["activeLongStopOrderId"].startswith("ORD:"))
        self.assertNotEqual(a_state["activeLongStopOrderId"], b_state["activeLongStopOrderId"])
        self.assertEqual(b_state["activeLongStopPrice"], 80.0)
        cancel_decision = next(e for e in events if e["eventType"] == EVENT_POLICY_DECISION and e["eventTimeMs"] == TSTAR + 2*MINUTE_MS)
        self.assertEqual(cancel_decision["metadata"]["sourceObservationId"], "MICRO:02")
        self.assertEqual(cancel_decision["metadata"]["sourceResolution"], "1m")
        self.assertEqual(cancel_decision["metadata"]["featureCutoffTimeMs"], TSTAR + 2*MINUTE_MS)
        cancel = next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED)
        self.assertEqual(cancel["metadata"]["orderId"], b_state["activeLongStopOrderId"])
        self.assertEqual(cancel["metadata"]["requestedOrderId"], b_state["activeLongStopOrderId"])

        stale = StatefulOrderPolicy("stale_cancel")
        with self.assertRaises(PolicySimulationError):
            simulate_policy_for_micro_schedule(schedule, stale)

    def test_a2_order_id_reconstructs_from_persisted_decision_and_durable_replay(self):
        schedule = make_schedule()
        policy = StatefulOrderPolicy("replace_cancel")
        sim, events = simulate_policy_for_micro_schedule(schedule, policy, input_feature_sha256="a"*64, input_derived_sha256="b"*64)
        decision_events = [e for e in events if e["eventType"] == EVENT_POLICY_DECISION]
        initial_decision = next(e for e in decision_events if e["eventTimeMs"] == TSTAR)
        replace_decision = next(e for e in decision_events if e["eventTimeMs"] == TSTAR + MINUTE_MS)
        order_a = reconstruct_order_id_from_decision_event(
            lifecycle_id=LIFECYCLE, decision_event=initial_decision, action_index=0, order_type="LONG_STOP")
        order_b = reconstruct_order_id_from_decision_event(
            lifecycle_id=LIFECYCLE, decision_event=replace_decision, action_index=0, order_type="LONG_STOP")
        self.assertEqual(order_a, policy.seen[TSTAR + MINUTE_MS]["activeLongStopOrderId"])
        self.assertEqual(order_b, policy.seen[TSTAR + 2 * MINUTE_MS]["activeLongStopOrderId"])
        self.assertNotEqual(order_a, order_b)
        cancel = next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED)
        self.assertEqual(cancel["metadata"]["orderId"], order_b)
        self.assertEqual(cancel["metadata"]["requestedOrderId"], order_b)
        validate_micro_simulation_against_schedule(sim, events, schedule)

        # Re-running the same source and causal policy produces exact same durable identity/event bytes.
        policy2 = StatefulOrderPolicy("replace_cancel")
        sim2, events2 = simulate_policy_for_micro_schedule(schedule, policy2, input_feature_sha256="a"*64, input_derived_sha256="b"*64)
        self.assertEqual(sim, sim2)
        self.assertEqual(events, events2)

    def test_m1_cross_simulation_order_identity_is_simulation_scoped_and_replay_stable(self):
        schedule = make_schedule()
        policy_a = SimulationScopedOrderPolicy(policy_version="1.0", config_tag="A")
        policy_version_only = SimulationScopedOrderPolicy(policy_version="2.0", config_tag="A")
        policy_config_only = SimulationScopedOrderPolicy(policy_version="1.0", config_tag="B")
        sim_a, events_a = simulate_policy_for_micro_schedule(schedule, policy_a)
        sim_version, events_version = simulate_policy_for_micro_schedule(schedule, policy_version_only)
        sim_config, events_config = simulate_policy_for_micro_schedule(schedule, policy_config_only)
        self.assertEqual(len({sim_a["simulationId"], sim_version["simulationId"], sim_config["simulationId"]}), 3)
        decision_a = next(e for e in events_a if e["eventType"] == EVENT_POLICY_DECISION and e["eventTimeMs"] == TSTAR)
        decision_version = next(e for e in events_version if e["eventType"] == EVENT_POLICY_DECISION and e["eventTimeMs"] == TSTAR)
        decision_config = next(e for e in events_config if e["eventType"] == EVENT_POLICY_DECISION and e["eventTimeMs"] == TSTAR)
        # DecisionId deliberately ignores policy version/config, reproducing the audited collision precondition.
        self.assertEqual(decision_a["metadata"]["decisionId"], decision_version["metadata"]["decisionId"])
        self.assertEqual(decision_a["metadata"]["decisionId"], decision_config["metadata"]["decisionId"])
        order_a = reconstruct_order_id_from_decision_event(
            lifecycle_id=LIFECYCLE, decision_event=decision_a, action_index=0, order_type="LONG_STOP")
        order_version = reconstruct_order_id_from_decision_event(
            lifecycle_id=LIFECYCLE, decision_event=decision_version, action_index=0, order_type="LONG_STOP")
        order_config = reconstruct_order_id_from_decision_event(
            lifecycle_id=LIFECYCLE, decision_event=decision_config, action_index=0, order_type="LONG_STOP")
        self.assertEqual(order_a, policy_a.active_id)
        self.assertEqual(order_version, policy_version_only.active_id)
        self.assertEqual(order_config, policy_config_only.active_id)
        self.assertEqual(len({order_a, order_version, order_config}), 3)
        validate_micro_simulation_against_schedule(sim_a, events_a, schedule)
        validate_micro_simulation_against_schedule(sim_version, events_version, schedule)
        validate_micro_simulation_against_schedule(sim_config, events_config, schedule)

        # Same simulation/spec/source deterministically reconstructs the exact same order ID.
        policy_a2 = SimulationScopedOrderPolicy(policy_version="1.0", config_tag="A")
        sim_a2, events_a2 = simulate_policy_for_micro_schedule(schedule, policy_a2)
        self.assertEqual(sim_a["simulationId"], sim_a2["simulationId"])
        self.assertEqual(policy_a.active_id, policy_a2.active_id)
        self.assertEqual(events_a, events_a2)

    def test_m1_cross_simulation_requested_order_id_injection_rejected(self):
        schedule = make_schedule()
        policy_a = SimulationScopedOrderPolicy(policy_version="1.0", config_tag="A")
        simulate_policy_for_micro_schedule(schedule, policy_a)
        self.assertIsNotNone(policy_a.active_id)
        policy_b = SimulationScopedOrderPolicy(
            policy_version="2.0", config_tag="B", foreign_cancel_order_id=policy_a.active_id)
        with self.assertRaises(PolicySimulationError):
            simulate_policy_for_micro_schedule(schedule, policy_b)

    def test_duplicate_cancel_action_rejected(self):
        from post_entry_research.policy_simulator.models import validate_policy_decision_structure
        action = PolicyAction(ACTION_CANCEL_LONG_STOP, requested_order_id="ORD:x")
        decision = PolicyDecision(
            policy_id="DUP_CANCEL", path_snapshot_id="P", analysis_time_ms=TSTAR,
            actions=(action, action),
        )
        with self.assertRaises(ValueError):
            validate_policy_decision_structure(decision)

    def test_a2_legacy_official_durable_replay_reconstructs_cancel_order_id(self):
        features, derived = load_sources()
        policy = LegacyCancelPolicy(features[0]["analysisTimeMs"], features[1]["analysisTimeMs"])
        sim, events = simulate_policy_for_lifecycle(features, derived, policy)
        self.assertIsNotNone(policy.active_id)
        self.assertEqual((sim["schemaVersion"], sim["engineVersion"]), ("1.1", "1.1-research"))
        cancel = next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED)
        self.assertEqual(cancel["metadata"]["orderId"], policy.active_id)
        self.assertEqual(cancel["metadata"]["requestedOrderId"], policy.active_id)
        validate_simulation_against_source_events(sim, events, features)

    def test_m2_legacy_cancel_source_provenance_binds_to_next_actual_15m_source(self):
        features, derived = load_sources()
        policy = LegacyCancelPolicy(features[0]["analysisTimeMs"], features[1]["analysisTimeMs"])
        sim, events = simulate_policy_for_lifecycle(features, derived, policy)
        cancel = next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED)
        # CANCEL decision is made on features[1], so activation is the open represented by features[2].
        self.assertEqual(cancel["metadata"]["effectiveSourceObservationId"], features[2]["pathSnapshotId"])
        self.assertEqual(cancel["metadata"]["sourceResolution"], "15m")
        validate_simulation_against_source_events(sim, events, features)

    def test_order_cancelled_durable_identity_tamper_rejected(self):
        features, derived = load_sources()
        policy = LegacyCancelPolicy(features[0]["analysisTimeMs"], features[1]["analysisTimeMs"])
        sim, events = simulate_policy_for_lifecycle(features, derived, policy)
        cancel_index = next(i for i,e in enumerate(events) if e["eventType"] == EVENT_ORDER_CANCELLED)
        cases = {
            "orderId": lambda e: e["metadata"].__setitem__("orderId", "ORD:tampered"),
            "requestedOrderId": lambda e: e["metadata"].__setitem__("requestedOrderId", "ORD:tampered"),
            "actionId": lambda e: e["metadata"].__setitem__("actionId", "DEC:tampered:A00"),
            "stopPrice": lambda e: (e.__setitem__("price", float(e["price"])+1), e["metadata"].__setitem__("cancelledStopPrice", float(e["metadata"]["cancelledStopPrice"])+1)),
            "effectiveTime": lambda e: (e.__setitem__("eventTimeMs", int(e["eventTimeMs"])+1), e.__setitem__("executionTimeMs", int(e["executionTimeMs"])+1)),
            "effectiveSourceObservationId": lambda e: e["metadata"].__setitem__("effectiveSourceObservationId", "BAD"),
            "sourceResolution": lambda e: e["metadata"].__setitem__("sourceResolution", "1m"),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                bad = copy.deepcopy(events)
                mutate(bad[cancel_index])
                with self.assertRaises(Exception):
                    validate_simulation_against_source_events(sim, bad, features)

    def test_cancel_no_active_and_cancel_after_flat_fail_closed(self):
        with self.assertRaises(PolicySimulationError):
            simulate_policy_for_micro_schedule(make_schedule(), StatefulOrderPolicy("cancel_no_active"))
        with self.assertRaises(PolicySimulationError):
            simulate_policy_for_micro_schedule(make_schedule(), ExitThenCancelPolicy())


class Phase6A3MissingIntervalTest(unittest.TestCase):
    def test_active_risk_plus_pending_cancel_missing_interval_is_terminal_partial(self):
        schedule = make_schedule()
        # Step0 is actual: SET activates and CANCEL decision is formed at T*+1.
        # Step1 [T*+1,T*+2) is missing while old stop remains active.
        schedule = mutate_step(schedule, 1, bar=None)
        policy = StatefulOrderPolicy("active_gap_cancel")
        sim, events = simulate_policy_for_micro_schedule(schedule, policy)
        self.assertEqual(sim["simulationQuality"], "PARTIAL")
        self.assertEqual(sim["unresolvedReason"], "ACTIVE_RESTING_RISK_MISSING_INTERVAL")
        self.assertEqual(sim["executionResolvedThroughMs"], TSTAR + MINUTE_MS)
        self.assertEqual(sim["finalPositionState"], "LONG_OPEN")
        self.assertEqual(sim["finalPositionFraction"], 1.0)
        self.assertFalse(any(e["eventType"] == EVENT_ORDER_CANCELLED for e in events))
        self.assertFalse(any(e["eventTimeMs"] > TSTAR + MINUTE_MS for e in events))
        validate_micro_simulation_against_schedule(sim, events, schedule)

    def test_active_risk_plus_pending_replacement_missing_interval_is_terminal_partial(self):
        schedule = make_schedule()
        schedule = mutate_step(schedule, 1, bar=None)
        policy = StatefulOrderPolicy("replace_cancel")
        sim, events = simulate_policy_for_micro_schedule(schedule, policy)
        self.assertEqual(sim["simulationQuality"], "PARTIAL")
        self.assertEqual(sim["unresolvedReason"], "ACTIVE_RESTING_RISK_MISSING_INTERVAL")
        self.assertEqual(sim["executionResolvedThroughMs"], TSTAR + MINUTE_MS)
        updates = [e for e in events if e["eventType"] == EVENT_ORDER_UPDATED]
        self.assertEqual(len(updates), 1)  # replacement B never becomes exact
        self.assertEqual(updates[0]["price"], 90.0)
        self.assertFalse(any(e["eventTimeMs"] > TSTAR + MINUTE_MS for e in events))

    def test_active_take_profit_plus_pending_set_missing_interval_is_terminal_partial(self):
        schedule = make_schedule()
        schedule = mutate_step(schedule, 1, bar=None)
        sim, events = simulate_policy_for_micro_schedule(schedule, ActiveTpThenSetStopPolicy())
        self.assertEqual(sim["simulationQuality"], "PARTIAL")
        self.assertEqual(sim["unresolvedReason"], "ACTIVE_RESTING_RISK_MISSING_INTERVAL")
        self.assertEqual(sim["executionResolvedThroughMs"], TSTAR + MINUTE_MS)
        updates = [e for e in events if e["eventType"] == EVENT_ORDER_UPDATED]
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["reason"], "SET_LONG_TAKE_PROFIT")

    def test_no_active_risk_pending_new_set_waits_for_next_actual_bar(self):
        schedule = make_schedule()
        schedule = mutate_step(schedule, 0, bar=None)
        policy = SetOnlyPolicy()
        sim, events = simulate_policy_for_micro_schedule(schedule, policy)
        self.assertEqual(sim["simulationQuality"], "COMPLETE")
        updated = next(e for e in events if e["eventType"] == EVENT_ORDER_UPDATED)
        # First actual bar after missing [T*,T*+1) opens at T*+1.
        self.assertEqual(updated["executionTimeMs"], TSTAR + MINUTE_MS)
        self.assertEqual(updated["reason"], "SET_LONG_STOP")

    def test_cancel_effective_before_same_boundary_gap_open_marketability(self):
        schedule = make_schedule()
        steps = list(schedule.steps)
        # First interval keeps stop=99 alive; second opens below 99 and would fill if cancel did not apply first.
        steps[0] = replace(steps[0], bar=_bar(TSTAR, TSTAR + MINUTE_MS, open_price=100, high=100.5, low=99.5, close=100))
        steps[1] = replace(steps[1], bar=_bar(TSTAR + MINUTE_MS, TSTAR + 2*MINUTE_MS, open_price=98, high=100, low=97, close=99))
        schedule = replace(schedule, steps=tuple(steps))
        policy = StatefulOrderPolicy("cancel_boundary", stop_a=99.0)
        sim, events = simulate_policy_for_micro_schedule(schedule, policy)
        cancel = next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED)
        self.assertEqual(cancel["executionTimeMs"], TSTAR + MINUTE_MS)
        self.assertFalse(any(e["eventType"] == EVENT_STOP_LOSS_HIT for e in events))
        self.assertEqual(sim["simulationQuality"], "COMPLETE")

    def test_stop_fill_before_later_cancel_decision_wins(self):
        schedule = make_schedule()
        steps = list(schedule.steps)
        steps[0] = replace(steps[0], bar=_bar(TSTAR, TSTAR + MINUTE_MS, open_price=100, high=100.5, low=98.5, close=99))
        schedule = replace(schedule, steps=tuple(steps))
        policy = StatefulOrderPolicy("cancel_boundary", stop_a=99.0)
        sim, events = simulate_policy_for_micro_schedule(schedule, policy)
        self.assertTrue(any(e["eventType"] == EVENT_STOP_LOSS_HIT for e in events))
        self.assertFalse(any(e["eventType"] == EVENT_ORDER_CANCELLED for e in events))
        self.assertEqual(sim["finalPositionState"], "FLAT")


class Phase6MicroScheduleAndIsolationTest(unittest.TestCase):
    def test_micro_schedule_exact_handoff_no_overlap(self):
        schedule = make_schedule()
        micro = schedule.steps[:15]
        post = schedule.steps[15:]
        self.assertEqual([s.source_resolution for s in micro], ["1m"]*15)
        self.assertEqual(micro[-1].analysis_time_ms, TSTAR + 15*MINUTE_MS)
        self.assertTrue(post)
        self.assertEqual(post[0].source_resolution, "5m")
        self.assertEqual(post[0].open_time_ms, TSTAR + 15*MINUTE_MS)
        self.assertEqual(post[0].analysis_time_ms, TSTAR + 20*MINUTE_MS)
        intervals = [(s.open_time_ms, s.close_boundary_ms) for s in schedule.steps]
        self.assertEqual(len(intervals), len(set(intervals)))
        for left, right in zip(intervals, intervals[1:]):
            self.assertLessEqual(left[1], right[0])

    def test_official_micro_source_builder_excludes_tstar_plus15_universal_overlap(self):
        trigger = {
            "datasetId": "PHASE6-FIXTURE", "lifecycleId": LIFECYCLE, "symbol": SYMBOL, "sourceDirection": "LONG",
            "entryTimeMs": ENTRY, "entryPrice": 100.0, "pathSnapshotId": "STAGE5:TSTAR",
            "v1FirstTouchAnalysisTimeMs": TSTAR, "canonicalV1DecisionId": "V1:DEC",
        }
        stage5 = [dict(_payload(TSTAR), pathSnapshotId="STAGE5:TSTAR")]
        universal = [
            dict(_payload(ENTRY), pathSnapshotId="U5:T0", closed5mBar=None),
            dict(_payload(TSTAR), pathSnapshotId="U5:TSTAR", closed5mBar=None),
            dict(_payload(TSTAR + 15*MINUTE_MS), pathSnapshotId="U5:T15", closed5mBar=_bar(TSTAR+10*MINUTE_MS,TSTAR+15*MINUTE_MS)),
            dict(_payload(TSTAR + 20*MINUTE_MS), pathSnapshotId="U5:T20", closed5mBar=_bar(TSTAR+15*MINUTE_MS,TSTAR+20*MINUTE_MS)),
        ]
        micro = []
        for i in range(1,16):
            t = TSTAR + i*MINUTE_MS
            micro.append(dict(
                _payload(t), microSnapshotId=f"M:{i}", canonicalV1DecisionId="V1:DEC",
                closed1mBar=_bar(t-MINUTE_MS,t),
            ))
        schedule = build_micro_execution_schedule(
            trigger=trigger, micro_rows=micro, universal_rows=universal, stage5_rows=stage5,
        )
        ids = [s.source_observation_id for s in schedule.steps]
        self.assertIn("M:15", ids)
        self.assertNotIn("U5:T15", ids)
        self.assertIn("U5:T20", ids)
        self.assertEqual(schedule.steps[15].open_time_ms, TSTAR + 15*MINUTE_MS)

    def test_feature_cutoff_future_is_rejected_and_future_source_mutation_does_not_change_earlier_events(self):
        schedule = make_schedule()
        bad_payload = dict(schedule.steps[0].causal_payload)
        bad_payload["featureCutoffTimeMs"] = schedule.steps[0].analysis_time_ms + 1
        bad_schedule = replace(schedule, steps=(replace(schedule.steps[0], causal_payload=bad_payload),) + schedule.steps[1:])
        with self.assertRaises(ValueError):
            simulate_policy_for_micro_schedule(bad_schedule, NoOpPolicy())

        policy1 = StatefulOrderPolicy("replace_cancel")
        sim1, events1 = simulate_policy_for_micro_schedule(schedule, policy1)
        steps = list(schedule.steps)
        late_index = 20
        late = steps[late_index]
        changed_bar = dict(late.bar)
        changed_bar.update({"high": 150.0, "low": 50.0, "close": 101.0})
        changed_payload = dict(late.causal_payload); changed_payload["analysisPrice"] = 101.0
        steps[late_index] = replace(late, bar=changed_bar, causal_payload=changed_payload)
        mutated = replace(schedule, steps=tuple(steps))
        policy2 = StatefulOrderPolicy("replace_cancel")
        sim2, events2 = simulate_policy_for_micro_schedule(mutated, policy2)
        cutoff = late.open_time_ms
        prefix1 = [e for e in events1 if e["eventTimeMs"] < cutoff]
        prefix2 = [e for e in events2 if e["eventTimeMs"] < cutoff]
        self.assertEqual(prefix1, prefix2)

    def test_phase5_mutation_or_failure_cannot_change_stage7_runtime(self):
        import post_entry_research.profit_management.micro_labels as phase5_labels
        schedule = make_schedule()
        baseline = simulate_policy_for_micro_schedule(schedule, StatefulOrderPolicy("replace_cancel"))
        with patch.object(phase5_labels, "build_v1_micro_execution_labels", side_effect=AssertionError("PHASE5 MUST NOT BE CALLED")):
            actual = simulate_policy_for_micro_schedule(schedule, StatefulOrderPolicy("replace_cancel"))
        self.assertEqual(actual, baseline)

    def test_phase5_runtime_dependency_absent_and_future_payload_rejected(self):
        execution_text = Path("post_entry_research/policy_simulator/execution.py").read_text()
        source_text = Path("post_entry_research/policy_simulator/micro_source.py").read_text()
        self.assertNotIn("micro_labels", execution_text)
        self.assertNotIn("micro_labels", source_text)
        schedule = make_schedule()
        bad_payload = dict(schedule.steps[0].causal_payload)
        bad_payload["PreTouchObservationCount"] = 3
        bad_step = replace(schedule.steps[0], causal_payload=bad_payload)
        bad_schedule = replace(schedule, steps=(bad_step,) + schedule.steps[1:])
        with self.assertRaises(ValueError):
            simulate_policy_for_micro_schedule(bad_schedule, NoOpPolicy())


class Phase6A4VersioningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features, cls.derived = load_sources()

    def test_legacy_15m_serialized_contract_stays_v10_and_readable(self):
        sim, events = simulate_policy_for_lifecycle(self.features, self.derived, NoOpPolicy())
        self.assertEqual((sim["schemaVersion"], sim["engineVersion"]),
                         (POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION))
        self.assertEqual((sim["schemaVersion"], sim["engineVersion"]), ("1.0", "1.0-research"))
        for event in events:
            self.assertEqual((event["schemaVersion"], event["engineVersion"]), ("1.0", "1.0-research"))
            validate_policy_event_record(event)
        validate_policy_simulation_record(sim)

    def test_micro_extended_persisted_shape_is_v11(self):
        sim, events = simulate_policy_for_micro_schedule(make_schedule(), StatefulOrderPolicy("replace_cancel"))
        self.assertEqual((sim["schemaVersion"], sim["engineVersion"]),
                         (POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION))
        self.assertEqual((sim["schemaVersion"], sim["engineVersion"]), ("1.1", "1.1-research"))
        self.assertEqual(sim["sourceScheduleType"], SOURCE_SCHEDULE_MICRO_V3)
        self.assertIn("executionResolvedThroughMs", sim)
        self.assertIn("unresolvedReason", sim)
        cancel = next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED)
        self.assertIn("requestedOrderId", cancel["metadata"])
        self.assertIn("orderId", cancel["metadata"])
        # Top-level event shape remains the pre-existing extensible event contract.
        legacy_sim, legacy_events = simulate_policy_for_lifecycle(self.features, self.derived, NoOpPolicy())
        self.assertEqual(set(cancel), set(legacy_events[0]))
        validate_policy_simulation_record(sim)
        for event in events:
            validate_policy_event_record(event)

    def test_m3_order_cancelled_requires_extended_event_version(self):
        policy = StatefulOrderPolicy("replace_cancel")
        _, events = simulate_policy_for_micro_schedule(make_schedule(), policy)
        cancel = copy.deepcopy(next(e for e in events if e["eventType"] == EVENT_ORDER_CANCELLED))
        cancel["schemaVersion"] = POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION
        cancel["engineVersion"] = POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION
        with self.assertRaises(ValueError):
            validate_policy_event_record(cancel)

    def test_m3_policy_decision_version_is_bound_to_extended_source_provenance(self):
        # Extended 1.1 decision must carry all three source-provenance fields.
        _, extended_events = simulate_policy_for_micro_schedule(make_schedule(), StatefulOrderPolicy("replace_cancel"))
        extended = copy.deepcopy(next(e for e in extended_events if e["eventType"] == EVENT_POLICY_DECISION))
        for missing in ("sourceObservationId", "sourceResolution", "featureCutoffTimeMs"):
            with self.subTest(missing=missing):
                bad = copy.deepcopy(extended)
                bad["metadata"].pop(missing)
                with self.assertRaises(ValueError):
                    validate_policy_event_record(bad)

        # Legacy 1.0 decision cannot smuggle the extended provenance family.
        _, legacy_events = simulate_policy_for_lifecycle(self.features, self.derived, NoOpPolicy())
        legacy = copy.deepcopy(next(e for e in legacy_events if e["eventType"] == EVENT_POLICY_DECISION))
        legacy["metadata"].update({
            "sourceObservationId": legacy["pathSnapshotId"],
            "sourceResolution": "15m",
            "featureCutoffTimeMs": legacy["decisionObservedAtMs"],
        })
        with self.assertRaises(ValueError):
            validate_policy_event_record(legacy)

        # Downgrading an extended decision without stripping its semantics is also invalid.
        downgraded = copy.deepcopy(extended)
        downgraded["schemaVersion"] = POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION
        downgraded["engineVersion"] = POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION
        with self.assertRaises(ValueError):
            validate_policy_event_record(downgraded)



if __name__ == "__main__":
    unittest.main()
