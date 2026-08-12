import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.artifacts import ArtifactIdentityConflict
from post_entry_research.derived import (
    PostEntryDerivedIntegrityError,
    build_post_entry_derived_rows,
    find_forbidden_derived_paths,
    load_and_validate_stage4_inputs,
    run_post_entry_derived_pass,
    validate_lifecycle_derived_sequence,
    validate_post_entry_derived_record,
)
from post_entry_research.derived_artifacts import PostEntryDerivedArtifactStore, sha256_file

ROOT=Path(__file__).resolve().parent
FIX=ROOT/'fixtures/post_entry_stage4_example_v1'


def load_stage4():
    rows=[json.loads(x) for x in (FIX/'post_entry_feature_path.jsonl').read_text().splitlines()]
    raw_rows=[json.loads(x) for x in (FIX/'post_entry_market_structure_raw.jsonl').read_text().splitlines()]
    return rows,{r['marketStructureRef']:r for r in raw_rows}


def copy_inputs(tmp):
    for name in ('post_entry_feature_path.jsonl','post_entry_market_structure_raw.jsonl'):
        (Path(tmp)/name).write_bytes((FIX/name).read_bytes())


class Stage5IntegrationTest(unittest.TestCase):
    def test_empty_valid_stage4_writes_empty_derived_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'post_entry_feature_path.jsonl').write_bytes(b'')
            (root / 'post_entry_market_structure_raw.jsonl').write_bytes(b'')
            summary = run_post_entry_derived_pass(
                run_dir=root, phase_adapter=MainMarketPhaseReplayAdapter()
            )
            derived = root / 'post_entry_derived_path.jsonl'
            self.assertTrue(derived.exists())
            self.assertEqual(derived.read_bytes(), b'')
            self.assertEqual(summary['derivedRowCount'], 0)
            self.assertEqual(summary['lifecycleCount'], 0)

    def test_frozen_stage4_builds_17_derived_rows(self):
        rows,raw=load_stage4(); derived=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        self.assertEqual(len(derived),17)
        self.assertEqual([r['pathSnapshotId'] for r in derived],[r['pathSnapshotId'] for r in rows])
        for row in derived: validate_post_entry_derived_record(row)
        validate_lifecycle_derived_sequence(derived)

    def test_v12_current_shape_record_remains_readable(self):
        rows, raw = load_stage4()
        record = build_post_entry_derived_rows(
            rows, raw, phase_adapter=MainMarketPhaseReplayAdapter()
        )[0]
        record["schemaVersion"] = "1.2"
        record["engineVersion"] = "1.2-shadow"
        validate_post_entry_derived_record(record)

    def test_stage4_inputs_are_revalidated_before_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy_inputs(tmp)
            p=Path(tmp)/'post_entry_feature_path.jsonl'; rows=[json.loads(x) for x in p.read_text().splitlines()]
            rows[1]['features']['analysisPrice']=-1
            p.write_text('\n'.join(json.dumps(x) for x in rows)+'\n')
            with self.assertRaises(Exception): load_and_validate_stage4_inputs(p,Path(tmp)/'post_entry_market_structure_raw.jsonl')

    def test_stage4_source_bytes_remain_unchanged(self):
        before=(sha256_file(FIX/'post_entry_feature_path.jsonl'),sha256_file(FIX/'post_entry_market_structure_raw.jsonl'))
        rows,raw=load_stage4(); build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        after=(sha256_file(FIX/'post_entry_feature_path.jsonl'),sha256_file(FIX/'post_entry_market_structure_raw.jsonl'))
        self.assertEqual(before,after)

    def test_offline_pass_makes_zero_market_api_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy_inputs(tmp)
            with patch('main.get_futures_klines',side_effect=AssertionError('API')), \
                 patch('main.get_open_interest_history',side_effect=AssertionError('API')), \
                 patch('main.get_historical_funding_rate',side_effect=AssertionError('API')), \
                 patch('main.spot_confirmation',side_effect=AssertionError('API')):
                summary=run_post_entry_derived_pass(run_dir=tmp,phase_adapter=MainMarketPhaseReplayAdapter())
            self.assertEqual(summary['derivedRowCount'],17)

    def test_rebuild_is_byte_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy_inputs(tmp); run_post_entry_derived_pass(run_dir=tmp,phase_adapter=MainMarketPhaseReplayAdapter())
            first=sha256_file(Path(tmp)/'post_entry_derived_path.jsonl')
            run_post_entry_derived_pass(run_dir=tmp,phase_adapter=MainMarketPhaseReplayAdapter())
            second=sha256_file(Path(tmp)/'post_entry_derived_path.jsonl')
            self.assertEqual(first,second)

    def test_summary_binds_stage4_input_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy_inputs(tmp); summary=run_post_entry_derived_pass(run_dir=tmp,phase_adapter=MainMarketPhaseReplayAdapter())
            self.assertEqual(summary['inputFeatureArtifactSha256'],sha256_file(Path(tmp)/'post_entry_feature_path.jsonl'))
            self.assertEqual(summary['inputMarketStructureArtifactSha256'],sha256_file(Path(tmp)/'post_entry_market_structure_raw.jsonl'))

    def test_derived_store_idempotent_and_conflict_safe(self):
        rows,raw=load_stage4(); record=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())[0]
        with tempfile.TemporaryDirectory() as tmp:
            store=PostEntryDerivedArtifactStore(Path(tmp)/'d.jsonl',validator=validate_post_entry_derived_record)
            self.assertEqual(store.append_if_absent(record),'WRITTEN')
            self.assertEqual(store.append_if_absent(record),'ALREADY_WRITTEN')
            changed=copy.deepcopy(record); changed['currentReturnPct']=1.0
            with self.assertRaises(Exception): store.append_if_absent(changed)

    def test_future_labels_are_forbidden_but_running_mfe_allowed(self):
        rows,raw=load_stage4(); record=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())[1]
        self.assertEqual(find_forbidden_derived_paths(record),())
        bad=copy.deepcopy(record); bad['transitions']['futureLongMfe']=1
        self.assertTrue(find_forbidden_derived_paths(bad))

    def test_missing_middle_snapshot_marks_exact_delta_missing_without_forward_fill(self):
        rows,raw=load_stage4(); rows=[r for r in rows if r['minutesSinceEntry'] != 30]
        derived=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        t90=next(r for r in derived if r['minutesSinceEntry']==90)
        self.assertFalse(t90['deltas']['60m']['available'])
        self.assertEqual(t90['deltas']['60m']['missingReason'],'MISSING_EXACT_PRIOR_SNAPSHOT')
        t45=next(r for r in derived if r['minutesSinceEntry']==45)
        self.assertIn('MISSING_PREVIOUS_SCHEDULED_SNAPSHOT',t45['missingDerivedFeatures'])

    def test_same_symbol_overlapping_lifecycles_keep_running_state_independent(self):
        rows,raw=load_stage4()
        # Make the shared T+15 market bar carry a larger high than T+30. Lifecycle A
        # observes it post-entry; lifecycle B is born at T+15 so that same candle is
        # B's pre-entry signal bar and must not enter B's excursion state.
        a_rows=[copy.deepcopy(r) for r in rows[:3]]
        a_rows[1]['latestClosed15mBar']['high']=105.0
        a_rows[1]['features']['latestHigh']=105.0
        a_rows[1]['features']['candleRange']=105.0-a_rows[1]['features']['latestLow']

        b_rows=[]
        for source in a_rows[1:3]:
            clone=copy.deepcopy(source)
            clone['lifecycleId']='TESTUSDT-STAGE5-B'
            clone['entryTimeMs']=a_rows[1]['analysisTimeMs']
            clone['entryPrice']=a_rows[1]['features']['analysisPrice']
            clone['minutesSinceEntry']=(clone['analysisTimeMs']-clone['entryTimeMs'])//60_000
            clone['barsSinceEntry']=clone['minutesSinceEntry']//15
            clone['isEntrySnapshot']=clone['analysisTimeMs']==clone['entryTimeMs']
            clone['pathSnapshotId']=f"TESTUSDT-STAGE5-B:{clone['analysisTimeMs']}"
            b_rows.append(clone)

        combined=[a_rows[0],a_rows[1],b_rows[0],a_rows[2],b_rows[1]]
        derived=build_post_entry_derived_rows(combined,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        a=next(r for r in derived if r['lifecycleId']=='TESTUSDT-STAGE4' and r['minutesSinceEntry']==30)
        b=next(r for r in derived if r['lifecycleId']=='TESTUSDT-STAGE5-B' and r['minutesSinceEntry']==15)
        self.assertGreater(a['runningState']['runningMfePct'],b['runningState']['runningMfePct'])
        self.assertEqual(a['analysisTimeMs'],b['analysisTimeMs'])

    def test_sequence_rejects_mfe_decrease(self):
        rows,raw=load_stage4(); derived=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        bad=copy.deepcopy(derived); bad[2]['runningState']['runningMfePct']=0.0; bad[2]['runningState']['runningPeakPrice']=100.0
        with self.assertRaises(ValueError): validate_lifecycle_derived_sequence(bad)

    def test_sequence_rejects_mae_improvement(self):
        rows,raw=load_stage4(); derived=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        bad=copy.deepcopy(derived); bad[2]['runningState']['runningMaePct']=0.0; bad[2]['runningState']['runningTroughPrice']=100.0
        with self.assertRaises(ValueError): validate_lifecycle_derived_sequence(bad)

    def test_record_rejects_wrong_giveback_formula(self):
        rows,raw=load_stage4(); derived=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        bad=copy.deepcopy(derived[1]); bad['runningState']['givebackFromPeakPctPoints']+=1
        with self.assertRaises(ValueError): validate_post_entry_derived_record(bad)


    def test_persisted_derived_corruption_is_rejected_on_load(self):
        rows,raw=load_stage4(); record=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())[1]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'d.jsonl'
            bad=copy.deepcopy(record); bad['runningState']['givebackFromPeakPctPoints']+=5
            path.write_text(json.dumps(bad)+'\n')
            with self.assertRaises(Exception):
                PostEntryDerivedArtifactStore(path,validator=validate_post_entry_derived_record)

    def test_summary_hash_binding_rejects_mutated_derived_file(self):
        from post_entry_research.derived import validate_post_entry_derived_summary
        with tempfile.TemporaryDirectory() as tmp:
            copy_inputs(tmp); summary=run_post_entry_derived_pass(run_dir=tmp,phase_adapter=MainMarketPhaseReplayAdapter())
            path=Path(tmp)/'post_entry_derived_path.jsonl'; path.write_bytes(path.read_bytes()+b'\n')
            with self.assertRaises(ValueError):
                validate_post_entry_derived_summary(summary,feature_path=Path(tmp)/'post_entry_feature_path.jsonl',raw_path=Path(tmp)/'post_entry_market_structure_raw.jsonl',derived_path=path)

    def test_phase_never_resets_first_complete_after_t0(self):
        rows,raw=load_stage4(); derived=build_post_entry_derived_rows(rows,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        self.assertTrue(all('FIRST_COMPLETE_OBSERVATION' not in r['temporalMarketPhase']['reasonCodes'] for r in derived[1:]))


if __name__=='__main__': unittest.main()
