import copy
import json
import math
import unittest
from pathlib import Path

from genesis import (
    GENESIS_CLASSIFIER_VERSION,
    GENESIS_OUTPUT_FIELDS,
    GENESIS_REQUIRED_FEATURES,
    classify_genesis,
)
from genesis.classifier import RECOVERY_BOUNDARY_EPSILON


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "genesis_v1_historical_parity.json"


def _base_features():
    return {
        "candidateReturn1h": 2.5,
        "rvolDelta30m": 1.0,
        "oiDelta30m": 1.0,
        "takerBuyShareDelta30m": 1.0,
        "recent30Return": 3.0,
        "prior30Return": 1.6,
        "nonOverlapping30mAccelerationPctPoints": 1.4,
        "recoveryFromRecentLowPct": 4.0,
        "marketMedianRvol15m": 0.8,
    }


class GenesisComponentTests(unittest.TestCase):
    def test_version_and_canonical_input_contract_are_exact(self):
        self.assertEqual(GENESIS_CLASSIFIER_VERSION, "GENESIS_V1")
        self.assertEqual(
            GENESIS_REQUIRED_FEATURES,
            (
                "candidateReturn1h",
                "rvolDelta30m",
                "oiDelta30m",
                "takerBuyShareDelta30m",
                "recent30Return",
                "prior30Return",
                "nonOverlapping30mAccelerationPctPoints",
                "recoveryFromRecentLowPct",
                "marketMedianRvol15m",
            ),
        )

    def test_output_schema_and_key_order_are_exact(self):
        expected = (
            "genesisClassifierVersion",
            "candidateReturn1h",
            "rvolDelta30m",
            "oiDelta30m",
            "takerBuyShareDelta30m",
            "recent30Return",
            "prior30Return",
            "acceleration30",
            "recoveryFromRecentLowPct",
            "marketMedianRvol15m",
            "participationClass",
            "impulseClass",
            "phaseClass",
            "recovery45Class",
            "marketClass",
            "genesisState",
            "genesisDataQuality",
            "genesisMissingFeatures",
            "genesisReasonCodes",
        )
        result = classify_genesis(_base_features())
        self.assertEqual(GENESIS_OUTPUT_FIELDS, expected)
        self.assertEqual(tuple(result), expected)
        self.assertNotIn("nonOverlapping30mAccelerationPctPoints", result)
        self.assertNotIn("recoveryClass", result)

    def test_participation_counts_only_strictly_positive_values(self):
        cases = (
            ((1.0, 1.0, 1.0), "BROAD_BUILD"),
            ((1.0, 1.0, 0.0), "BUILD_BIASED"),
            ((1.0, 0.0, -1.0), "FADE_BIASED"),
            ((0.0, -1.0, -2.0), "BROAD_FADE"),
        )
        for values, expected in cases:
            with self.subTest(values=values):
                features = _base_features()
                features.update(zip(
                    ("rvolDelta30m", "oiDelta30m", "takerBuyShareDelta30m"),
                    values,
                ))
                self.assertEqual(
                    classify_genesis(features)["participationClass"], expected
                )

    def test_impulse_boundary_is_inclusive(self):
        features = _base_features()
        features["recent30Return"] = 2.85
        self.assertEqual(classify_genesis(features)["impulseClass"], "HIGH")
        features["recent30Return"] = math.nextafter(2.85, -math.inf)
        self.assertEqual(classify_genesis(features)["impulseClass"], "NORMAL")

    def test_phase_boundaries_are_inclusive(self):
        features = _base_features()
        for acceleration, expected in (
            (1.4, "ACCELERATING"),
            (math.nextafter(1.4, -math.inf), "MIXED_STEADY"),
            (-1.0, "DECELERATING"),
            (math.nextafter(-1.0, math.inf), "MIXED_STEADY"),
        ):
            with self.subTest(acceleration=acceleration):
                features["nonOverlapping30mAccelerationPctPoints"] = acceleration
                self.assertEqual(classify_genesis(features)["phaseClass"], expected)

    def test_recovery_uses_epsilon_at_three_and_six(self):
        features = _base_features()
        epsilon = RECOVERY_BOUNDARY_EPSILON
        for recovery, expected in (
            (3.0, "LOW"),
            (3.0 + epsilon / 2.0, "LOW"),
            (3.0 + epsilon * 2.0, "MID"),
            (6.0, "MID"),
            (6.0 + epsilon / 2.0, "MID"),
            (6.0 + epsilon * 2.0, "OVEREXTENDED"),
        ):
            with self.subTest(recovery=recovery):
                features["recoveryFromRecentLowPct"] = recovery
                self.assertEqual(classify_genesis(features)["recovery45Class"], expected)

    def test_market_requires_both_strict_weak_conditions(self):
        features = _base_features()
        for candidate_return, median_rvol, expected in (
            (math.nextafter(2.0, -math.inf), math.nextafter(1.0, -math.inf), "WEAK_MARKET"),
            (2.0, 0.5, "NORMAL_MARKET"),
            (1.5, 1.0, "NORMAL_MARKET"),
            (2.0, 1.0, "NORMAL_MARKET"),
        ):
            with self.subTest(candidate_return=candidate_return, median_rvol=median_rvol):
                features["candidateReturn1h"] = candidate_return
                features["marketMedianRvol15m"] = median_rvol
                self.assertEqual(classify_genesis(features)["marketClass"], expected)


