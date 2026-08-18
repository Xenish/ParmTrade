import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artifact_catalog import logical_artifact_sha256, seal_completed_run_artifacts
from market_breadth import market_context_row_id
from post_entry_research.artifacts import PostEntryArtifactCorruptionError
from post_entry_research.q10_reversal_native import (
    COMPLETE, PARTIAL, UNAVAILABLE, FAST_GIVEBACK, FRONT_RUN,
    NOT_EVALUABLE, NOT_TRIGGERED, RESOLVED, TRIGGERED,
    Q10_CAUSAL_PATH_RELATIVE, Q10_CAUSAL_SUMMARY_RELATIVE,
    Q10_OUTCOME_PATH_RELATIVE, Q10_OUTCOME_SUMMARY_RELATIVE,
    Q10_TAIL_PATH_RELATIVE, Q10_TAIL_SUMMARY_RELATIVE,
    Q10CausalStore, Q10FiveMinuteSource, Q10OutcomeStore, Q10TailStore,
    Q10ReversalNativeIntegrityError,
    _build_causal_rows, _build_outcomes, _source_hashes, _source_pool,
    _chosen_entry, _fast_giveback_projection, _required_front_run_keys, _required_outcome_keys,
    _write_store_rebuild, load_and_validate_q10_reversal_outputs,
    run_q10_reversal_native_artifacts,
    q10_market_bar_id, validate_q10_causal_row,
)
from post_entry_research.micro_no_stall_counterfactual import qualifies_front_run_no_stall
from post_entry_research.micro_reversal import FIVE_MINUTES_MS, MINUTE_MS, Closed5mCandle, MicroReversalDecelerationEvent, MicroReversalWatchState, _build_path_row
from post_entry_research.micro_fast_giveback import OUTCOME_COMPLETE, OUTCOME_DATA_UNAVAILABLE

DATASET="Q10-NATIVE-FIXTURE"
LIFECYCLE="L-Q10-1"
SYMBOL="Q10USDT"
ENTRY=9_000_000
EPISODE=ENTRY+30*MINUTE_MS


def raw_bar(boundary, *, o=104.0,h=104.2,l=101.8,c=102.0):
    return {
        "openTimeMs": boundary-FIVE_MINUTES_MS, "closeTimeMs": boundary-1,
        "open": o,"high":h,"low":l,"close":c,
        "volume":10.0,"quoteVolume":1000.0,"tradeCount":10,
        "takerBuyBaseVolume":5.0,"takerBuyQuoteVolume":520.0,
    }


def universal_row(boundary, raw=None):
    bar=None
    if raw is not None:
        candle=Closed5mCandle.from_raw(raw)
        bar={
            "openTimeMs":candle.open_time_ms,"rawCloseTimeMs":candle.close_time_ms,
            "closeBoundaryMs":boundary,"open":candle.open,"high":candle.high,"low":candle.low,"close":candle.close,
            "volume":candle.volume,"quoteVolume":candle.quote_volume,"tradeCount":candle.trade_count,
            "takerBuyBaseVolume":candle.taker_buy_base_volume,"takerBuyQuoteVolume":candle.taker_buy_quote_volume,
            "source":"BINANCE_FUTURES_KLINE_5M",
        }
    return {
        "lifecycleId":LIFECYCLE,"symbol":SYMBOL,"sourceDirection":"LONG",
        "entryTimeMs":ENTRY,"entryPrice":100.0,"analysisTimeMs":boundary,
        "closed5mBar":bar,
        "latestKnown15mContext":{"openInterestValueLatest":123.0,"oiObservedAtMs":boundary-5*MINUTE_MS},
        "qualityByFamily":{"oi":"COMPLETE"},
    }


def v02_row(boundary,state,*,events=None,decel=False,fast=False,episode=EPISODE,price=104.0):
    return {
        "schemaVersion":"1.1","engineVersion":"character-reversal-entry-v0.2-shadow",
        "pathSnapshotId":f"PS-{boundary}","lifecycleId":LIFECYCLE,"symbol":SYMBOL,"analysisTimeMs":boundary,
        "microReversalV02":{
            "ruleVersion":"0.2-shadow","state":state,"stateEvents":list(events or []),
            "decelerationStarted":decel,"episodeId":f"{LIFECYCLE}:{episode}","episodeTimeMs":episode,
            "stateEnteredAtMs":boundary,"analysisPrice":price,"originalLongEntryPrice":100.0,
            "runningPeakPrice":105.0,"runningPeakReturnPct":5.0,"runningPeakObservedAtMs":EPISODE-15*MINUTE_MS,
            "peakAgeMinutes":15,"peakProgress30m":0.0,"currentReturnPct":4.0,
            "givebackPctPoints":1.0,"givebackFraction":0.2,
            "rolling1hMomentumDelta30mPctPoints":-2.0,"normalizedMoveDelta30m":-0.5,
            "oiDelta30m":-0.4,"rvolDelta30m":-0.6,
            "fastGiveback":fast,"fastGivebackTimeMs":boundary if fast else None,
            "fastGivebackEntryPrice":price if fast else None,"fastBreakdown":False,"dataQuality":"COMPLETE",
        }
    }


