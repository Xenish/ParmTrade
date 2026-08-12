import copy
import json
import unittest
from pathlib import Path

from market_structure import MarketStructureConfig, MarketStructureEngine
from market_structure_projection import (
    MARKET_STRUCTURE_PROJECTION_VERSION,
    build_market_structure_projection,
    projection_json_size_bytes,
    resolve_entity,
)
from post_entry_research.collector import validate_market_structure_raw_record
from post_entry_research.market_structure_snapshot import (
    build_market_structure_raw_record,
    build_post_entry_market_structure_summary,
)
from test_market_structure_integration import aligned_series


class MarketStructureV134ProjectionTest(unittest.TestCase):
    def setUp(self):
        self.cutoff = 1_800_000_000_000
        self.candles_15m = aligned_series(192, 900_000, self.cutoff)
        self.candles_1h = aligned_series(168, 3_600_000, self.cutoff)
        self.config = MarketStructureConfig()
        self.native = MarketStructureEngine(self.config).analyze(
            candles_15m=self.candles_15m,
            candles_1h=self.candles_1h,
            analysis_time_ms=self.cutoff,
            reference_price=110.0,
        ).to_dict()
        self.projected = build_market_structure_projection(
            self.native,
            history_bars_15m=192,
            history_bars_1h=168,
        )

    def shadow(self, payload):
        return {
            "marketStructure": payload,
            "marketStructureStatus": "AVAILABLE",
            "marketStructureQualityReasons": [],
            "marketStructureError": None,
        }

    def test_projection_is_deterministic_bounded_and_does_not_mutate_native(self):
        before = json.dumps(self.native, sort_keys=True, separators=(",", ":"))
        second = build_market_structure_projection(
            self.native,
            history_bars_15m=192,
            history_bars_1h=168,
        )
        self.assertEqual(self.projected, second)
        self.assertEqual(before, json.dumps(self.native, sort_keys=True, separators=(",", ":")))
        self.assertNotIn("marketStructure", self.projected)
        self.assertEqual(
            self.projected["integrationProjection"]["version"],
            MARKET_STRUCTURE_PROJECTION_VERSION,
        )
        self.assertLess(
            projection_json_size_bytes(self.projected),
            projection_json_size_bytes(self.native),
        )

    def test_selector_objects_become_resolvable_ids(self):
        for timeframe in ("15m", "1h"):
            sr = self.projected["timeframes"][timeframe]["supportResistance"]
            self.assertTrue(all(isinstance(item, str) for item in sr["supports"]))
            for identifier in sr["supports"]:
                resolved = resolve_entity(sr, identifier, all_key="zones", id_key="zoneId")
                self.assertEqual(resolved["zoneId"], identifier)
            fvg = self.projected["timeframes"][timeframe]["fvg"]
            self.assertTrue(all(isinstance(item, str) for item in fvg["bullishActive"]))
            liquidity = self.projected["timeframes"][timeframe]["liquidity"]
            self.assertTrue(all(isinstance(item, str) for item in liquidity["buySidePools"]))
            for identifier in liquidity["buySidePools"]:
                resolved = resolve_entity(
                    liquidity,
                    identifier,
                    all_key="pools",
                    id_key="liquidityPoolId",
                )
                self.assertEqual(resolved["liquidityPoolId"], identifier)

    def test_legacy_compact_summary_is_projection_invariant(self):
        self.assertEqual(
            build_post_entry_market_structure_summary(self.shadow(self.native)),
            build_post_entry_market_structure_summary(self.shadow(self.projected)),
        )

    def test_projected_raw_record_accepts_causal_remaining_gap_fields(self):
        raw = build_market_structure_raw_record(
            symbol="TESTUSDT",
            analysis_time_ms=self.cutoff,
            shadow=self.shadow(self.projected),
            config_hash=self.config.config_hash(),
        )
        validate_market_structure_raw_record(raw)
        causal_excursion = copy.deepcopy(raw)
        # Compact persistence deliberately omits full zone/reaction histories.
        # Causal remaining-gap state is retained inside the semantic summary.
        nearest = causal_excursion["data"]["summary"]["semantic"]["15m"]["imbalance"].get("nearestBullishFvg")
        if nearest is not None:
            nearest["remainingDistanceAtr"] = 1.25
            nearest["remainingDistancePct"] = 0.5
        validate_market_structure_raw_record(causal_excursion)

    def test_koma_rolling_window_projection_stays_below_one_megabyte(self):
        base = Path(__file__).resolve().parent / "validation_data" / "KOMAUSDT_2026-07-27_2026-08-10"
        candles_15m = json.loads(
            (base / "KOMAUSDT_binance_futures_15m_raw.json").read_text(encoding="utf-8")
        )[-192:]
        candles_1h = json.loads(
            (base / "KOMAUSDT_binance_futures_1h_raw.json").read_text(encoding="utf-8")
        )[-168:]
        native = MarketStructureEngine(self.config).analyze(
            candles_15m=candles_15m,
            candles_1h=candles_1h,
            analysis_time_ms=1_786_320_000_000,
        ).to_dict()
        projected = build_market_structure_projection(
            native, history_bars_15m=192, history_bars_1h=168
        )
        self.assertLess(projection_json_size_bytes(projected), 1_000_000)
        self.assertLess(projection_json_size_bytes(projected), projection_json_size_bytes(native))

    def test_new_temporal_fields_and_real_future_labels_remain_guarded(self):
        raw = build_market_structure_raw_record(
            symbol="TESTUSDT",
            analysis_time_ms=self.cutoff,
            shadow=self.shadow(self.projected),
            config_hash=self.config.config_hash(),
        )
        future_time = copy.deepcopy(raw)
        future_time["data"]["historyCoverageThroughMs"] = self.cutoff + 1
        with self.assertRaises(ValueError):
            validate_market_structure_raw_record(future_time)

        future_label = copy.deepcopy(raw)
        future_label["data"]["futureLabels"] = {}
        with self.assertRaises(ValueError):
            validate_market_structure_raw_record(future_label)


if __name__ == "__main__":
    unittest.main()
