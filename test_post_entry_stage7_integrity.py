import copy
import json
import tempfile
import unittest
from pathlib import Path

import tp_sl

from post_entry_research.policy_simulator.artifacts import POLICY_EVENTS_FILENAME, POLICY_SIMULATIONS_FILENAME
from post_entry_research.policy_simulator.batch import load_and_validate_policy_simulation_outputs, run_policy_simulation_batch
from post_entry_research.policy_simulator.config import PolicySimulationConfig
from post_entry_research.policy_simulator.evaluation import evaluate_policy_simulation
from post_entry_research.policy_simulator.models import ACTION_EXIT_LONG, ACTION_SET_LONG_STOP, PolicyAction
from post_entry_research.policy_simulator.policies import FixedTpSlPolicyAdapter, NoOpPolicy, ScriptedPolicy
from post_entry_research.policy_simulator.registry import validate_policy_registry
from post_entry_stage7_test_helpers import copy_stage45_inputs, load_jsonl, load_sources, clone_lifecycle, rebuild_derived


class Stage7DurableFillIntegrityTest(unittest.TestCase):
    def _run_exit(self, td):
        copy_stage45_inputs(td); t30=1785949200000
        run_policy_simulation_batch(run_dir=td,policies=(ScriptedPolicy({t30:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='MUT_EXIT'),))

    def test_market_fill_price_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_exit(td); p=Path(td)/POLICY_EVENTS_FILENAME; rows=load_jsonl(p)
            event=next(e for e in rows if e['eventType']=='MARKET_EXIT'); event['price'] += .1
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_market_fill_time_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_exit(td); p=Path(td)/POLICY_EVENTS_FILENAME; rows=load_jsonl(p)
            event=next(e for e in rows if e['eventType']=='MARKET_EXIT'); event['executionTimeMs'] += 1; event['eventTimeMs'] += 1
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_simulation_gross_mutation_rejected_even_if_shape_valid(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_exit(td); p=Path(td)/POLICY_SIMULATIONS_FILENAME; rows=load_jsonl(p)
            rows[0]['grossReturnPct'] += .1; rows[0]['realizedGrossReturnPct'] += .1; rows[0]['netReturnPct'] += .1
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_forced_close_price_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            p=Path(td)/POLICY_EVENTS_FILENAME; rows=load_jsonl(p)
            event=next(e for e in rows if e['eventType']=='FORCED_TRACK_END_CLOSE'); event['price'] += .1
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_order_update_price_mutation_causes_hit_reconciliation_failure(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); t30=1785949200000
            run_policy_simulation_batch(run_dir=td,policies=(ScriptedPolicy({t30:(PolicyAction(ACTION_SET_LONG_STOP,price=99.75),)},policy_id='STOP_MUT'),))
            p=Path(td)/POLICY_EVENTS_FILENAME; rows=load_jsonl(p)
            upd=next(e for e in rows if e['eventType']=='ORDER_UPDATED'); upd['price']=99.6
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_leg_summary_gross_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_exit(td); p=Path(td)/POLICY_SIMULATIONS_FILENAME; rows=load_jsonl(p)
            rows[0]['legSummaries'][0]['grossReturnContributionPct'] += .1
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_leg_summary_final_exit_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_exit(td); p=Path(td)/POLICY_SIMULATIONS_FILENAME; rows=load_jsonl(p)
            rows[0]['legSummaries'][-1]['exitPrice'] += .1
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_same_bar_ambiguity_event_mutation_rejected(self):
        from post_entry_stage7_test_helpers import mutated_source
        from post_entry_research.policy_simulator.execution import simulate_policy_for_lifecycle, validate_simulation_against_source_events
        f,d=mutated_source(bar_mutations={15:{'open_price':100,'high':101.2,'low':99.4,'close':100}})
        scenario={'scenarioId':'AMB','basis':tp_sl.SCENARIO_BASIS_PERCENT,'takeProfitValue':1.0,'stopLossValue':0.5,'timeStopMinutes':240,'maxHoldingMinutes':240}
        sim,events=simulate_policy_for_lifecycle(f,d,FixedTpSlPolicyAdapter(scenario,ambiguous_policy='CONSERVATIVE'))
        mutated=copy.deepcopy(events)
        hit=next(e for e in mutated if e['eventType'] in {'STOP_LOSS_HIT','TAKE_PROFIT_HIT'})
        hit['eventType']='TAKE_PROFIT_HIT' if hit['eventType']=='STOP_LOSS_HIT' else 'STOP_LOSS_HIT'
        with self.assertRaises(Exception):
            validate_simulation_against_source_events(sim,mutated,f)

    def test_nontriggered_order_update_price_mutation_rejected_via_decision_binding(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); t30=1785949200000
            # Far-away stop never hits, so only decision↔order-update binding can catch corruption.
            run_policy_simulation_batch(run_dir=td,policies=(ScriptedPolicy({t30:(PolicyAction(ACTION_SET_LONG_STOP,price=50.0),)},policy_id='STOP_NO_HIT_MUT'),))
            p=Path(td)/POLICY_EVENTS_FILENAME; rows=load_jsonl(p)
            upd=next(e for e in rows if e['eventType']=='ORDER_UPDATED'); upd['price']=49.0
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_policy_decision_metadata_future_payload_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_exit(td); p=Path(td)/POLICY_EVENTS_FILENAME; rows=load_jsonl(p)
            decision=next(e for e in rows if e['eventType']=='POLICY_DECISION')
            decision['metadata']['policyMetadata']['remainingLongMfePct']=99
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)


class Stage7RegistryIsolationTest(unittest.TestCase):
    def test_duplicate_policy_registry_rejected(self):
        with self.assertRaises(ValueError): validate_policy_registry((NoOpPolicy(),NoOpPolicy()))

    def test_same_symbol_distinct_lifecycle_ids_do_not_share_simulation_id(self):
        f,d=load_sources(); f2=clone_lifecycle(f,lifecycle_id='TESTUSDT-STAGE7-B'); d2=rebuild_derived(f2)
        from post_entry_research.policy_simulator.execution import simulate_policy_for_lifecycle
        s1,_=simulate_policy_for_lifecycle(f,d,NoOpPolicy()); s2,_=simulate_policy_for_lifecycle(f2,d2,NoOpPolicy())
        self.assertNotEqual(s1['simulationId'],s2['simulationId'])
        self.assertEqual(s1['symbol'],s2['symbol'])

    def test_fixed_policy_levels_are_instance_local(self):
        from post_entry_research.policy_simulator.models import PolicyObservation
        from post_entry_research.policy_simulator.policies import FixedTpSlPolicyAdapter
        import tp_sl
        f,d=load_sources(); obs1=PolicyObservation.from_source_rows(f[0],d[0])
        # Manually create a second immutable observation with a different entry anchor for pure policy init.
        obs2=PolicyObservation(obs1.path_snapshot_id,obs1.lifecycle_id,obs1.symbol,obs1.source_direction,obs1.entry_time_ms,105.0,obs1.analysis_time_ms,0,obs1.stage4,obs1.stage5)
        scenario={'basis':tp_sl.SCENARIO_BASIS_PERCENT,'takeProfitValue':1.0,'stopLossValue':.5,'maxHoldingMinutes':240,'timeStopMinutes':240}
        p=FixedTpSlPolicyAdapter(scenario)
        a=p.initialize(obs1); b=p.initialize(obs2)
        self.assertNotEqual(a['takeProfitPrice'],b['takeProfitPrice']); self.assertNotEqual(a['stopLossPrice'],b['stopLossPrice'])


class Stage7EvaluationPureMetricTest(unittest.TestCase):
    def test_capture_ratio_null_when_t0_final_mfe_zero(self):
        sim={'simulationId':'SIM:X','policyId':'P','lifecycleId':'L','grossReturnPct':1.0,'evaluationAnchorPathSnapshotId':'L:T1'}
        base={'lifecycleId':'L'}
        labels={
            'L:T0':dict(base,pathSnapshotId='L:T0',analysisTimeMs=0,remainingTrackedPath={'quality':'COMPLETE','remainingLongMfePct':0.0,'remainingLongMaePct':0.0},peakLabels={'quality':'COMPLETE','finalPeakAlreadyObserved':True,'futureAdditionalRunningMfePctPoints':0.0}),
            'L:T1':dict(base,pathSnapshotId='L:T1',analysisTimeMs=1,remainingTrackedPath={'quality':'COMPLETE','remainingLongMfePct':0.0,'remainingLongMaePct':0.0},peakLabels={'quality':'COMPLETE','finalPeakAlreadyObserved':True,'futureAdditionalRunningMfePctPoints':0.0}),
        }
        row=evaluate_policy_simulation(sim,labels,simulation_artifact_sha256='a',future_label_artifact_sha256='b')
        self.assertIsNone(row['captureRatioVsFinalMfe'])


if __name__=='__main__': unittest.main()
