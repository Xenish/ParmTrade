import copy
import unittest

from post_entry_research.future_labels import build_post_entry_future_label_rows, validate_post_entry_future_label_record
from post_entry_stage6_test_helpers import load_sources, remove_snapshot_and_rebuild_derived, update_bar_consistently


class Stage6CoverageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features,cls.derived=load_sources()
        cls.labels=build_post_entry_future_label_rows(cls.features,cls.derived)

    def row(self,minute): return next(r for r in self.labels if r['minutesSinceEntry']==minute)

    def test_fixed15_availability_count(self):
        self.assertEqual(sum(r['fixedHorizons']['15m']['quality']=='COMPLETE' for r in self.labels),16)

    def test_fixed30_availability_count(self):
        self.assertEqual(sum(r['fixedHorizons']['30m']['quality']=='COMPLETE' for r in self.labels),15)

    def test_fixed60_availability_count(self):
        self.assertEqual(sum(r['fixedHorizons']['60m']['quality']=='COMPLETE' for r in self.labels),13)

    def test_fixed120_availability_count(self):
        self.assertEqual(sum(r['fixedHorizons']['120m']['quality']=='COMPLETE' for r in self.labels),9)

    def test_fixed240_only_t0(self):
        complete=[r['minutesSinceEntry'] for r in self.labels if r['fixedHorizons']['240m']['quality']=='COMPLETE']
        self.assertEqual(complete,[0])

    def test_t225_fixed15_available(self):
        self.assertTrue(self.row(225)['fixedHorizons']['15m']['available'])

    def test_t240_fixed15_unavailable(self):
        h=self.row(240)['fixedHorizons']['15m']
        self.assertFalse(h['available']); self.assertEqual(h['quality'],'UNAVAILABLE'); self.assertEqual(h['missingReason'],'INSUFFICIENT_TRACKED_FUTURE_HORIZON')

    def test_t60_fixed240_not_fake(self):
        h=self.row(60)['fixedHorizons']['240m']
        self.assertFalse(h['available']); self.assertIsNone(h['longMfePct']); self.assertEqual(h['missingReason'],'INSUFFICIENT_TRACKED_FUTURE_HORIZON')

    def test_final_remaining_zero_contract(self):
        r=self.row(240); p=r['remainingTrackedPath']
        self.assertEqual(r['remainingTrackedMinutes'],0); self.assertEqual(r['futureScheduledBarCount'],0); self.assertEqual(r['futureObservedBarCount'],0)
        for k in ('remainingLongMfePct','remainingLongMaePct','remainingShortMfePct','remainingShortMaePct','remainingLongCloseReturnPct','remainingShortCloseReturnPct'):
            self.assertEqual(p[k],0.0)

    def test_current_bar_excluded_from_future_excursion(self):
        base=copy.deepcopy(self.labels)
        f=copy.deepcopy(self.features)
        t15=next(r for r in f if r['minutesSinceEntry']==15)
        update_bar_consistently(t15,high=120.0)
        new=build_post_entry_future_label_rows(f,self.derived)
        oldrow=next(r for r in base if r['minutesSinceEntry']==15)
        newrow=next(r for r in new if r['minutesSinceEntry']==15)
        self.assertEqual(oldrow['remainingTrackedPath'],newrow['remainingTrackedPath'])

    def test_missing_future_snapshot_fixed60_partial(self):
        features,derived=remove_snapshot_and_rebuild_derived(90)
        labels=build_post_entry_future_label_rows(features,derived)
        t30=next(r for r in labels if r['minutesSinceEntry']==30)
        h=t30['fixedHorizons']['60m']
        self.assertEqual(h['quality'],'PARTIAL'); self.assertFalse(h['available']); self.assertEqual(h['missingReason'],'MISSING_FUTURE_SCHEDULED_SNAPSHOT')
        self.assertIsNone(h['longMfePct']); self.assertIsNone(h['shortMfePct'])

    def test_missing_future_snapshot_remaining_partial(self):
        features,derived=remove_snapshot_and_rebuild_derived(90)
        labels=build_post_entry_future_label_rows(features,derived)
        t30=next(r for r in labels if r['minutesSinceEntry']==30)
        p=t30['remainingTrackedPath']
        self.assertEqual(p['quality'],'PARTIAL'); self.assertIsNone(p['remainingLongMfePct'])

    def test_missing_future_snapshot_thresholds_partial(self):
        features,derived=remove_snapshot_and_rebuild_derived(90)
        labels=build_post_entry_future_label_rows(features,derived)
        t30=next(r for r in labels if r['minutesSinceEntry']==30)
        self.assertEqual(t30['longThresholdHits']['quality'],'PARTIAL')
        self.assertIsNone(t30['longThresholdHits']['1pct']['hit'])

    def test_t120_remaining_matches_fixed120(self):
        r=self.row(120); rem=r['remainingTrackedPath']; fixed=r['fixedHorizons']['120m']
        self.assertAlmostEqual(rem['remainingLongMfePct'],fixed['longMfePct'])
        self.assertAlmostEqual(rem['remainingShortMfePct'],fixed['shortMfePct'])

    def test_t180_remaining_matches_fixed60(self):
        r=self.row(180); rem=r['remainingTrackedPath']; fixed=r['fixedHorizons']['60m']
        self.assertAlmostEqual(rem['remainingLongMaePct'],fixed['longMaePct'])

    def test_t210_remaining_matches_fixed30(self):
        r=self.row(210); self.assertEqual(r['remainingTrackedMinutes'],30)
        self.assertEqual(r['remainingTrackedPath']['remainingLongCloseReturnPct'],r['fixedHorizons']['30m']['longCloseReturnPct'])

    def test_t225_remaining_matches_fixed15(self):
        r=self.row(225); self.assertEqual(r['remainingTrackedMinutes'],15)
        self.assertEqual(r['remainingTrackedPath']['remainingShortCloseReturnPct'],r['fixedHorizons']['15m']['shortCloseReturnPct'])

    def test_complete_horizon_symmetry_all_rows(self):
        for row in self.labels:
            for h in row['fixedHorizons'].values():
                if h['quality']=='COMPLETE':
                    self.assertAlmostEqual(h['shortMfePct'],-h['longMaePct'])
                    self.assertAlmostEqual(h['shortMaePct'],-h['longMfePct'])
                    self.assertAlmostEqual(h['shortCloseReturnPct'],-h['longCloseReturnPct'])

    def test_fixed_validator_rejects_numeric_when_unavailable(self):
        row=copy.deepcopy(self.row(240)); row['fixedHorizons']['15m']['longMfePct']=1.0
        with self.assertRaises(Exception): validate_post_entry_future_label_record(row)

    def test_fixed_validator_rejects_beyond_track_complete(self):
        row=copy.deepcopy(self.row(60)); h=row['fixedHorizons']['240m']; h['available']=True; h['quality']='COMPLETE'; h['missingReason']=None; h['observedFutureBarCount']=h['expectedFutureBarCount']
        for k in ('longMfePct','longMaePct','shortMfePct','shortMaePct','longCloseReturnPct','shortCloseReturnPct'): h[k]=0.0
        with self.assertRaises(Exception): validate_post_entry_future_label_record(row)


if __name__=='__main__': unittest.main()
