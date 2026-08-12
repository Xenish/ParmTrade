import copy
import json
import unittest
from pathlib import Path

from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.derived import (
    build_post_entry_derived_rows,
    find_forbidden_derived_paths,
    validate_lifecycle_derived_sequence,
    validate_post_entry_derived_record,
)
from post_entry_research.transitions import extract_raw_active_sets

ROOT = Path(__file__).resolve().parent
STAGE4 = ROOT / "fixtures/post_entry_stage4_example_v1"
ROWS = [json.loads(line) for line in (STAGE4 / "post_entry_feature_path.jsonl").read_text().splitlines()]
RAW_ROWS = [json.loads(line) for line in (STAGE4 / "post_entry_market_structure_raw.jsonl").read_text().splitlines()]
RAW = {row["marketStructureRef"]: row for row in RAW_ROWS}


def build(rows=None):
    return build_post_entry_derived_rows(
        list(ROWS if rows is None else rows), RAW,
        phase_adapter=MainMarketPhaseReplayAdapter(),
    )


class Stage5CausalCompletenessHardeningTest(unittest.TestCase):
    def test_missing_middle_snapshot_running_history_stays_partial_to_end(self):
        rows = [row for row in ROWS if row["minutesSinceEntry"] != 30]
        derived = build(rows)
        t45 = next(row for row in derived if row["minutesSinceEntry"] == 45)
        t240 = next(row for row in derived if row["minutesSinceEntry"] == 240)
        for row in (t45, t240):
            self.assertFalse(row["runningState"]["runningStateHistoryComplete"])
            self.assertEqual(row["derivedQuality"]["runningState"], "PARTIAL")
            self.assertEqual(row["dataQuality"], "PARTIAL")
            self.assertIn("RUNNING_STATE_HISTORY_INCOMPLETE", row["missingDerivedFeatures"])
        validate_lifecycle_derived_sequence(derived)

    def test_missing_extreme_bar_understates_mfe_but_quality_remains_partial(self):
        rows = [copy.deepcopy(row) for row in ROWS[:5]]
        # Make T30 the only large favorable excursion, then remove that snapshot.
        t30 = next(row for row in rows if row["minutesSinceEntry"] == 30)
        t30["latestClosed15mBar"]["high"] = 110.0
        t30["features"]["latestHigh"] = 110.0
        t30["features"]["candleRange"] = 110.0 - t30["features"]["latestLow"]
        full = build(rows)
        self.assertGreaterEqual(full[-1]["runningState"]["runningMfePct"], 10.0 - 1e-9)
        missing = build([row for row in rows if row["minutesSinceEntry"] != 30])
        self.assertLess(missing[-1]["runningState"]["runningMfePct"], 10.0)
        self.assertFalse(missing[-1]["runningState"]["runningStateHistoryComplete"])
        self.assertEqual(missing[-1]["derivedQuality"]["runningState"], "PARTIAL")

    def test_missing_t0_never_fabricates_market_phase(self):
        derived = build(ROWS[1:])
        for row in derived:
            phase = row["temporalMarketPhase"]
            self.assertFalse(phase["initializedFromLegacy"])
            self.assertFalse(phase["marketPhaseHistoryComplete"])
            self.assertEqual(phase["quality"], "PARTIAL")
            self.assertIsNone(phase["phase"])
            self.assertIsNone(phase["candidate"])
            self.assertIsNone(phase["confirmationCount"])
            self.assertIn("MISSING_T0_MARKET_PHASE_STATE", phase["reasonCodes"])

    def test_middle_gap_market_phase_history_stays_partial_to_end(self):
        derived = build([row for row in ROWS if row["minutesSinceEntry"] != 30])
        t45 = next(row for row in derived if row["minutesSinceEntry"] == 45)
        t240 = next(row for row in derived if row["minutesSinceEntry"] == 240)
        for row in (t45, t240):
            phase = row["temporalMarketPhase"]
            self.assertFalse(phase["marketPhaseHistoryComplete"])
            self.assertEqual(phase["quality"], "PARTIAL")
            self.assertIn("MARKET_PHASE_HISTORY_GAP", phase["reasonCodes"])
            self.assertEqual(row["derivedQuality"]["marketPhaseReplay"], "PARTIAL")

    def test_sequence_rejects_history_complete_recovery_after_gap(self):
        derived = build([row for row in ROWS if row["minutesSinceEntry"] != 30])
        bad = copy.deepcopy(derived)
        last = bad[-1]
        last["runningState"]["runningStateHistoryComplete"] = True
        last["derivedQuality"]["runningState"] = "COMPLETE"
        last["missingDerivedFeatures"] = [x for x in last["missingDerivedFeatures"] if x != "RUNNING_STATE_HISTORY_INCOMPLETE"]
        with self.assertRaises(ValueError):
            validate_lifecycle_derived_sequence(bad)


