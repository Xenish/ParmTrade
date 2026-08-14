import copy
import unittest
from unittest.mock import patch

import main as scanner


def kline(open_time, interval_ms, base_price):
    open_price = float(base_price)
    close = open_price + 0.2
    return [
        int(open_time), str(open_price), str(open_price + 1.0), str(open_price - 1.0),
        str(close), "0", int(open_time + interval_ms - 1), "1000", "0", "0", "600",
    ]


def aligned_series(count, interval_ms, cutoff_ms, start_price=100.0):
    start = cutoff_ms - count * interval_ms
    return [
        kline(start + index * interval_ms, interval_ms, start_price + index * 0.05)
        for index in range(count)
    ]


class MarketStructureIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.cutoff = 1_800_000_000_000  # divisible by both 15m and 1h
        self.candles_15m = aligned_series(200, 900_000, self.cutoff)
        self.candles_1h = aligned_series(200, 3_600_000, self.cutoff)

    def test_model_metadata_exposes_engine_versions_and_config_hash(self):
        metadata = scanner.build_model_metadata()
        self.assertEqual(
            metadata["marketStructureEngineVersion"], scanner.MARKET_STRUCTURE_ENGINE_VERSION
        )
        self.assertEqual(
            metadata["marketStructureSchemaVersion"], scanner.MARKET_STRUCTURE_SCHEMA_VERSION
        )
        self.assertEqual(
            metadata["marketStructureIntegrationVersion"],
            scanner.MARKET_STRUCTURE_INTEGRATION_VERSION,
        )
        self.assertEqual(
            metadata["marketStructureConfigHash"], scanner.MARKET_STRUCTURE_CONFIG.config_hash()
        )
        config = scanner.build_model_config()["marketStructure"]
        self.assertEqual(config["decisionImpact"], "SHADOW_ONLY")
        self.assertEqual(config["projectionVersion"], "2.7-shadow")
        self.assertEqual(config["requiredHistoryBars"], {"15m": 192, "1h": 168})

    def test_shadow_builder_uses_frozen_history_and_returns_available(self):
        def get_klines(symbol, interval, limit, cutoff, historical=False):
            self.assertEqual(symbol, "TESTUSDT")
            self.assertEqual(limit, scanner.MARKET_STRUCTURE_FETCH_LIMIT)
            self.assertEqual(cutoff, self.cutoff)
            return self.candles_15m if interval == "15m" else self.candles_1h

        with patch("main.get_futures_klines", side_effect=get_klines):
            shadow = scanner.build_market_structure_shadow(
                "TESTUSDT", self.cutoff, 110.0, historical=True
            )
        self.assertEqual(shadow["marketStructureStatus"], "AVAILABLE")
        self.assertEqual(shadow["marketStructureQualityReasons"], [])
        self.assertIsNone(shadow["marketStructureError"])
        structure = shadow["marketStructure"]
        self.assertEqual(structure["engineVersion"], "1.5.9")
        self.assertEqual(structure["schemaVersion"], "1.16")
        self.assertNotIn("marketStructure", structure)
        self.assertEqual(
            structure["integrationProjection"]["version"],
            scanner.MARKET_STRUCTURE_INTEGRATION_VERSION,
        )
        self.assertEqual(
            structure["integrationProjection"]["historyScope"], "ROLLING_WINDOW"
        )
        self.assertEqual(
            structure["integrationProjection"]["historyBars"], {"15m": 192, "1h": 168}
        )
        self.assertEqual(
            structure["diagnostics"]["timeframes"]["15m"]["eligibleCandleCount"], 192
        )
        self.assertEqual(
            structure["diagnostics"]["timeframes"]["1h"]["eligibleCandleCount"], 168
        )

    def test_insufficient_history_is_partial_but_snapshot_is_preserved(self):
        short_1h = self.candles_1h[-70:]
        with patch(
            "main.get_futures_klines",
            side_effect=lambda symbol, interval, limit, cutoff, historical=False:
                self.candles_15m if interval == "15m" else short_1h,
        ):
            shadow = scanner.build_market_structure_shadow(
                "TESTUSDT", self.cutoff, 110.0, historical=True
            )
        self.assertEqual(shadow["marketStructureStatus"], "PARTIAL")
        self.assertIn("INSUFFICIENT_1H_HISTORY", shadow["marketStructureQualityReasons"])
        self.assertIsNotNone(shadow["marketStructure"])

    def test_structure_failure_is_shadow_only(self):
        legacy = {
            "signalStatus": "WATCH", "score": 60, "legacyScore": 60,
            "dataQuality": "COMPLETE", "symbol": "TESTUSDT",
        }
        before = copy.deepcopy(legacy)
        with patch("main.get_futures_klines", side_effect=RuntimeError("structure unavailable")):
            shadow = scanner.build_market_structure_shadow(
                "TESTUSDT", self.cutoff, 110.0, historical=True
            )
        legacy.update(shadow)
        for key, value in before.items():
            self.assertEqual(legacy[key], value)
        self.assertEqual(legacy["marketStructureStatus"], "UNAVAILABLE")
        self.assertIsNone(legacy["marketStructure"])
        self.assertIn("RuntimeError", legacy["marketStructureError"])

    def test_initial_snapshot_keeps_market_structure_for_lifecycle_research(self):
        item = {
            "marketStructure": {"engineVersion": "1.1.0", "timeframes": {}},
            "marketStructureStatus": "AVAILABLE",
            "marketStructureQualityReasons": [],
            "marketStructureError": None,
            "marketStructureIntegrationVersion": scanner.MARKET_STRUCTURE_INTEGRATION_VERSION,
        }
        snapshot = scanner.build_initial_snapshot(item)
        self.assertEqual(snapshot["marketStructureStatus"], "AVAILABLE")
        self.assertEqual(snapshot["marketStructure"]["engineVersion"], "1.1.0")
        self.assertIn("marketStructureConfigHash", snapshot["modelMetadataRef"])

    def test_market_structure_request_stage_is_nested_and_restored(self):
        captured = []
        original = scanner.build_market_structure_shadow

        def probe(*args, **kwargs):
            captured.append(getattr(scanner.THREAD_LOCAL, "request_stage", None))
            return {
                "marketStructure": None,
                "marketStructureStatus": "UNAVAILABLE",
                "marketStructureQualityReasons": ["TEST"],
                "marketStructureError": "test",
                "marketStructureIntegrationVersion": scanner.MARKET_STRUCTURE_INTEGRATION_VERSION,
            }

        with scanner.request_stage_scope("PHASE_2"):
            result = scanner.run_in_request_stage(
                "MARKET_STRUCTURE", probe, "TESTUSDT", self.cutoff, 100.0, True
            )
            self.assertEqual(getattr(scanner.THREAD_LOCAL, "request_stage", None), "PHASE_2")
        self.assertEqual(captured, ["MARKET_STRUCTURE"])
        self.assertEqual(result["marketStructureStatus"], "UNAVAILABLE")
        self.assertIs(original, scanner.build_market_structure_shadow)

    def test_phase1_quota_emergency_is_reraised(self):
        ticker = {
            "symbol": "TESTUSDT", "lastPrice": "100",
            "quoteVolume": "20000000", "priceChangePercent": "1",
        }
        with patch(
            "main.get_futures_klines",
            side_effect=scanner.QuotaEmergencyError("PHASE1_EMERGENCY"),
        ):
            with self.assertRaises(scanner.QuotaEmergencyError):
                scanner.analyze_symbol_phase_1(
                    ticker, self.cutoff, historical=True, hourly_klines=self.candles_1h
                )

    def test_market_structure_quota_emergency_escapes_analyze_symbol(self):
        latest = self.candles_15m[-1]
        latest[7] = "1000"
        latest[10] = "600"
        phase_1 = {
            "status": "CONTINUE",
            "preOiEligible": True,
            "context": {
                "closed15m": self.candles_15m[-30:],
                "latest": latest,
                "latestClose": float(latest[4]),
                "close4CandlesAgo": float(self.candles_15m[-5][4]),
                "totalVolume1h": 4000.0,
                "takerBuyVolume1h": 2400.0,
                "latestVolume": 1000.0,
                "priceChange": 2.0,
                "breakoutLevel": float(latest[4]) - 1.0,
                "breakoutHolding": True,
                "barsSince": 0,
                "freshness": "FRESH_BREAKOUT",
                "breakoutScore": 15,
                "futuresRvol": 3.0,
                "breakoutCandleRvol": 3.0,
                "breakoutCandleOpenTime": int(latest[0]),
                "breakoutSnapshot": {},
                "breakoutObservationWindow": [],
                "hourly": {
                    "atr14_1h": 2.0, "atrPct1h": 1.0,
                    "smaAtrPct1h": 1.0, "smaAtr14_1h": 2.0,
                    "ema20_1h": float(latest[4]) - 1.0,
                    "ema50_1h": float(latest[4]) - 2.0,
                    "trend1h": "BULLISH", "trendScore": 5,
                },
                "normalizedMove": 1.5,
            },
        }
        signal_time = int(latest[6]) + 1
        oi_history = [
            {
                "timestamp": signal_time - (4 - index) * 900_000,
                "sumOpenInterest": str(100 + index),
                "sumOpenInterestValue": str(1000 + index * 10),
            }
            for index in range(5)
        ]
        ticker = {
            "symbol": "TESTUSDT", "lastPrice": str(latest[4]),
            "quoteVolume": "20000000", "priceChangePercent": "1",
        }
        with patch("main.get_open_interest_history", return_value=oi_history), \
             patch(
                 "main.build_market_structure_shadow",
                 side_effect=scanner.QuotaEmergencyError("MARKET_STRUCTURE_EMERGENCY"),
             ):
            with self.assertRaises(scanner.QuotaEmergencyError):
                scanner.analyze_symbol(
                    ticker, 0.0, self.cutoff, "2026-08-07T00:00:00+00:00",
                    set(), funding_data_available=True,
                    spot_universe_available=False, historical=True, phase_1=phase_1,
                )


if __name__ == "__main__":
    unittest.main()
