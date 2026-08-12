import unittest

from post_entry_research.future_label_config import (
    POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION, POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
    PostEntryFutureLabelConfig, DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
    post_entry_future_label_config_hash,
)
from post_entry_research.label_math import future_excursion, close_returns, first_threshold_hit


class Stage6ConfigMathTest(unittest.TestCase):
    def test_version_contract(self):
        self.assertEqual(POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,'1.0')
        self.assertEqual(POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,'1.0-research')

    def test_default_config(self):
        c=DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG
        self.assertEqual(c.interval_minutes,15); self.assertEqual(c.tracked_horizon_minutes,240)
        self.assertEqual(c.horizons_minutes,(15,30,60,120,240)); self.assertEqual(c.thresholds_pct,(1.0,2.0,3.0))

    def test_config_hash_deterministic(self):
        hashes={post_entry_future_label_config_hash(DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG) for _ in range(100)}
        self.assertEqual(len(hashes),1); self.assertEqual(len(next(iter(hashes))),64)

    def test_config_hash_changes_horizon(self):
        a=post_entry_future_label_config_hash(DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG)
        b=post_entry_future_label_config_hash(PostEntryFutureLabelConfig(horizons_minutes=(15,30,60)))
        self.assertNotEqual(a,b)

    def test_invalid_bool_interval_rejected(self):
        with self.assertRaises((TypeError,ValueError)): PostEntryFutureLabelConfig(interval_minutes=True)

    def test_invalid_nondivisible_track_rejected(self):
        with self.assertRaises(ValueError): PostEntryFutureLabelConfig(tracked_horizon_minutes=241)

    def test_invalid_duplicate_horizon_rejected(self):
        with self.assertRaises(ValueError): PostEntryFutureLabelConfig(horizons_minutes=(15,15,30))

    def test_invalid_threshold_rejected(self):
        with self.assertRaises(ValueError): PostEntryFutureLabelConfig(thresholds_pct=(0.0,1.0))

    def test_one_future_up_candle_long_mfe(self):
        out=future_excursion(100,[{'high':103,'low':100}])
        self.assertAlmostEqual(out['longMfePct'],3.0); self.assertEqual(out['longMaePct'],0.0)

    def test_one_future_down_candle_long_mae(self):
        out=future_excursion(100,[{'high':100,'low':97}])
        self.assertEqual(out['longMfePct'],0.0); self.assertAlmostEqual(out['longMaePct'],-3.0)

    def test_short_symmetry(self):
        out=future_excursion(100,[{'high':104,'low':96}])
        self.assertAlmostEqual(out['shortMfePct'],-out['longMaePct'])
        self.assertAlmostEqual(out['shortMaePct'],-out['longMfePct'])

    def test_mixed_intrabar_does_not_order_events(self):
        out=future_excursion(100,[{'high':103,'low':98}])
        self.assertAlmostEqual(out['longMfePct'],3); self.assertAlmostEqual(out['longMaePct'],-2)
        self.assertNotIn('first',out)

    def test_empty_future_excursion_zero(self):
        out=future_excursion(100,[])
        self.assertEqual(out,{'longMfePct':0.0,'longMaePct':0.0,'shortMfePct':0.0,'shortMaePct':0.0})

    def test_close_return_symmetry(self):
        out=close_returns(100,103)
        self.assertAlmostEqual(out['longCloseReturnPct'],3); self.assertAlmostEqual(out['shortCloseReturnPct'],-3)

    def test_threshold_long_hit(self):
        rows=[{'analysisTimeMs':900000,'latestClosed15mBar':{'high':100.5,'low':99}}, {'analysisTimeMs':1800000,'latestClosed15mBar':{'high':101.2,'low':99}}]
        out=first_threshold_hit(reference_price=100,future_rows=rows,threshold_pct=1,side='LONG',current_analysis_time_ms=0)
        self.assertTrue(out['hit']); self.assertEqual(out['firstHitObservedAtMs'],1800000); self.assertEqual(out['minutesToFirstHitObservation'],30)

    def test_threshold_short_hit(self):
        rows=[{'analysisTimeMs':900000,'latestClosed15mBar':{'high':101,'low':98.8}}]
        out=first_threshold_hit(reference_price=100,future_rows=rows,threshold_pct=1,side='SHORT',current_analysis_time_ms=0)
        self.assertTrue(out['hit']); self.assertEqual(out['minutesToFirstHitObservation'],15)

    def test_threshold_no_hit(self):
        rows=[{'analysisTimeMs':900000,'latestClosed15mBar':{'high':100.2,'low':99.8}}]
        out=first_threshold_hit(reference_price=100,future_rows=rows,threshold_pct=1,side='LONG',current_analysis_time_ms=0)
        self.assertEqual(out,{'hit':False,'firstHitObservedAtMs':None,'minutesToFirstHitObservation':None})

    def test_threshold_current_time_not_allowed(self):
        rows=[{'analysisTimeMs':0,'latestClosed15mBar':{'high':110,'low':90}}]
        with self.assertRaises(ValueError): first_threshold_hit(reference_price=100,future_rows=rows,threshold_pct=1,side='LONG',current_analysis_time_ms=0)


if __name__=='__main__': unittest.main()
