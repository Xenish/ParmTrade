import unittest

from post_entry_research.policy_simulator.config import PolicySimulationConfig
from post_entry_research.policy_simulator.execution import (
    EVENT_PARTIAL_EXIT, EVENT_POSITION_OPENED, EVENT_POSITION_CLOSED,
    PolicySimulationError, simulate_policy_for_lifecycle,
)
from post_entry_research.policy_simulator.models import (
    ACTION_ENTER_SHORT, ACTION_EXIT_LONG, ACTION_EXIT_SHORT,
    ACTION_SET_SHORT_STOP, ACTION_SET_SHORT_TAKE_PROFIT, ACTION_TAKE_PARTIAL_LONG,
    CAPABILITY_LONG_SHORT, PolicyAction,
)
from post_entry_research.policy_simulator.policies import ScriptedPolicy
from post_entry_stage7_test_helpers import load_sources


class Stage7PartialAccountingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features,cls.derived=load_sources()
        cls.t30=cls.features[2]['analysisTimeMs']; cls.t60=cls.features[4]['analysisTimeMs']

    def test_50pct_partial_then_force_close_exact(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.5),)},policy_id='PARTIAL50')
        sim,events=simulate_policy_for_lifecycle(self.features,self.derived,p)
        fill=self.features[3]['latestClosed15mBar']['open']
        final=self.features[-1]['features']['analysisPrice']
        expected=.5*((fill/100)-1)*100+.5*((final/100)-1)*100
        self.assertAlmostEqual(sim['grossReturnPct'],expected)
        partial=next(e for e in events if e['eventType']==EVENT_PARTIAL_EXIT)
        self.assertEqual(partial['remainingFraction'],.5)
        forced=next(e for e in events if e['eventType']=='FORCED_TRACK_END_CLOSE')
        self.assertEqual(forced['fraction'],.5)

    def test_multiple_partials_sum(self):
        t45=self.features[3]['analysisTimeMs']
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.25),),
            t45:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.25),),
        },policy_id='PARTIAL25X2')
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p)
        f1=self.features[3]['latestClosed15mBar']['open']; f2=self.features[4]['latestClosed15mBar']['open']; final=self.features[-1]['features']['analysisPrice']
        expected=.25*((f1/100)-1)*100+.25*((f2/100)-1)*100+.5*((final/100)-1)*100
        self.assertAlmostEqual(sim['grossReturnPct'],expected)

    def test_partial_then_market_exit_remaining(self):
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.5),),
            self.t60:(PolicyAction(ACTION_EXIT_LONG),),
        },policy_id='PARTIAL_EXIT')
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p)
        f1=self.features[3]['latestClosed15mBar']['open']; f2=self.features[5]['latestClosed15mBar']['open']
        expected=.5*((f1/100)-1)*100+.5*((f2/100)-1)*100
        self.assertAlmostEqual(sim['grossReturnPct'],expected)
        self.assertEqual(sim['finalPositionFraction'],0)

    def test_full_fraction_partial_closes_position(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=1.0),)},policy_id='PARTIAL100')
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p)
        self.assertEqual(sim['exitReason'],'POLICY_PARTIAL_COMPLETED_POSITION')

    def test_partial_disabled_rejects(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.5),)})
        with self.assertRaises(PolicySimulationError):
            simulate_policy_for_lifecycle(self.features,self.derived,p,config=PolicySimulationConfig(allow_partials=False))


