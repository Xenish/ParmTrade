import unittest
from io import StringIO
from unittest.mock import patch

import main
from live_operation import (
    MOVEMENT_DECISION_CUTOFF,
    build_live_operation_context,
    movement_capability,
)


class LiveOperationVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.item = {
            "symbol": "TESTUSDT",
            "signalTimeMs": 30 * 900_000,
            "analysisTimeMs": 30 * 900_000,
            "signalPrice": 110.0,
            "atr14_1h": 2.0,
            "priceChange1hPct": 4.0,
            "atrPct1h": 3.0,
            "relativeVolume15m": 3.0,
        }
        self.target = {
            "targets": {"3pct": {"rawObstructionCount": 1}}
        }
        self.downside = {
            "targets": {
                "minus3pct": {
                    "support": {
                        "totalCount": 2,
                        "levels": [{"directionalState": "SUPPORT"}],
                    }
                }
            }
        }

    def _context(self, genesis_state, impulse="NORMAL"):
        genesis = {
            "genesisState": genesis_state,
            "genesisDataQuality": "COMPLETE",
            "impulseClass": impulse,
        }
        fresh = {
            "freshGeometry": True,
            "freshRecoveryDataQuality": "COMPLETE",
        }
        with patch("live_operation.classify_genesis", return_value=genesis), patch(
            "live_operation._fresh", return_value=fresh
        ):
            return build_live_operation_context(
                self.item,
                candles15m=[],
                oi_records=[],
                market_median_rvol15m=1.2,
                target_aware=self.target,
                downside_target_aware=self.downside,
            )

    def test_frozen_movement_model_is_bound_to_exact_cutoff(self):
        output = movement_capability(self.item)
        self.assertGreaterEqual(output["movementScore"], MOVEMENT_DECISION_CUTOFF)
        self.assertTrue(output["movementCapabilityPass"])
        self.assertEqual(output["movementCapabilityStatus"], "PASS")

    def test_strict_t0_only_rejects_high_overextended_after_movement_pass(self):
        clean = self._context("HIGH_CLEAN_BUILD")
        risky = self._context("HIGH_OVEREXTENDED", impulse="HIGH")
        self.assertEqual(clean["strictT0Status"], "PASS")
        self.assertTrue(clean["strictT0Candidate"])
        self.assertEqual(risky["strictT0Status"], "REJECT_STRICT")
        self.assertFalse(risky["strictT0Candidate"])

    def test_context_fields_do_not_become_hard_filters(self):
        output = self._context("MIXED_OTHER")
        output["fresh"] = False
        output["downFloorCapable"] = False
        output["upperBurdenTP3"] = 9
        self.assertEqual(output["strictT0Status"], "PASS")
        self.assertEqual(output["decisionImpact"], "DISPLAY_ONLY")

    def test_missing_tail_model_is_explicit(self):
        output = self._context("MIXED_OTHER")
        self.assertEqual(output["tailState"], "UNAVAILABLE")
        self.assertIsNone(output["tailRiskPercentile"])
        self.assertIn("TAIL_UNAVAILABLE", output["warnings"])

    def test_terminal_operational_table_includes_prod4_suppressed_candidates(self):
        def candidate(symbol, eligible, operation):
            return {
                "symbol": symbol,
                "candidateObservationId": f"OBS:{symbol}",
                "signalTimeMs": 1,
                "longEligibility": {
                    "consumerScope": "LONG_ENTRY_ONLY",
                    "eligible": eligible,
                    "decision": "PASS" if eligible else "REJECT",
                },
                "signalEvent": "NEW",
                "signalStatus": "CONFIRMED",
                "score": 80,
                "scores": {},
                "setupType": "SETUP",
                "priceChange1hPct": 4.0,
                "normalizedMove1h": 2.0,
                "relativeVolume15m": 3.0,
                "spotConfirmation": "STRONG",
                "trend1h": "UP",
                "warnings": [],
                "liveOperation": operation,
            }

        clean = self._context("HIGH_CLEAN_BUILD")
        risky = self._context("HIGH_OVEREXTENDED", impulse="HIGH")
        candidates = [
            candidate("PASSUSDT", True, clean),
            candidate("SUPPRESSEDUSDT", False, risky),
        ]
        summary = {
            key: 0 for key in (
                "activeSymbols", "volumeFilteredSymbols", "prefilterPassedSymbols",
                "hourlyAnalyzedSymbols", "failedSymbols", "matchedSymbols",
                "watchSymbols", "confirmedSymbols", "spotValidatedSymbols",
                "newSignals", "updatedSignals", "upgradedSignals",
                "downgradedSignals", "unchangedSignals", "expiredSignals",
                "evaluatedOutcomeHorizons", "completedOutcomeSignals",
                "pendingOutcomeSignals", "failedOutcomeSymbols",
            )
        }
        stream = StringIO()
        with patch("sys.stdout", stream):
            main.print_results(summary, candidates)
        rendered = stream.getvalue()
        self.assertIn("LIVE OPERATIONAL VIEW", rendered)
        self.assertIn("PASSUSDT", rendered)
        self.assertIn("SUPPRESSEDUSDT", rendered)
        self.assertIn("STRICT_T0_CANDIDATE: 1/2", rendered)


if __name__ == "__main__":
    unittest.main()
