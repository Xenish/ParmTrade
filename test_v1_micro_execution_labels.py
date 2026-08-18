import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artifact_catalog import logical_artifact_sha256, seal_completed_run_artifacts, artifact_exists, _logical_group
from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME
from post_entry_research.universal_5m import UNIVERSAL_5M_PATH_RELATIVE
from post_entry_research.profit_management.v1_state import (
    V1_STATE_ID, V1_STATE_VERSION, V1_STATE_SPEC_HASH,
    V1_TRIGGER_FILENAME,
)
from post_entry_research.profit_management.micro_burst import (
    V1_MICRO_PATH_RELATIVE, build_v1_micro_rows,
)
import post_entry_research.profit_management.micro_labels as labels
from post_entry_research.profit_management.micro_labels import (
    LABEL_PATH_RELATIVE, LABEL_SUMMARY_RELATIVE, POLICY_LABEL_FAMILY,
    POLICY_SPEC_HASH, QUALITY_COMPLETE, QUALITY_PARTIAL,
    TOUCH_INTRABAR_LOW_CROSS, TOUCH_MARKETABLE_AT_OPEN, TOUCH_NO_TOUCH,
    EXIT_HOLD_T240, V1MicroExecutionLabelError, V1MicroExecutionLabelStore,
    build_v1_micro_execution_labels, load_and_validate_v1_micro_execution_label_outputs,
)
from test_v1_micro_1m import (
    DATASET, ENTRY, LIFECYCLE, MINUTE_MS, SYMBOL, TSTAR,
    market_rows, micro_inputs, one_minute_rows, running_seed,
    stage5_row, trigger_event, universal_rows_from_1m,
)


def _phase4_sources(raw=None, *, t_star=TSTAR):
    if t_star == TSTAR:
        raw = one_minute_rows() if raw is None else raw
        triggers, srows, _, mrows, provider = micro_inputs(raw)
        srows[0]["analysisPrice"] = 101.2
        # A missing 1m source interval must not cause a bogus re-bucketing of
        # the independent Universal5m reference. Restore only missing opens in
        # the reference while preserving any explicit OHLC mutations.
        reference_raw = one_minute_rows()
        by_open = {int(row[0]): copy.deepcopy(row) for row in reference_raw}
        for row in raw:
            by_open[int(row[0])] = copy.deepcopy(row)
        urows = universal_rows_from_1m([by_open[t] for t in sorted(by_open)])
        rows, _ = build_v1_micro_rows(
            trigger_rows=triggers, stage5_rows=srows, universal_rows=urows,
            market_context_rows=mrows, provider=provider,
            as_of_time_ms=t_star + 20 * MINUTE_MS,
            source_stage5_sha="b"*64, source_trigger_sha="c"*64,
            source_universal_sha="d"*64,
        )
        return triggers, srows, rows, urows
    raise ValueError("custom tstar uses _t240_sources")


def _extend_universal(trigger, urows, *, touch_boundary=None, gap_open_boundary=None, missing_boundary=None):
    values = copy.deepcopy(urows)
    price = float(values[-1].get("analysisPrice") or 101.45)
    state = copy.deepcopy(values[-1].get("runningState") or running_seed())
    t_star = int(trigger["v1FirstTouchAnalysisTimeMs"])
    end = int(trigger["entryTimeMs"]) + 240 * MINUTE_MS
    for boundary in range(t_star + 20 * MINUTE_MS, end + 1, 5 * MINUTE_MS):
        open_time = boundary - 5 * MINUTE_MS
        if boundary == missing_boundary:
            bar = None
            price_quality = "UNAVAILABLE"
            taker_quality = "UNAVAILABLE"
        else:
            open_price = price
            low = price - 0.05
            close = price
            if boundary == touch_boundary:
                low = 100.90
                close = max(101.05, price - 0.02)
            if boundary == gap_open_boundary:
                open_price = 100.80
                low = 100.70
                close = 100.90
            bar = {
                "openTimeMs": open_time, "rawCloseTimeMs": boundary - 1,
                "closeBoundaryMs": boundary, "open": open_price,
                "high": max(open_price, close) + 0.05, "low": low, "close": close,
                "volume": 10.0, "quoteVolume": 1000.0, "tradeCount": 10,
                "takerBuyBaseVolume": 5.0, "takerBuyQuoteVolume": 520.0,
                "source": "BINANCE_FUTURES_KLINE_5M",
            }
            price = close
            price_quality = "COMPLETE"
            taker_quality = "COMPLETE"
        values.append({
            "lifecycleId": trigger["lifecycleId"], "symbol": trigger["symbol"],
            "sourceDirection": "LONG", "entryTimeMs": trigger["entryTimeMs"],
            "entryPrice": trigger["entryPrice"], "analysisTimeMs": boundary,
            "analysisPrice": None if bar is None else bar["close"],
            "runningState": state,
            "qualityByFamily": {"price5m": price_quality, "taker": taker_quality},
            "closed5mBar": bar,
        })
    return values


