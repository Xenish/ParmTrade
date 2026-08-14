import copy
import csv
import hashlib
import json
import math
import unittest
from pathlib import Path

from structural_recovery import (
    FRESH_RECOVERY_OUTPUT_FIELDS,
    FRESH_RECOVERY_VERSION,
    reconstruct_fresh_structural_recovery,
)


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "fresh_sr_v1"
GOLDEN_PATH = FIXTURE_DIR / "fresh_sr_v1_blockA_golden_184.csv"
CAUSAL_PATH = FIXTURE_DIR / "fresh_sr_v1_blockA_causal_184.json"
GOLDEN_SHA256 = "32cad90f398e44d3385e8aa3ad5a93dabc07e5c6a9e748cfab246aa8f7e35026"
FULL_GOLDEN_PATH = FIXTURE_DIR / "fresh_sr_v1_blockA_golden_220.csv"
FULL_CAUSAL_PATH = FIXTURE_DIR / "fresh_sr_v1_blockA_causal_220.json"
FULL_GOLDEN_SHA256 = "2837bd8775f2db49e6f446b0228fbd3f040bea689a285fe62345d8e355d28fa2"
ARX_INVALIDATED_LIFECYCLE_ID = "ARXUSDT-1784592900000"

FRESH_FLOAT_FIELDS = (
    "searchFresh_low",
    "searchFresh_priorlow",
    "searchFresh_recoveryPct",
    "searchFresh_depthAtr",
    "searchFresh_recoveryFraction",
    "searchFresh_prePeak",
)
PIVOT_FIELDS = (
    "searchPivot_pattern",
    "searchPivot_idx",
    "searchPivot_age",
    "searchPivot_low",
    "searchPivot_depthAtr",
)

KNOWN_OPTIONAL_PIVOT_MISMATCHES = {
    "PROMUSDT-1784494800000",
    "FARTCOINUSDT-1784506500000",
    "SIRENUSDT-1784514600000",
    "EVAAUSDT-1784525400000",
    "TIAUSDT-1784535300000",
    "CRVUSDT-1784541600000",
    "TOWNSUSDT-1784556000000",
    "ZBTUSDT-1784585700000",
    "LAUSDT-1784606400000",
    "YGGUSDT-1784610000000",
    "EPICUSDT-1784633400000",
    "GRAMUSDT-1784646000000",
}


def _read_fixtures():
    with GOLDEN_PATH.open(newline="", encoding="utf-8") as stream:
        golden = list(csv.DictReader(stream))
    causal_payload = json.loads(CAUSAL_PATH.read_text(encoding="utf-8"))
    return golden, causal_payload


def _read_full_population_fixtures():
    with FULL_GOLDEN_PATH.open(newline="", encoding="utf-8") as stream:
        golden = list(csv.DictReader(stream))
    causal_payload = json.loads(FULL_CAUSAL_PATH.read_text(encoding="utf-8"))
    return golden, causal_payload


def _optional_float(value):
    return None if value == "" else float(value)


def _optional_index(value):
    return None if value == "" else int(float(value))


def _expected_bool(value):
    if value == "True":
        return True
    if value == "False":
        return False
    raise AssertionError(f"unexpected golden boolean: {value!r}")


def _classify(row):
    return reconstruct_fresh_structural_recovery(
        row["candles15m"],
        signal_price=row["signalPrice"],
        atr14_1h=row["atr14_1h"],
        signal_time_ms=row["signalTimeMs"],
    )


def _assert_search_fresh_row(test_case, expected, actual):
    pattern = _expected_bool(expected["searchFresh_pattern"])
    test_case.assertEqual(actual["searchFresh_pattern"], pattern)
    test_case.assertEqual(
        actual["searchFresh_idx"],
        _optional_index(expected["searchFresh_idx"]),
    )
    test_case.assertEqual(
        actual["searchFresh_age"],
        _optional_float(expected["searchFresh_age"]),
    )
    for field in FRESH_FLOAT_FIELDS:
        expected_value = _optional_float(expected[field])
        if expected_value is None:
            test_case.assertIsNone(actual[field], field)
        else:
            test_case.assertTrue(
                math.isclose(
                    actual[field],
                    expected_value,
                    rel_tol=1e-12,
                    abs_tol=1e-12,
                ),
                f"{field}: {actual[field]!r} != {expected_value!r}",
            )
    if pattern:
        expected_geometry = (
            float(expected["searchFresh_age"]) <= 120.0
            and float(expected["searchFresh_recoveryPct"]) <= 6.0
        )
        test_case.assertEqual(actual["freshGeometry"], expected_geometry)
        test_case.assertEqual(actual["freshRecoveryDataQuality"], "COMPLETE")
        test_case.assertIsNone(actual["freshRecoveryMissingReason"])
    else:
        test_case.assertIsNone(actual["freshGeometry"])
        test_case.assertEqual(actual["freshRecoveryDataQuality"], "UNAVAILABLE")
        test_case.assertEqual(
            actual["freshRecoveryMissingReason"],
            "SEARCH_FRESH_PIVOT_NOT_FOUND",
        )


