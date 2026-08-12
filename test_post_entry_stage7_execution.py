import copy
import unittest

from post_entry_research.policy_simulator.config import PolicySimulationConfig
from post_entry_research.policy_simulator.execution import (
    EXIT_TRACK_END_FORCE_CLOSE, EVENT_POLICY_DECISION, EVENT_MARKET_EXIT,
    PolicySimulationError, PolicySourceIntegrityError,
    simulate_policy_for_lifecycle, validate_policy_event_sequence,
)
from post_entry_research.policy_simulator.models import (
    ACTION_EXIT_LONG,ACTION_HOLD,ACTION_SET_LONG_STOP,ACTION_SET_LONG_TAKE_PROFIT,
    PolicyAction,
)
from post_entry_research.policy_simulator.policies import NoOpPolicy, ScriptedPolicy
from post_entry_stage7_test_helpers import load_sources


class Stage7NoOpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.features,cls.derived=load_sources()

    def test_noop_track_end_force_close(self):
        sim,events=simulate_policy_for_lifecycle(self.features,self.derived,NoOpPolicy())
        self.assertEqual(sim['exitReason'],EXIT_TRACK_END_FORCE_CLOSE)
        self.assertEqual(sim['exitTimeMs'],self.features[-1]['analysisTimeMs'])
        self.assertEqual(sim['exitPrice'],self.features[-1]['features']['analysisPrice'])

    def test_noop_stage5_final_return_parity(self):
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,NoOpPolicy())
        self.assertAlmostEqual(sim['grossReturnPct'],self.derived[-1]['currentReturnPct'])

    def test_noop_no_t240_policy_decision(self):
        _,events=simulate_policy_for_lifecycle(self.features,self.derived,NoOpPolicy())
        decision_times=[e['eventTimeMs'] for e in events if e['eventType']==EVENT_POLICY_DECISION]
        self.assertNotIn(self.features[-1]['analysisTimeMs'],decision_times)
        self.assertEqual(len(decision_times),16)

    def test_event_sequence_deterministic(self):
        sim,events=simulate_policy_for_lifecycle(self.features,self.derived,NoOpPolicy())
        validate_policy_event_sequence(events,sim['simulationId'])


class Stage7NextBarOpenExecutionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.features,cls.derived=load_sources(); cls.t30=cls.features[2]['analysisTimeMs']

    def test_t30_exit_fills_next_bar_open_not_t30_close(self):
        policy=ScriptedPolicy({self.t30:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='SCRIPTED_EXIT_T30')
        sim,events=simulate_policy_for_lifecycle(self.features,self.derived,policy)
        next_bar=self.features[3]['latestClosed15mBar']
        self.assertEqual(sim['exitPrice'],next_bar['open'])
        self.assertEqual(sim['exitTimeMs'],next_bar['openTimeMs'])
        self.assertNotEqual(sim['exitPrice'],self.features[2]['features']['analysisPrice'])
        exit_event=next(e for e in events if e['eventType']==EVENT_MARKET_EXIT)
        self.assertEqual(exit_event['decisionObservedAtMs'],self.t30)
        self.assertEqual(exit_event['executionTimeMs'],next_bar['openTimeMs'])

    def test_same_clock_boundary_is_allowed(self):
        policy=ScriptedPolicy({self.t30:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='SCRIPTED_BOUNDARY')
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,policy)
        self.assertEqual(sim['exitTimeMs'],self.t30)

    def test_queued_stop_not_applied_to_decision_bar(self):
        # T30 current bar low is irrelevant; stop activates at T30 boundary for the T30->T45 bar.
        stop=99.75
        policy=ScriptedPolicy({self.t30:(PolicyAction(ACTION_SET_LONG_STOP,price=stop),)},policy_id='SCRIPTED_STOP_T30')
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,policy)
        self.assertEqual(sim['exitReason'],'STOP_LOSS')
        self.assertEqual(sim['exitTimeMs'],self.features[3]['analysisTimeMs'])

    def test_t240_action_not_called(self):
        final=self.features[-1]['analysisTimeMs']
        policy=ScriptedPolicy({final:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='SCRIPTED_FINAL_ACTION')
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,policy)
        self.assertEqual(sim['exitReason'],EXIT_TRACK_END_FORCE_CLOSE)

    def test_missing_source_snapshot_rejected(self):
        f=copy.deepcopy(self.features); d=copy.deepcopy(self.derived); del f[3]; del d[3]
        with self.assertRaises(PolicySourceIntegrityError):
            simulate_policy_for_lifecycle(f,d,NoOpPolicy())

    def test_duplicate_source_snapshot_rejected(self):
        f=copy.deepcopy(self.features); d=copy.deepcopy(self.derived); f[3]=copy.deepcopy(f[2]); d[3]=copy.deepcopy(d[2])
        with self.assertRaises(Exception): simulate_policy_for_lifecycle(f,d,NoOpPolicy())


class Stage7ActionValidityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.features,cls.derived=load_sources(); cls.t0=cls.features[0]['analysisTimeMs']

    def test_partial_negative_rejected_by_action(self):
        with self.assertRaises(ValueError): PolicyAction('TAKE_PARTIAL_LONG',fraction=-0.1)

    def test_partial_above_one_rejected(self):
        with self.assertRaises(ValueError): PolicyAction('TAKE_PARTIAL_LONG',fraction=1.1)

    def test_nan_stop_rejected(self):
        with self.assertRaises(ValueError): PolicyAction(ACTION_SET_LONG_STOP,price=float('nan'))

    def test_duplicate_stop_actions_rejected(self):
        p=ScriptedPolicy({self.t0:(PolicyAction(ACTION_SET_LONG_STOP,price=99),PolicyAction(ACTION_SET_LONG_STOP,price=98))})
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p)

    def test_full_exit_plus_partial_rejected(self):
        p=ScriptedPolicy({self.t0:(PolicyAction(ACTION_EXIT_LONG),PolicyAction('TAKE_PARTIAL_LONG',fraction=.5))})
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p)


    def test_exit_while_flat_rejected(self):
        t15=self.features[1]['analysisTimeMs']
        p=ScriptedPolicy({self.t0:(PolicyAction(ACTION_EXIT_LONG),),t15:(PolicyAction(ACTION_EXIT_LONG),)},capability='LONG_SHORT')
        with self.assertRaises(PolicySimulationError):
            simulate_policy_for_lifecycle(self.features,self.derived,p,config=PolicySimulationConfig(allow_short=True))

    def test_partial_exceeding_remaining_after_previous_partial_rejected(self):
        t15=self.features[1]['analysisTimeMs']
        p=ScriptedPolicy({self.t0:(PolicyAction('TAKE_PARTIAL_LONG',fraction=.8),),t15:(PolicyAction('TAKE_PARTIAL_LONG',fraction=.5),)})
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p)

    def test_duplicate_take_profit_actions_rejected(self):
        p=ScriptedPolicy({self.t0:(PolicyAction(ACTION_SET_LONG_TAKE_PROFIT,price=101),PolicyAction(ACTION_SET_LONG_TAKE_PROFIT,price=102))})
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p)

    def test_hold_plus_other_rejected(self):
        p=ScriptedPolicy({self.t0:(PolicyAction(ACTION_HOLD),PolicyAction(ACTION_SET_LONG_STOP,price=99))})
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p)


if __name__=='__main__': unittest.main()