def _build(*, raw=None, touch_boundary=None, gap_open_boundary=None, missing_boundary=None):
    triggers, srows, micro, urows = _phase4_sources(raw)
    urows = _extend_universal(
        triggers[0], urows, touch_boundary=touch_boundary,
        gap_open_boundary=gap_open_boundary, missing_boundary=missing_boundary,
    )
    records = build_v1_micro_execution_labels(
        trigger_rows=triggers, stage5_rows=srows, micro_rows=micro, universal_rows=urows,
        source_stage5_sha="b"*64, source_trigger_sha="c"*64,
        source_micro_sha="e"*64, source_universal_sha="d"*64,
    )
    return records[0], triggers, srows, micro, urows


def _trigger_at(t_star):
    trigger = copy.deepcopy(trigger_event())
    trigger["v1FirstTouchAnalysisTimeMs"] = t_star
    trigger["minutesSinceEntry"] = (t_star - ENTRY) // MINUTE_MS
    trigger["pathSnapshotId"] = f"PS-{t_star}"
    trigger["canonicalV1DecisionId"] = hashlib.sha256(
        f"{DATASET}|{LIFECYCLE}|{V1_STATE_ID}|{V1_STATE_VERSION}|{trigger['pathSnapshotId']}|{t_star}".encode()
    ).hexdigest()
    return trigger


def _t240_sources():
    t_star = ENTRY + 240 * MINUTE_MS
    trigger = _trigger_at(t_star)
    state = copy.deepcopy(running_seed())
    stage5 = [{
        "lifecycleId": LIFECYCLE, "symbol": SYMBOL, "sourceDirection": "LONG",
        "entryTimeMs": ENTRY, "entryPrice": 100.0, "analysisTimeMs": t_star,
        "analysisPrice": 101.2, "runningState": state,
    }]
    universal = [{
        "lifecycleId": LIFECYCLE, "symbol": SYMBOL, "sourceDirection": "LONG",
        "entryTimeMs": ENTRY, "entryPrice": 100.0, "analysisTimeMs": t_star,
        "analysisPrice": 101.2, "runningState": copy.deepcopy(state),
        "qualityByFamily": {"price5m": "COMPLETE", "taker": "COMPLETE"},
        "closed5mBar": {"openTimeMs": t_star-5*MINUTE_MS, "rawCloseTimeMs": t_star-1,
                        "closeBoundaryMs": t_star, "open":101.1,"high":101.3,"low":101.0,"close":101.2,
                        "volume":10.0,"quoteVolume":1000.0,"tradeCount":10,"takerBuyBaseVolume":5.0,
                        "takerBuyQuoteVolume":520.0,"source":"BINANCE_FUTURES_KLINE_5M"},
    }]
    micro = []
    for minute in range(1,16):
        boundary=t_star+minute*MINUTE_MS
        micro.append({
            "lifecycleId":LIFECYCLE,"analysisTimeMs":boundary,
            "qualityByFamily":{"price1m":"UNAVAILABLE","taker":"UNAVAILABLE"},
            "closed1mBar":None,
        })
    return trigger, stage5, micro, universal