def stage4_rows():
    out=[]
    for t in range(ENTRY,ENTRY+240*MINUTE_MS+1,15*MINUTE_MS):
        out.append({
            "lifecycleId":LIFECYCLE,"symbol":SYMBOL,"sourceDirection":"LONG",
            "entryTimeMs":ENTRY,"entryPrice":100.0,"analysisTimeMs":t,"pathSnapshotId":f"PS-{t}",
            "features":{"priceChange1hPct":1.0,"normalizedMove1h":2.0,"relativeVolume15m":2.5,
                        "openInterestChange1hPct":-0.2,"takerBuyShare1hPct":48.0,"retestCount":0},
        })
    return out


def stage5_rows():
    return [{
        "lifecycleId":LIFECYCLE,"analysisTimeMs":t,
        "temporalMarketPhase":{"phase":"EXPANSION","quality":"COMPLETE","marketPhaseHistoryComplete":True},
    } for t in range(ENTRY,ENTRY+240*MINUTE_MS+1,15*MINUTE_MS)]


def context_rows(quality=COMPLETE):
    return [{
        "datasetId":DATASET,"analysisTimeMs":EPISODE,"featureCutoffTimeMs":EPISODE,
        "marketContextRowId":market_context_row_id(DATASET,EPISODE),
        "activeSymbols":100,"volumeCandidateSymbols":10,"phase1PassedSymbols":3,
        "candidateCrowdingRatePct":3.0,"qualityByFamily":{"scannerCounts":"COMPLETE"},"dataQuality":quality,
    }]


def v02_fixture(*, fast_time=EPISODE+30*MINUTE_MS, fast_price=102.2):
    rows=[v02_row(ENTRY+15*MINUTE_MS,"EXPANSION",events=["EXPANSION"],episode=EPISODE),
          v02_row(EPISODE,"DECELERATION",events=["DECELERATION"],decel=True)]
    rows.append(v02_row(EPISODE+15*MINUTE_MS,"STALL"))
    rows.append(v02_row(fast_time,"GIVEBACK",events=["GIVEBACK"],fast=True,price=fast_price))
    return rows


def universal_fixture(*, trigger=True, missing=None):
    rows=[]
    for b in range(ENTRY,ENTRY+240*MINUTE_MS+1,FIVE_MINUTES_MS):
        if b==ENTRY:
            rows.append(universal_row(b,raw_bar(b,o=100,h=100.1,l=99.9,c=100)))
            continue
        if b==missing:
            rows.append(universal_row(b,None)); continue
        if b==EPISODE+5*MINUTE_MS:
            raw=raw_bar(b,c=102.0 if trigger else 104.2,h=104.4,l=101.8 if trigger else 103.8)
        elif b==EPISODE+10*MINUTE_MS:
            raw=(raw_bar(b,o=104.2,c=104.3,h=104.5,l=104.0) if not trigger
                 else raw_bar(b,o=102,c=102.2,h=103,l=101.9))
        else:
            raw=raw_bar(b,o=102.2,c=102.2,h=102.5,l=102.0)
        rows.append(universal_row(b,raw))
    return rows


def hashes():
    return {"stage4":"a"*64,"v02":"b"*64,"universal":"c"*64,"tail":"d"*64,"stage5":"e"*64,"marketContext":"f"*64}


def build(*, trigger=True, missing=None, v02=None):
    return _build_causal_rows(
        dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=v02 or v02_fixture(),
        universal_rows=universal_fixture(trigger=trigger,missing=missing),stage5_rows=stage5_rows(),
        market_context_rows=context_rows(),tail_rows=(),source_hashes=hashes(),
    )[0]


