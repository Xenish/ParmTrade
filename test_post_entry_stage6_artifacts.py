import ast
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.artifacts import ArtifactIdentityConflict, PostEntryArtifactCorruptionError
from post_entry_research.derived import (
    run_post_entry_derived_pass, validate_post_entry_derived_record,
)
from post_entry_research.future_label_artifacts import PostEntryFutureLabelArtifactStore, sha256_file
from post_entry_research.future_labels import (
    PostEntryFutureLabelIntegrityError, build_post_entry_future_label_rows,
    load_and_validate_stage6_outputs, load_and_validate_stage6_sources,
    run_post_entry_future_label_pass, validate_future_label_against_sources,
    validate_post_entry_future_label_record,
)
from post_entry_stage6_test_helpers import ROOT, STAGE4_FIX, STAGE5_FIX, copy_run_inputs, load_sources


class Stage6ArtifactIsolationTest(unittest.TestCase):
    def test_empty_valid_sources_write_empty_future_label_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'post_entry_feature_path.jsonl').write_bytes(b'')
            (root / 'post_entry_market_structure_raw.jsonl').write_bytes(b'')
            run_post_entry_derived_pass(
                run_dir=root, phase_adapter=MainMarketPhaseReplayAdapter()
            )
            summary = run_post_entry_future_label_pass(run_dir=root)
            labels = root / 'post_entry_future_labels.jsonl'
            self.assertTrue(labels.exists())
            self.assertEqual(labels.read_bytes(), b'')
            self.assertEqual(summary['labelRowCount'], 0)
            self.assertEqual(summary['lifecycleCount'], 0)

    def test_offline_pass_makes_zero_market_api_calls(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td)
            with patch('main.get_futures_klines',side_effect=AssertionError('API')), patch('main.get_open_interest_history',side_effect=AssertionError('API')), patch('main.get_historical_funding_rate',side_effect=AssertionError('API')), patch('main.spot_confirmation',side_effect=AssertionError('API')):
                summary=run_post_entry_future_label_pass(run_dir=td)
            self.assertEqual(summary['apiRequestCount'],0); self.assertEqual(summary['labelRowCount'],17)

    def test_stage4_stage5_source_bytes_immutable(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); d=Path(td)
            names=('post_entry_feature_path.jsonl','post_entry_market_structure_raw.jsonl','post_entry_derived_path.jsonl','post_entry_derived_summary.json')
            before={n:sha256_file(d/n) for n in names}; run_post_entry_future_label_pass(run_dir=d); after={n:sha256_file(d/n) for n in names}
            self.assertEqual(before,after)

    def test_deterministic_rebuild_same_sha(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); d=Path(td); run_post_entry_future_label_pass(run_dir=d); a=sha256_file(d/'post_entry_future_labels.jsonl'); run_post_entry_future_label_pass(run_dir=d); b=sha256_file(d/'post_entry_future_labels.jsonl'); self.assertEqual(a,b)

    def test_summary_binds_feature_derived_and_label_sha(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); d=Path(td); s=run_post_entry_future_label_pass(run_dir=d)
            self.assertEqual(s['inputFeatureArtifactSha256'],sha256_file(d/'post_entry_feature_path.jsonl'))
            self.assertEqual(s['inputDerivedArtifactSha256'],sha256_file(d/'post_entry_derived_path.jsonl'))
            self.assertEqual(s['futureLabelArtifactSha256'],sha256_file(d/'post_entry_future_labels.jsonl'))

    def test_store_idempotent_same_payload(self):
        features,derived=load_sources(); row=build_post_entry_future_label_rows(features,derived)[0]
        with tempfile.TemporaryDirectory() as td:
            store=PostEntryFutureLabelArtifactStore(Path(td)/'x.jsonl',validator=validate_post_entry_future_label_record)
            self.assertEqual(store.append_if_absent(row),'WRITTEN'); self.assertEqual(store.append_if_absent(row),'ALREADY_WRITTEN')

    def test_store_same_id_different_payload_conflict(self):
        features,derived=load_sources(); row=build_post_entry_future_label_rows(features,derived)[0]
        with tempfile.TemporaryDirectory() as td:
            store=PostEntryFutureLabelArtifactStore(Path(td)/'x.jsonl',validator=validate_post_entry_future_label_record); store.append_if_absent(row)
            bad=copy.deepcopy(row); bad['referencePrice'] += 1
            with self.assertRaises(Exception): store.append_if_absent(bad)

    def test_corrupt_jsonl_hard_error(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'x.jsonl'; p.write_text('{bad\n')
            with self.assertRaises(PostEntryArtifactCorruptionError): PostEntryFutureLabelArtifactStore(p,validator=validate_post_entry_future_label_record)

    def test_cross_source_reference_price_mismatch_rejected(self):
        features,derived=load_sources(); bad=copy.deepcopy(derived); bad[0]['analysisPrice']+=1
        with self.assertRaises(Exception): build_post_entry_future_label_rows(features,bad)

    def test_missing_path_snapshot_in_derived_rejected(self):
        features,derived=load_sources()
        with self.assertRaises(Exception): build_post_entry_future_label_rows(features,derived[:-1])

    def test_duplicate_path_snapshot_rejected(self):
        features,derived=load_sources()
        with self.assertRaises(Exception): build_post_entry_future_label_rows(features+[copy.deepcopy(features[0])],derived+[copy.deepcopy(derived[0])])

    def test_derived_summary_source_hash_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); p=Path(td)/'post_entry_derived_summary.json'; data=json.loads(p.read_text()); data['inputFeatureArtifactSha256']='0'*64; p.write_text(json.dumps(data))
            with self.assertRaises(Exception): load_and_validate_stage6_sources(run_dir=td)

    def test_loaded_output_reconciles_sources(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); run_post_entry_future_label_pass(run_dir=td); rows,summary=load_and_validate_stage6_outputs(run_dir=td); self.assertEqual(len(rows),17); self.assertEqual(summary['labelRowCount'],17)

    def test_persisted_label_source_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); run_post_entry_future_label_pass(run_dir=td); p=Path(td)/'post_entry_future_labels.jsonl'; rows=[json.loads(x) for x in p.read_text().splitlines()]; rows[0]['peakLabels']['finalRunningMfePct'] += 1; p.write_text('\n'.join(json.dumps(x) for x in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_stage6_outputs(run_dir=td)

    def test_stage0_5_modules_do_not_import_stage6(self):
        # main.py is now the explicit post-scan orchestrator and performs a
        # deferred Stage-6 import only after Stage-5 is durable. Lower stages
        # must remain label-blind.
        files=['feature_snapshot.py','post_entry_research/collector.py','post_entry_research/acquisition.py','post_entry_research/tracker.py','post_entry_research/scheduler.py','post_entry_research/derived.py','candidate_variants.py','mfe_path.py','tp_sl.py']
        forbidden=('post_entry_research.future_labels','post_entry_research.future_label_config','post_entry_research.future_label_artifacts','post_entry_research.label_math','post_entry_stage6')
        for rel in files:
            tree=ast.parse((ROOT/rel).read_text()); imports=[]
            for node in ast.walk(tree):
                if isinstance(node,ast.Import): imports += [a.name for a in node.names]
                elif isinstance(node,ast.ImportFrom) and node.module: imports.append(node.module)
            for imp in imports:
                self.assertFalse(any(imp==x or imp.startswith(x+'.') for x in forbidden),f'{rel} imports {imp}')

    def test_stage6_modules_have_no_requests_main_import(self):
        for rel in ('post_entry_research/future_labels.py','post_entry_research/future_label_config.py','post_entry_research/future_label_artifacts.py','post_entry_research/label_math.py'):
            tree=ast.parse((ROOT/rel).read_text()); imports=[]
            for node in ast.walk(tree):
                if isinstance(node,ast.Import): imports += [a.name for a in node.names]
                elif isinstance(node,ast.ImportFrom) and node.module: imports.append(node.module)
            self.assertNotIn('main',imports); self.assertNotIn('requests',imports)

    def test_label_top_schema_prevents_feature_copy(self):
        features,derived=load_sources(); row=build_post_entry_future_label_rows(features,derived)[0]; bad=copy.deepcopy(row); bad['scores']={'legacy':99}
        with self.assertRaises(Exception): validate_post_entry_future_label_record(bad)

    def test_stage5b_complete_phase_version_none_rejected(self):
        _,derived=load_sources(); bad=copy.deepcopy(derived[1]); bad['temporalMarketPhase']['marketPhaseVersion']=None
        with self.assertRaises(Exception): validate_post_entry_derived_record(bad)

    def test_stage5b_complete_phase_version_empty_rejected(self):
        _,derived=load_sources(); bad=copy.deepcopy(derived[1]); bad['temporalMarketPhase']['marketPhaseVersion']=''
        with self.assertRaises(Exception): validate_post_entry_derived_record(bad)

    def test_stage5b_complete_phase_version_whitespace_rejected(self):
        _,derived=load_sources(); bad=copy.deepcopy(derived[1]); bad['temporalMarketPhase']['marketPhaseVersion']='   '
        with self.assertRaises(Exception): validate_post_entry_derived_record(bad)

    def test_stage5b_valid_phase_version_passes(self):
        _,derived=load_sources(); validate_post_entry_derived_record(derived[1]); self.assertTrue(derived[1]['temporalMarketPhase']['marketPhaseVersion'].strip())


if __name__=='__main__': unittest.main()
