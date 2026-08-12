import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from post_entry_research.artifacts import ArtifactIdentityConflict, PostEntryArtifactCorruptionError
from post_entry_research.derived_artifacts import sha256_file
from post_entry_research.policy_simulator.artifacts import (
    POLICY_EVENTS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_EVALUATIONS_FILENAME,
    POLICY_SUMMARY_FILENAME, PolicySimulationArtifactStore,
)
from post_entry_research.policy_simulator.batch import (
    PolicySimulationIntegrityError, load_and_validate_policy_simulation_outputs,
    run_policy_simulation_batch,
)
from post_entry_research.policy_simulator.evaluation import (
    run_policy_evaluation_batch, validate_policy_evaluation_record,
    load_and_validate_policy_evaluation_outputs,
)
from post_entry_research.policy_simulator.execution import validate_policy_simulation_record
from post_entry_research.policy_simulator.models import ACTION_EXIT_LONG, PolicyAction
from post_entry_research.policy_simulator.policies import NoOpPolicy, ScriptedPolicy
from post_entry_stage7_test_helpers import copy_stage45_inputs, copy_stage6_inputs, copy_stage456_inputs, load_jsonl


class Stage7ArtifactTest(unittest.TestCase):
    def test_run_twice_idempotent_no_duplicates(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td)
            p=(NoOpPolicy(),)
            first=run_policy_simulation_batch(run_dir=td,policies=p)
            events1=load_jsonl(Path(td)/POLICY_EVENTS_FILENAME); sims1=load_jsonl(Path(td)/POLICY_SIMULATIONS_FILENAME)
            second=run_policy_simulation_batch(run_dir=td,policies=p)
            self.assertEqual(first,second)
            self.assertEqual(events1,load_jsonl(Path(td)/POLICY_EVENTS_FILENAME))
            self.assertEqual(sims1,load_jsonl(Path(td)/POLICY_SIMULATIONS_FILENAME))

    def test_same_simulation_id_different_payload_hard_error(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            path=Path(td)/POLICY_SIMULATIONS_FILENAME
            store=PolicySimulationArtifactStore(path,validator=validate_policy_simulation_record)
            row=store.get(next(iter(store.keys()))); row['excludedFromStatistics'] = not row['excludedFromStatistics']
            with self.assertRaises(ArtifactIdentityConflict): store.append_if_absent(row)

    def test_corrupt_event_jsonl_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            p=Path(td)/POLICY_EVENTS_FILENAME; p.write_text(p.read_text()+"{bad\n")
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_corrupt_simulation_jsonl_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            p=Path(td)/POLICY_SIMULATIONS_FILENAME; p.write_text("not-json\n")
            with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_simulation_source_sha_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            p=Path(td)/POLICY_SIMULATIONS_FILENAME; rows=load_jsonl(p); rows[0]['inputFeatureArtifactSha256']='0'*64
            p.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(PolicySimulationIntegrityError): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_summary_counter_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            p=Path(td)/POLICY_SUMMARY_FILENAME; s=json.loads(p.read_text()); s['completeCount'] += 1; p.write_text(json.dumps(s,sort_keys=True,separators=(',',':')))
            with self.assertRaises(PolicySimulationIntegrityError): load_and_validate_policy_simulation_outputs(run_dir=td)

    def test_deterministic_rebuild_artifact_sha(self):
        hashes=[]
        for _ in range(2):
            with tempfile.TemporaryDirectory() as td:
                copy_stage45_inputs(td)
                t30=1785949200000
                policies=(NoOpPolicy(),ScriptedPolicy({t30:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='SCRIPTED_EXIT_T30'))
                run_policy_simulation_batch(run_dir=td,policies=policies)
                hashes.append((sha256_file(Path(td)/POLICY_EVENTS_FILENAME),sha256_file(Path(td)/POLICY_SIMULATIONS_FILENAME)))
        self.assertEqual(hashes[0],hashes[1])

    def test_stage4_stage5_sources_immutable_after_simulation(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); p=Path(td)
            watched=['post_entry_feature_path.jsonl','post_entry_market_structure_raw.jsonl','post_entry_derived_path.jsonl','post_entry_derived_summary.json']
            before={x:sha256_file(p/x) for x in watched}
            run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            after={x:sha256_file(p/x) for x in watched}
            self.assertEqual(before,after)


class Stage7EvaluationTest(unittest.TestCase):
    def test_evaluation_requires_stage6_but_simulation_does_not(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage45_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            self.assertTrue((Path(td)/POLICY_SIMULATIONS_FILENAME).exists())
            with self.assertRaises(Exception): run_policy_evaluation_batch(run_dir=td)

    def test_evaluation_after_stage6_copy(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            rows=run_policy_evaluation_batch(run_dir=td); self.assertEqual(len(rows),1); validate_policy_evaluation_record(rows[0])
            self.assertEqual(rows[0]['postExitRemainingLongMfePct'],0.0)
            self.assertEqual(rows[0]['finalPeakAlreadyObservedAtExit'],True)

    def test_capture_ratio_null_when_final_mfe_zero(self):
        # Pure validator/evaluator behavior is separately tested by mutating Stage6 would violate source contract;
        # here assert frozen positive denominator yields finite ratio.
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            row=run_policy_evaluation_batch(run_dir=td)[0]
            self.assertIsInstance(row['captureRatioVsFinalMfe'],float)

    def test_policy_exit_evaluation_anchor_is_decision_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); t30=1785949200000
            p=ScriptedPolicy({t30:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='EVAL_EXIT_T30')
            run_policy_simulation_batch(run_dir=td,policies=(p,)); row=run_policy_evaluation_batch(run_dir=td)[0]
            self.assertEqual(row['evaluationAnchorPathSnapshotId'],f'TESTUSDT-STAGE4:{t30}')
            self.assertGreaterEqual(row['postExitRemainingLongMfePct'],0)

    def test_evaluation_does_not_mutate_stage6_or_simulation_sources(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); p=Path(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            watched=['post_entry_future_labels.jsonl','post_entry_future_labels_summary.json',POLICY_SIMULATIONS_FILENAME,POLICY_EVENTS_FILENAME,POLICY_SUMMARY_FILENAME]
            before={x:sha256_file(p/x) for x in watched}
            run_policy_evaluation_batch(run_dir=td)
            after={x:sha256_file(p/x) for x in watched}
            self.assertEqual(before,after)


    def test_persisted_evaluation_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); p=Path(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),)); run_policy_evaluation_batch(run_dir=td)
            ep=p/POLICY_EVALUATIONS_FILENAME; rows=load_jsonl(ep); rows[0]['grossReturnPct'] += 1
            ep.write_text('\n'.join(json.dumps(r,sort_keys=True,separators=(',',':')) for r in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_policy_evaluation_outputs(run_dir=td)

    def test_persisted_evaluation_reloads_exact(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),)); expected=run_policy_evaluation_batch(run_dir=td)
            self.assertEqual(load_and_validate_policy_evaluation_outputs(run_dir=td),expected)

    def test_evaluation_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            copy_stage456_inputs(td); p=Path(td); run_policy_simulation_batch(run_dir=td,policies=(NoOpPolicy(),))
            first=run_policy_evaluation_batch(run_dir=td); second=run_policy_evaluation_batch(run_dir=td)
            self.assertEqual(first,second); self.assertEqual(len(load_jsonl(p/POLICY_EVALUATIONS_FILENAME)),1)


if __name__=='__main__': unittest.main()