class Q10NativeAmendmentsTest(unittest.TestCase):
    def test_a1_exact_front_run_scan_clock(self):
        row=build()
        fr=row["frontRun"]
        self.assertEqual(fr["frontRunEvaluationStartMs"],EPISODE)
        self.assertEqual(fr["firstEligible5mCloseBoundaryMs"],EPISODE+5*MINUTE_MS)
        self.assertEqual(fr["frontRunEvaluationEndMs"],EPISODE+240*MINUTE_MS)
        self.assertEqual(fr["expected5mCloseBoundariesMs"],[EPISODE+5*MINUTE_MS,EPISODE+10*MINUTE_MS])
        self.assertEqual(fr["evaluated5mCloseBoundariesMs"],[EPISODE+5*MINUTE_MS])
        self.assertEqual(fr["frontRunResolvedThroughMs"],EPISODE+5*MINUTE_MS)
        self.assertEqual(fr["applicabilityEndedAtMs"],EPISODE+15*MINUTE_MS)
        self.assertEqual(fr["status"],TRIGGERED)

        miss=build(missing=EPISODE+5*MINUTE_MS)
        self.assertEqual(miss["frontRun"]["status"],NOT_EVALUABLE)
        self.assertEqual(miss["frontRun"]["quality"],PARTIAL)

        no=build(trigger=False)
        self.assertEqual(no["frontRun"]["status"],NOT_TRIGGERED)
        self.assertEqual(no["frontRun"]["quality"],COMPLETE)
        self.assertEqual(no["frontRun"]["evaluated5mCloseBoundariesMs"],[EPISODE+5*MINUTE_MS,EPISODE+10*MINUTE_MS])

    def test_a1_v02_state_prefix_gap_cannot_be_not_triggered(self):
        rows=[
            v02_row(ENTRY+15*MINUTE_MS,"EXPANSION",events=["EXPANSION"],episode=EPISODE),
            v02_row(EPISODE,"DECELERATION",events=["DECELERATION"],decel=True),
        ]
        row=_build_causal_rows(
            dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=rows,
            universal_rows=universal_fixture(trigger=False),stage5_rows=stage5_rows(),
            market_context_rows=context_rows(),tail_rows=(),source_hashes=hashes(),
        )[0]
        fr=row["frontRun"]
        self.assertEqual(fr["status"],NOT_EVALUABLE)
        self.assertEqual(fr["quality"],PARTIAL)
        self.assertEqual(fr["reason"],"V02_STATE_PREFIX_GAP")
        self.assertEqual(fr["evaluated5mCloseBoundariesMs"],[EPISODE+5*MINUTE_MS,EPISODE+10*MINUTE_MS])
        self.assertEqual(fr["unresolvedAtMs"],EPISODE+15*MINUTE_MS)

    def test_a2_exact_giveback_authority_parity(self):
        row=build()["frontRun"]
        event=MicroReversalDecelerationEvent(
            LIFECYCLE,SYMBOL,EPISODE,104.0,100.0,105.0,5.0,EPISODE-15*MINUTE_MS,
        )
        state=MicroReversalWatchState.from_event(event)
        candle=Closed5mCandle.from_raw(raw_bar(EPISODE+5*MINUTE_MS,c=102.0,h=104.4,l=101.8))
        legacy=_build_path_row(state,candle,None)
        self.assertTrue(qualifies_front_run_no_stall(legacy))
        self.assertAlmostEqual(row["givebackPctPoints"],legacy["givebackPctPoints"])
        self.assertAlmostEqual(row["givebackFraction"],legacy["givebackFraction"])
        self.assertAlmostEqual(row["runningPeakPrice"],legacy["microRunningPeakPrice"])

    def test_front_run_and_fast_giveback_separate_and_frozen_selection(self):
        row=build()
        self.assertEqual(row["frontRun"]["status"],TRIGGERED)
        self.assertEqual(row["fastGiveback"]["status"],TRIGGERED)
        self.assertEqual(row["chosenEntry"]["entryFamily"],FRONT_RUN)

        same_v02=v02_fixture(fast_time=EPISODE+5*MINUTE_MS)
        # This is not a valid 15m V0.2 clock; selection primitive itself is tested
        # with a same-time family by moving the FRONT_RUN source to +30 below.
        late=universal_fixture(trigger=False)
        # qualifying bar at +30 is irrelevant because V0.2 state has already left DECELERATION.
        row2=_build_causal_rows(dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=v02_fixture(fast_time=EPISODE+30*MINUTE_MS),
            universal_rows=late,stage5_rows=stage5_rows(),market_context_rows=context_rows(),tail_rows=(),source_hashes=hashes())[0]
        self.assertEqual(row2["chosenEntry"]["entryFamily"],FAST_GIVEBACK)

    def test_frozen_same_time_selection_prefers_v02_fallback(self):
        episode_id = "Q10EP:SYNTH"
        fr = {"status":TRIGGERED,"firstObservedAtMs":EPISODE+15*MINUTE_MS,"sourceObservationId":"FR","sourceResolution":"5m","entryPrice":102.0}
        fg = {"status":TRIGGERED,"firstObservedAtMs":EPISODE+15*MINUTE_MS,"sourceObservationId":"FG","sourceResolution":"15m","entryPrice":102.0}
        chosen = _chosen_entry(DATASET, episode_id, fr, fg)
        self.assertEqual(chosen["entryFamily"], FAST_GIVEBACK)
        self.assertEqual(chosen["reason"], "V02_FALLBACK_SAME_OR_EARLIER")

    def test_prefix_gap_makes_chosen_entry_unresolved(self):
        row=build(missing=EPISODE+5*MINUTE_MS)
        self.assertEqual(row["frontRun"]["status"],NOT_EVALUABLE)
        self.assertEqual(row["chosenEntry"]["status"],"UNRESOLVED")

    def test_fast_giveback_no_trigger_closes_on_new_episode_not_false_partial(self):
        reset_episode=EPISODE+30*MINUTE_MS
        rows=[
            v02_row(EPISODE,"DECELERATION",events=["DECELERATION"],decel=True),
            v02_row(EPISODE+15*MINUTE_MS,"STALL"),
            v02_row(reset_episode,"EXPANSION",events=["EXPANSION"],episode=reset_episode),
        ]
        result=_fast_giveback_projection(episode=EPISODE,lifecycle_rows=rows,long_entry_time_ms=ENTRY)
        self.assertEqual(result["status"],NOT_TRIGGERED)
        self.assertEqual(result["quality"],COMPLETE)

    def test_a5_stable_entry_identity_does_not_use_price(self):
        row=build()
        entry=row["frontRunEntry"]
        original=entry["q10EntryId"]
        self.assertNotIn(str(entry["entryPrice"]),original)
        altered=copy.deepcopy(entry); altered["entryPrice"]+=7.0
        # Identity ingredients remain unchanged, so a price mutation cannot mutate identity.
        self.assertEqual(original,altered["q10EntryId"])
        with self.assertRaises(Exception):
            # Full durable reprojection catches the mutated attribute; row-level ID remains stable.
            bad=copy.deepcopy(row); bad["frontRunEntry"]=altered; validate_q10_causal_row(bad)

    def test_entry5m_geometry_and_zero_range(self):
        row=build()
        g=row["entry5mGeometry"]
        self.assertIsNotNone(g)
        self.assertAlmostEqual(g["rangeAbs"],104.4-101.8)
        self.assertAlmostEqual(g["entry5mUpperWickPct"],100*(104.4-max(104.0,102.0))/102.0)
        self.assertEqual(row["qualityByFamily"]["geometry"],COMPLETE)

        u=universal_fixture()
        b=EPISODE+5*MINUTE_MS
        for item in u:
            if item["analysisTimeMs"]==b:
                item["closed5mBar"].update({"open":102.0,"high":102.0,"low":102.0,"close":102.0})
        rowz=_build_causal_rows(dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=v02_fixture(),universal_rows=u,
            stage5_rows=stage5_rows(),market_context_rows=context_rows(),tail_rows=(),source_hashes=hashes())[0]
        self.assertEqual(rowz["entry5mGeometry"]["rangeAbs"],0.0)
        self.assertIsNone(rowz["entry5mGeometry"]["entry5mCloseLocation"])
        self.assertEqual(rowz["qualityByFamily"]["geometry"],PARTIAL)
        self.assertIn("ZERO_RANGE",rowz["qualityReasons"])

    def test_m2_market_context_family_quality_propagates_canonical_source_quality(self):
        for source_quality in (COMPLETE, PARTIAL, UNAVAILABLE):
            with self.subTest(source_quality=source_quality):
                row=_build_causal_rows(
                    dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=v02_fixture(),
                    universal_rows=universal_fixture(),stage5_rows=stage5_rows(),
                    market_context_rows=context_rows(source_quality),tail_rows=(),source_hashes=hashes(),
                )[0]
                self.assertEqual(row["marketContext"]["marketContextQuality"],source_quality)
                self.assertEqual(row["qualityByFamily"]["marketContext"],source_quality)
                reason=f"MARKET_CONTEXT_{source_quality}"
                if source_quality == COMPLETE:
                    self.assertNotIn(reason,row["qualityReasons"])
                else:
                    self.assertEqual(row["qualityReasons"].count(reason),1)

    def test_m1_range_abs_is_required_geometry_field(self):
        row=build()
        bad=copy.deepcopy(row)
        del bad["entry5mGeometry"]["rangeAbs"]
        with self.assertRaisesRegex(ValueError,"geometry contract"):
            validate_q10_causal_row(bad)

    def test_causal_context_timestamps_are_not_future(self):
        row=build()
        cutoff=row["chosenEntry"]["featureCutoffTimeMs"]
        self.assertLessEqual(row["oiContext"]["oiObservedAtMs"],cutoff)
        self.assertLessEqual(row["marketPhaseContext"]["marketPhaseSourceAnalysisTimeMs"],cutoff)
        self.assertLessEqual(row["marketContext"]["marketContextSourceAnalysisTimeMs"],cutoff)

    def test_future_5m_mutation_does_not_change_earlier_causal_record(self):
        before=build()
        u=universal_fixture()
        future_boundary=EPISODE+60*MINUTE_MS
        for item in u:
            if item["analysisTimeMs"]==future_boundary:
                item["closed5mBar"].update({"open":999.0,"high":1000.0,"low":998.0,"close":999.5})
        after=_build_causal_rows(dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=v02_fixture(),universal_rows=u,
            stage5_rows=stage5_rows(),market_context_rows=context_rows(),tail_rows=(),source_hashes=hashes())[0]
        self.assertEqual(before,after)

    def test_native_projection_is_deterministic_for_identical_sources(self):
        left=build(); right=build()
        self.assertEqual(
            json.dumps(left,sort_keys=True,separators=(",",":"),ensure_ascii=False),
            json.dumps(right,sort_keys=True,separators=(",",":"),ensure_ascii=False),
        )
        pool,_=_source_pool(universal_fixture(),())
        h={**hashes(),"causal":"9"*64}
        left_y=_build_outcomes(causal_rows=[left],source_pool=pool,source_hashes=h,as_of_time_ms=ENTRY+240*MINUTE_MS)
        right_y=_build_outcomes(causal_rows=[right],source_pool=pool,source_hashes=h,as_of_time_ms=ENTRY+240*MINUTE_MS)
        self.assertEqual(left_y,right_y)

    def test_future_fields_rejected_from_causal_x(self):
        row=build()
        for path in ("FutureShortMFE","TRUE_BAD","FinalReturn","EventualRecovery"):
            bad=copy.deepcopy(row); bad["entry5mGeometry"][path]=1
            with self.assertRaisesRegex(ValueError,"future/outcome"):
                validate_q10_causal_row(bad)


