import unittest

from market_structure import MarketStructureConfig, TimeframeConfig


class ConfigTest(unittest.TestCase):
    def test_config_hash_is_deterministic_and_changes_with_math_parameter(self):
        a = MarketStructureConfig()
        b = MarketStructureConfig()
        self.assertEqual(a.config_hash(), b.config_hash())
        changed = MarketStructureConfig(
            timeframe_15m=TimeframeConfig(required_history_bars=192, fvg_min_width_atr=0.20),
            timeframe_1h=TimeframeConfig(required_history_bars=168),
        )
        self.assertNotEqual(a.config_hash(), changed.config_hash())

    def test_config_round_trip(self):
        original = MarketStructureConfig()
        rebuilt = MarketStructureConfig.from_dict(original.to_dict())
        self.assertEqual(original, rebuilt)


if __name__ == "__main__":
    unittest.main()
