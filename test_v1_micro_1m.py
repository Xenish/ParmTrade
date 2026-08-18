import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from market_breadth import market_context_row_id
from post_entry_research.models import build_lifecycle_plan, build_path_snapshot_id
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.running_state import initialize_running_state, advance_running_state
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME
from post_entry_research.universal_5m import UNIVERSAL_5M_PATH_RELATIVE
from artifact_catalog import logical_artifact_sha256, seal_completed_run_artifacts, artifact_exists
import post_entry_research.profit_management.v1_state as v1mod
import post_entry_research.profit_management.micro_burst as burstmod
from post_entry_research.profit_management.v1_state import (
    TRIGGERED, NOT_TRIGGERED, NOT_EVALUABLE,
    V1_STATE_ID, V1_STATE_VERSION, V1_STATE_SPEC_HASH,
    V1_TRIGGER_SCHEMA_VERSION, V1_TRIGGER_ENGINE_VERSION,
    build_v1_first_touch_events, evaluate_v1_stage5_row, validate_v1_trigger_record,
    V1TriggerArtifactStore, V1_TRIGGER_FILENAME, V1_TRIGGER_SUMMARY_FILENAME,
    load_and_validate_v1_trigger_outputs,
)
from post_entry_research.profit_management.micro_burst import (
    MINUTE_MS, V1_MICRO_SCHEMA_VERSION, V1_MICRO_ENGINE_VERSION,
    Closed1mCandle, V1MicroBurstError, build_v1_micro_rows,
    V1Micro1mArtifactStore, V1_MICRO_PATH_RELATIVE, V1_MICRO_SUMMARY_RELATIVE,
    load_and_validate_v1_micro_1m_outputs, _load_market_context_dependency,
    validate_v1_micro_row, _forbidden_paths,
)

ENTRY = 9_000_000
TSTAR = ENTRY + 30 * MINUTE_MS
DATASET = "PHASE4-FIXTURE"
LIFECYCLE = "L-PH4-001"
SYMBOL = "TESTUSDT"


def repo():
    value = PostEntryTrackerRepository()
    value.register_plan(build_lifecycle_plan(LIFECYCLE, SYMBOL, "LONG", ENTRY, 100.0))
    return value


def running_seed():
    state = initialize_running_state(entry_time_ms=ENTRY, entry_price=100.0)
    state.update({
        "runningMfePct": 2.0, "runningMaePct": 0.0,
        "runningPeakPrice": 102.0, "runningPeakSource": "CANDLE",
        "runningPeakObservedAtMs": TSTAR - 15 * MINUTE_MS,
        "runningPeakCandleOpenTimeMs": TSTAR - 30 * MINUTE_MS,
        "runningPeakCandleCloseTimeMs": TSTAR - 15 * MINUTE_MS - 1,
        "runningTroughPrice": 100.0, "runningTroughSource": "ENTRY_ANCHOR",
        "runningTroughObservedAtMs": ENTRY,
        "runningTroughCandleOpenTimeMs": None, "runningTroughCandleCloseTimeMs": None,
        "barsSinceRunningPeak": 3, "minutesSinceRunningPeak": 15,
        "barsSinceRunningTrough": 6, "minutesSinceRunningTrough": 30,
        "givebackFromPeakPctPoints": 0.8, "givebackRatio": 0.4,
        "givebackRelativePct": 40.0, "peakRetentionRatio": 0.6,
        "newRunningHighThisBar": False, "newRunningLowThisBar": False,
    })
    return state