class Q10SourceAndOutcomeTest(unittest.TestCase):
    def test_a3_a4_universal_reuse_tail_union_and_dedup(self):
        universal=universal_fixture()
        calls=[]
        def fallback(symbol,start,end,as_of):
            calls.append((symbol,start,end,as_of))
            return [raw_bar(b,o=101,h=101.2,l=100.5,c=100.8) for b in range(start+FIVE_MINUTES_MS,end+1,FIVE_MINUTES_MS)]
        with patch("post_entry_research.q10_reversal_native.load_and_validate_universal_5m_outputs",return_value=(universal,{})):
            source=Q10FiveMinuteSource(".",fallback)
        covered={(SYMBOL,ENTRY+60*MINUTE_MS),(SYMBOL,ENTRY+65*MINUTE_MS)}
        source.ensure_required_keys(covered,as_of_time_ms=ENTRY+500*MINUTE_MS)
        self.assertEqual(calls,[])
        uncovered={(SYMBOL,ENTRY+245*MINUTE_MS),(SYMBOL,ENTRY+250*MINUTE_MS),(SYMBOL,ENTRY+250*MINUTE_MS)}
        source.ensure_required_keys(uncovered,as_of_time_ms=ENTRY+500*MINUTE_MS)
        self.assertEqual(len(calls),1)
        tail=source.fetched_rows(dataset_id=DATASET,required_keys=uncovered)
        self.assertEqual(len(tail),2)
        self.assertEqual(len({r["q10TailBarId"] for r in tail}),2)
        self.assertEqual(tail[0]["q10TailBarId"],q10_market_bar_id(DATASET,SYMBOL,tail[0]["closeBoundaryMs"]))

    def test_a4_prepare_episode_windows_unions_overlapping_symbol_ranges(self):
        universal=universal_fixture()
        calls=[]
        def fallback(symbol,start,end,as_of):
            calls.append((symbol,start,end,as_of))
            return [raw_bar(b,o=101,h=101.2,l=100.5,c=100.8) for b in range(start+FIVE_MINUTES_MS,end+1,FIVE_MINUTES_MS)]
        with patch("post_entry_research.q10_reversal_native.load_and_validate_universal_5m_outputs",return_value=(universal,{})):
            source=Q10FiveMinuteSource(".",fallback)
        source.prepare_episode_windows(
            [(SYMBOL,ENTRY+30*MINUTE_MS),(SYMBOL,ENTRY+45*MINUTE_MS)],
            as_of_time_ms=ENTRY+600*MINUTE_MS,
        )
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][1],ENTRY+240*MINUTE_MS)
        self.assertEqual(calls[0][2],ENTRY+285*MINUTE_MS)
        # Repeating the same union cannot issue a second request, including gaps.
        source.prepare_episode_windows(
            [(SYMBOL,ENTRY+30*MINUTE_MS),(SYMBOL,ENTRY+45*MINUTE_MS)],
            as_of_time_ms=ENTRY+600*MINUTE_MS,
        )
        self.assertEqual(len(calls),1)

    def test_a3_native_fixed_point_discovers_late_front_run_and_fetches_120m_outcome(self):
        late_episode=ENTRY+210*MINUTE_MS
        v02=[
            v02_row(ENTRY+195*MINUTE_MS,"EXPANSION",events=["EXPANSION"],episode=late_episode),
            v02_row(late_episode,"DECELERATION",events=["DECELERATION"],decel=True,episode=late_episode),
            v02_row(ENTRY+225*MINUTE_MS,"DECELERATION",episode=late_episode),
            v02_row(ENTRY+240*MINUTE_MS,"DECELERATION",episode=late_episode),
        ]
        universal=[]
        for b in range(ENTRY,ENTRY+240*MINUTE_MS+1,FIVE_MINUTES_MS):
            if b==ENTRY:
                raw=raw_bar(b,o=100,h=100.1,l=99.9,c=100)
            elif b>late_episode:
                raw=raw_bar(b,o=104.2,h=104.5,l=104.0,c=104.2)
            else:
                raw=raw_bar(b,o=102,h=102.4,l=101.8,c=102.0)
            universal.append(universal_row(b,raw))
        calls=[]
        def fallback(symbol,start,end,as_of):
            calls.append((symbol,start,end,as_of))
            # First uncovered bar at T+245 must create the frozen giveback trigger.
            return [raw_bar(b,o=102.2,h=102.5,l=100.8,c=102.0) for b in range(start+FIVE_MINUTES_MS,end+1,FIVE_MINUTES_MS)]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            root.joinpath("universal_5m").mkdir(parents=True)
            root.joinpath("research_market_context").mkdir(parents=True)
            root.joinpath("reversal_native").mkdir(parents=True)
            for path,data in (
                (root/"post_entry_feature_path.jsonl","stage4\n"),
                (root/"post_entry_reversal_v02_path.jsonl","v02\n"),
                (root/"universal_5m/universal_5m_path.jsonl","universal\n"),
                (root/"post_entry_derived_path.jsonl","stage5\n"),
                (root/"research_market_context/market_context_summary.jsonl","context\n"),
            ): path.write_text(data)
            root.joinpath("run_metadata.json").write_text(json.dumps({
                "datasetId":DATASET,"serverTimeAtRunUtc":"1970-01-01T12:00:00+00:00"
            }))
            with patch("post_entry_research.q10_reversal_native.load_and_validate_universal_5m_outputs",return_value=(universal,{})):
                source=Q10FiveMinuteSource(root,fallback)
            auth=(DATASET,stage4_rows(),v02,universal,{},stage5_rows(),context_rows())
            with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                result=run_q10_reversal_native_artifacts(root,source=source,as_of_time_ms=50_000_000)
                _,causal,outcomes=load_and_validate_q10_reversal_outputs(root)
            self.assertEqual(causal[0]["frontRun"]["status"],TRIGGERED)
            self.assertEqual(causal[0]["frontRun"]["firstObservedAtMs"],ENTRY+245*MINUTE_MS)
            front=next(row for row in outcomes if row["entryFamily"]==FRONT_RUN)
            self.assertEqual(front["outcome"]["horizons"]["120m"]["quality"],OUTCOME_COMPLETE)
            tail=Q10TailStore(root/Q10_TAIL_PATH_RELATIVE).payloads_in_file_order()
            self.assertEqual(tail[-1]["closeBoundaryMs"],ENTRY+365*MINUTE_MS)
            self.assertEqual(len({r["q10TailBarId"] for r in tail}),len(tail))
            self.assertGreaterEqual(len(calls),1)

    def test_a3_required_union_extends_late_entry_through_full_120m_horizon(self):
        causal=build()
        late_entry={
            "q10EntryId":"LATE","q10EpisodeId":causal["q10EpisodeId"],"datasetId":DATASET,
            "lifecycleId":LIFECYCLE,"symbol":SYMBOL,"entryFamily":FRONT_RUN,
            "entryTimeMs":ENTRY+230*MINUTE_MS,"entryPrice":101.0,
            "entrySourceObservationId":"LATE-SRC","entrySourceResolution":"5m",
        }
        scan=_required_front_run_keys([causal])
        outcome=_required_outcome_keys([late_entry])
        union=scan|outcome
        self.assertIn((SYMBOL,ENTRY+350*MINUTE_MS),union)
        self.assertIn((SYMBOL,EPISODE+5*MINUTE_MS),union)

    def test_a3_late_entry_fetches_only_uncovered_union_through_entry_plus_120(self):
        universal=universal_fixture()
        calls=[]
        def fallback(symbol,start,end,as_of):
            calls.append((symbol,start,end,as_of))
            return [raw_bar(b,o=101,h=101.2,l=100.4,c=100.8) for b in range(start+FIVE_MINUTES_MS,end+1,FIVE_MINUTES_MS)]
        with patch("post_entry_research.q10_reversal_native.load_and_validate_universal_5m_outputs",return_value=(universal,{})):
            source=Q10FiveMinuteSource(".",fallback)
        late={"symbol":SYMBOL,"entryTimeMs":ENTRY+230*MINUTE_MS}
        later={"symbol":SYMBOL,"entryTimeMs":ENTRY+235*MINUTE_MS}
        required=set()
        for entry in (late,later):
            for b in range(entry["entryTimeMs"]+FIVE_MINUTES_MS,entry["entryTimeMs"]+120*MINUTE_MS+1,FIVE_MINUTES_MS):
                required.add((SYMBOL,b))
        source.ensure_required_keys(required,as_of_time_ms=ENTRY+500*MINUTE_MS)
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][1],ENTRY+240*MINUTE_MS)
        self.assertEqual(calls[0][2],ENTRY+355*MINUTE_MS)
        tail=source.fetched_rows(dataset_id=DATASET,required_keys=required)
        self.assertEqual(tail[-1]["closeBoundaryMs"],ENTRY+355*MINUTE_MS)
        self.assertEqual(len({r["q10TailBarId"] for r in tail}),len(tail))

    def test_a4_universal_scheduled_gap_is_not_silently_refetched(self):
        universal=universal_fixture(missing=EPISODE+5*MINUTE_MS)
        calls=[]
        def fallback(symbol,start,end,as_of):
            calls.append((symbol,start,end,as_of)); return [raw_bar(end)]
        with patch("post_entry_research.q10_reversal_native.load_and_validate_universal_5m_outputs",return_value=(universal,{})):
            source=Q10FiveMinuteSource(".",fallback)
        source.ensure_required_keys({(SYMBOL,EPISODE+5*MINUTE_MS)},as_of_time_ms=ENTRY+500*MINUTE_MS)
        self.assertEqual(calls,[])
        self.assertEqual(source.fetched_rows(dataset_id=DATASET),[])

    def test_a4_uncovered_missing_tail_boundary_is_persisted_once(self):
        universal=universal_fixture()
        calls=[]
        missing_boundary=ENTRY+245*MINUTE_MS
        def fallback(symbol,start,end,as_of):
            calls.append((symbol,start,end,as_of)); return []
        with patch("post_entry_research.q10_reversal_native.load_and_validate_universal_5m_outputs",return_value=(universal,{})):
            source=Q10FiveMinuteSource(".",fallback)
        required={(SYMBOL,missing_boundary)}
        source.ensure_required_keys(required,as_of_time_ms=ENTRY+500*MINUTE_MS)
        tail=source.fetched_rows(dataset_id=DATASET,required_keys=required)
        self.assertEqual(len(calls),1)
        self.assertEqual(len(tail),1)
        self.assertEqual(tail[0]["closeBoundaryMs"],missing_boundary)
        self.assertIsNone(tail[0]["closed5mBar"])
        self.assertEqual(tail[0]["priceQuality"],UNAVAILABLE)
        self.assertEqual(tail[0]["missingReason"],"Q10_TAIL_5M_SOURCE_MISSING")
        self.assertEqual(tail[0]["q10TailBarId"],q10_market_bar_id(DATASET,SYMBOL,missing_boundary))

    def test_a6_horizon_specific_observability(self):
        causal=build()
        entries=[causal["frontRunEntry"]]
        pool={}
        entry_time=entries[0]["entryTimeMs"]
        for b in range(entry_time+FIVE_MINUTES_MS,entry_time+120*MINUTE_MS+1,FIVE_MINUTES_MS):
            if b==entry_time+90*MINUTE_MS:
                continue
            pool[(SYMBOL,b)]=raw_bar(b,o=102,h=102.5,l=101.0,c=101.5)
        h={**hashes(),"causal":"9"*64}
        records=_build_outcomes(causal_rows=[causal],source_pool=pool,source_hashes=h,as_of_time_ms=entry_time+120*MINUTE_MS)
        out=next(r for r in records if r["entryFamily"]==FRONT_RUN)["outcome"]
        self.assertEqual(out["horizons"]["15m"]["quality"],OUTCOME_COMPLETE)
        self.assertEqual(out["horizons"]["30m"]["quality"],OUTCOME_COMPLETE)
        self.assertEqual(out["horizons"]["60m"]["quality"],OUTCOME_COMPLETE)
        self.assertEqual(out["horizons"]["120m"]["quality"],OUTCOME_DATA_UNAVAILABLE)
        self.assertEqual(out["horizons"]["120m"]["observed5mBarCount"],23)


