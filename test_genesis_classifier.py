import copy
import collections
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
from genesis_reference_oracle import (
    ORACLE_VERSION,
    classify_canonical_genesis_v1,
)
from rebuild_genesis_v1_fixture import build_expected_fixture


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "genesis_v1_historical_parity.json"
CAUSAL_FIXTURE_PATH = (
    Path(__file__).parent / "fixtures" / "genesis_v1_causal_inputs.json"
)
SMOKE_FIXTURE_PATH = (
    Path(__file__).parent / "fixtures" / "genesis_v1_smoke_22_causal_inputs.json"
)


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
            recent30Return=2.0,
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

    def test_underdeveloped_requires_every_canonical_predicate(self):
        canonical = _base_features()
        canonical["recent30Return"] = 2.0
        self.assertEqual(
            classify_genesis(canonical)["genesisState"],
            "UNDERDEVELOPED_BUILD",
        )
        mutations = (
            {"recent30Return": 3.0, "recoveryFromRecentLowPct": 2.0},
            {"nonOverlapping30mAccelerationPctPoints": 0.5},
            {"recoveryFromRecentLowPct": 7.0},
            {"oiDelta30m": -1.0, "takerBuyShareDelta30m": -1.0},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                features = copy.deepcopy(canonical)
                features.update(mutation)
                self.assertEqual(
                    classify_genesis(features)["genesisState"],
                    "MIXED_OTHER",
                )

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
    def test_588_historical_rows_match_independent_canonical_oracle(self):
        fixture = json.loads(FIXTURE_PATH.read_text())
        causal_fixture = json.loads(CAUSAL_FIXTURE_PATH.read_text())
        self.assertEqual(fixture["classifierVersion"], "GENESIS_V1")
        self.assertEqual(fixture["oracleVersion"], ORACLE_VERSION)
        self.assertFalse(fixture["oracleImportsProductionClassifier"])
        self.assertEqual(fixture["developmentRowCount"], 374)
        self.assertEqual(fixture["robustnessRowCount"], 214)
        self.assertEqual(fixture["combinedRowCount"], 588)
        self.assertEqual(len(fixture["rows"]), 588)
        self.assertEqual(
            [block["fixtureRowCount"] for block in fixture["sourceBlocks"]],
            [220, 154, 214],
        )

        expected_columns = fixture["columnOrder"]
        causal_columns = causal_fixture["columnOrder"]
        matched = 0
        for causal_packed, expected_packed in zip(
            causal_fixture["rows"], fixture["rows"]
        ):
            causal_row = dict(zip(causal_columns, causal_packed))
            expected_row = dict(zip(expected_columns, expected_packed))
            features = {
                field: causal_row[field] for field in GENESIS_REQUIRED_FEATURES
            }
            oracle = classify_canonical_genesis_v1(features)
            actual = classify_genesis(features)
            with self.subTest(
                dataset=causal_row["datasetId"],
                lifecycle_id=causal_row["lifecycleId"],
            ):
                self.assertEqual(
                    tuple(causal_row[field] for field in (
                        "datasetId", "lifecycleId", "symbol", "signalTimeMs"
                    )),
                    tuple(expected_row[field] for field in (
                        "datasetId", "lifecycleId", "symbol", "signalTimeMs"
                    )),
                )
                self.assertEqual(
                    oracle,
                    {field: expected_row[field] for field in GENESIS_OUTPUT_FIELDS},
                )
                self.assertEqual(actual, oracle)
            matched += 1
        self.assertEqual(matched, 588)

    def test_causal_fixture_contains_no_expected_or_future_fields(self):
        fixture = json.loads(CAUSAL_FIXTURE_PATH.read_text())
        allowed_columns = {
            "datasetId",
            "lifecycleId",
            "symbol",
            "signalTimeMs",
            *GENESIS_REQUIRED_FEATURES,
        }
        self.assertEqual(set(fixture["columnOrder"]), allowed_columns)
        forbidden = {"genesisState", "mfe4hPct", "mae4hPct", "tpHit", "slHit"}
        self.assertFalse(forbidden.intersection(fixture["columnOrder"]))

    def test_golden_rebuild_is_deterministic_and_oracle_is_independent(self):
        causal_fixture = json.loads(CAUSAL_FIXTURE_PATH.read_text())
        expected_fixture = json.loads(FIXTURE_PATH.read_text())
        self.assertEqual(build_expected_fixture(causal_fixture), expected_fixture)
        oracle_source = (
            Path(__file__).parent / "genesis_reference_oracle.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("from genesis", oracle_source)
        self.assertNotIn("import genesis", oracle_source)

    def test_canonical_historical_state_distribution_is_frozen(self):
        fixture = json.loads(FIXTURE_PATH.read_text())
        columns = fixture["columnOrder"]
        rows = [dict(zip(columns, packed)) for packed in fixture["rows"]]
        self.assertEqual(
            collections.Counter(row["genesisState"] for row in rows),
            {
                "MIXED_OTHER": 172,
                "HIGH_OVEREXTENDED": 101,
                "HIGH_CLEAN_BUILD": 96,
                "UNDERDEVELOPED_BUILD": 87,
                "FRONT_LOADED_DECEL": 72,
                "WEAK_MARKET_GENESIS": 60,
            },
        )
        self.assertTrue(all(
            row["phaseClass"] == "ACCELERATING"
            for row in rows if row["genesisState"] == "UNDERDEVELOPED_BUILD"
        ))

    def test_stage6_smoke_is_22_of_22_with_expected_distribution(self):
        fixture = json.loads(SMOKE_FIXTURE_PATH.read_text())
        self.assertEqual(fixture["rowCount"], 22)
        columns = fixture["columnOrder"]
        states = []
        for packed in fixture["rows"]:
            row = dict(zip(columns, packed))
            features = {
                field: row[field] for field in GENESIS_REQUIRED_FEATURES
            }
            oracle = classify_canonical_genesis_v1(features)
            actual = classify_genesis(features)
            self.assertEqual(actual, oracle)
            states.append(actual["genesisState"])
        self.assertEqual(
            collections.Counter(states),
            {
                "MIXED_OTHER": 10,
                "HIGH_CLEAN_BUILD": 6,
                "HIGH_OVEREXTENDED": 4,
                "UNDERDEVELOPED_BUILD": 1,
                "FRONT_LOADED_DECEL": 1,
            },
        )


if __name__ == "__main__":
    unittest.main()