def stage5_row(analysis_time, *, status="false", delta_available=True):
    minutes = (analysis_time - ENTRY) // MINUTE_MS
    state = copy.deepcopy(running_seed())
    state["minutesSinceRunningPeak"] = max(0, (analysis_time - state["runningPeakObservedAtMs"]) // MINUTE_MS)
    state["barsSinceRunningPeak"] = state["minutesSinceRunningPeak"] // 15
    state["minutesSinceRunningTrough"] = (analysis_time - ENTRY) // MINUTE_MS
    state["barsSinceRunningTrough"] = state["minutesSinceRunningTrough"] // 15
    if status == "false":
        state["runningMfePct"] = 0.5
        state["runningPeakPrice"] = 100.5
        state["givebackFromPeakPctPoints"] = 0.1
        state["givebackRatio"] = 0.2
        state["givebackRelativePct"] = 20.0
        state["peakRetentionRatio"] = 0.8
    delta = {
        "available": delta_available,
        "priceChange1hPct": -1.0 if delta_available else None,
        "takerBuyShare1hPct": -2.0 if delta_available else None,
        "openInterestChange1hPct": -3.0 if delta_available else None,
    }
    return {
        "lifecycleId": LIFECYCLE, "symbol": SYMBOL, "sourceDirection": "LONG",
        "entryTimeMs": ENTRY, "entryPrice": 100.0, "analysisTimeMs": analysis_time,
        "minutesSinceEntry": minutes, "pathSnapshotId": build_path_snapshot_id(LIFECYCLE, analysis_time),
        "runningState": state, "deltas": {"30m": delta},
        "derivedQuality": {"runningState": "COMPLETE"},
        "temporalMarketPhase": {"quality": "COMPLETE", "phase": "EXPANSION", "marketPhaseHistoryComplete": True},
    }


def trigger_event():
    event = {
        "schemaVersion": V1_TRIGGER_SCHEMA_VERSION, "engineVersion": V1_TRIGGER_ENGINE_VERSION,
        "stateId": V1_STATE_ID, "stateVersion": V1_STATE_VERSION, "stateSpecHash": V1_STATE_SPEC_HASH,
        "datasetId": DATASET, "lifecycleId": LIFECYCLE, "symbol": SYMBOL, "sourceDirection": "LONG",
        "entryTimeMs": ENTRY, "entryPrice": 100.0,
        "pathSnapshotId": build_path_snapshot_id(LIFECYCLE, TSTAR),
        "v1FirstTouchAnalysisTimeMs": TSTAR, "minutesSinceEntry": 30,
        "sourceStage4ArtifactSha256": "a"*64, "sourceStage5ArtifactSha256": "b"*64,
        "requiredFeatureQuality": "COMPLETE", "triggerStatus": "TRIGGERED",
    }
    import hashlib
    event["canonicalV1DecisionId"] = hashlib.sha256(
        f"{DATASET}|{LIFECYCLE}|{V1_STATE_ID}|{V1_STATE_VERSION}|{event['pathSnapshotId']}|{TSTAR}".encode()
    ).hexdigest()
    validate_v1_trigger_record(event)
    return event


def one_minute_rows():
    rows=[]; price=101.2
    for i in range(15):
        open_time=TSTAR+i*MINUTE_MS
        open_price=price
        delta=(0.04 if i < 5 else -0.02 if i < 10 else 0.03)
        close=open_price+delta
        high=max(open_price,close)+0.01
        low=min(open_price,close)-0.01
        quote=1000.0+i
        buy=quote*(0.55 if i%2==0 else 0.48)
        rows.append([open_time, str(open_price), str(high), str(low), str(close), "10", open_time+MINUTE_MS-1, str(quote), 10+i, "5", str(buy)])
        price=close
    return rows


def universal_rows_from_1m(raw):
    seed=running_seed(); rows=[{
        "lifecycleId":LIFECYCLE,"symbol":SYMBOL,"sourceDirection":"LONG","entryTimeMs":ENTRY,"entryPrice":100.0,
        "analysisTimeMs":TSTAR,"analysisPrice":101.2,"runningState":copy.deepcopy(seed),
        "cumulativeSignedTakerFlowQuoteSinceEntry":1000.0,
        "latestKnown15mContext":{"openInterestValueLatest":123.0,"openInterestLatestTimestamp":TSTAR},
        "qualityByFamily":{"price5m":"COMPLETE","oi":"COMPLETE"},"closed5mBar":None,
    }]
    state=copy.deepcopy(seed)
    for block in range(3):
        candles=[Closed1mCandle.from_raw(x) for x in raw[block*5:(block+1)*5]]
        boundary=TSTAR+(block+1)*5*MINUTE_MS
        agg={"openTimeMs":candles[0].open_time_ms,"closeTimeMs":boundary,"high":max(c.high for c in candles),"low":min(c.low for c in candles)}
        state, current, _=advance_running_state(state,entry_time_ms=ENTRY,entry_price=100.0,analysis_time_ms=boundary,analysis_price=candles[-1].close,latest_closed_15m_bar=agg,interval_minutes=5)
        state=copy.deepcopy(state); state["extremaSemantics"]="EXACT_PATH_EXTREMA"
        rows.append({
            "lifecycleId":LIFECYCLE,"symbol":SYMBOL,"sourceDirection":"LONG","entryTimeMs":ENTRY,"entryPrice":100.0,
            "analysisTimeMs":boundary,"analysisPrice":candles[-1].close,"runningState":state,
            "cumulativeSignedTakerFlowQuoteSinceEntry":1000.0,
            "latestKnown15mContext":{"openInterestValueLatest":123.0,"openInterestLatestTimestamp":TSTAR},
            "qualityByFamily":{"price5m":"COMPLETE","oi":"COMPLETE"},
            "closed5mBar":{"open":candles[0].open,"close":candles[-1].close,"high":max(c.high for c in candles),"low":min(c.low for c in candles)},
        })
    return rows


def market_rows():
    return [{
        "datasetId":DATASET,"analysisTimeMs":TSTAR,"featureCutoffTimeMs":TSTAR,
        "marketContextRowId":market_context_row_id(DATASET,TSTAR),
        "activeSymbols":100,"volumeCandidateSymbols":10,"phase1PassedSymbols":3,
        "candidateCrowdingRatePct":3.0,"qualityByFamily":{"scannerCounts":"COMPLETE"},"dataQuality":"COMPLETE",
    }]


def micro_inputs(raw=None):
    raw=one_minute_rows() if raw is None else raw
    urows=universal_rows_from_1m(raw)
    srow=stage5_row(TSTAR,status="trigger",delta_available=True)
    srow["runningState"]=copy.deepcopy(running_seed())
    def provider(symbol,start,end,as_of):
        provider.calls.append((symbol,start,end,as_of)); return copy.deepcopy(raw)
    provider.calls=[]
    return [trigger_event()],[srow],urows,market_rows(),provider


class Phase4V1TriggerAmendmentsTest(unittest.TestCase):
    def test_a1_tri_state_and_exact_first_touch(self):
        false=stage5_row(ENTRY,status="false",delta_available=False)
        unknown=stage5_row(ENTRY+15*MINUTE_MS,status="trigger",delta_available=False)
        trigger=stage5_row(TSTAR,status="trigger",delta_available=True)
        self.assertEqual(evaluate_v1_stage5_row(false),NOT_TRIGGERED)
        self.assertEqual(evaluate_v1_stage5_row(unknown),NOT_EVALUABLE)
        self.assertEqual(evaluate_v1_stage5_row(trigger),TRIGGERED)

        stage5=[]
        for t in repo().all()[0].plan.planned_snapshot_times_ms:
            stage5.append(stage5_row(t,status="trigger" if t==TSTAR else "false",delta_available=t>=TSTAR))
        stage4=[{"lifecycleId":LIFECYCLE,"symbol":SYMBOL,"sourceDirection":"LONG","entryTimeMs":ENTRY,"entryPrice":100.0,"analysisTimeMs":ENTRY}]
        universal=copy.deepcopy(stage4)
        events,meta=build_v1_first_touch_events(repository=repo(),stage4_rows=stage4,stage5_rows=stage5,universal_rows=universal,dataset_id=DATASET,source_stage4_sha="a"*64,source_stage5_sha="b"*64)
        self.assertEqual(len(events),1); self.assertEqual(events[0]["v1FirstTouchAnalysisTimeMs"],TSTAR)
        self.assertEqual(meta["v1ExactTriggeredLifecycleIds"],[LIFECYCLE])

        stage5[1]=stage5_row(ENTRY+15*MINUTE_MS,status="trigger",delta_available=False)
        events,meta=build_v1_first_touch_events(repository=repo(),stage4_rows=stage4,stage5_rows=stage5,universal_rows=universal,dataset_id=DATASET,source_stage4_sha="a"*64,source_stage5_sha="b"*64)
        self.assertEqual(events,[]); self.assertEqual(meta["v1FirstTouchUnresolvedLifecycleIds"],[LIFECYCLE])

    def test_a2_trigger_artifact_is_event_only_by_contract(self):
        event=trigger_event()
        validate_v1_trigger_record(event)
        bad=copy.deepcopy(event); bad["triggerStatus"]="NOT_TRIGGERED"
        with self.assertRaises(ValueError): validate_v1_trigger_record(bad)


class Phase4MicroBurstAmendmentsTest(unittest.TestCase):
    def build(self, raw=None):
        triggers,srows,urows,mrows,provider=micro_inputs(raw)
        rows,meta=build_v1_micro_rows(trigger_rows=triggers,stage5_rows=srows,universal_rows=urows,market_context_rows=mrows,provider=provider,as_of_time_ms=TSTAR+20*MINUTE_MS,source_stage5_sha="b"*64,source_trigger_sha="c"*64,source_universal_sha="d"*64)
        return rows,meta,provider,urows

    def test_exact_15_rows_a3_cadence_neutral_bridge_and_a5_provider_window(self):
        rows,meta,provider,_=self.build()
        self.assertEqual(len(rows),15)
        self.assertEqual([r["minutesSinceV1Touch"] for r in rows],list(range(1,16)))
        self.assertEqual([r["analysisTimeMs"] for r in rows],[TSTAR+i*MINUTE_MS for i in range(1,16)])
        self.assertEqual(provider.calls[0][1:3],(TSTAR,TSTAR+15*MINUTE_MS))
        self.assertEqual(meta["burstRequiredEndMsByLifecycle"][LIFECYCLE],TSTAR+15*MINUTE_MS)
        for row in rows:
            self.assertNotIn("barsSinceRunningPeak",row["runningState"])
            self.assertNotIn("barsSinceRunningTrough",row["runningState"])
            self.assertEqual(row["runningState"]["minutesSincePeak"],(row["analysisTimeMs"]-row["runningState"]["runningPeakObservedAtMs"])//MINUTE_MS)

        universal_by_time = {r["analysisTimeMs"]: r for r in self.build()[3]}
        for minute in (5, 10, 15):
            micro = rows[minute - 1]["runningState"]
            universal = universal_by_time[TSTAR + minute * MINUTE_MS]["runningState"]
            for field in ("runningMfePct", "runningMaePct", "runningPeakPrice", "runningTroughPrice"):
                self.assertAlmostEqual(micro[field], universal[field], places=9)

    def test_a4_cross_resolution_ohlc_mismatch_is_hard_failure(self):
        raw=one_minute_rows(); universal=universal_rows_from_1m(raw)
        tampered=copy.deepcopy(raw); tampered[2][2]=str(float(tampered[2][2])+1.0)
        trigger=trigger_event(); srow=stage5_row(TSTAR,status="trigger",delta_available=True); srow["runningState"]=copy.deepcopy(running_seed())
        with self.assertRaisesRegex(V1MicroBurstError,"CROSS_RESOLUTION_1M_5M_OHLC_MISMATCH"):
            build_v1_micro_rows(trigger_rows=[trigger],stage5_rows=[srow],universal_rows=universal,market_context_rows=market_rows(),provider=lambda *args: tampered,as_of_time_ms=TSTAR+20*MINUTE_MS,source_stage5_sha="b"*64,source_trigger_sha="c"*64,source_universal_sha="d"*64)

    def test_missing_bar_keeps_scheduled_row_and_history_incomplete_forever(self):
        raw=one_minute_rows(); del raw[3]
        # Universal reference must come from untampered complete source; blocks with the missing 1m are skipped for OHLC parity.
        triggers,srows,urows,mrows,provider=micro_inputs(one_minute_rows())
        provider=lambda *args: copy.deepcopy(raw)
        rows,_=build_v1_micro_rows(trigger_rows=triggers,stage5_rows=srows,universal_rows=urows,market_context_rows=mrows,provider=provider,as_of_time_ms=TSTAR+20*MINUTE_MS,source_stage5_sha="b"*64,source_trigger_sha="c"*64,source_universal_sha="d"*64)
        self.assertIsNone(rows[3]["closed1mBar"])
        self.assertFalse(rows[3]["runningState"]["runningStateHistoryComplete"])
        self.assertTrue(all(not r["runningState"]["runningStateHistoryComplete"] for r in rows[3:]))

    def test_future_candle_mutation_does_not_change_earlier_rows(self):
        first,_,_,_=self.build()
        raw=one_minute_rows(); raw[10][4]=str(float(raw[10][4])+0.2); raw[10][2]=str(max(float(raw[10][2]),float(raw[10][4])+0.01))
        # Build the matching Universal source from the same mutated raw path so cross-resolution integrity remains valid.
        triggers,srows,_,mrows,provider=micro_inputs(raw)
        second,_=build_v1_micro_rows(trigger_rows=triggers,stage5_rows=srows,universal_rows=universal_rows_from_1m(raw),market_context_rows=mrows,provider=provider,as_of_time_ms=TSTAR+20*MINUTE_MS,source_stage5_sha="b"*64,source_trigger_sha="c"*64,source_universal_sha="d"*64)
        self.assertEqual(first[:10],second[:10])

    def test_a7_versions_frozen_and_phase3_style_future_fields_absent(self):
        rows,_,_,_=self.build()
        for row in rows:
            self.assertEqual(row["schemaVersion"],V1_MICRO_SCHEMA_VERSION)
            self.assertEqual(row["engineVersion"],V1_MICRO_ENGINE_VERSION)
            self.assertEqual(row["stateVersion"],V1_STATE_VERSION)
            self.assertEqual(row["stateSpecHash"],V1_STATE_SPEC_HASH)
            self.assertFalse(any(key.startswith(("future","remaining","final","preTouch","postTouch","peakLock")) for key in row))

    def test_b1_forbidden_field_guard_is_case_insensitive_and_recursive(self):
        variants = (
            "PeakLockOutcome", "peakLockOutcome", "PEAKLOCKOUTCOME",
            "FinalMFE", "RemainingMFE", "FuturePeak", "PostTouchNewPeak",
            "PreTouchObservationCount", "EventualRecovery",
        )
        for key in variants:
            with self.subTest(key=key, location="root"):
                self.assertTrue(_forbidden_paths({key: 1}))
            with self.subTest(key=key, location="runningState"):
                self.assertTrue(_forbidden_paths({"runningState": {key: 1}}))
            with self.subTest(key=key, location="deep"):
                self.assertTrue(_forbidden_paths({"nested": {"deep": {key: 1}}}))
        rows,_,_,_=self.build()
        bad=copy.deepcopy(rows[0])
        bad["runningState"]["PeakLockOutcome"]={"touch":True}
        with self.assertRaisesRegex(ValueError,"future/evaluation leakage"):
            validate_v1_micro_row(bad)

    def test_close_timestamp_normalization(self):
        raw=one_minute_rows()[0]
        a=Closed1mCandle.from_raw(raw)
        b=copy.deepcopy(raw); b[6]=b[0]+MINUTE_MS
        self.assertEqual(a.close_boundary_ms,Closed1mCandle.from_raw(b).close_boundary_ms)
        b[6]+=1
        with self.assertRaises(ValueError): Closed1mCandle.from_raw(b)

    def test_a6_market_context_dependency_must_be_materialized_and_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with self.assertRaisesRegex(V1MicroBurstError,"DEPENDENCY_MISSING"):
                _load_market_context_dependency(root,DATASET)
            out=root/'research_market_context'; out.mkdir()
            row=market_rows()[0]
            path=out/'market_context_summary.jsonl'; path.write_text(json.dumps(row,sort_keys=True,separators=(",",":"))+"\n")
            import hashlib
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            (out/'manifest.json').write_text(json.dumps({"canonicalMarketContextSchemaVersion":"1.0","status":"COMPLETE","marketContextSummarySha256":sha}))
            rows,manifest=_load_market_context_dependency(root,DATASET)
            self.assertEqual(rows[0]["marketContextRowId"],row["marketContextRowId"])
            self.assertEqual(manifest["status"],"COMPLETE")


class Phase4DurableRevalidationTest(unittest.TestCase):
    @staticmethod
    def _write_source_placeholders(root: Path):
        (root / FEATURE_PATH_FILENAME).write_text("stage4-source\n", encoding="utf-8")
        (root / MARKET_STRUCTURE_RAW_FILENAME).write_text("stage4-raw\n", encoding="utf-8")
        (root / DERIVED_PATH_FILENAME).write_text("stage5-source\n", encoding="utf-8")
        upath = root / UNIVERSAL_5M_PATH_RELATIVE
        upath.parent.mkdir(parents=True, exist_ok=True)
        upath.write_text("universal-source\n", encoding="utf-8")

    @staticmethod
    def _stage5_full():
        values = []
        for t in repo().all()[0].plan.planned_snapshot_times_ms:
            values.append(stage5_row(t, status="trigger" if t == TSTAR else "false", delta_available=t >= TSTAR))
        values[2]["runningState"] = copy.deepcopy(running_seed())
        return values

    def test_trigger_durable_reread_and_coordinated_row_summary_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "run_metadata.json").write_text(json.dumps({"datasetId": DATASET}), encoding="utf-8")
            PostEntryTrackerStateStore(root / "post_entry_tracker_state.json").save(repo())
            self._write_source_placeholders(root)
            stage4 = [{"lifecycleId":LIFECYCLE,"symbol":SYMBOL,"sourceDirection":"LONG","entryTimeMs":ENTRY,"entryPrice":100.0,"analysisTimeMs":ENTRY}]
            stage5 = self._stage5_full()
            universal = copy.deepcopy(stage4)
            stage4_sha = logical_artifact_sha256(root / FEATURE_PATH_FILENAME)
            stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
            events, metadata = build_v1_first_touch_events(
                repository=repo(), stage4_rows=stage4, stage5_rows=stage5, universal_rows=universal,
                dataset_id=DATASET, source_stage4_sha=stage4_sha, source_stage5_sha=stage5_sha,
            )
            V1TriggerArtifactStore(root / V1_TRIGGER_FILENAME).append_many(events)
            summary = v1mod._summary(root=root, events=events, metadata=metadata, dataset_id=DATASET,
                                     source_stage4_sha=stage4_sha, source_stage5_sha=stage5_sha)
            (root / V1_TRIGGER_SUMMARY_FILENAME).write_text(json.dumps(summary, sort_keys=True, separators=(",",":")), encoding="utf-8")
            patches = (
                patch.object(v1mod, "load_and_validate_stage4_inputs", return_value=(stage4, {})),
                patch.object(v1mod, "load_and_validate_stage5_outputs", return_value=(stage5, {})),
                patch.object(v1mod, "load_and_validate_universal_5m_outputs", return_value=(universal, {})),
            )
            for ctx in patches: ctx.start()
            try:
                durable, _ = load_and_validate_v1_trigger_outputs(root)
                self.assertEqual(durable, events)
                tampered = copy.deepcopy(events)
                tampered[0]["symbol"] = "WRONGUSDT"
                (root / V1_TRIGGER_FILENAME).write_text("\n".join(json.dumps(r, sort_keys=True, separators=(",",":")) for r in tampered)+"\n", encoding="utf-8")
                rebound = dict(summary)
                rebound["triggerArtifactSha256"] = logical_artifact_sha256(root / V1_TRIGGER_FILENAME)
                (root / V1_TRIGGER_SUMMARY_FILENAME).write_text(json.dumps(rebound, sort_keys=True, separators=(",",":")), encoding="utf-8")
                with self.assertRaisesRegex(Exception, "authoritative Stage5 first-touch"):
                    load_and_validate_v1_trigger_outputs(root)
            finally:
                for ctx in reversed(patches): ctx.stop()

    def test_micro_durable_reread_and_coordinated_row_summary_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_source_placeholders(root)
            event = trigger_event()
            V1TriggerArtifactStore(root / V1_TRIGGER_FILENAME).append_many([event])
            trigger_sha = logical_artifact_sha256(root / V1_TRIGGER_FILENAME)
            stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
            universal_sha = logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE)
            raw = one_minute_rows()
            urows = universal_rows_from_1m(raw)
            srow = stage5_row(TSTAR, status="trigger", delta_available=True)
            srow["runningState"] = copy.deepcopy(running_seed())
            out = root / "research_market_context"; out.mkdir()
            mrows = market_rows()
            mpath = out / "market_context_summary.jsonl"
            mpath.write_text("\n".join(json.dumps(r, sort_keys=True, separators=(",",":")) for r in mrows)+"\n", encoding="utf-8")
            msha = logical_artifact_sha256(mpath)
            mmanifest = {"canonicalMarketContextSchemaVersion":"1.0","status":"COMPLETE","marketContextSummarySha256":msha}
            (out / "manifest.json").write_text(json.dumps(mmanifest), encoding="utf-8")
            def provider(*args): return copy.deepcopy(raw)
            rows, metadata = build_v1_micro_rows(
                trigger_rows=[event], stage5_rows=[srow], universal_rows=urows, market_context_rows=mrows,
                provider=provider, as_of_time_ms=TSTAR+20*MINUTE_MS,
                source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha, source_universal_sha=universal_sha,
            )
            store = V1Micro1mArtifactStore(root / V1_MICRO_PATH_RELATIVE)
            store.append_many(rows)
            trigger_summary = {
                "datasetId":DATASET,"totalCanonicalLifecycles":1,
                "v1ExactTriggeredLifecycleCount":1,"v1NeverTriggeredCompleteLifecycleCount":0,
                "v1FirstTouchUnresolvedLifecycleCount":0,"v1EvaluationIncompleteLifecycleCount":0,
                "v1ExactTriggeredLifecycleIds":[LIFECYCLE],
            }
            summary = burstmod._summary(root=root, rows=rows, trigger_summary=trigger_summary, metadata=metadata,
                                        source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha,
                                        source_universal_sha=universal_sha, market_context_manifest=mmanifest)
            spath = root / V1_MICRO_SUMMARY_RELATIVE
            spath.write_text(json.dumps(summary, sort_keys=True, separators=(",",":")), encoding="utf-8")
            patches = (
                patch.object(burstmod, "load_and_validate_v1_trigger_outputs", return_value=([event], trigger_summary)),
                patch.object(burstmod, "load_and_validate_stage5_outputs", return_value=([srow], {})),
                patch.object(burstmod, "load_and_validate_universal_5m_outputs", return_value=(urows, {})),
            )
            for ctx in patches: ctx.start()
            try:
                durable, _ = load_and_validate_v1_micro_1m_outputs(root)
                self.assertEqual(durable, rows)
                ppath = root / V1_MICRO_PATH_RELATIVE

                def persist_with_rebound(tampered_rows):
                    ppath.write_text(
                        "\n".join(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in tampered_rows) + "\n",
                        encoding="utf-8",
                    )
                    rebound = dict(summary)
                    rebound["micro1mArtifactSha256"] = logical_artifact_sha256(ppath)
                    spath.write_text(json.dumps(rebound, sort_keys=True, separators=(",", ":")), encoding="utf-8")

                def set_running(row, field, value):
                    row["runningState"][field] = value

                scenarios = (
                    ("marketPhase", 0, lambda r: r.__setitem__("marketPhase", "FAILED")),
                    ("oiValueLatest", 0, lambda r: r.__setitem__("oiValueLatest", 999.0)),
                    ("oiObservedAtMs", 1, lambda r: r.__setitem__("oiObservedAtMs", TSTAR - MINUTE_MS)),
                    ("oiAgeMinutes", 1, lambda r: r.__setitem__("oiAgeMinutes", 999.0)),
                    ("oiQuality", 1, lambda r: r.__setitem__("oiQuality", "PARTIAL")),
                    ("v1TriggerPathSnapshotId", 2, lambda r: r.__setitem__("v1TriggerPathSnapshotId", "WRONG-PATH-SNAPSHOT")),
                    ("analysisPrice", 2, lambda r: r.__setitem__("analysisPrice", float(r["analysisPrice"]) + 0.01)),
                    ("currentReturnPct", 2, lambda r: r.__setitem__("currentReturnPct", float(r["currentReturnPct"]) + 0.01)),
                    ("return1mPct", 2, lambda r: r.__setitem__("return1mPct", 123.456)),
                    ("return3mPct", 3, lambda r: r.__setitem__("return3mPct", 123.456)),
                    ("return5mPct", 5, lambda r: r.__setitem__("return5mPct", 123.456)),
                    ("takerBuyShare1mPct", 2, lambda r: r.__setitem__("takerBuyShare1mPct", 1.0)),
                    ("signedTakerFlow1mQuote", 2, lambda r: r.__setitem__("signedTakerFlow1mQuote", 1.0)),
                    ("cumulativeSignedTakerFlowQuoteSinceBurst", 2, lambda r: r.__setitem__("cumulativeSignedTakerFlowQuoteSinceBurst", 1.0)),
                    ("cumulativeSignedTakerFlowQuoteSinceEntry", 2, lambda r: r.__setitem__("cumulativeSignedTakerFlowQuoteSinceEntry", 1.0)),
                    ("marketPhaseAgeMinutes", 2, lambda r: r.__setitem__("marketPhaseAgeMinutes", 999.0)),
                    ("marketPhaseQuality", 2, lambda r: r.__setitem__("marketPhaseQuality", "PARTIAL")),
                    ("marketContextAgeMinutes", 2, lambda r: r.__setitem__("marketContextAgeMinutes", 999.0)),
                    ("marketContextRowId", 2, lambda r: r.__setitem__("marketContextRowId", "WRONG-CONTEXT-ID")),
                    ("marketContextQuality", 2, lambda r: r.__setitem__("marketContextQuality", "PARTIAL")),
                    ("runningMfePct@T+1", 0, lambda r: set_running(r, "runningMfePct", float(r["runningState"]["runningMfePct"]) + 0.1)),
                    ("runningMaePct@T+2", 1, lambda r: set_running(r, "runningMaePct", float(r["runningState"]["runningMaePct"]) - 0.1)),
                    ("runningPeakPrice", 2, lambda r: set_running(r, "runningPeakPrice", float(r["runningState"]["runningPeakPrice"]) + 0.1)),
                    ("runningTroughPrice", 2, lambda r: set_running(r, "runningTroughPrice", float(r["runningState"]["runningTroughPrice"]) - 0.1)),
                    ("qualityByFamily", 2, lambda r: r["qualityByFamily"].__setitem__("marketPhase", "PARTIAL")),
                    ("qualityReasons", 2, lambda r: r["qualityReasons"].append("TAMPERED_REASON")),
                    ("missingFeatures", 2, lambda r: r["missingFeatures"].append("tamperedFeature")),
                )
                for name, index, mutate in scenarios:
                    with self.subTest(field=name):
                        tampered = copy.deepcopy(rows)
                        mutate(tampered[index])
                        persist_with_rebound(tampered)
                        with self.assertRaises(Exception):
                            load_and_validate_v1_micro_1m_outputs(root)

                # B1: coordinated all-row future-field injection plus rebound
                # summary must still be rejected by the official loader.
                tampered = copy.deepcopy(rows)
                for row in tampered:
                    row["runningState"]["PeakLockOutcome"] = {"touch": True}
                persist_with_rebound(tampered)
                with self.assertRaises(Exception):
                    load_and_validate_v1_micro_1m_outputs(root)

                # Restore the correct durable artifact and prove full semantic
                # re-projection succeeds before and after Phase0 sealing.
                persist_with_rebound(rows)
                plain, _ = load_and_validate_v1_micro_1m_outputs(root)
                self.assertEqual(plain, rows)
                seal_completed_run_artifacts(root)
                self.assertFalse(ppath.exists())
                self.assertTrue(artifact_exists(ppath))
                sealed, _ = load_and_validate_v1_micro_1m_outputs(root)
                self.assertEqual(sealed, rows)
            finally:
                for ctx in reversed(patches): ctx.stop()


