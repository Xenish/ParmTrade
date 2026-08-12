import copy
import unittest

from post_entry_research.future_labels import (
    build_post_entry_future_label_rows, validate_lifecycle_future_label_sequence,
    validate_post_entry_future_label_record,
)
from post_entry_stage6_test_helpers import load_sources, remove_snapshot_and_rebuild_derived


class Stage6LabelFamiliesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features,cls.derived=load_sources(); cls.labels=build_post_entry_future_label_rows(cls.features,cls.derived)
    def row(self,m): return next(r for r in self.labels if r['minutesSinceEntry']==m)

    def test_t0_peak_additional_equals_final_mfe(self):
        r=self.row(0); self.assertAlmostEqual(r['peakLabels']['futureAdditionalRunningMfePctPoints'],self.derived[-1]['runningState']['runningMfePct'])

    def test_t0_trough_additional_equals_final_mae(self):
        r=self.row(0); self.assertAlmostEqual(r['troughLabels']['futureAdditionalRunningMaePctPoints'],self.derived[-1]['runningState']['runningMaePct'])

    def test_peak_already_observed_false_then_true(self):
        self.assertFalse(self.row(0)['peakLabels']['finalPeakAlreadyObserved'])
        self.assertTrue(self.row(15)['peakLabels']['finalPeakAlreadyObserved'])

    def test_peak_true_never_false(self):
        seen=False
        for r in self.labels:
            flag=r['peakLabels']['finalPeakAlreadyObserved']
            if seen: self.assertTrue(flag)
            seen=seen or flag

    def test_final_peak_additional_zero(self):
        p=self.row(240)['peakLabels']; self.assertEqual(p['futureAdditionalRunningMfePctPoints'],0.0); self.assertFalse(p['willSetNewRunningPeak']); self.assertTrue(p['finalPeakAlreadyObserved']); self.assertIsNone(p['minutesUntilFinalPeakObservation'])

    def test_final_trough_additional_zero(self):
        p=self.row(240)['troughLabels']; self.assertEqual(p['futureAdditionalRunningMaePctPoints'],0.0); self.assertFalse(p['willSetNewRunningTrough'])

    def test_giveback_final_additional_zero(self):
        g=self.row(240)['givebackLabels']; self.assertEqual(g['additionalGivebackRiskPctPoints'],0.0); self.assertEqual(g['maxGivebackThroughTrackEndPctPoints'],g['finalGivebackPctPoints'])

    def test_giveback_additional_non_negative(self):
        for r in self.labels: self.assertGreaterEqual(r['givebackLabels']['additionalGivebackRiskPctPoints'],-1e-12)

    def test_future_additional_mfe_non_increasing(self):
        vals=[r['peakLabels']['futureAdditionalRunningMfePctPoints'] for r in self.labels]
        self.assertTrue(all(b <= a+1e-12 for a,b in zip(vals,vals[1:])))

    def test_future_additional_mae_moves_toward_zero(self):
        vals=[r['troughLabels']['futureAdditionalRunningMaePctPoints'] for r in self.labels]
        self.assertTrue(all(b >= a-1e-12 for a,b in zip(vals,vals[1:])))

    def test_running_history_partial_makes_peak_trough_partial(self):
        features,derived=remove_snapshot_and_rebuild_derived(30)
        labels=build_post_entry_future_label_rows(features,derived)
        t45=next(r for r in labels if r['minutesSinceEntry']==45)
        self.assertEqual(t45['peakLabels']['quality'],'PARTIAL'); self.assertIsNone(t45['peakLabels']['futureAdditionalRunningMfePctPoints'])
        self.assertEqual(t45['troughLabels']['quality'],'PARTIAL')

    def test_running_history_partial_makes_giveback_partial(self):
        features,derived=remove_snapshot_and_rebuild_derived(30)
        labels=build_post_entry_future_label_rows(features,derived)
        t45=next(r for r in labels if r['minutesSinceEntry']==45)
        self.assertEqual(t45['givebackLabels']['quality'],'PARTIAL'); self.assertIsNone(t45['givebackLabels']['additionalGivebackRiskPctPoints'])

    def test_price_label_can_be_complete_when_history_partial(self):
        features,derived=remove_snapshot_and_rebuild_derived(30)
        labels=build_post_entry_future_label_rows(features,derived)
        t45=next(r for r in labels if r['minutesSinceEntry']==45)
        self.assertEqual(t45['fixedHorizons']['15m']['quality'],'COMPLETE')
        self.assertEqual(t45['peakLabels']['quality'],'PARTIAL')

    def test_t0_remaining_long_mfe_stage5_final_parity(self):
        self.assertAlmostEqual(self.row(0)['remainingTrackedPath']['remainingLongMfePct'],self.derived[-1]['runningState']['runningMfePct'])

    def test_t0_remaining_long_mae_stage5_final_parity(self):
        self.assertAlmostEqual(self.row(0)['remainingTrackedPath']['remainingLongMaePct'],self.derived[-1]['runningState']['runningMaePct'])

    def test_t0_short_symmetry(self):
        p=self.row(0)['remainingTrackedPath']; self.assertAlmostEqual(p['remainingShortMfePct'],-p['remainingLongMaePct']); self.assertAlmostEqual(p['remainingShortMaePct'],-p['remainingLongMfePct'])

    def test_sequence_validator_accepts_frozen(self):
        validate_lifecycle_future_label_sequence(self.labels)

    def test_sequence_rejects_peak_additional_increase(self):
        bad=copy.deepcopy(self.labels); bad[2]['peakLabels']['futureAdditionalRunningMfePctPoints']=bad[1]['peakLabels']['futureAdditionalRunningMfePctPoints']+1
        bad[2]['peakLabels']['willSetNewRunningPeak']=True
        with self.assertRaises(Exception): validate_lifecycle_future_label_sequence(bad)

    def test_validator_rejects_wrong_short_symmetry(self):
        bad=copy.deepcopy(self.row(0)); bad['fixedHorizons']['15m']['shortMfePct'] += 1
        with self.assertRaises(Exception): validate_post_entry_future_label_record(bad)

    def test_validator_rejects_feature_copy_top_level(self):
        bad=copy.deepcopy(self.row(0)); bad['relativeVolume15m']=3.0
        with self.assertRaises(Exception): validate_post_entry_future_label_record(bad)


if __name__=='__main__': unittest.main()
