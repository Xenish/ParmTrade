import unittest

from post_entry_research.policy_simulator.config import COST_FIXED_BPS, PolicySimulationConfig
from post_entry_research.policy_simulator.execution import simulate_policy_for_lifecycle
from post_entry_research.policy_simulator.models import (
    ACTION_EXIT_LONG,ACTION_SET_LONG_STOP,ACTION_SET_LONG_TAKE_PROFIT,ACTION_TAKE_PARTIAL_LONG,
    PolicyAction,
)
from post_entry_research.policy_simulator.policies import ScriptedPolicy
from post_entry_stage7_test_helpers import load_sources, mutated_source


class Stage7GenericGapTest(unittest.TestCase):
    def test_marketable_long_stop_fills_next_open_not_stop_level(self):
        f,d=load_sources(); t0=f[0]['analysisTimeMs']
        p=ScriptedPolicy({t0:(PolicyAction(ACTION_SET_LONG_STOP,price=100.0),)},policy_id='GAP_STOP')
        sim,_=simulate_policy_for_lifecycle(f,d,p)
        self.assertEqual(sim['exitReason'],'STOP_LOSS'); self.assertEqual(sim['exitPrice'],f[1]['latestClosed15mBar']['open'])

    def test_marketable_long_tp_fills_next_open(self):
        f,d=load_sources(); t0=f[0]['analysisTimeMs']
        p=ScriptedPolicy({t0:(PolicyAction(ACTION_SET_LONG_TAKE_PROFIT,price=99.5),)},policy_id='GAP_TP')
        sim,_=simulate_policy_for_lifecycle(f,d,p)
        self.assertEqual(sim['exitReason'],'TAKE_PROFIT'); self.assertEqual(sim['exitPrice'],f[1]['latestClosed15mBar']['open'])

    def test_market_exit_has_priority_over_old_stop_at_same_open(self):
        # First bar keeps stop alive; second bar gaps below it exactly when queued market exit executes.
        f,d=mutated_source(bar_mutations={30:{'open_price':98.5,'high':100.2,'low':98.0,'close':100.0}})
        t0=f[0]['analysisTimeMs']; t15=f[1]['analysisTimeMs']
        p=ScriptedPolicy({
            t0:(PolicyAction(ACTION_SET_LONG_STOP,price=99.0),),
            t15:(PolicyAction(ACTION_EXIT_LONG),),
        },policy_id='MARKET_PRIORITY')
        sim,_=simulate_policy_for_lifecycle(f,d,p)
        self.assertEqual(sim['exitReason'],'POLICY_MARKET_EXIT'); self.assertEqual(sim['exitPrice'],98.5)

    def test_partial_executes_before_stop_update_at_same_open(self):
        f,d=load_sources(); t30=f[2]['analysisTimeMs']
        p=ScriptedPolicy({t30:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.3),PolicyAction(ACTION_SET_LONG_STOP,price=99.0))},policy_id='PARTIAL_STOP_ORDER')
        _,events=simulate_policy_for_lifecycle(f,d,p)
        same=[e for e in events if e['executionTimeMs']==t30 and e['eventType'] in {'PARTIAL_EXIT','ORDER_UPDATED'}]
        self.assertEqual([e['eventType'] for e in same],['PARTIAL_EXIT','ORDER_UPDATED'])


class Stage7CostModelTest(unittest.TestCase):
    def test_zero_cost_is_default(self):
        f,d=load_sources(); sim,_=simulate_policy_for_lifecycle(f,d,ScriptedPolicy({f[2]['analysisTimeMs']:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='ZERO_COST'))
        self.assertEqual(sim['executionCostPct'],0); self.assertEqual(sim['grossReturnPct'],sim['netReturnPct'])

    def test_fixed_bps_explicit_cost_model(self):
        f,d=load_sources(); cfg=PolicySimulationConfig(cost_model=COST_FIXED_BPS,entry_bps=5,exit_bps=5)
        sim,_=simulate_policy_for_lifecycle(f,d,ScriptedPolicy({f[2]['analysisTimeMs']:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='BPS_COST'),config=cfg)
        self.assertAlmostEqual(sim['executionCostPct'],0.10)
        self.assertAlmostEqual(sim['netReturnPct'],sim['grossReturnPct']-.10)


if __name__=='__main__': unittest.main()
