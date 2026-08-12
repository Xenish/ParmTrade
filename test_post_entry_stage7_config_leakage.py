import ast
import copy
import tempfile
import unittest
from pathlib import Path

from post_entry_research.policy_simulator.config import (
    COST_FIXED_BPS, PolicySimulationConfig, PostEntryPolicySourceScheduleMismatch,
    validate_policy_source_schedule,
)
from post_entry_research.policy_simulator.models import PolicyObservation, find_policy_observation_leakage
from post_entry_research.policy_simulator.batch import run_policy_simulation_batch
from post_entry_research.policy_simulator.policies import NoOpPolicy
from post_entry_stage7_test_helpers import copy_stage45_inputs, load_sources

ROOT=Path(__file__).resolve().parent


class Stage7ConfigTest(unittest.TestCase):
    def test_default_schedule_passes(self):
        validate_policy_source_schedule(PolicySimulationConfig())

    def test_30m_schedule_rejected(self):
        with self.assertRaises(PostEntryPolicySourceScheduleMismatch):
            validate_policy_source_schedule(PolicySimulationConfig(source_interval_minutes=30, tracked_horizon_minutes=240))

    def test_horizon_mismatch_rejected(self):
        with self.assertRaises(PostEntryPolicySourceScheduleMismatch):
            validate_policy_source_schedule(PolicySimulationConfig(source_interval_minutes=15, tracked_horizon_minutes=120))

    def test_non_finite_cost_bps_rejected(self):
        for bad in (float('nan'),float('inf'),float('-inf')):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    PolicySimulationConfig(cost_model=COST_FIXED_BPS,entry_bps=bad)


class Stage7LeakageTest(unittest.TestCase):
    def test_policy_observation_has_no_stage6_field(self):
        f,d=load_sources(); obs=PolicyObservation.from_source_rows(f[0],d[0])
        self.assertFalse(hasattr(obs,'futureLabels'))
        payload=obs.to_dict()
        self.assertNotIn('futureLabels',payload)
        self.assertEqual(find_policy_observation_leakage(payload),())

    def test_policy_observation_defensive_immutable_copy(self):
        f,d=load_sources(); source=copy.deepcopy(f[1]); obs=PolicyObservation.from_source_rows(source,d[1])
        with self.assertRaises(TypeError):
            obs.stage4['features']['analysisPrice']=999
        self.assertEqual(source['features']['analysisPrice'],100.0)

    def test_recursive_future_payload_rejected(self):
        self.assertTrue(find_policy_observation_leakage({'x':{'remainingLongMfePct':3}}))
        self.assertFalse(find_policy_observation_leakage({'x':{'runningMfePct':3,'futuresRvol':2}}))

    def test_simulation_works_with_stage6_files_absent(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td)
            summary=run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            self.assertEqual(summary['simulationCount'],1)
            self.assertFalse((Path(td)/'post_entry_future_labels.jsonl').exists())

    def test_simulation_modules_do_not_import_future_label_modules(self):
        files=['models.py','policies.py','execution.py','batch.py','config.py','registry.py']
        for name in files:
            tree=ast.parse((ROOT/'post_entry_research/policy_simulator'/name).read_text())
            imported=[]
            for node in ast.walk(tree):
                if isinstance(node,ast.Import): imported += [a.name for a in node.names]
                elif isinstance(node,ast.ImportFrom): imported.append(node.module or '')
            self.assertFalse(any('future_label' in value for value in imported),name)


    def test_stage0_to_stage6_runtime_modules_do_not_import_stage7(self):
        runtime_files=[
            'main.py','feature_snapshot.py','candidate_variants.py','mfe_path.py','tp_sl.py',
            'post_entry_research/collector.py','post_entry_research/acquisition.py',
            'post_entry_research/tracker.py','post_entry_research/scheduler.py',
            'post_entry_research/derived.py','post_entry_research/future_labels.py',
        ]
        runtime_files += [str(p.relative_to(ROOT)) for p in (ROOT/'market_structure').glob('*.py')]
        for relative in runtime_files:
            tree=ast.parse((ROOT/relative).read_text(encoding='utf-8'))
            imports=[]
            for node in ast.walk(tree):
                if isinstance(node,ast.Import): imports += [a.name for a in node.names]
                elif isinstance(node,ast.ImportFrom): imports.append(node.module or '')
            self.assertFalse(any('policy_simulator' in x or 'post_entry_stage7' in x for x in imports),relative)

    def test_zero_api_simulation_even_if_market_helpers_explode(self):
        import main
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td)
            targets=('get_futures_klines','get_open_interest_history','get_historical_funding_rate','spot_confirmation')
            patchers=[]
            try:
                for name in targets:
                    if hasattr(main,name):
                        patchers.append(patch.object(main,name,side_effect=AssertionError(f'API called: {name}')))
                for obj in patchers: obj.start()
                summary=run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
                self.assertEqual(summary['apiRequestCount'],0)
            finally:
                for obj in reversed(patchers): obj.stop()

    def test_only_evaluation_module_imports_stage6(self):
        text=(ROOT/'post_entry_research/policy_simulator/evaluation.py').read_text()
        self.assertIn('future_labels',text)


if __name__=='__main__': unittest.main()
