import copy
import unittest

from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.derived import build_post_entry_derived_rows
from post_entry_research.future_labels import build_post_entry_future_label_rows
from post_entry_stage6_test_helpers import STAGE4_FIX, load_jsonl, load_sources, update_bar_consistently


def rebuild(features):
    raw_rows=load_jsonl(STAGE4_FIX/'post_entry_market_structure_raw.jsonl')
    raw={r['marketStructureRef']:r for r in raw_rows}
    return build_post_entry_derived_rows(features,raw,phase_adapter=MainMarketPhaseReplayAdapter())


class Stage6ThresholdOverlapTest(unittest.TestCase):
    def test_long_1pct_hit_earliest_observation(self):
        features,_=load_sources(); features=copy.deepcopy(features)
        update_bar_consistently(features[1],high=101.2); update_bar_consistently(features[2],high=102.2)
        labels=build_post_entry_future_label_rows(features,rebuild(features))
        hit=labels[0]['longThresholdHits']['1pct']
        self.assertTrue(hit['hit']); self.assertEqual(hit['minutesToFirstHitObservation'],15)

    def test_long_2pct_hit(self):
        features,_=load_sources(); features=copy.deepcopy(features)
        update_bar_consistently(features[2],high=102.2)
        labels=build_post_entry_future_label_rows(features,rebuild(features))
        self.assertTrue(labels[0]['longThresholdHits']['2pct']['hit'])
        self.assertEqual(labels[0]['longThresholdHits']['2pct']['minutesToFirstHitObservation'],30)

    def test_long_3pct_no_hit(self):
        features,_=load_sources(); labels=build_post_entry_future_label_rows(features,rebuild(copy.deepcopy(features)))
        self.assertFalse(labels[0]['longThresholdHits']['3pct']['hit'])

    def test_short_1pct_hit(self):
        features,_=load_sources(); features=copy.deepcopy(features)
        update_bar_consistently(features[1],low=98.8)
        labels=build_post_entry_future_label_rows(features,rebuild(features))
        self.assertTrue(labels[0]['shortThresholdHits']['1pct']['hit'])

    def test_short_2pct_hit(self):
        features,_=load_sources(); features=copy.deepcopy(features)
        update_bar_consistently(features[2],low=97.8)
        labels=build_post_entry_future_label_rows(features,rebuild(features))
        self.assertTrue(labels[0]['shortThresholdHits']['2pct']['hit'])

    def test_short_3pct_no_hit(self):
        features,_=load_sources(); labels=build_post_entry_future_label_rows(features,rebuild(copy.deepcopy(features)))
        self.assertFalse(labels[0]['shortThresholdHits']['3pct']['hit'])

    def test_current_bar_threshold_hit_does_not_count(self):
        features,_=load_sources(); features=copy.deepcopy(features)
        update_bar_consistently(features[1],high=105.0)
        # T15's own high is huge, but T30+ remain below +1 from T15 reference.
        labels=build_post_entry_future_label_rows(features,rebuild(features))
        t15=next(r for r in labels if r['minutesSinceEntry']==15)
        self.assertFalse(t15['longThresholdHits']['1pct']['hit'])

    def test_t240_all_thresholds_false(self):
        features,_=load_sources(); labels=build_post_entry_future_label_rows(features,rebuild(copy.deepcopy(features)))
        last=labels[-1]
        for side in ('longThresholdHits','shortThresholdHits'):
            for key in ('1pct','2pct','3pct'): self.assertFalse(last[side][key]['hit'])

    def test_same_symbol_overlapping_lifecycle_fixed_labels_same_at_shared_time(self):
        features,_=load_sources(); raw_rows=load_jsonl(STAGE4_FIX/'post_entry_market_structure_raw.jsonl'); raw={r['marketStructureRef']:r for r in raw_rows}
        # A uses T0..T30. B starts at T15 and shares T15/T30 market observations.
        a=[copy.deepcopy(r) for r in features[:3]]
        b=[]
        for src in features[1:3]:
            x=copy.deepcopy(src); x['lifecycleId']='TESTUSDT-STAGE6-B'; x['entryTimeMs']=features[1]['analysisTimeMs']; x['entryPrice']=features[1]['features']['analysisPrice']
            x['minutesSinceEntry']=(x['analysisTimeMs']-x['entryTimeMs'])//60000; x['barsSinceEntry']=x['minutesSinceEntry']//15; x['isEntrySnapshot']=x['minutesSinceEntry']==0; x['pathSnapshotId']=f"TESTUSDT-STAGE6-B:{x['analysisTimeMs']}"; b.append(x)
        combined=[a[0],a[1],b[0],a[2],b[1]]
        derived=build_post_entry_derived_rows(combined,raw,phase_adapter=MainMarketPhaseReplayAdapter())
        labels=build_post_entry_future_label_rows(combined,derived)
        la=next(r for r in labels if r['lifecycleId']==a[0]['lifecycleId'] and r['analysisTimeMs']==features[1]['analysisTimeMs'])
        lb=next(r for r in labels if r['lifecycleId']=='TESTUSDT-STAGE6-B' and r['analysisTimeMs']==features[1]['analysisTimeMs'])
        # Same reference market observation; 15m future outcome uses same T30 bar.
        self.assertEqual(la['referencePrice'],lb['referencePrice'])
        self.assertEqual(la['fixedHorizons']['15m'],lb['fixedHorizons']['15m'])
        # Different lifecycle history/track-end can make lifecycle-dependent labels differ.
        self.assertNotEqual(la['remainingTrackedMinutes'],lb['remainingTrackedMinutes'])


if __name__=='__main__': unittest.main()