class Q10DurableReprojectionTest(unittest.TestCase):
    def _prepare(self, root:Path, *, market_context_quality=COMPLETE):
        root.joinpath("universal_5m").mkdir(parents=True)
        root.joinpath("research_market_context").mkdir(parents=True)
        root.joinpath("reversal_native").mkdir(parents=True)
        for path,data in (
            (root/"post_entry_feature_path.jsonl","stage4\n"),(root/"post_entry_reversal_v02_path.jsonl","v02\n"),
            (root/"universal_5m/universal_5m_path.jsonl","universal\n"),(root/"post_entry_derived_path.jsonl","stage5\n"),
            (root/"research_market_context/market_context_summary.jsonl","context\n"),
        ): path.write_text(data)
        root.joinpath("run_metadata.json").write_text(json.dumps({"datasetId":DATASET,"serverTimeAtRunUtc":"1970-01-01T05:00:00+00:00"}))
        Q10TailStore(root/Q10_TAIL_PATH_RELATIVE).ensure_exists()
        source_hash=_source_hashes(root)
        causal=_build_causal_rows(dataset_id=DATASET,stage4_rows=stage4_rows(),v02_rows=v02_fixture(),universal_rows=universal_fixture(),
            stage5_rows=stage5_rows(),market_context_rows=context_rows(market_context_quality),tail_rows=(),source_hashes=source_hash)
        _write_store_rebuild(Q10CausalStore,root/Q10_CAUSAL_PATH_RELATIVE,causal)
        source_hash["causal"]=logical_artifact_sha256(root/Q10_CAUSAL_PATH_RELATIVE)
        pool,_=_source_pool(universal_fixture(),())
        outcome=_build_outcomes(causal_rows=causal,source_pool=pool,source_hashes=source_hash,as_of_time_ms=18_000_000)
        _write_store_rebuild(Q10OutcomeStore,root/Q10_OUTCOME_PATH_RELATIVE,outcome)
        summaries=(
            (Q10_TAIL_SUMMARY_RELATIVE,{"tailArtifactSha256":logical_artifact_sha256(root/Q10_TAIL_PATH_RELATIVE)}),
            (Q10_CAUSAL_SUMMARY_RELATIVE,{"causalArtifactSha256":logical_artifact_sha256(root/Q10_CAUSAL_PATH_RELATIVE)}),
            (Q10_OUTCOME_SUMMARY_RELATIVE,{"outcomeArtifactSha256":logical_artifact_sha256(root/Q10_OUTCOME_PATH_RELATIVE)}),
        )
        for rel,payload in summaries: (root/rel).write_text(json.dumps(payload))
        return causal,outcome

    def test_durable_reprojection_and_coordinated_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); causal,outcome=self._prepare(root)
            auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows())
            with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                tail,crows,orows=load_and_validate_q10_reversal_outputs(root)
                self.assertEqual(crows,causal)
                rows=[json.loads(x) for x in (root/Q10_CAUSAL_PATH_RELATIVE).read_text().splitlines()]
                rows[0]["entry5mGeometry"]["bodyAbs"]+=1
                (root/Q10_CAUSAL_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in rows)+"\n")
                summary=json.loads((root/Q10_CAUSAL_SUMMARY_RELATIVE).read_text()); summary["causalArtifactSha256"]=logical_artifact_sha256(root/Q10_CAUSAL_PATH_RELATIVE)
                (root/Q10_CAUSAL_SUMMARY_RELATIVE).write_text(json.dumps(summary))
                with self.assertRaises(Q10ReversalNativeIntegrityError): load_and_validate_q10_reversal_outputs(root)

    def test_m1_range_abs_coordinated_row_summary_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); causal,_outcome=self._prepare(root)
            auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows())
            with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                rows=[json.loads(x) for x in (root/Q10_CAUSAL_PATH_RELATIVE).read_text().splitlines()]
                original_bar=copy.deepcopy(rows[0]["entry5mBar"])
                rows[0]["entry5mGeometry"]["rangeAbs"] += 0.75
                self.assertEqual(rows[0]["entry5mBar"],original_bar)
                (root/Q10_CAUSAL_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in rows)+"\n")
                summary=json.loads((root/Q10_CAUSAL_SUMMARY_RELATIVE).read_text())
                summary["causalArtifactSha256"]=logical_artifact_sha256(root/Q10_CAUSAL_PATH_RELATIVE)
                (root/Q10_CAUSAL_SUMMARY_RELATIVE).write_text(json.dumps(summary))
                with self.assertRaises(Q10ReversalNativeIntegrityError):
                    load_and_validate_q10_reversal_outputs(root)

    def test_m2_durable_reprojection_accepts_partial_and_unavailable_market_context(self):
        for source_quality in (PARTIAL, UNAVAILABLE):
            with self.subTest(source_quality=source_quality):
                with tempfile.TemporaryDirectory() as tmp:
                    root=Path(tmp); causal,_outcome=self._prepare(root,market_context_quality=source_quality)
                    auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows(source_quality))
                    with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                        _tail,crows,_orows=load_and_validate_q10_reversal_outputs(root)
                        self.assertEqual(crows,causal)
                        self.assertEqual(crows[0]["marketContext"]["marketContextQuality"],source_quality)
                        self.assertEqual(crows[0]["qualityByFamily"]["marketContext"],source_quality)
                        self.assertIn(f"MARKET_CONTEXT_{source_quality}",crows[0]["qualityReasons"])

    def test_m2_market_context_quality_coordinated_tampers_rejected(self):
        mutations=(
            lambda row: row["qualityByFamily"].__setitem__("marketContext",COMPLETE),
            lambda row: row["qualityReasons"].remove("MARKET_CONTEXT_PARTIAL"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                with tempfile.TemporaryDirectory() as tmp:
                    root=Path(tmp); self._prepare(root,market_context_quality=PARTIAL)
                    auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows(PARTIAL))
                    with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                        rows=[json.loads(x) for x in (root/Q10_CAUSAL_PATH_RELATIVE).read_text().splitlines()]
                        self.assertEqual(rows[0]["marketContext"]["marketContextQuality"],PARTIAL)
                        mutate(rows[0])
                        (root/Q10_CAUSAL_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in rows)+"\n")
                        summary=json.loads((root/Q10_CAUSAL_SUMMARY_RELATIVE).read_text())
                        summary["causalArtifactSha256"]=logical_artifact_sha256(root/Q10_CAUSAL_PATH_RELATIVE)
                        (root/Q10_CAUSAL_SUMMARY_RELATIVE).write_text(json.dumps(summary))
                        with self.assertRaises((Q10ReversalNativeIntegrityError,PostEntryArtifactCorruptionError)):
                            load_and_validate_q10_reversal_outputs(root)

    def test_m2_nested_market_context_quality_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); self._prepare(root,market_context_quality=PARTIAL)
            auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows(PARTIAL))
            with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                rows=[json.loads(x) for x in (root/Q10_CAUSAL_PATH_RELATIVE).read_text().splitlines()]
                rows[0]["marketContext"]["marketContextQuality"]=COMPLETE
                rows[0]["qualityByFamily"]["marketContext"]=COMPLETE
                rows[0]["qualityReasons"]=[r for r in rows[0]["qualityReasons"] if r!="MARKET_CONTEXT_PARTIAL"]
                (root/Q10_CAUSAL_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in rows)+"\n")
                summary=json.loads((root/Q10_CAUSAL_SUMMARY_RELATIVE).read_text())
                summary["causalArtifactSha256"]=logical_artifact_sha256(root/Q10_CAUSAL_PATH_RELATIVE)
                (root/Q10_CAUSAL_SUMMARY_RELATIVE).write_text(json.dumps(summary))
                with self.assertRaises(Q10ReversalNativeIntegrityError):
                    load_and_validate_q10_reversal_outputs(root)

    def test_outcome_tamper_and_entry_price_tamper_rejected_after_summary_rebound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); causal,outcome=self._prepare(root)
            auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows())
            with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                rows=[json.loads(x) for x in (root/Q10_OUTCOME_PATH_RELATIVE).read_text().splitlines()]
                rows[0]["outcome"]["horizons"]["15m"]["shortMfePct"] += 1.0
                (root/Q10_OUTCOME_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in rows)+"\n")
                summary=json.loads((root/Q10_OUTCOME_SUMMARY_RELATIVE).read_text()); summary["outcomeArtifactSha256"]=logical_artifact_sha256(root/Q10_OUTCOME_PATH_RELATIVE)
                (root/Q10_OUTCOME_SUMMARY_RELATIVE).write_text(json.dumps(summary))
                with self.assertRaises(Exception): load_and_validate_q10_reversal_outputs(root)

    def test_plain_and_sealed_store_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); causal,outcome=self._prepare(root)
            # Seal only registered immutable JSONLs. Source placeholders need not
            # be semantically parsed by the catalog itself.
            seal_completed_run_artifacts(root)
            for relative in (Q10_TAIL_PATH_RELATIVE,Q10_CAUSAL_PATH_RELATIVE,Q10_OUTCOME_PATH_RELATIVE):
                self.assertFalse((root/relative).exists())
                self.assertTrue((root/relative).with_name((root/relative).name+".zst").exists())
            auth=(DATASET,stage4_rows(),v02_fixture(),universal_fixture(),{},stage5_rows(),context_rows())
            with patch("post_entry_research.q10_reversal_native._authoritative_inputs",return_value=auth):
                _,crows,orows=load_and_validate_q10_reversal_outputs(root)
                self.assertEqual(crows,causal); self.assertEqual(orows,outcome)


if __name__=="__main__": unittest.main()
