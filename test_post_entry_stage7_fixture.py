import json
import shutil
import tempfile
import unittest
from pathlib import Path

import tp_sl
from post_entry_research.derived_artifacts import sha256_file
from post_entry_research.policy_simulator.artifacts import (
    POLICY_EVENTS_FILENAME,POLICY_SIMULATIONS_FILENAME,POLICY_EVALUATIONS_FILENAME,POLICY_SUMMARY_FILENAME,
)
from post_entry_research.policy_simulator.batch import run_policy_simulation_batch, load_and_validate_policy_simulation_outputs
from post_entry_research.policy_simulator.evaluation import run_policy_evaluation_batch, load_and_validate_policy_evaluation_outputs
from post_entry_research.policy_simulator.execution import validate_policy_event_sequence, validate_policy_simulation_record
from post_entry_stage7_test_helpers import (
    ROOT,STAGE4_FIX,STAGE5_FIX,STAGE6_FIX,copy_stage45_inputs,copy_stage6_inputs,
    frozen_stage7_config_and_policies,load_jsonl,load_sources,tp_sl_candles,
)

FIX=ROOT/'fixtures/post_entry_stage7_policy_simulator_v1'


class Stage7FrozenFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta=json.loads((FIX/'fixture_metadata.json').read_text())
        cls.events=load_jsonl(FIX/POLICY_EVENTS_FILENAME); cls.sims=load_jsonl(FIX/POLICY_SIMULATIONS_FILENAME); cls.evals=load_jsonl(FIX/POLICY_EVALUATIONS_FILENAME); cls.summary=json.loads((FIX/POLICY_SUMMARY_FILENAME).read_text())
        cls.config,cls.policies=frozen_stage7_config_and_policies(); cls.features,cls.derived=load_sources()

    def test_fixture_version(self): self.assertEqual(self.meta['fixtureVersion'],'post-entry-stage7-policy-simulator-v1')

    def test_fixture_hashes(self):
        for name,digest in self.meta['fileSha256'].items(): self.assertEqual(sha256_file(FIX/name),digest)

    def test_source_sha_bindings(self):
        self.assertEqual(self.meta['sourceFeatureArtifactSha256'],sha256_file(STAGE4_FIX/'post_entry_feature_path.jsonl'))
        self.assertEqual(self.meta['sourceDerivedArtifactSha256'],sha256_file(STAGE5_FIX/'post_entry_derived_path.jsonl'))
        self.assertEqual(self.meta['sourceFutureLabelArtifactSha256'],sha256_file(STAGE6_FIX/'post_entry_future_labels.jsonl'))

    def test_all_simulations_and_event_sequences_validate(self):
        by={}
        for e in self.events: by.setdefault(e['simulationId'],[]).append(e)
        for s in self.sims:
            validate_policy_simulation_record(s); validate_policy_event_sequence(sorted(by[s['simulationId']],key=lambda x:x['sequence']),s['simulationId'])

    def test_simulation_rebuild_exact_without_stage6_files(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=self.policies,config=self.config)
            self.assertFalse((Path(td)/'post_entry_future_labels.jsonl').exists())
            self.assertEqual(load_jsonl(Path(td)/POLICY_EVENTS_FILENAME),self.events)
            self.assertEqual(load_jsonl(Path(td)/POLICY_SIMULATIONS_FILENAME),self.sims)
            self.assertEqual(json.loads((Path(td)/POLICY_SUMMARY_FILENAME).read_text()),self.summary)

    def test_evaluation_rebuild_exact(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=self.policies,config=self.config); copy_stage6_inputs(td)
            generated=run_policy_evaluation_batch(run_dir=td,config=self.config)
            self.assertEqual(generated,self.evals); self.assertEqual(load_and_validate_policy_evaluation_outputs(run_dir=td,config=self.config),self.evals)

    def test_noop_parity(self):
        sim=next(s for s in self.sims if s['policyId']=='NO_OP_V1')
        self.assertEqual(sim['exitReason'],'TRACK_END_FORCE_CLOSE'); self.assertAlmostEqual(sim['grossReturnPct'],self.derived[-1]['currentReturnPct'])

    def test_fixed_tpsl_frozen_legacy_parity(self):
        sim=next(s for s in self.sims if s['policyId']=='FIXED_TPSL_PARITY_V1')
        scenario=next(p for p in self.policies if p.policy_id=='FIXED_TPSL_PARITY_V1').scenario
        tp,sl=tp_sl.price_levels_for_scenario(100,'LONG',dict(scenario))
        old=tp_sl.simulate_tp_sl(tp_sl_candles(self.features),'LONG',100,tp,sl,240,'CONSERVATIVE',entry_time_ms=self.features[0]['analysisTimeMs'],time_stop_minutes=240)
        self.assertEqual(sim['exitReason'],old['exitType']); self.assertEqual(sim['rawExitReason'],old['rawExitType']); self.assertEqual(sim['exitPrice'],old['exitPrice']); self.assertAlmostEqual(sim['grossReturnPct'],old['returnPct'])

    def test_scripted_exit_t30_next_open(self):
        sim=next(s for s in self.sims if s['policyId']=='SCRIPTED_EXIT_T30'); self.assertEqual(sim['exitPrice'],self.features[3]['latestClosed15mBar']['open']); self.assertEqual(sim['exitTimeMs'],self.features[2]['analysisTimeMs'])

    def test_scripted_partial_weighted_return(self):
        sim=next(s for s in self.sims if s['policyId']=='SCRIPTED_PARTIAL_T30_EXIT_T60'); self.assertAlmostEqual(sim['grossReturnPct'],-.2); self.assertEqual(sim['legSummaries'][0]['side'],'LONG')

    def test_scripted_short_has_neutral_then_short_leg(self):
        sim=next(s for s in self.sims if s['policyId']=='SCRIPTED_LONG_EXIT_SHORT_ENTRY'); self.assertEqual([x['side'] for x in sim['legSummaries']],['LONG','SHORT'])
        events=[e for e in self.events if e['simulationId']==sim['simulationId']]; long_close=next(i for i,e in enumerate(events) if e['eventType']=='POSITION_CLOSED' and e['side']=='LONG'); short_open=next(i for i,e in enumerate(events) if e['eventType']=='POSITION_OPENED' and e['side']=='SHORT'); self.assertGreater(short_open,long_close)

    def test_simulation_artifact_has_no_stage6_sha(self):
        for sim in self.sims:
            self.assertNotIn('sourceLabelSha256',sim); self.assertNotIn('inputFutureLabelArtifactSha256',sim)

    def test_evaluation_artifact_binds_stage6_sha(self):
        expected=sha256_file(STAGE6_FIX/'post_entry_future_labels.jsonl')
        self.assertTrue(all(row['inputFutureLabelArtifactSha256']==expected for row in self.evals))

    def test_summary_integrity_counts_only(self):
        self.assertEqual(self.summary['simulationCount'],5); self.assertEqual(self.summary['completeCount'],5); self.assertEqual(self.summary['failedCount'],0); self.assertEqual(self.summary['apiRequestCount'],0)


if __name__=='__main__': unittest.main()
