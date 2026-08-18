import json
import shutil
import tempfile
import unittest
from pathlib import Path

import main
from post_entry_research.future_label_artifacts import sha256_file
from post_entry_research.future_labels import (
    build_post_entry_future_label_rows, load_and_validate_stage6_outputs,
    run_post_entry_future_label_pass, validate_lifecycle_future_label_sequence,
    validate_post_entry_future_label_record,
)
from post_entry_stage6_test_helpers import ROOT, STAGE4_FIX, STAGE5_FIX, copy_run_inputs, load_jsonl, load_sources

FIX=ROOT/'fixtures/post_entry_stage6_future_labels_v1'


class Stage6FrozenFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=load_jsonl(FIX/'post_entry_future_labels.jsonl')
        cls.summary=json.loads((FIX/'post_entry_future_labels_summary.json').read_text())
        cls.meta=json.loads((FIX/'fixture_metadata.json').read_text())
        cls.features,cls.derived=load_sources()

    def test_fixture_version_and_count(self):
        self.assertEqual(self.meta['fixtureVersion'],'post-entry-stage6-future-labels-v1'); self.assertEqual(len(self.rows),17)

    def test_fixture_file_hashes(self):
        for name,expected in self.meta['fileSha256'].items(): self.assertEqual(sha256_file(FIX/name),expected)

    def test_all_frozen_rows_validate(self):
        for row in self.rows: validate_post_entry_future_label_record(row)

    def test_frozen_sequence_validates(self):
        validate_lifecycle_future_label_sequence(self.rows)

    def test_frozen_rebuild_exact_payload(self):
        rebuilt=build_post_entry_future_label_rows(self.features,self.derived)
        legacy=[]
        for row in rebuilt:
            projected=dict(row)
            projected['schemaVersion']='1.0'
            projected['engineVersion']='1.0-research'
            legacy.append(projected)
        self.assertEqual(legacy,self.rows)

    def test_frozen_rebuild_exact_sha(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); run_post_entry_future_label_pass(run_dir=td)
            rebuilt=load_jsonl(Path(td)/'post_entry_future_labels.jsonl')
            legacy=[]
            for row in rebuilt:
                projected=dict(row)
                projected['schemaVersion']='1.0'
                projected['engineVersion']='1.0-research'
                legacy.append(projected)
            self.assertEqual(legacy,self.rows)

    def test_summary_validates_in_packaged_style_run(self):
        with tempfile.TemporaryDirectory() as td:
            copy_run_inputs(td); shutil.copy2(FIX/'post_entry_future_labels.jsonl',Path(td)/'post_entry_future_labels.jsonl'); shutil.copy2(FIX/'post_entry_future_labels_summary.json',Path(td)/'post_entry_future_labels_summary.json')
            rows,summary=load_and_validate_stage6_outputs(run_dir=td); self.assertEqual(len(rows),17); self.assertEqual(summary,self.summary)

    def test_source_hash_binding(self):
        self.assertEqual(self.meta['inputFeatureArtifactSha256'],sha256_file(STAGE4_FIX/'post_entry_feature_path.jsonl'))
        self.assertEqual(self.meta['inputDerivedArtifactSha256'],sha256_file(STAGE5_FIX/'post_entry_derived_path.jsonl'))

    def test_expected_fixed_horizon_availability(self):
        self.assertEqual(self.summary['fixedHorizonAvailability'],{'15m':16,'30m':15,'60m':13,'120m':9,'240m':1})

    def test_t0_remaining_mfe_mae_stage5_parity(self):
        t0=self.rows[0]['remainingTrackedPath']; final=self.derived[-1]['runningState']
        self.assertAlmostEqual(t0['remainingLongMfePct'],final['runningMfePct']); self.assertAlmostEqual(t0['remainingLongMaePct'],final['runningMaePct'])

    def test_t0_remaining_mfe_mae_legacy_4h_parity(self):
        candles=[]
        for r in self.features[1:]:
            b=r['latestClosed15mBar']; candles.append([b['openTimeMs'],b['open'],b['high'],b['low'],b['close']])
        mfe,mae=main.directional_excursion_pct(self.rows[0]['referencePrice'],candles,'LONG')
        self.assertAlmostEqual(self.rows[0]['remainingTrackedPath']['remainingLongMfePct'],mfe)
        self.assertAlmostEqual(self.rows[0]['remainingTrackedPath']['remainingLongMaePct'],mae)

    def test_t0_short_symmetry_legacy(self):
        p=self.rows[0]['remainingTrackedPath']; self.assertAlmostEqual(p['remainingShortMfePct'],-p['remainingLongMaePct']); self.assertAlmostEqual(p['remainingShortMaePct'],-p['remainingLongMfePct'])

    def test_all_complete_fixed_horizons_match_legacy_long_excursion(self):
        feature_by_time={r['analysisTimeMs']:r for r in self.features}
        for label in self.rows:
            for key,h in label['fixedHorizons'].items():
                if h['quality']!='COMPLETE': continue
                minutes=int(key[:-1]); step=15*60_000
                times=range(label['analysisTimeMs']+step,label['analysisTimeMs']+minutes*60_000+1,step)
                candles=[]
                for t in times:
                    b=feature_by_time[t]['latestClosed15mBar']; candles.append([b['openTimeMs'],b['open'],b['high'],b['low'],b['close']])
                mfe,mae=main.directional_excursion_pct(label['referencePrice'],candles,'LONG')
                self.assertAlmostEqual(h['longMfePct'],mfe); self.assertAlmostEqual(h['longMaePct'],mae)

    def test_all_complete_fixed_horizons_match_legacy_short_excursion(self):
        feature_by_time={r['analysisTimeMs']:r for r in self.features}
        for label in self.rows:
            for key,h in label['fixedHorizons'].items():
                if h['quality']!='COMPLETE': continue
                minutes=int(key[:-1]); step=15*60_000
                times=range(label['analysisTimeMs']+step,label['analysisTimeMs']+minutes*60_000+1,step)
                candles=[]
                for t in times:
                    b=feature_by_time[t]['latestClosed15mBar']; candles.append([b['openTimeMs'],b['open'],b['high'],b['low'],b['close']])
                mfe,mae=main.directional_excursion_pct(label['referencePrice'],candles,'SHORT')
                self.assertAlmostEqual(h['shortMfePct'],mfe); self.assertAlmostEqual(h['shortMaePct'],mae)

    def test_t0_peak_label_parity(self):
        self.assertAlmostEqual(self.rows[0]['peakLabels']['futureAdditionalRunningMfePctPoints'],self.derived[-1]['runningState']['runningMfePct'])

    def test_final_row_boundary(self):
        r=self.rows[-1]; self.assertEqual(r['remainingTrackedMinutes'],0); self.assertEqual(r['remainingTrackedPath']['remainingLongMfePct'],0); self.assertFalse(r['longThresholdHits']['1pct']['hit'])

    def test_fixture_contains_no_feature_payload_copy(self):
        forbidden={'priceChange1hPct','relativeVolume15m','openInterestChange1hPct','fundingRatePct','cvdProxy1hQuote','scores','marketStructureSummary','opportunityType','marketPhase'}
        for row in self.rows: self.assertTrue(forbidden.isdisjoint(row.keys()))


if __name__=='__main__': unittest.main()
