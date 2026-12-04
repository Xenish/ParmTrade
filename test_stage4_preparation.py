"""Frozen-output checks for observation-local Stage-4 preparation."""
import copy
import subprocess
import sys
import types
import unittest
import tempfile
import json
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

import main
from post_entry_research import collector, market_structure_snapshot as snapshots
from test_post_entry_stage4_hardening import available_ms_shadow
from test_post_entry_stage4 import ENTRY, observation, thresholds
from test_post_entry_stage4 import IV15, IV1H, series, oi_series
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.scheduler import get_due_snapshot_obligations
from post_entry_research.acquisition import FrozenMarketDataProvider
from post_entry_research.state_store import PostEntryTrackerStateStore
from market_structure_research.payload_store import ResearchPayloadStore, artifact_storage_contract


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


def group_obligations(count=3, *, include_short=False):
    config = replace(DEFAULT_POST_ENTRY_CONFIG, source_directions=("LONG", "SHORT"))
    repo = PostEntryTrackerRepository(config)
    for i in range(count):
        repo.register_plan(build_lifecycle_plan(
            f"L{i}", "TESTUSDT", "SHORT" if include_short and i == 2 else "LONG",
            ENTRY if i == 0 else ENTRY - IV15, 100. + i,
            config,
        ))
    return tuple(o for o in get_due_snapshot_obligations(repo, ENTRY) if o.analysis_time_ms == ENTRY)


def reference_collector_module():
    module = reference_module("post_entry_research/collector.py", "collector")
    old = reference_snapshot_module()
    module.build_market_structure_raw_record = old.build_market_structure_raw_record
    module.build_post_entry_market_structure_summary = old.build_post_entry_market_structure_summary
    return module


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


class GroupPreparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = reference_collector_module()
        cls.native = available_ms_shadow()

    def test_prepared_rows_equal_reference_in_mixed_telemetry_and_entry_groups(self):
        for count in (1, 2, 3):
            obs = observation("TESTUSDT", ENTRY, market_structure=copy.deepcopy(self.native))
            original = copy.deepcopy(obs)
            obligations = group_obligations(count)
            context = collector._PreparedGroupObservation(obligations[0], obs, "POINT_IN_TIME_FETCH", thresholds())
            with patch.object(collector, "build_post_entry_market_structure_summary", wraps=collector.build_post_entry_market_structure_summary) as summary:
                rows = [collector._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context) for o in obligations]
            expected = [self.old._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds()) for o in obligations]
            self.assertEqual(rows, expected)
            self.assertEqual(summary.call_count, 2)
            self.assertEqual(obs, original)
            rows[0][0]["features"].clear()
            self.assertTrue(collector._build_feature_row(obligations[0], obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context)[0]["features"])

    def test_owned_snapshot_survives_source_mutation_and_rejects_other_context(self):
        obs = observation("TESTUSDT", ENTRY, market_structure=copy.deepcopy(self.native))
        o = group_obligations(1)[0]
        context = collector._PreparedGroupObservation(o, obs, "POINT_IN_TIME_FETCH", thresholds())
        before = collector._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context)
        obs["marketStructureShadow"].clear()
        self.assertEqual(before, collector._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context))
        with self.assertRaises(collector.PostEntryCollectionIntegrityError):
            collector._build_feature_row(o, copy.deepcopy(obs), observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context)

    def test_current_long_only_contract_still_rejects_short_rows(self):
        obs = observation("TESTUSDT", ENTRY, market_structure=copy.deepcopy(self.native))
        o = group_obligations(3, include_short=True)[-1]
        context = collector._PreparedGroupObservation(o, obs, "POINT_IN_TIME_FETCH", thresholds())
        for module, extra in ((self.old, {}), (collector, {"_prepared": context})):
            with self.assertRaisesRegex(ValueError, "source_direction"):
                module._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), **extra)

    def test_collector_owned_path_and_unique_variants_are_detached(self):
        for n in (1, 2, 3):
            obs = observation("TESTUSDT", ENTRY, market_structure=copy.deepcopy(self.native))
            before = copy.deepcopy(obs)
            obligations = group_obligations(n)
            context = collector._prepare_group_observation(obligations, obs, "POINT_IN_TIME_FETCH", thresholds())
            actual = [collector._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context) for o in obligations]
            expected = [self.old._build_feature_row(o, obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds()) for o in obligations]
            self.assertEqual(actual, expected)
            self.assertEqual(obs, before)
            actual[0][1]["data"].clear()
            self.assertEqual(collector._build_feature_row(obligations[0], obs, observation_source="POINT_IN_TIME_FETCH", thresholds=thresholds(), _prepared=context), expected[0])

    def test_referenced_collector_bytes_and_dedup_counters_equal_reference(self):
        outputs = []
        for module in (self.old, collector):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                store = ResearchPayloadStore(root, create=True, defer_manifest_materialization=True)
                store.checkpoint_manifest(materialize=False)
                (root / "run_metadata.json").write_text(json.dumps({"mode": "BATCH_HISTORICAL", "artifactStorage": artifact_storage_contract()}))
                repo = PostEntryTrackerRepository()
                for i in range(3):
                    repo.register_plan(build_lifecycle_plan(f"L{i}", "TESTUSDT", "LONG", ENTRY, 100. + i, DEFAULT_POST_ENTRY_CONFIG))
                state = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
                state.save(repo)
                provider = FrozenMarketDataProvider({("TESTUSDT", ENTRY): observation("TESTUSDT", ENTRY, market_structure=self.native)})
                module.run_post_entry_collection_pass(
                    repository=repo, state_store=state, timeline=[], provider=provider,
                    run_dir=root, scan_end_ms=ENTRY, collection_as_of_ms=ENTRY,
                    thresholds=thresholds(), max_workers=2,
                )
                outputs.append({str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()})
        self.assertEqual(outputs[0], outputs[1])


if __name__ == "__main__":
    unittest.main()