class Phase5AmendmentsTest(unittest.TestCase):
    def test_frozen_static_peaklock50_exact_price(self):
        row, triggers, srows, micro, urows = _build()
        s8=copy.deepcopy(srows); u8=copy.deepcopy(urows)
        s8[0]["runningState"]["runningMfePct"] = 8.0
        s8[0]["analysisPrice"] = 105.0
        next(x for x in u8 if x["analysisTimeMs"] == TSTAR)["analysisPrice"] = 105.0
        record=build_v1_micro_execution_labels(
            trigger_rows=triggers,stage5_rows=s8,micro_rows=micro,universal_rows=u8,
            source_stage5_sha="b"*64,source_trigger_sha="c"*64,source_micro_sha="e"*64,source_universal_sha="d"*64,
        )[0]
        self.assertAlmostEqual(record["staticPeakLock50"]["lockedReturnPct"],4.0)
        self.assertAlmostEqual(record["staticPeakLock50"]["protectionPrice"],104.0)

    def test_a1_full_hybrid_pre_touch_counts(self):
        # Touch in second post-burst 5m interval: [T*+20,T*+25).
        row, *_ = _build(touch_boundary=TSTAR + 25 * MINUTE_MS)
        touch = row["staticPeakLock50"]["touch"]
        self.assertTrue(touch["touch"])
        self.assertEqual(touch["firstTouchResolution"], "5m")
        self.assertEqual(touch["touchMode"], TOUCH_INTRABAR_LOW_CROSS)
        self.assertEqual(row["preTouchObservationCount"], 16)
        self.assertEqual(row["preTouchMicroObservationCount"], 15)
        self.assertEqual(row["preTouchCompletePriceObservationCount"], 16)
        self.assertEqual(row["preTouchCompleteFlowObservationCount"], 16)

        # Gap-open at first post-burst 5m open T*+15 uses strict-before: T*+15 micro close is excluded.
        gap, *_ = _build(gap_open_boundary=TSTAR + 20 * MINUTE_MS)
        self.assertEqual(gap["staticPeakLock50"]["touch"]["touchMode"], TOUCH_MARKETABLE_AT_OPEN)
        self.assertEqual(gap["preTouchObservationCount"], 14)
        self.assertEqual(gap["preTouchMicroObservationCount"], 14)

    def test_a1_micro_off_by_one_and_gap_prefix_semantics(self):
        raw = one_minute_rows(); raw[2][3] = "100.90"
        row, *_ = _build(raw=raw)
        self.assertEqual(row["staticPeakLock50"]["touch"]["firstTouchResolution"], "1m")
        self.assertEqual(row["preTouchObservationCount"], 2)
        self.assertEqual(row["preTouchMicroObservationCount"], 2)

        raw = one_minute_rows(); raw[0][3] = "100.90"
        first, *_ = _build(raw=raw)
        self.assertEqual(first["preTouchObservationCount"], 0)

        raw = one_minute_rows(); raw[2][3] = "100.90"; del raw[0]
        unresolved, *_ = _build(raw=raw)
        self.assertEqual(unresolved["staticPeakLock50"]["touch"]["quality"], QUALITY_PARTIAL)
        self.assertIsNone(unresolved["preTouchObservationCount"])
        self.assertIsNone(unresolved["preTouchCompleteFlowObservationCount"])

    def test_a2_trigger_grid_invariant(self):
        row, triggers, srows, micro, urows = _build()
        bad = copy.deepcopy(triggers[0])
        bad["v1FirstTouchAnalysisTimeMs"] = ENTRY + 235 * MINUTE_MS
        with self.assertRaisesRegex(V1MicroExecutionLabelError, "TRIGGER_GRID"):
            build_v1_micro_execution_labels(
                trigger_rows=[bad], stage5_rows=srows, micro_rows=micro, universal_rows=urows,
                source_stage5_sha="b"*64, source_trigger_sha="c"*64,
                source_micro_sha="e"*64, source_universal_sha="d"*64,
            )

    def test_a3_decision_and_activation_clocks_are_explicit(self):
        row, *_ = _build()
        self.assertEqual(row["decisionTimeMs"], TSTAR)
        self.assertEqual(row["effectiveSourceBarOpenTimeMs"], TSTAR)
        self.assertEqual(row["staticPeakLock50"]["touch"]["touchMode"], TOUCH_NO_TOUCH)

    def test_a4_decision_price_and_protection_integrity(self):
        row, triggers, srows, micro, urows = _build()
        self.assertAlmostEqual(row["staticPeakLock50"]["lockedReturnPct"], 1.0)
        self.assertAlmostEqual(row["staticPeakLock50"]["protectionPrice"], 101.0)
        self.assertLess(row["staticPeakLock50"]["protectionPrice"], row["decisionAnalysisPrice"])

        mismatch = copy.deepcopy(urows)
        next(x for x in mismatch if x["analysisTimeMs"] == TSTAR)["analysisPrice"] += 0.1
        with self.assertRaisesRegex(V1MicroExecutionLabelError, "DECISION_PRICE_SOURCE_MISMATCH"):
            build_v1_micro_execution_labels(
                trigger_rows=triggers, stage5_rows=srows, micro_rows=micro, universal_rows=mismatch,
                source_stage5_sha="b"*64, source_trigger_sha="c"*64,
                source_micro_sha="e"*64, source_universal_sha="d"*64,
            )

        s_bad = copy.deepcopy(srows); u_bad = copy.deepcopy(urows)
        s_bad[0]["analysisPrice"] = 100.5
        next(x for x in u_bad if x["analysisTimeMs"] == TSTAR)["analysisPrice"] = 100.5
        with self.assertRaisesRegex(V1MicroExecutionLabelError, "PROTECTION_ALREADY_MARKETABLE"):
            build_v1_micro_execution_labels(
                trigger_rows=triggers, stage5_rows=s_bad, micro_rows=micro, universal_rows=u_bad,
                source_stage5_sha="b"*64, source_trigger_sha="c"*64,
                source_micro_sha="e"*64, source_universal_sha="d"*64,
            )

    def test_a5_t240_zero_window_exact_freeze(self):
        trigger, stage5, micro, universal = _t240_sources()
        row = build_v1_micro_execution_labels(
            trigger_rows=[trigger], stage5_rows=stage5, micro_rows=micro, universal_rows=universal,
            source_stage5_sha="b"*64, source_trigger_sha="c"*64,
            source_micro_sha="e"*64, source_universal_sha="d"*64,
        )[0]
        self.assertEqual(row["expectedSourceIntervalCount"], 0)
        self.assertEqual(row["observedSourceIntervalCount"], 0)
        touch=row["staticPeakLock50"]["touch"]
        self.assertEqual(touch["quality"], QUALITY_COMPLETE); self.assertFalse(touch["touch"])
        for key in ("preTouchObservationCount","preTouchMicroObservationCount","preTouchCompletePriceObservationCount","preTouchCompleteFlowObservationCount"):
            self.assertEqual(row[key],0)
        rem=row["remainingFromV1Decision"]
        self.assertEqual(rem["longMfePct"],0.0); self.assertEqual(rem["longMaePct"],0.0); self.assertEqual(rem["closeReturnPct"],0.0)
        outcome=row["staticPolicyOutcome"]
        self.assertEqual(outcome["quality"],QUALITY_COMPLETE)
        self.assertEqual(outcome["exitReason"],EXIT_HOLD_T240)
        self.assertAlmostEqual(outcome["grossReturnPct"],1.2)


    def test_m1_hold_to_t240_entry_return_persisted_and_separated_from_decision_return(self):
        row, *_ = _build()
        self.assertIn("holdToT240EntryReturnPct", row)
        self.assertEqual(row["holdToT240Endpoint"]["quality"], QUALITY_COMPLETE)
        self.assertAlmostEqual(
            row["holdToT240EntryReturnPct"],
            row["holdToT240Endpoint"]["grossReturnPct"],
        )
        endpoint_price = row["holdToT240Endpoint"]["price"]
        expected_entry_return = 100.0 * (endpoint_price / row["entryPrice"] - 1.0)
        expected_decision_return = 100.0 * (endpoint_price / row["decisionAnalysisPrice"] - 1.0)
        self.assertAlmostEqual(row["holdToT240EntryReturnPct"], expected_entry_return)
        self.assertAlmostEqual(row["remainingFromV1Decision"]["closeReturnPct"], expected_decision_return)
        self.assertNotAlmostEqual(
            row["holdToT240EntryReturnPct"],
            row["remainingFromV1Decision"]["closeReturnPct"],
        )

    def test_m1_missing_t240_endpoint_keeps_scalar_null(self):
        row, *_ = _build(missing_boundary=ENTRY + 240 * MINUTE_MS)
        self.assertEqual(row["holdToT240Endpoint"]["quality"], QUALITY_PARTIAL)
        self.assertIsNone(row["holdToT240Endpoint"]["grossReturnPct"])
        self.assertIsNone(row["holdToT240EntryReturnPct"])

    def test_m1_t240_zero_window_preserves_entry_relative_comparator(self):
        trigger, stage5, micro, universal = _t240_sources()
        stage5[0]["analysisPrice"] = 105.0
        universal[0]["analysisPrice"] = 105.0
        universal[0]["closed5mBar"]["close"] = 105.0
        row = build_v1_micro_execution_labels(
            trigger_rows=[trigger], stage5_rows=stage5, micro_rows=micro, universal_rows=universal,
            source_stage5_sha="b"*64, source_trigger_sha="c"*64,
            source_micro_sha="e"*64, source_universal_sha="d"*64,
        )[0]
        self.assertEqual(row["remainingFromV1Decision"]["closeReturnPct"], 0.0)
        self.assertAlmostEqual(row["holdToT240EntryReturnPct"], 5.0)
        self.assertAlmostEqual(row["holdToT240Endpoint"]["grossReturnPct"], 5.0)
        self.assertEqual(row["staticPolicyOutcome"]["exitReason"], EXIT_HOLD_T240)
        self.assertAlmostEqual(row["staticPolicyOutcome"]["grossReturnPct"], 5.0)

    def test_m1_validator_requires_type_and_endpoint_parity(self):
        row, *_ = _build()
        missing = copy.deepcopy(row)
        del missing["holdToT240EntryReturnPct"]
        with self.assertRaisesRegex(ValueError, "top-level contract"):
            labels.validate_v1_micro_execution_label_record(missing)

        wrong_type = copy.deepcopy(row)
        wrong_type["holdToT240EntryReturnPct"] = "5.0"
        with self.assertRaisesRegex(ValueError, "finite numeric"):
            labels.validate_v1_micro_execution_label_record(wrong_type)

        inconsistent = copy.deepcopy(row)
        inconsistent["holdToT240EntryReturnPct"] += 1.0
        with self.assertRaisesRegex(ValueError, "endpoint gross return"):
            labels.validate_v1_micro_execution_label_record(inconsistent)

    def test_static_policy_outcome_and_quality_are_explicit(self):
        row, *_ = _build(touch_boundary=TSTAR+25*MINUTE_MS)
        outcome=row["staticPolicyOutcome"]
        self.assertEqual(set(outcome),{"quality","exitReason","exitObservedAtMs","executionPrice","grossReturnPct","touchMode"})
        self.assertEqual(outcome["quality"],QUALITY_COMPLETE)
        self.assertEqual(outcome["exitReason"],labels.EXIT_PROTECTION_STOP)
        self.assertAlmostEqual(outcome["executionPrice"],101.0)
        self.assertAlmostEqual(outcome["grossReturnPct"],1.0)

    def test_gap_after_exact_touch_preserves_touch_but_gap_before_touch_unresolved(self):
        raw=one_minute_rows(); raw[0][3]="100.90"; del raw[8]
        row, *_ = _build(raw=raw)
        self.assertTrue(row["staticPeakLock50"]["touch"]["touch"])
        self.assertEqual(row["staticPeakLock50"]["touch"]["quality"],QUALITY_COMPLETE)

        row, *_ = _build(missing_boundary=TSTAR+20*MINUTE_MS, touch_boundary=TSTAR+25*MINUTE_MS)
        self.assertEqual(row["staticPeakLock50"]["touch"]["quality"],QUALITY_PARTIAL)
        self.assertIsNone(row["preTouchObservationCount"])

    def test_endpoint_can_be_exact_when_excursion_is_partial(self):
        row, *_ = _build(missing_boundary=TSTAR+20*MINUTE_MS)
        rem=row["remainingFromV1Decision"]
        self.assertEqual(rem["excursionQuality"],QUALITY_PARTIAL)
        self.assertEqual(rem["endpointQuality"],QUALITY_COMPLETE)
        self.assertIsNone(rem["longMfePct"]); self.assertIsNotNone(rem["closeReturnPct"])


    def test_catalog_classifies_phase5_y_as_future_labels(self):
        self.assertEqual(_logical_group("micro_1m/v1_micro_execution_labels.jsonl"), "FUTURE_LABELS")

    def test_hybrid_schedule_does_not_backfill_missing_micro_with_5m(self):
        raw=one_minute_rows(); del raw[4]
        row, *_ = _build(raw=raw)
        self.assertEqual(row["staticPeakLock50"]["touch"]["quality"], QUALITY_PARTIAL)
        self.assertEqual(row["observedSourceIntervalCount"], row["expectedSourceIntervalCount"]-1)

    def test_deferred_families_are_not_in_records(self):
        row, *_ = _build()
        encoded=json.dumps(row)
        for token in ("ratchetPeakLock50","postTouchNewPeak","postTouchFinalReturn","minutesUntilNewPeak","remainingAfterProtectionTouch"):
            self.assertNotIn(token,encoded)
        self.assertEqual(POLICY_LABEL_FAMILY,"PEAK_FRACTION_PROTECT_50_V2")
        self.assertEqual(len(POLICY_SPEC_HASH),64)