class Stage5TransitionAndDurableContractHardeningTest(unittest.TestCase):
    def test_active_zone_set_uses_only_supports_and_resistances(self):
        raw = {
            "data": {"timeframes": {
                timeframe: {
                    "supportResistance": {
                        "zones": [{"zoneId": "BROKEN_B", "state": "BROKEN_SUPPORT"}],
                        "supports": [{"zoneId": "ACTIVE_S"}],
                        "resistances": [{"zoneId": "ACTIVE_R"}],
                    },
                    "fvg": {"bullishActive": [], "bearishActive": []},
                }
                for timeframe in ("15m", "1h")
            }}
        }
        sets = extract_raw_active_sets(raw)
        self.assertEqual(sets["15m"]["activeZoneIds"], {"ACTIVE_S", "ACTIVE_R"})
        self.assertNotIn("BROKEN_B", sets["15m"]["activeZoneIds"])

    def test_broken_zone_leaves_active_set_and_emits_removed_diff(self):
        from post_entry_research.transitions import build_transitions
        prev_raw = copy.deepcopy(RAW[ROWS[1]["marketStructureRef"]])
        curr_raw = copy.deepcopy(RAW[ROWS[2]["marketStructureRef"]])
        for tf in ("15m", "1h"):
            prev_sr = prev_raw["data"]["timeframes"][tf]["supportResistance"]
            curr_sr = curr_raw["data"]["timeframes"][tf]["supportResistance"]
            prev_sr["zones"] = [{"zoneId": "Z1", "state": "ACTIVE_SUPPORT"}]
            prev_sr["supports"] = [{"zoneId": "Z1", "state": "ACTIVE_SUPPORT"}]
            prev_sr["resistances"] = []
            curr_sr["zones"] = [{"zoneId": "Z1", "state": "BROKEN_SUPPORT"}]
            curr_sr["supports"] = []
            curr_sr["resistances"] = []
        raw = {prev_raw["marketStructureRef"]: prev_raw, curr_raw["marketStructureRef"]: curr_raw}
        out = build_transitions(ROWS[2], ROWS[1], raw_by_ref=raw)
        self.assertEqual(out["rawSetDiff"]["15m"]["zones"]["removed"], ["Z1"])

    def test_future_label_prefix_families_are_rejected_but_futures_is_allowed(self):
        base = build()[1]
        forbidden_keys = (
            "finalPeakPrice", "finalPeakTimeMs", "shortMfe4h", "shortMae1h",
            "longExitLabelScore", "flipLabelScore", "shortOpportunityScore", "flipOpportunityScore",
        )
        for key in forbidden_keys:
            with self.subTest(key=key):
                bad = copy.deepcopy(base)
                bad["transitions"][key] = 1
                paths = find_forbidden_derived_paths(bad)
                self.assertTrue(any(path.endswith("." + key) for path in paths), paths)
        allowed = copy.deepcopy(base)
        allowed["transitions"]["futuresRvol"] = 1
        self.assertFalse(any(path.endswith(".futuresRvol") for path in find_forbidden_derived_paths(allowed)))

    def test_persisted_quality_is_rederived(self):
        derived = build()
        t0 = copy.deepcopy(derived[0])
        self.assertEqual(t0["dataQuality"], "PARTIAL")
        t0["dataQuality"] = "COMPLETE"
        with self.assertRaises(ValueError):
            validate_post_entry_derived_record(t0)

        complete = copy.deepcopy(derived[-1])
        complete["derivedQuality"]["runningState"] = "PARTIAL"
        with self.assertRaises(ValueError):
            validate_post_entry_derived_record(complete)

        t0 = copy.deepcopy(derived[0])
        t0["missingDerivedFeatures"] = []
        with self.assertRaises(ValueError):
            validate_post_entry_derived_record(t0)

    def test_temporal_market_phase_enum_is_strict(self):
        record = copy.deepcopy(build()[-1])
        record["temporalMarketPhase"]["phase"] = "GARBAGE"
        with self.assertRaises(ValueError):
            validate_post_entry_derived_record(record)
        record = copy.deepcopy(build()[-1])
        record["temporalMarketPhase"]["candidate"] = "GARBAGE"
        with self.assertRaises(ValueError):
            validate_post_entry_derived_record(record)

    def test_complete_market_phase_requires_non_null_state(self):
        base = build()[1]
        self.assertEqual(base["temporalMarketPhase"]["quality"], "COMPLETE")
        self.assertTrue(base["temporalMarketPhase"]["marketPhaseHistoryComplete"])
        for field in ("phase", "candidate", "confirmationCount"):
            with self.subTest(field=field):
                record = copy.deepcopy(base)
                record["temporalMarketPhase"][field] = None
                with self.assertRaises(ValueError):
                    validate_post_entry_derived_record(record)

    def test_complete_market_phase_requires_non_empty_version(self):
        base = build()[1]
        self.assertEqual(base["temporalMarketPhase"]["quality"], "COMPLETE")
        self.assertTrue(base["temporalMarketPhase"]["marketPhaseHistoryComplete"])
        self.assertTrue(base["temporalMarketPhase"]["marketPhaseVersion"].strip())
        for version in (None, "", "   "):
            with self.subTest(version=repr(version)):
                record = copy.deepcopy(base)
                record["temporalMarketPhase"]["marketPhaseVersion"] = version
                with self.assertRaises(ValueError):
                    validate_post_entry_derived_record(record)

    def test_transition_change_endpoints_are_domain_typed(self):
        base = build()[1]
        invalid_string_endpoints = (
            {"tpSlOutcome": "TP"},
            {"mfePct": 99},
            ["future", "payload"],
        )
        for payload in invalid_string_endpoints:
            with self.subTest(payload=repr(payload)):
                record = copy.deepcopy(base)
                record["transitions"]["trend"] = {
                    "changed": True,
                    "from": payload,
                    "to": "NEUTRAL",
                }
                with self.assertRaises(TypeError):
                    validate_post_entry_derived_record(record)

        record = copy.deepcopy(base)
        record["transitions"]["marketStructure"]["15m"]["insideResistance"] = {
            "changed": True,
            "from": "false",
            "to": True,
        }
        with self.assertRaises(TypeError):
            validate_post_entry_derived_record(record)

    def test_unavailable_transition_payload_must_be_null(self):
        t0 = copy.deepcopy(build()[0])
        self.assertFalse(t0["transitions"]["available"])
        t0["transitions"]["trend"] = {"changed": True, "from": "BULLISH", "to": "BEARISH"}
        with self.assertRaises(ValueError):
            validate_post_entry_derived_record(t0)


if __name__ == "__main__":
    unittest.main()
