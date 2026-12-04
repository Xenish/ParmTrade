"""Frozen-output checks for observation-local Stage-4 preparation."""
import copy
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

import main
from post_entry_research import collector, market_structure_snapshot as snapshots
from test_post_entry_stage4_hardening import available_ms_shadow
from test_post_entry_stage4 import ENTRY, observation, thresholds


BASELINE = "c57309439560f135cd16dd6494494f57fecf2f1e"


def reference_module(path, suffix):
    name = "post_entry_research._preparation_reference_" + suffix
    module = types.ModuleType(name)
    module.__file__ = BASELINE + ":" + path
    module.__package__ = "post_entry_research"
    sys.modules[name] = module
    code = subprocess.check_output(["git", "show", BASELINE + ":" + path])
    exec(compile(code, module.__file__, "exec"), module.__dict__)
    return module


def reference_snapshot_module():
    return reference_module("post_entry_research/market_structure_snapshot.py", "snapshots")


class ProjectionPreparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = reference_snapshot_module()
        cls.native = available_ms_shadow()

    def test_raw_and_persistence_equal_reference_for_native_compact_and_legacy(self):
        compact = snapshots.build_post_entry_market_structure_persistence(self.native)
        cases = [self.native, {**self.native, "marketStructure": compact},
                 {"marketStructure": {"timeframes": {}}, "marketStructureStatus": "PARTIAL"},
                 {"marketStructure": None, "marketStructureStatus": "UNAVAILABLE"}]
        for shadow in cases:
            for telemetry in (False, True):
                with self.subTest(telemetry=telemetry, status=shadow.get("marketStructureStatus")):
                    before = copy.deepcopy(shadow)
                    for module in (self.old, snapshots):
                        result = module.build_market_structure_raw_record(
                            symbol="TESTUSDT", analysis_time_ms=ENTRY, shadow=shadow,
                            config_hash="test", include_telemetry=telemetry,
                        )
                        if module is self.old:
                            expected = result
                        else:
                            self.assertEqual(result, expected)
                    self.assertEqual(
                        snapshots.build_post_entry_market_structure_persistence(shadow, include_telemetry=telemetry),
                        self.old.build_post_entry_market_structure_persistence(shadow, include_telemetry=telemetry),
                    )
                    self.assertEqual(shadow, before)

    def test_raw_builder_computes_summary_once_and_detaches_results(self):
        with patch.object(snapshots, "build_post_entry_market_structure_summary", wraps=snapshots.build_post_entry_market_structure_summary) as summary:
            first = snapshots.build_market_structure_raw_record(
                symbol="TESTUSDT", analysis_time_ms=ENTRY, shadow=self.native, config_hash="test",
            )
        self.assertEqual(summary.call_count, 1)
        first["data"].clear()
        second = snapshots.build_market_structure_raw_record(
            symbol="TESTUSDT", analysis_time_ms=ENTRY, shadow=self.native, config_hash="test",
        )
        self.assertTrue(second["data"])


if __name__ == "__main__":
    unittest.main()