class GenesisStateTests(unittest.TestCase):
    def test_final_state_priority_and_predicates(self):
        cases = []

        weak = _base_features()
        weak.update(
            candidateReturn1h=1.5,
            marketMedianRvol15m=0.5,
            recent30Return=4.0,
            nonOverlapping30mAccelerationPctPoints=-2.0,
            recoveryFromRecentLowPct=8.0,
        )
        cases.append((weak, "WEAK_MARKET_GENESIS"))

        front_loaded = _base_features()
        front_loaded.update(
            recent30Return=4.0,
            nonOverlapping30mAccelerationPctPoints=-1.0,
            recoveryFromRecentLowPct=8.0,
        )
        cases.append((front_loaded, "FRONT_LOADED_DECEL"))

        overextended = _base_features()
        overextended.update(
            recent30Return=4.0,
            nonOverlapping30mAccelerationPctPoints=1.4,
            recoveryFromRecentLowPct=6.0 + RECOVERY_BOUNDARY_EPSILON * 2.0,
        )
        cases.append((overextended, "HIGH_OVEREXTENDED"))

        clean = _base_features()
        cases.append((clean, "HIGH_CLEAN_BUILD"))

        underdeveloped = _base_features()
        underdeveloped["recent30Return"] = 2.0
        cases.append((underdeveloped, "UNDERDEVELOPED_BUILD"))

        mixed = _base_features()
        mixed.update(
            rvolDelta30m=1.0,
            oiDelta30m=-1.0,
            takerBuyShareDelta30m=-1.0,
            recent30Return=2.0,
        )
        cases.append((mixed, "MIXED_OTHER"))

        for features, expected in cases:
            with self.subTest(expected=expected):
                result = classify_genesis(features)
                self.assertEqual(result["genesisState"], expected)
                self.assertEqual(result["genesisDataQuality"], "COMPLETE")
                self.assertEqual(result["genesisMissingFeatures"], [])
                self.assertTrue(result["genesisReasonCodes"][-1].startswith("STATE_"))

    def test_missing_feature_is_partial_and_never_counted_as_negative(self):
        features = _base_features()
        del features["oiDelta30m"]
        result = classify_genesis(features)
        self.assertEqual(result["genesisDataQuality"], "PARTIAL")
        self.assertEqual(result["genesisMissingFeatures"], ["oiDelta30m"])
        self.assertIsNone(result["participationClass"])
        self.assertEqual(result["impulseClass"], "HIGH")
        self.assertEqual(result["phaseClass"], "ACCELERATING")
        self.assertEqual(result["recovery45Class"], "MID")
        self.assertEqual(result["marketClass"], "NORMAL_MARKET")
        self.assertIsNone(result["genesisState"])
        self.assertIn(
            "MISSING_REQUIRED_FEATURE:oiDelta30m", result["genesisReasonCodes"]
        )

    def test_historical_acceleration_name_is_not_an_alternate_input(self):
        features = _base_features()
        del features["nonOverlapping30mAccelerationPctPoints"]
        features["acceleration30"] = 100.0
        result = classify_genesis(features)
        self.assertEqual(result["genesisDataQuality"], "PARTIAL")
        self.assertIn(
            "nonOverlapping30mAccelerationPctPoints",
            result["genesisMissingFeatures"],
        )
        self.assertIsNone(result["phaseClass"])
        self.assertIsNone(result["genesisState"])

    def test_acceleration30_output_is_a_direct_alias_not_a_recalculation(self):
        features = _base_features()
        features["recent30Return"] = 100.0
        features["prior30Return"] = -100.0
        features["nonOverlapping30mAccelerationPctPoints"] = -0.25
        result = classify_genesis(features)
        self.assertEqual(result["acceleration30"], -0.25)
        self.assertEqual(result["phaseClass"], "MIXED_STEADY")

    def test_unknown_post_entry_and_future_fields_cannot_change_output(self):
        features = _base_features()
        baseline = classify_genesis(features)
        poisoned = copy.deepcopy(features)
        poisoned.update(
            mfe4hPct=-999.0,
            mae4hPct=999.0,
            tpHit=True,
            slHit=True,
            futureReturn=-999.0,
        )
        self.assertEqual(classify_genesis(poisoned), baseline)

    def test_invalid_required_values_are_missing(self):
        for invalid in (None, True, "1.0", float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                features = _base_features()
                features["recent30Return"] = invalid
                result = classify_genesis(features)
                self.assertEqual(result["genesisDataQuality"], "PARTIAL")
                self.assertIn("recent30Return", result["genesisMissingFeatures"])
                self.assertIsNone(result["impulseClass"])
                self.assertIsNone(result["genesisState"])


class GenesisHistoricalParityTests(unittest.TestCase):
    def test_588_historical_rows_have_exact_component_and_state_parity(self):
        fixture = json.loads(FIXTURE_PATH.read_text())
        self.assertEqual(fixture["classifierVersion"], "GENESIS_V1")
        self.assertEqual(fixture["developmentRowCount"], 374)
        self.assertEqual(fixture["robustnessRowCount"], 214)
        self.assertEqual(fixture["combinedRowCount"], 588)
        self.assertEqual(len(fixture["rows"]), 588)
        self.assertEqual(
            [block["fixtureRowCount"] for block in fixture["sourceBlocks"]],
            [220, 154, 214],
        )

        columns = fixture["columnOrder"]
        input_fields = list(GENESIS_REQUIRED_FEATURES)
        matched = 0
        for packed_row in fixture["rows"]:
            row = dict(zip(columns, packed_row))
            features = {
                field: (
                    row["acceleration30"]
                    if field == "nonOverlapping30mAccelerationPctPoints"
                    else row[field]
                )
                for field in input_fields
            }
            actual = classify_genesis(features)
            with self.subTest(
                dataset=row["datasetId"], lifecycle_id=row["lifecycleId"]
            ):
                self.assertEqual(actual, {field: row[field] for field in GENESIS_OUTPUT_FIELDS})
            matched += 1
        self.assertEqual(matched, 588)

    def test_historical_fixture_contains_only_causal_inputs_and_expected_classes(self):
        fixture = json.loads(FIXTURE_PATH.read_text())
        allowed_columns = {
            "datasetId",
            "lifecycleId",
            "symbol",
            "signalTimeMs",
            *GENESIS_OUTPUT_FIELDS,
        }
        self.assertEqual(set(fixture["columnOrder"]), allowed_columns)


if __name__ == "__main__":
    unittest.main()