class Phase5DurableReprojectionTest(unittest.TestCase):
    def _sources(self):
        row, triggers, srows, micro, urows = _build(touch_boundary=TSTAR+25*MINUTE_MS)
        return triggers,srows,micro,urows

    def test_official_loader_reprojects_and_summary_rebound_cannot_bypass(self):
        triggers,srows,micro,urows=self._sources()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            # logical scientific source placeholders; authoritative rows are supplied by patched validators.
            paths=[root/DERIVED_PATH_FILENAME,root/V1_TRIGGER_FILENAME,root/V1_MICRO_PATH_RELATIVE,root/UNIVERSAL_5M_PATH_RELATIVE]
            for p in paths:
                p.parent.mkdir(parents=True,exist_ok=True); p.write_text("{}\n",encoding="utf-8")
            ssha=logical_artifact_sha256(root/DERIVED_PATH_FILENAME)
            tsha=logical_artifact_sha256(root/V1_TRIGGER_FILENAME)
            msha=logical_artifact_sha256(root/V1_MICRO_PATH_RELATIVE)
            usha=logical_artifact_sha256(root/UNIVERSAL_5M_PATH_RELATIVE)
            records=build_v1_micro_execution_labels(
                trigger_rows=triggers,stage5_rows=srows,micro_rows=micro,universal_rows=urows,
                source_stage5_sha=ssha,source_trigger_sha=tsha,source_micro_sha=msha,source_universal_sha=usha,
            )
            V1MicroExecutionLabelStore(root/LABEL_PATH_RELATIVE).append_many(records)
            trigger_summary={"datasetId":DATASET,"v1ExactTriggeredLifecycleCount":1}
            summary=labels._summary(root=root,records=records,trigger_summary=trigger_summary,
                                    source_stage5_sha=ssha,source_trigger_sha=tsha,source_micro_sha=msha,source_universal_sha=usha)
            (root/LABEL_SUMMARY_RELATIVE).write_text(json.dumps(summary,sort_keys=True,separators=(",",":")),encoding="utf-8")
            patches=(
                patch.object(labels,"load_and_validate_v1_trigger_outputs",return_value=(triggers,trigger_summary)),
                patch.object(labels,"load_and_validate_v1_micro_1m_outputs",return_value=(micro,{})),
                patch.object(labels,"load_and_validate_stage5_outputs",return_value=(srows,{})),
                patch.object(labels,"load_and_validate_universal_5m_outputs",return_value=(urows,{})),
            )
            for p in patches:p.start()
            try:
                durable,_=load_and_validate_v1_micro_execution_label_outputs(root)
                self.assertEqual(durable,records)
                def tamper_count(r): r["preTouchObservationCount"] += 1
                def tamper_remaining(r): r["remainingFromV1Decision"]["longMfePct"] += 0.25
                def tamper_outcome(r): r["staticPolicyOutcome"]["grossReturnPct"] += 0.25
                def tamper_touch_time(r): r["staticPeakLock50"]["touch"]["firstTouchObservedAtMs"] += MINUTE_MS
                def tamper_source_sha(r): r["sourceUniversal5mArtifactSha256"] = "f"*64
                def tamper_hold_scalar(r): r["holdToT240EntryReturnPct"] += 0.5
                def tamper_hold_scalar_and_endpoint(r):
                    r["holdToT240EntryReturnPct"] += 0.5
                    r["holdToT240Endpoint"]["grossReturnPct"] += 0.5
                for name, mutation in (("count",tamper_count),("remaining",tamper_remaining),("outcome",tamper_outcome),("touchTime",tamper_touch_time),("sourceSha",tamper_source_sha),("holdScalar",tamper_hold_scalar),("holdScalarEndpoint",tamper_hold_scalar_and_endpoint)):
                    with self.subTest(tamper=name):
                        tampered=copy.deepcopy(records); mutation(tampered[0])
                        (root/LABEL_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in tampered)+"\n",encoding="utf-8")
                        rebound=copy.deepcopy(summary); rebound["executionLabelArtifactSha256"]=logical_artifact_sha256(root/LABEL_PATH_RELATIVE)
                        (root/LABEL_SUMMARY_RELATIVE).write_text(json.dumps(rebound,sort_keys=True,separators=(",",":")),encoding="utf-8")
                        with self.assertRaises(Exception) as caught:
                            load_and_validate_v1_micro_execution_label_outputs(root)
                        self.assertRegex(
                            str(caught.exception),
                            r"re-projection|holdToT240EntryReturnPct",
                        )
                # restore canonical rows for a final correct durable re-read
                (root/LABEL_PATH_RELATIVE).write_text("\n".join(json.dumps(r,sort_keys=True,separators=(",",":")) for r in records)+"\n",encoding="utf-8")
                canonical_summary=labels._summary(root=root,records=records,trigger_summary=trigger_summary,source_stage5_sha=ssha,source_trigger_sha=tsha,source_micro_sha=msha,source_universal_sha=usha)
                (root/LABEL_SUMMARY_RELATIVE).write_text(json.dumps(canonical_summary,sort_keys=True,separators=(",",":")),encoding="utf-8")
                self.assertEqual(load_and_validate_v1_micro_execution_label_outputs(root)[0],records)
            finally:
                for p in reversed(patches):p.stop()

    def test_plain_and_sealed_label_store_are_logically_equivalent(self):
        triggers,srows,micro,urows=self._sources()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            paths=[root/DERIVED_PATH_FILENAME,root/V1_TRIGGER_FILENAME,root/V1_MICRO_PATH_RELATIVE,root/UNIVERSAL_5M_PATH_RELATIVE]
            for p in paths:
                p.parent.mkdir(parents=True,exist_ok=True); p.write_text("{}\n",encoding="utf-8")
            ssha=logical_artifact_sha256(root/DERIVED_PATH_FILENAME); tsha=logical_artifact_sha256(root/V1_TRIGGER_FILENAME)
            msha=logical_artifact_sha256(root/V1_MICRO_PATH_RELATIVE); usha=logical_artifact_sha256(root/UNIVERSAL_5M_PATH_RELATIVE)
            records=build_v1_micro_execution_labels(trigger_rows=triggers,stage5_rows=srows,micro_rows=micro,universal_rows=urows,source_stage5_sha=ssha,source_trigger_sha=tsha,source_micro_sha=msha,source_universal_sha=usha)
            V1MicroExecutionLabelStore(root/LABEL_PATH_RELATIVE).append_many(records)
            plain_sha=logical_artifact_sha256(root/LABEL_PATH_RELATIVE)
            seal_completed_run_artifacts(root)
            self.assertFalse((root/LABEL_PATH_RELATIVE).exists())
            self.assertTrue(artifact_exists(root/LABEL_PATH_RELATIVE))
            self.assertEqual(logical_artifact_sha256(root/LABEL_PATH_RELATIVE),plain_sha)
            self.assertEqual(V1MicroExecutionLabelStore(root/LABEL_PATH_RELATIVE).payloads_in_file_order(),records)

    def test_run_artifact_pass_has_zero_network_and_source_logical_shas_immutable(self):
        triggers,srows,micro,urows=self._sources()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            paths=[root/DERIVED_PATH_FILENAME,root/V1_TRIGGER_FILENAME,root/V1_MICRO_PATH_RELATIVE,root/UNIVERSAL_5M_PATH_RELATIVE]
            for p in paths:
                p.parent.mkdir(parents=True,exist_ok=True); p.write_text("{}\n",encoding="utf-8")
            before=tuple(logical_artifact_sha256(p) for p in paths)
            trigger_summary={"datasetId":DATASET,"v1ExactTriggeredLifecycleCount":1}
            patches=(
                patch.object(labels,"load_and_validate_v1_trigger_outputs",return_value=(triggers,trigger_summary)),
                patch.object(labels,"load_and_validate_v1_micro_1m_outputs",return_value=(micro,{})),
                patch.object(labels,"load_and_validate_stage5_outputs",return_value=(srows,{})),
                patch.object(labels,"load_and_validate_universal_5m_outputs",return_value=(urows,{})),
            )
            for ctx in patches:ctx.start()
            try:
                summary=labels.run_v1_micro_execution_label_artifacts(root)
            finally:
                for ctx in reversed(patches):ctx.stop()
            after=tuple(logical_artifact_sha256(p) for p in paths)
            self.assertEqual(before,after)
            self.assertEqual(summary["apiRequestCount"],0)
            self.assertTrue(artifact_exists(root/LABEL_PATH_RELATIVE))

    def test_phase4_source_hashes_immutable(self):
        triggers,srows,micro,urows=self._sources()
        # Builder has no writer/reference to Phase4 artifacts; source objects remain byte-equivalent.
        before=(copy.deepcopy(triggers),copy.deepcopy(micro),copy.deepcopy(urows))
        build_v1_micro_execution_labels(
            trigger_rows=triggers,stage5_rows=srows,micro_rows=micro,universal_rows=urows,
            source_stage5_sha="b"*64,source_trigger_sha="c"*64,source_micro_sha="e"*64,source_universal_sha="d"*64,
        )
        self.assertEqual(before,(triggers,micro,urows))


if __name__ == "__main__":
    unittest.main()
