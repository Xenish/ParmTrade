import copy
import math
import unittest

import main
import mfe_path
from post_entry_research.derived import validate_lifecycle_derived_sequence, validate_post_entry_derived_record
from post_entry_research.derived_config import DEFAULT_POST_ENTRY_DERIVED_CONFIG
from post_entry_research.running_state import advance_running_state, initialize_running_state

ENTRY = 1_800_000_000_000
IV15 = 900_000


def bar(index, *, high=100.0, low=100.0, close=100.0, open_price=100.0):
    open_time = ENTRY + (index - 1) * IV15
    return {
        "openTimeMs": open_time,
        "closeTimeMs": open_time + IV15 - 1,
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "volume": 10.0,
        "quoteVolume": 1000.0,
    }


class Stage5RunningStateTest(unittest.TestCase):
    def test_t0_entry_anchor(self):
        state = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        self.assertEqual(state["runningMfePct"], 0.0)
        self.assertEqual(state["runningMaePct"], 0.0)
        self.assertEqual(state["runningPeakPrice"], 100.0)
        self.assertEqual(state["runningTroughPrice"], 100.0)
        self.assertEqual(state["runningPeakSource"], "ENTRY_ANCHOR")
        self.assertIsNone(state["givebackRatio"])

    def test_first_bar_sets_mfe_and_mae(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        state, ret, quality = advance_running_state(
            previous, entry_time_ms=ENTRY, entry_price=100.0,
            analysis_time_ms=ENTRY+IV15, analysis_price=101.0,
            latest_closed_15m_bar=bar(1, high=103.0, low=98.0, close=101.0), interval_minutes=15,
        )
        self.assertAlmostEqual(state["runningMfePct"], 3.0)
        self.assertAlmostEqual(state["runningMaePct"], -2.0)
        self.assertAlmostEqual(ret, 1.0)
        self.assertEqual(quality, "COMPLETE")
        self.assertTrue(state["newRunningHighThisBar"])
        self.assertTrue(state["newRunningLowThisBar"])

    def test_equal_high_is_not_new_high(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        first, _, _ = advance_running_state(previous, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+IV15, analysis_price=101.0, latest_closed_15m_bar=bar(1, high=103, low=99, close=101), interval_minutes=15)
        second, _, _ = advance_running_state(first, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+2*IV15, analysis_price=102.0, latest_closed_15m_bar=bar(2, high=103, low=100, close=102), interval_minutes=15)
        self.assertFalse(second["newRunningHighThisBar"])
        self.assertEqual(second["runningPeakPrice"], 103.0)
        self.assertEqual(second["barsSinceRunningPeak"], 1)

    def test_higher_high_updates_peak_time(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        first, _, _ = advance_running_state(previous, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+IV15, analysis_price=101.0, latest_closed_15m_bar=bar(1, high=103, low=99, close=101), interval_minutes=15)
        second, _, _ = advance_running_state(first, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+2*IV15, analysis_price=103.0, latest_closed_15m_bar=bar(2, high=105, low=100, close=103), interval_minutes=15)
        self.assertTrue(second["newRunningHighThisBar"])
        self.assertEqual(second["runningPeakPrice"], 105.0)
        self.assertEqual(second["runningPeakObservedAtMs"], ENTRY+2*IV15)
        self.assertEqual(second["barsSinceRunningPeak"], 0)

    def test_lower_low_updates_trough_time(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        first, _, _ = advance_running_state(previous, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+IV15, analysis_price=100.0, latest_closed_15m_bar=bar(1, high=101, low=98, close=100), interval_minutes=15)
        second, _, _ = advance_running_state(first, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+2*IV15, analysis_price=99.0, latest_closed_15m_bar=bar(2, high=100, low=96, close=99), interval_minutes=15)
        self.assertTrue(second["newRunningLowThisBar"])
        self.assertEqual(second["runningTroughPrice"], 96.0)
        self.assertEqual(second["runningTroughObservedAtMs"], ENTRY+2*IV15)

    def test_giveback_can_exceed_running_mfe(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        state, ret, _ = advance_running_state(previous, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+IV15, analysis_price=98.0, latest_closed_15m_bar=bar(1, high=105, low=97, close=98), interval_minutes=15)
        self.assertAlmostEqual(state["runningMfePct"], 5.0)
        self.assertAlmostEqual(ret, -2.0)
        self.assertAlmostEqual(state["givebackFromPeakPctPoints"], 7.0)
        self.assertAlmostEqual(state["givebackRatio"], 1.4)

    def test_zero_mfe_ratio_is_null(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        state, _, _ = advance_running_state(previous, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+IV15, analysis_price=99.0, latest_closed_15m_bar=bar(1, high=100, low=98, close=99), interval_minutes=15)
        self.assertEqual(state["runningMfePct"], 0.0)
        self.assertIsNone(state["givebackRatio"])
        self.assertIsNone(state["peakRetentionRatio"])

    def test_missing_bar_extremes_preserves_observed_state_but_partial(self):
        previous = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        incomplete = bar(1)
        incomplete["high"] = None; incomplete["low"] = None
        state, _, quality = advance_running_state(previous, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+IV15, analysis_price=100.0, latest_closed_15m_bar=incomplete, interval_minutes=15)
        self.assertEqual(quality, "PARTIAL")
        self.assertEqual(state["runningMfePct"], 0.0)
        self.assertEqual(state["runningMaePct"], 0.0)
        self.assertEqual(state["barsSinceRunningPeak"], 1)


    def test_running_final_parity_with_existing_mfe_path_engine(self):
        state = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        candles=[]
        for i in range(1,17):
            hi=100.0+i*0.2; lo=100.0-i*0.15; close=100.0+(i%3-1)*0.1
            b=bar(i,high=hi,low=lo,close=close)
            state,_,_=advance_running_state(state,entry_time_ms=ENTRY,entry_price=100.0,analysis_time_ms=ENTRY+i*IV15,analysis_price=close,latest_closed_15m_bar=b,interval_minutes=15)
            candles.append([b['openTimeMs'],str(b['open']),str(b['high']),str(b['low']),str(b['close']),'10',b['closeTimeMs']])
        legacy=mfe_path.calculate_excursion_path(100.0,ENTRY,'LONG',candles,horizon_minutes=240)
        self.assertEqual(legacy['pathStatus'],'EVALUATED')
        self.assertAlmostEqual(state['runningMfePct'],legacy['mfePct'])
        self.assertAlmostEqual(state['runningMaePct'],legacy['maePct'])
        self.assertAlmostEqual(state['runningPeakPrice'],legacy['mfePrice'])
        self.assertAlmostEqual(state['runningTroughPrice'],legacy['maePrice'])

    def test_running_final_parity_with_existing_excursion_engine(self):
        highs = [101, 103, 102, 106, 104, 105, 107, 103, 102, 101, 100, 99, 98, 101, 103, 102]
        lows = [99, 98, 97, 100, 96, 95, 99, 94, 93, 92, 91, 90, 89, 95, 96, 97]
        state = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
        candles=[]
        for i,(hi,lo) in enumerate(zip(highs,lows),1):
            b=bar(i, high=hi, low=lo, close=(hi+lo)/2)
            state,_,_=advance_running_state(state, entry_time_ms=ENTRY, entry_price=100.0, analysis_time_ms=ENTRY+i*IV15, analysis_price=b['close'], latest_closed_15m_bar=b, interval_minutes=15)
            candles.append([b['openTimeMs'], str(b['open']), str(b['high']), str(b['low']), str(b['close']), '10', b['closeTimeMs']])
        legacy_mfe, legacy_mae = main.directional_excursion_pct(100.0, candles, main.LONG)
        self.assertAlmostEqual(state["runningMfePct"], legacy_mfe)
        self.assertAlmostEqual(state["runningMaePct"], legacy_mae)
        self.assertEqual(state["runningPeakPrice"], max(highs))
        self.assertEqual(state["runningTroughPrice"], min(lows))


if __name__ == '__main__':
    unittest.main()