class Phase4ArtifactIntegrationTest(unittest.TestCase):
    def test_trigger_and_micro_paths_use_phase0_sealed_legacy_compatibility(self):
        raw = one_minute_rows()
        triggers, srows, urows, mrows, provider = micro_inputs(raw)
        rows, _ = build_v1_micro_rows(
            trigger_rows=triggers, stage5_rows=srows, universal_rows=urows,
            market_context_rows=mrows, provider=provider,
            as_of_time_ms=TSTAR+20*MINUTE_MS,
            source_stage5_sha="b"*64, source_trigger_sha="c"*64,
            source_universal_sha="d"*64,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trigger_path = root / V1_TRIGGER_FILENAME
            micro_path = root / V1_MICRO_PATH_RELATIVE
            V1TriggerArtifactStore(trigger_path).append_many(triggers)
            V1Micro1mArtifactStore(micro_path).append_many(rows)
            trigger_sha = logical_artifact_sha256(trigger_path)
            micro_sha = logical_artifact_sha256(micro_path)
            seal_completed_run_artifacts(root)
            self.assertFalse(trigger_path.exists())
            self.assertFalse(micro_path.exists())
            self.assertTrue((root / (V1_TRIGGER_FILENAME + ".zst")).exists())
            self.assertTrue(micro_path.with_suffix(micro_path.suffix + ".zst").exists())
            self.assertTrue(artifact_exists(trigger_path))
            self.assertTrue(artifact_exists(micro_path))
            self.assertEqual(V1TriggerArtifactStore(trigger_path).payloads_in_file_order(), triggers)
            self.assertEqual(V1Micro1mArtifactStore(micro_path).payloads_in_file_order(), rows)
            self.assertEqual(logical_artifact_sha256(trigger_path), trigger_sha)
            self.assertEqual(logical_artifact_sha256(micro_path), micro_sha)


class Phase4RequestAccountingTest(unittest.TestCase):
    def test_1m_request_classification_and_exact_provider_open_window(self):
        import main
        metrics=main.RequestMetrics(); old=main.ACTIVE_REQUEST_METRICS
        try:
            main.ACTIVE_REQUEST_METRICS=metrics
            main.record_logical_request('/fapi/v1/klines',{'interval':'1m','startTime':TSTAR})
            snap=metrics.snapshot()
            self.assertEqual(snap['futures1mRequestCount'],1)
            self.assertEqual(snap['futures5mRequestCount'],0)
            self.assertEqual(snap['outcomeRequestCount'],0)
        finally:
            main.ACTIVE_REQUEST_METRICS=old
        extra=one_minute_rows()+[[TSTAR+15*MINUTE_MS,'1','1','1','1','1',TSTAR+16*MINUTE_MS-1,'1',1,'1','1']]
        with patch('main.get_json',return_value=extra) as get_json:
            rows=main.get_v1_micro_1m_klines(SYMBOL,TSTAR,TSTAR+15*MINUTE_MS,TSTAR+20*MINUTE_MS)
        params=get_json.call_args.args[2]
        self.assertEqual(params['startTime'],TSTAR); self.assertEqual(params['endTime'],TSTAR+15*MINUTE_MS-1)
        self.assertEqual(len(rows),15); self.assertTrue(all(r[0] < TSTAR+15*MINUTE_MS for r in rows))


if __name__=='__main__': unittest.main()
