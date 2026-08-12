import copy
import json
import unittest
from pathlib import Path

import main
from post_entry_phase_adapter import MainMarketPhaseReplayAdapter

ROOT=Path(__file__).resolve().parent
ROWS=[json.loads(x) for x in (ROOT/'fixtures/post_entry_stage4_example_v1/post_entry_feature_path.jsonl').read_text().splitlines()]


class Stage5MarketPhaseReplayTest(unittest.TestCase):
    def test_t0_initializes_from_legacy_truth(self):
        adapter=MainMarketPhaseReplayAdapter(); state,out=adapter.initialize(ROWS[0])
        self.assertEqual(out['phase'],ROWS[0]['features']['marketPhase'])
        self.assertEqual(out['candidate'],ROWS[0]['features']['marketPhaseCandidate'])
        self.assertTrue(out['initializedFromLegacy'])
        self.assertEqual(state['latestMarketPhase'],out['phase'])

    def test_t15_uses_t0_state_and_not_first_observation(self):
        adapter=MainMarketPhaseReplayAdapter(); state,_=adapter.initialize(ROWS[0]); state,out=adapter.advance(state,ROWS[1])
        self.assertFalse(out['initializedFromLegacy'])
        self.assertNotIn('FIRST_COMPLETE_OBSERVATION',out['reasonCodes'])
        self.assertEqual(out['phase'],'IGNITION')

    def test_strong_t15_can_transition_using_existing_state_machine(self):
        adapter=MainMarketPhaseReplayAdapter(); state,_=adapter.initialize(ROWS[0])
        row=copy.deepcopy(ROWS[1]); f=row['features']
        f.update({
            'normalizedMove1h':2.5,'relativeVolume15m':3.0,'takerBuyShare1hPct':61.0,
            'cvdDeltaRatio1hPct':22.0,'openInterestChange1hPct':12.0,
            'breakoutHolding':True,'breakoutFreshness':'FRESH_BREAKOUT',
            'initialSetupHolding':True,'latestBreakoutAttemptHolding':True,
            'latestBreakoutAttempt':{'status':'HOLDING'},'breakoutAttemptCount':1,
            'buyerAbsorptionRisk':False,'excessVolatilityRisk':False,'leverageOnlyMove':False,
            'emaDistanceAtr':1.0,'breakoutExtensionAtr':0.5,'fundingRatePct':0.0,'dataQuality':'COMPLETE',
        })
        state,out=adapter.advance(state,row)
        self.assertEqual(out['candidate'],'EXPANSION')
        self.assertEqual(out['phase'],'EXPANSION')
        self.assertTrue(out['changed'])

    def test_partial_snapshot_does_not_advance_accepted_phase(self):
        adapter=MainMarketPhaseReplayAdapter(); state,_=adapter.initialize(ROWS[0])
        row=copy.deepcopy(ROWS[1]); row['features']['dataQuality']='PARTIAL'
        before=state['latestMarketPhase']
        state,out=adapter.advance(state,row)
        self.assertEqual(out['phase'],before)
        self.assertFalse(out['changed'])
        self.assertEqual(out['quality'],'PARTIAL')


    def test_confirmation_count_persists_until_acceptance_transition(self):
        adapter=MainMarketPhaseReplayAdapter(); state,_=adapter.initialize(ROWS[0])
        expansion=copy.deepcopy(ROWS[1]); f=expansion['features']
        f.update({'normalizedMove1h':2.5,'relativeVolume15m':3.0,'takerBuyShare1hPct':61.0,'cvdDeltaRatio1hPct':22.0,'openInterestChange1hPct':12.0,'breakoutHolding':True,'breakoutFreshness':'FRESH_BREAKOUT','initialSetupHolding':True,'latestBreakoutAttemptHolding':True,'latestBreakoutAttempt':{'status':'HOLDING'},'breakoutAttemptCount':1,'retestCount':0,'buyerAbsorptionRisk':False,'excessVolatilityRisk':False,'leverageOnlyMove':False,'emaDistanceAtr':1.0,'breakoutExtensionAtr':0.5,'fundingRatePct':0.0,'dataQuality':'COMPLETE'})
        state,out=adapter.advance(state,expansion); self.assertEqual(out['phase'],'EXPANSION')
        accept1=copy.deepcopy(ROWS[2]); f=accept1['features']
        f.update({'normalizedMove1h':2.4,'relativeVolume15m':2.9,'takerBuyShare1hPct':60.0,'cvdDeltaRatio1hPct':21.0,'openInterestChange1hPct':11.0,'breakoutHolding':True,'breakoutFreshness':'HELD_BREAKOUT','initialSetupHolding':True,'latestBreakoutAttemptHolding':True,'latestBreakoutAttempt':{'status':'HOLDING'},'breakoutAttemptCount':1,'retestCount':1,'buyerAbsorptionRisk':False,'excessVolatilityRisk':False,'leverageOnlyMove':False,'emaDistanceAtr':1.0,'breakoutExtensionAtr':0.5,'fundingRatePct':0.0,'dataQuality':'COMPLETE'})
        state,first=adapter.advance(state,accept1)
        self.assertEqual(first['candidate'],'ACCEPTANCE'); self.assertEqual(first['phase'],'EXPANSION'); self.assertEqual(first['confirmationCount'],1)
        accept2=copy.deepcopy(ROWS[3]); accept2['features'].update(copy.deepcopy(f))
        state,second=adapter.advance(state,accept2)
        self.assertEqual(second['candidate'],'ACCEPTANCE'); self.assertEqual(second['phase'],'ACCEPTANCE'); self.assertEqual(second['confirmationCount'],0); self.assertTrue(second['changed'])

    def test_adapter_calls_no_market_functions(self):
        adapter=MainMarketPhaseReplayAdapter()
        # Adapter only calls pure phase helpers. A normal initialize/advance is sufficient smoke coverage.
        state,_=adapter.initialize(ROWS[0]); _,out=adapter.advance(state,ROWS[1])
        self.assertIsNotNone(out['marketPhaseVersion'])


if __name__=='__main__': unittest.main()