class FreshStructuralRecoveryContractTests(unittest.TestCase):
    def test_version_and_output_schema_are_exact(self):
        self.assertEqual(FRESH_RECOVERY_VERSION, "FRESH_SR_V1")
        self.assertEqual(
            FRESH_RECOVERY_OUTPUT_FIELDS,
            (
                "freshRecoveryVersion",
                "searchFresh_pattern",
                "searchFresh_idx",
                "searchFresh_age",
                "searchFresh_low",
                "searchFresh_priorlow",
                "searchFresh_recoveryPct",
                "searchFresh_depthAtr",
                "searchFresh_recoveryFraction",
                "searchFresh_prePeak",
                "searchPivot_pattern",
                "searchPivot_idx",
                "searchPivot_age",
                "searchPivot_low",
                "searchPivot_depthAtr",
                "freshGeometry",
                "freshRecoveryDataQuality",
                "freshRecoveryMissingReason",
            ),
        )

    def test_missing_pivot_is_explicit_unavailable_not_false_geometry(self):
        start = 1_000_000_000
        candles = []
        for index in range(8):
            open_time = start + index * 900_000
            candles.append(
                {
                    "openTime": open_time,
                    "closeTime": open_time + 899_999,
                    "low": 10.0 + index,
                    "close": 10.5 + index,
                }
            )
        result = reconstruct_fresh_structural_recovery(
            candles,
            signal_price=18.0,
            atr14_1h=1.0,
            signal_time_ms=start + 8 * 900_000,
        )
        self.assertFalse(result["searchFresh_pattern"])
        self.assertIsNone(result["freshGeometry"])
        self.assertEqual(result["freshRecoveryDataQuality"], "UNAVAILABLE")
        self.assertEqual(
            result["freshRecoveryMissingReason"],
            "SEARCH_FRESH_PIVOT_NOT_FOUND",
        )

    def test_post_entry_candle_is_rejected(self):
        _, payload = _read_fixtures()
        row = copy.deepcopy(payload["rows"][0])
        last = row["candles15m"][-1]
        row["candles15m"].append(
            {
                "openTime": last["closeTime"] + 1,
                "closeTime": last["closeTime"] + 900_000,
                "low": last["low"],
                "close": last["close"],
            }
        )
        result = _classify(row)
        self.assertEqual(result["freshRecoveryDataQuality"], "UNAVAILABLE")
        self.assertTrue(result["freshRecoveryMissingReason"].startswith("NON_CAUSAL_CANDLE:"))

    def test_unknown_future_and_outcome_fields_cannot_influence_result(self):
        _, payload = _read_fixtures()
        row = copy.deepcopy(payload["rows"][0])
        baseline = _classify(row)
        for candle in row["candles15m"]:
            candle.update(
                {
                    "mfe": 1e9,
                    "mae": -1e9,
                    "tp": True,
                    "sl": False,
                    "outcome": "WIN",
                    "futureClose": 1e12,
                }
            )
        self.assertEqual(_classify(row), baseline)

    def test_causal_fixture_contains_no_future_or_outcome_keys(self):
        _, payload = _read_fixtures()
        forbidden = ("mfe", "mae", "tp", "sl", "outcome", "future", "postentry")

        def visit(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    normalized = key.lower().replace("_", "")
                    self.assertFalse(
                        any(token in normalized for token in forbidden),
                        key,
                    )
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)

        visit(payload)


class FreshStructuralRecoveryGoldenParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.golden, cls.causal_payload = _read_fixtures()
        cls.causal = {
            row["lifecycleId"]: row for row in cls.causal_payload["rows"]
        }

    def test_reference_hash_counts_and_identity_are_frozen(self):
        self.assertEqual(hashlib.sha256(GOLDEN_PATH.read_bytes()).hexdigest(), GOLDEN_SHA256)
        self.assertEqual(len(self.golden), 184)
        self.assertEqual(self.causal_payload["rowCount"], 184)
        self.assertEqual(self.causal_payload["goldenSha256"], GOLDEN_SHA256)
        self.assertEqual({row["lifecycleId"] for row in self.golden}, set(self.causal))
        self.assertTrue(all(len(row["candles15m"]) == 29 for row in self.causal.values()))

    def test_block_a_search_fresh_output_parity_is_184_of_184(self):
        matched = 0
        for expected in self.golden:
            lifecycle_id = expected["lifecycleId"]
            with self.subTest(lifecycleId=lifecycle_id):
                actual = _classify(self.causal[lifecycle_id])
                _assert_search_fresh_row(self, expected, actual)
                matched += 1
        self.assertEqual(matched, 184)

    def test_all_fixture_candles_are_closed_before_signal(self):
        for row in self.causal.values():
            with self.subTest(lifecycleId=row["lifecycleId"]):
                self.assertLess(
                    max(candle["closeTime"] for candle in row["candles15m"]),
                    row["signalTimeMs"],
                )

    def test_optional_search_pivot_diagnostic_gap_is_explicit_and_frozen(self):
        mismatches = set()
        for expected in self.golden:
            lifecycle_id = expected["lifecycleId"]
            actual = _classify(self.causal[lifecycle_id])
            expected_values = {
                "searchPivot_pattern": _expected_bool(expected["searchPivot_pattern"]),
                "searchPivot_idx": _optional_index(expected["searchPivot_idx"]),
                "searchPivot_age": _optional_float(expected["searchPivot_age"]),
                "searchPivot_low": _optional_float(expected["searchPivot_low"]),
                "searchPivot_depthAtr": _optional_float(expected["searchPivot_depthAtr"]),
            }
            row_matches = True
            for field in PIVOT_FIELDS:
                expected_value = expected_values[field]
                actual_value = actual[field]
                if isinstance(expected_value, float):
                    row_matches &= math.isclose(
                        actual_value,
                        expected_value,
                        rel_tol=1e-12,
                        abs_tol=1e-12,
                    )
                else:
                    row_matches &= actual_value == expected_value
            if not row_matches:
                mismatches.add(lifecycle_id)
        self.assertEqual(184 - len(mismatches), 172)
        self.assertEqual(mismatches, KNOWN_OPTIONAL_PIVOT_MISMATCHES)


class FreshStructuralRecoveryFullPopulationParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.golden, cls.causal_payload = _read_full_population_fixtures()
        cls.causal = {
            row["lifecycleId"]: row for row in cls.causal_payload["rows"]
        }

    def test_full_reference_is_outcome_free_and_frozen(self):
        self.assertEqual(
            hashlib.sha256(FULL_GOLDEN_PATH.read_bytes()).hexdigest(),
            FULL_GOLDEN_SHA256,
        )
        self.assertEqual(len(self.golden), 220)
        self.assertEqual(self.causal_payload["rowCount"], 220)
        self.assertEqual(
            self.causal_payload["goldenSha256"],
            FULL_GOLDEN_SHA256,
        )
        self.assertEqual(
            {row["lifecycleId"] for row in self.golden},
            set(self.causal),
        )
        forbidden = ("mfe", "mae", "outcome", "future", "postentry")
        for field in self.golden[0]:
            normalized = field.lower().replace("_", "")
            self.assertFalse(
                any(token in normalized for token in forbidden)
                or normalized.startswith(("tp", "sl")),
                field,
            )
        for row in self.causal.values():
            self.assertEqual(
                set(row),
                {
                    "lifecycleId",
                    "symbol",
                    "signalTimeMs",
                    "signalPrice",
                    "atr14_1h",
                    "candles15m",
                },
            )
            self.assertTrue(
                all(
                    set(candle) == {"openTime", "closeTime", "low", "close"}
                    for candle in row["candles15m"]
                )
            )
            self.assertLess(
                max(candle["closeTime"] for candle in row["candles15m"]),
                row["signalTimeMs"],
            )

    def test_block_a_all_momentum_event_parity_is_220_of_220(self):
        matched = 0
        for expected in self.golden:
            lifecycle_id = expected["lifecycleId"]
            with self.subTest(lifecycleId=lifecycle_id):
                actual = _classify(self.causal[lifecycle_id])
                _assert_search_fresh_row(self, expected, actual)
                matched += 1
        self.assertEqual(matched, 220)

    def test_arx_later_strictly_lower_signal_low_invalidates_candidate(self):
        row = self.causal[ARX_INVALIDATED_LIFECYCLE_ID]
        lows = [candle["low"] for candle in row["candles15m"]]
        self.assertLess(lows[22], min(lows[17:22]))
        self.assertLessEqual(lows[22], lows[23])
        self.assertLess(lows[-1], lows[22])

        actual = _classify(row)
        self.assertFalse(actual["searchFresh_pattern"])
        self.assertIsNone(actual["searchFresh_idx"])
        self.assertIsNone(actual["freshGeometry"])
        self.assertEqual(actual["freshRecoveryDataQuality"], "UNAVAILABLE")
        self.assertEqual(
            actual["freshRecoveryMissingReason"],
            "SEARCH_FRESH_PIVOT_NOT_FOUND",
        )

    def test_equal_later_low_does_not_invalidate_candidate(self):
        row = copy.deepcopy(self.causal[ARX_INVALIDATED_LIFECYCLE_ID])
        candidate_low = row["candles15m"][22]["low"]
        row["candles15m"][-1]["low"] = candidate_low

        actual = _classify(row)
        self.assertTrue(actual["searchFresh_pattern"])
        self.assertEqual(actual["searchFresh_idx"], 22)
        self.assertEqual(actual["freshRecoveryDataQuality"], "COMPLETE")
        self.assertIsNone(actual["freshRecoveryMissingReason"])


if __name__ == "__main__":
    unittest.main()