class Stage7ShortExecutionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features,cls.derived=load_sources()
        cls.t30=cls.features[2]['analysisTimeMs']; cls.t45=cls.features[3]['analysisTimeMs']; cls.t90=cls.features[6]['analysisTimeMs']
        cls.cfg=PolicySimulationConfig(allow_short=True)

    def test_long_exit_does_not_auto_short(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='LONG_EXIT_ONLY',capability=CAPABILITY_LONG_SHORT)
        sim,events=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        opened=[e for e in events if e['eventType']==EVENT_POSITION_OPENED]
        self.assertEqual([e['side'] for e in opened],['LONG'])

    def test_same_decision_instant_flip_rejected(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_EXIT_LONG),PolicyAction(ACTION_ENTER_SHORT))},capability=CAPABILITY_LONG_SHORT)
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)

    def test_neutral_state_then_short_entry_next_open(self):
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_EXIT_LONG),),
            self.t45:(PolicyAction(ACTION_ENTER_SHORT),),
            self.t90:(PolicyAction(ACTION_EXIT_SHORT),),
        },policy_id='LONG_FLAT_SHORT',capability=CAPABILITY_LONG_SHORT)
        sim,events=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        short_open=next(e for e in events if e['eventType']==EVENT_POSITION_OPENED and e['side']=='SHORT')
        self.assertEqual(short_open['executionTimeMs'],self.features[4]['latestClosed15mBar']['openTimeMs'])
        self.assertTrue(any(e['positionStateAfter']=='FLAT' for e in events if e['eventType']==EVENT_POSITION_CLOSED))
        self.assertEqual([leg['side'] for leg in sim['legSummaries']],['LONG','SHORT'])

    def test_short_return_formula_exact(self):
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_EXIT_LONG),),
            self.t45:(PolicyAction(ACTION_ENTER_SHORT),),
            self.t90:(PolicyAction(ACTION_EXIT_SHORT),),
        },policy_id='SHORT_RETURN',capability=CAPABILITY_LONG_SHORT)
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        long_exit=self.features[3]['latestClosed15mBar']['open']
        short_entry=self.features[4]['latestClosed15mBar']['open']
        short_exit=self.features[7]['latestClosed15mBar']['open']
        expected=((long_exit/100)-1)*100+((short_entry-short_exit)/short_entry)*100
        self.assertAlmostEqual(sim['grossReturnPct'],expected)

    def test_short_action_rejected_when_allow_short_false(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_EXIT_LONG),),self.t45:(PolicyAction(ACTION_ENTER_SHORT),)},capability=CAPABILITY_LONG_SHORT)
        with self.assertRaises(PolicySimulationError): simulate_policy_for_lifecycle(self.features,self.derived,p)

    def test_short_stop_trigger(self):
        # Short enters at T45 boundary, set stop at T60 decision, active in T60->T75 bar.
        t60=self.features[4]['analysisTimeMs']
        stop=99.9
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_EXIT_LONG),),
            self.t45:(PolicyAction(ACTION_ENTER_SHORT),),
            t60:(PolicyAction(ACTION_SET_SHORT_STOP,price=stop),),
        },policy_id='SHORT_STOP',capability=CAPABILITY_LONG_SHORT)
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        # open=99.8, high=100.2 => intrabar stop at 99.9
        self.assertEqual(sim['exitReason'],'STOP_LOSS'); self.assertEqual(sim['exitPrice'],stop)

    def test_short_take_profit_trigger(self):
        t60=self.features[4]['analysisTimeMs']; tp=99.75
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_EXIT_LONG),),self.t45:(PolicyAction(ACTION_ENTER_SHORT),),
            t60:(PolicyAction(ACTION_SET_SHORT_TAKE_PROFIT,price=tp),),
        },policy_id='SHORT_TP',capability=CAPABILITY_LONG_SHORT)
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        self.assertEqual(sim['exitReason'],'TAKE_PROFIT'); self.assertEqual(sim['exitPrice'],tp)

    def test_short_same_bar_ambiguity_conservative_stop(self):
        t60=self.features[4]['analysisTimeMs']
        p=ScriptedPolicy({
            self.t30:(PolicyAction(ACTION_EXIT_LONG),),self.t45:(PolicyAction(ACTION_ENTER_SHORT),),
            t60:(PolicyAction(ACTION_SET_SHORT_STOP,price=99.9),PolicyAction(ACTION_SET_SHORT_TAKE_PROFIT,price=99.75)),
        },policy_id='SHORT_AMBIG',capability=CAPABILITY_LONG_SHORT)
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        self.assertEqual(sim['exitReason'],'STOP_LOSS'); self.assertEqual(sim['exitPrice'],99.9)

    def test_short_track_end_force_close(self):
        p=ScriptedPolicy({self.t30:(PolicyAction(ACTION_EXIT_LONG),),self.t45:(PolicyAction(ACTION_ENTER_SHORT),)},policy_id='SHORT_HOLD',capability=CAPABILITY_LONG_SHORT)
        sim,_=simulate_policy_for_lifecycle(self.features,self.derived,p,config=self.cfg)
        self.assertEqual(sim['exitReason'],'TRACK_END_FORCE_CLOSE')
        self.assertEqual(sim['legSummaries'][-1]['side'],'SHORT')


if __name__=='__main__': unittest.main()
