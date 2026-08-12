import copy
import json
import unittest
from pathlib import Path

from post_entry_research.deltas import build_numeric_deltas
from post_entry_research.transitions import build_transitions

ROOT = Path(__file__).resolve().parent
ROWS = [json.loads(x) for x in (ROOT/'fixtures/post_entry_stage4_example_v1/post_entry_feature_path.jsonl').read_text().splitlines()]
RAW = {r['marketStructureRef']: r for r in [json.loads(x) for x in (ROOT/'fixtures/post_entry_stage4_example_v1/post_entry_market_structure_raw.jsonl').read_text().splitlines()]}


class Stage5DeltaTest(unittest.TestCase):
    def test_t0_all_windows_unavailable(self):
        row=ROWS[0]; out=build_numeric_deltas(row,{row['analysisTimeMs']:row},windows_minutes=(15,30,60))
        self.assertTrue(all(not out[k]['available'] for k in ('15m','30m','60m')))

    def test_t15_only_15m_available(self):
        by={r['analysisTimeMs']:r for r in ROWS[:2]}; out=build_numeric_deltas(ROWS[1],by,windows_minutes=(15,30,60))
        self.assertTrue(out['15m']['available']); self.assertFalse(out['30m']['available']); self.assertFalse(out['60m']['available'])

    def test_t30_15_and_30_available(self):
        by={r['analysisTimeMs']:r for r in ROWS[:3]}; out=build_numeric_deltas(ROWS[2],by,windows_minutes=(15,30,60))
        self.assertTrue(out['15m']['available']); self.assertTrue(out['30m']['available']); self.assertFalse(out['60m']['available'])

    def test_t60_all_windows_available(self):
        by={r['analysisTimeMs']:r for r in ROWS[:5]}; out=build_numeric_deltas(ROWS[4],by,windows_minutes=(15,30,60))
        self.assertTrue(all(out[k]['available'] for k in ('15m','30m','60m')))

    def test_missing_exact_prior_never_forward_fills(self):
        current=ROWS[6] # T90, 60m target is T30
        by={r['analysisTimeMs']:r for r in ROWS[:7] if r['minutesSinceEntry'] != 30}
        out=build_numeric_deltas(current,by,windows_minutes=(15,30,60))
        self.assertFalse(out['60m']['available'])
        self.assertEqual(out['60m']['missingReason'],'MISSING_EXACT_PRIOR_SNAPSHOT')
        self.assertIsNone(out['60m']['priceChange1hPct'])

    def test_oi_unavailable_produces_null_delta(self):
        current=copy.deepcopy(ROWS[2]); prior=copy.deepcopy(ROWS[1])
        current['features']['oiChangeAvailable']=False
        by={prior['analysisTimeMs']:prior,current['analysisTimeMs']:current}
        out=build_numeric_deltas(current,by,windows_minutes=(15,30,60))
        self.assertTrue(out['15m']['available'])
        self.assertIsNone(out['15m']['openInterestChange1hPct'])

    def test_price_delta_exact(self):
        current=copy.deepcopy(ROWS[2]); prior=copy.deepcopy(ROWS[1])
        current['features']['priceChange1hPct']=1.75; prior['features']['priceChange1hPct']=1.25
        out=build_numeric_deltas(current,{prior['analysisTimeMs']:prior,current['analysisTimeMs']:current},windows_minutes=(15,30,60))
        self.assertAlmostEqual(out['15m']['priceChange1hPct'],0.5)

    def test_score_delta_exact(self):
        current=copy.deepcopy(ROWS[2]); prior=copy.deepcopy(ROWS[1])
        current['features']['scores']['risk']=42; prior['features']['scores']['risk']=30
        out=build_numeric_deltas(current,{prior['analysisTimeMs']:prior,current['analysisTimeMs']:current},windows_minutes=(15,30,60))
        self.assertEqual(out['15m']['riskScore'],12.0)

    def test_sr_distance_delta_exact(self):
        current=copy.deepcopy(ROWS[2]); prior=copy.deepcopy(ROWS[1])
        current['marketStructureSummary']['1h']['resistanceDistanceAtr']=1.2
        prior['marketStructureSummary']['1h']['resistanceDistanceAtr']=2.0
        out=build_numeric_deltas(current,{prior['analysisTimeMs']:prior,current['analysisTimeMs']:current},windows_minutes=(15,30,60))
        self.assertAlmostEqual(out['15m']['resistanceDistanceAtr1h'],-0.8)


class Stage5TransitionTest(unittest.TestCase):
    def test_trend_unchanged(self):
        out=build_transitions(ROWS[2],ROWS[1],raw_by_ref=RAW)
        self.assertFalse(out['trend']['changed'])

    def test_trend_change(self):
        cur=copy.deepcopy(ROWS[2]); prev=copy.deepcopy(ROWS[1]); prev['features']['trend1h']='BEARISH'
        out=build_transitions(cur,prev,raw_by_ref=RAW)
        self.assertTrue(out['trend']['changed'])

    def test_scanner_eligibility_lost(self):
        out=build_transitions(ROWS[1],ROWS[0],raw_by_ref=RAW)
        self.assertTrue(out['scannerEligibility']['lostThisBar'])
        self.assertFalse(out['scannerEligibility']['regainedThisBar'])

    def test_scanner_eligibility_regained(self):
        cur=copy.deepcopy(ROWS[2]); prev=copy.deepcopy(ROWS[1])
        cur['scannerEligibilityAtTime']=copy.deepcopy(ROWS[0]['scannerEligibilityAtTime'])
        out=build_transitions(cur,prev,raw_by_ref=RAW)
        self.assertTrue(out['scannerEligibility']['regainedThisBar'])

    def test_sr_state_change(self):
        cur=copy.deepcopy(ROWS[2]); prev=copy.deepcopy(ROWS[1])
        prev['marketStructureSummary']['1h']['nearestSupportState']='ACTIVE_SUPPORT'
        cur['marketStructureSummary']['1h']['nearestSupportState']='BROKEN_SUPPORT'
        out=build_transitions(cur,prev,raw_by_ref=RAW)
        self.assertTrue(out['marketStructure']['1h']['nearestSupportState']['changed'])

    def test_fvg_inside_change(self):
        cur=copy.deepcopy(ROWS[2]); prev=copy.deepcopy(ROWS[1])
        prev['marketStructureSummary']['15m']['insideBearishFvg']=False
        cur['marketStructureSummary']['15m']['insideBearishFvg']=True
        out=build_transitions(cur,prev,raw_by_ref=RAW)
        self.assertTrue(out['marketStructure']['15m']['insideBearishFvg']['changed'])

    def test_raw_fvg_added_and_removed_set_diff(self):
        prev=copy.deepcopy(RAW[ROWS[1]['marketStructureRef']]); cur=copy.deepcopy(RAW[ROWS[2]['marketStructureRef']])
        prev['data']['timeframes']['15m']['fvg']['bullishActive']=[{'fvgId':'A'}]
        cur['data']['timeframes']['15m']['fvg']['bullishActive']=[{'fvgId':'B'}]
        raw={prev['marketStructureRef']:prev,cur['marketStructureRef']:cur}
        out=build_transitions(ROWS[2],ROWS[1],raw_by_ref=raw)
        diff=out['rawSetDiff']['15m']['bullishFvg']
        self.assertEqual(diff['added'],['B']); self.assertEqual(diff['removed'],['A'])


if __name__ == '__main__': unittest.main()
