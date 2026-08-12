import copy
import random
import unittest

import tp_sl
from post_entry_research.policy_simulator.execution import simulate_policy_for_lifecycle
from post_entry_research.policy_simulator.policies import FixedTpSlPolicyAdapter
from post_entry_stage7_test_helpers import load_sources, mutated_source, tp_sl_candles, update_bar

SCENARIO={
    'scenarioId':'TEST_PCT_TP1_SL0_5','basis':tp_sl.SCENARIO_BASIS_PERCENT,
    'takeProfitValue':1.0,'stopLossValue':0.5,'timeStopMinutes':240,'maxHoldingMinutes':240,
}


def legacy(features, policy='CONSERVATIVE'):
    tp,sl=tp_sl.price_levels_for_scenario(100.0,'LONG',SCENARIO)
    return tp_sl.simulate_tp_sl(
        tp_sl_candles(features),'LONG',100.0,tp,sl,240,policy,
        entry_time_ms=features[0]['analysisTimeMs'],time_stop_minutes=240,
    )


def stage7(features,derived, policy='CONSERVATIVE'):
    sim,events=simulate_policy_for_lifecycle(features,derived,FixedTpSlPolicyAdapter(SCENARIO,ambiguous_policy=policy))
    return sim,events


class Stage7FixedTpSlParityTest(unittest.TestCase):
    def assertParity(self, features, derived, ambiguity='CONSERVATIVE'):
        old=legacy(features,ambiguity); sim,_=stage7(features,derived,ambiguity)
        self.assertEqual(sim['exitReason'],old['exitType'])
        self.assertEqual(sim['rawExitReason'],old['rawExitType'])
        self.assertEqual(sim['ambiguousBothHit'],old['ambiguousBothHit'])
        self.assertEqual(sim['exitTimeMs'],old['exitTimeMs'])
        self.assertAlmostEqual(sim['exitPrice'],old['exitPrice'])
        self.assertAlmostEqual(sim['grossReturnPct'],old['returnPct'])

    def test_tp_only_parity(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':101.2,'low':99.7,'close':100}}); self.assertParity(f,d)

    def test_sl_only_parity(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':100.2,'low':99.4,'close':100}}); self.assertParity(f,d)

    def test_no_hit_time_stop_parity(self):
        f,d=mutated_source(); self.assertParity(f,d)

    def test_same_bar_conservative_parity(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':101.2,'low':99.4,'close':100}}); self.assertParity(f,d,'CONSERVATIVE')

    def test_same_bar_optimistic_parity(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':101.2,'low':99.4,'close':100}}); self.assertParity(f,d,'OPTIMISTIC')

    def test_gap_through_stop_preserves_legacy_fill_level(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':99.0,'high':100.2,'low':98.8,'close':100}}); self.assertParity(f,d)
        sim,_=stage7(f,d); self.assertEqual(sim['exitPrice'],99.5)

    def test_gap_through_tp_preserves_legacy_fill_level(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':101.5,'high':101.7,'low':99.8,'close':100.5}}); self.assertParity(f,d)
        sim,_=stage7(f,d); self.assertEqual(sim['exitPrice'],101.0)

    def test_t0_signal_candle_not_included(self):
        f,d=mutated_source()
        # T0 compact bar has no high/low; parity run uses only features[1:].
        old=legacy(f); sim,_=stage7(f,d)
        self.assertEqual(sim['exitTimeMs'],old['exitTimeMs'])



    def test_fixed_policy_scenario_is_defensively_frozen(self):
        from post_entry_research.policy_simulator.models import canonical_policy_config_hash
        source=dict(SCENARIO)
        policy=FixedTpSlPolicyAdapter(source)
        before_hash=canonical_policy_config_hash(policy)
        source['takeProfitValue']=9.0
        self.assertEqual(policy.scenario['takeProfitValue'],1.0)
        self.assertEqual(canonical_policy_config_hash(policy),before_hash)
        with self.assertRaises(TypeError):
            policy.scenario['takeProfitValue']=2.0

    def test_fixed_policy_unknown_scenario_key_rejected(self):
        bad=dict(SCENARIO); bad["mystery"] = 1
        with self.assertRaises(ValueError):
            FixedTpSlPolicyAdapter(bad)


    def test_same_bar_exclude_refuses_fabricated_numeric_execution(self):
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':101.2,'low':99.4,'close':100}})
        old=legacy(f,'EXCLUDE')
        self.assertEqual(old['rawExitType'],tp_sl.EXIT_AMBIGUOUS_BOTH_HIT)
        self.assertTrue(old['excludedFromStatistics'])
        self.assertIsNone(old['exitPrice'])
        self.assertIsNone(old['returnPct'])
        from post_entry_research.policy_simulator.execution import PolicySimulationError
        with self.assertRaisesRegex(PolicySimulationError,'AMBIGUOUS_BOTH_HIT_EXCLUDED'):
            stage7(f,d,'EXCLUDE')

    def test_randomized_executable_legacy_parity(self):
        base_f,base_d=load_sources()
        rng=random.Random(701)
        scenarios=(
            SCENARIO,
            {
                'scenarioId':'TEST_PCT_TP2_SL1_T120','basis':tp_sl.SCENARIO_BASIS_PERCENT,
                'takeProfitValue':2.0,'stopLossValue':1.0,'timeStopMinutes':120,'maxHoldingMinutes':240,
            },
        )
        comparisons=0
        for _case in range(25):
            f=copy.deepcopy(base_f); d=copy.deepcopy(base_d)
            # Keep closes anchored at 100 so Stage-5 causal rows stay valid while
            # randomizing the actual high/low execution path used by both engines.
            for row in f[1:]:
                high=100.0*(1.0+rng.uniform(0.0,0.015))
                low=100.0*(1.0-rng.uniform(0.0,0.015))
                update_bar(row,open_price=100.0,high=high,low=low,close=100.0)
            candles=tp_sl_candles(f)
            for scenario in scenarios:
                tp,sl=tp_sl.price_levels_for_scenario(100.0,'LONG',scenario)
                for ambiguity in ('CONSERVATIVE','OPTIMISTIC'):
                    old=tp_sl.simulate_tp_sl(
                        candles,'LONG',100.0,tp,sl,scenario['maxHoldingMinutes'],ambiguity,
                        entry_time_ms=f[0]['analysisTimeMs'],
                        time_stop_minutes=scenario.get('timeStopMinutes'),
                    )
                    sim,_=simulate_policy_for_lifecycle(
                        f,d,FixedTpSlPolicyAdapter(scenario,ambiguous_policy=ambiguity)
                    )
                    self.assertEqual(sim['exitReason'],old['exitType'])
                    self.assertEqual(sim['rawExitReason'],old['rawExitType'])
                    self.assertEqual(sim['ambiguousBothHit'],old['ambiguousBothHit'])
                    self.assertEqual(sim['exitTimeMs'],old['exitTimeMs'])
                    self.assertAlmostEqual(sim['exitPrice'],old['exitPrice'])
                    self.assertAlmostEqual(sim['grossReturnPct'],old['returnPct'])
                    comparisons+=1
        self.assertEqual(comparisons,100)

    def test_atr_levels_use_t0_current_safe_atr(self):
        scenario={
            'scenarioId':'ATR_TEST','basis':tp_sl.SCENARIO_BASIS_ATR,
            'takeProfitValue':1.0,'stopLossValue':0.5,'timeStopMinutes':240,'maxHoldingMinutes':240,
        }
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':101.2,'low':99.7,'close':100}})
        policy=FixedTpSlPolicyAdapter(scenario)
        sim,_=simulate_policy_for_lifecycle(f,d,policy)
        # frozen T0 ATR=1 => TP=101, so first bar TP.
        self.assertEqual(sim['exitReason'],'TAKE_PROFIT'); self.assertEqual(sim['exitPrice'],101.0)


if __name__=='__main__': unittest.main()
