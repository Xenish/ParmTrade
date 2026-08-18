import ast
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from post_entry_research import (
    DEFAULT_POST_ENTRY_CONFIG,
    FORBIDDEN_FUTURE_KEYS,
    POST_ENTRY_ENGINE_VERSION,
    POST_ENTRY_RESEARCH_MODE,
    POST_ENTRY_SCHEMA_VERSION,
    PostEntryConfig,
    PostEntryLifecyclePlan,
    PostEntrySnapshotIdentity,
    assert_future_safe_live_contract,
    build_lifecycle_plan,
    build_path_snapshot_id,
    build_snapshot_identity,
    find_forbidden_future_paths,
    planned_snapshot_offsets_minutes,
    planned_snapshot_times_ms,
    post_entry_config_hash,
)
from post_entry_research.models import _construct_lifecycle_plan, _construct_snapshot_identity
from stage0_baseline import load_stage0_fixture, verify_stage0_fixture
from test_post_entry_stage0 import build_current_stage0_payload

BASE_DIR = Path(__file__).resolve().parent
ENTRY_TIME = 1_785_947_400_000
LIFECYCLE_ID = "TESTUSDT-1785947400000"
EXPECTED_STAGE0_HASH = "302b8c2990eb688f1287f50547f4b92c3f1ef56d117fbadb95204e1e17445827"
# Stage 1 froze production bytes while its domain layer was being introduced.
# Stage 2 intentionally refactors main.py behind an exact scanner-parity fixture, so
# main.py byte identity is now owned by Stage-2 semantic parity rather than this
# Stage-1-only byte assertion. All other Stage-0 protected files remain immutable.
EXPECTED_PROTECTED_SHA = {
    "candidate_variants.py": "9c7e017825c3d778b0e09355671c52951cc26ffc100bbed9907b45b1024e99d4",
    "mfe_path.py": "93e2bf356bf670bdfe0844f9f1eacd8857403b1d17a86f062f2584c938fedc0c",
    "tp_sl.py": "baddab675c6c735e66a3f75d155bfecdacd986e376eca35a874ab7db91d74eac",
    # PHASE 0 accepted resolver-compatible baseline; PHASE 1 must preserve it.
    "backtest_lab.py": "594788eaa7f054923cb89b6b331adf0609fabd1d08b69cfb55ca41ce98481ff3",
    "stage0_baseline.py": "62888bb1a3fd82361a031640f84da6ebc764913ab0744fdc81067a815c0a1bce",
    "fixtures/post_entry_stage0_baseline_v1_1.json": "aa242801f6abfb7246c72204a7c36dd29e13814fb922ace5bf1f77737fa1ad80",
    "test_post_entry_stage0.py": "9060312aa19984327e4874c7a42bb406e7f1191b0ca167167ff41a0d47af04f9",
}
PROTECTED_IMPORT_ROOTS = {
    "main", "candidate_variants", "tp_sl", "mfe_path", "backtest_lab",
    "api_quota", "market_structure", "requests",
}
CORE_PACKAGE_FILES = (
    "post_entry_research/version.py",
    "post_entry_research/config.py",
    "post_entry_research/models.py",
    "post_entry_research/analysis_contract.py",
)
PRODUCTION_FILES = (
    "main.py", "candidate_variants.py", "mfe_path.py", "tp_sl.py",
    "backtest_lab.py", "api_quota.py",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def default_plan():
    return build_lifecycle_plan(
        LIFECYCLE_ID, "TESTUSDT", "LONG", ENTRY_TIME, 100.0,
        DEFAULT_POST_ENTRY_CONFIG,
    )


class VersionContractTest(unittest.TestCase):
    def test_versions_are_exact(self):
        self.assertEqual(POST_ENTRY_SCHEMA_VERSION, "1.0")
        self.assertEqual(POST_ENTRY_ENGINE_VERSION, "1.0-shadow")
        self.assertEqual(POST_ENTRY_RESEARCH_MODE, "SHADOW")


class ConfigContractTest(unittest.TestCase):
    def test_default_config_exact(self):
        self.assertEqual(DEFAULT_POST_ENTRY_CONFIG.to_dict(), {
            "enabled": True,
            "intervalMinutes": 15,
            "horizonMinutes": 240,
            "includeEntrySnapshot": True,
            "sourceDirections": ["LONG"],
        })

    def test_config_is_immutable(self):
        with self.assertRaises((AttributeError, TypeError)):
            DEFAULT_POST_ENTRY_CONFIG.interval_minutes = 30

    def test_serialized_dict_mutation_does_not_mutate_config(self):
        value = DEFAULT_POST_ENTRY_CONFIG.to_dict()
        value["intervalMinutes"] = 999
        value["sourceDirections"].append("SHORT")
        self.assertEqual(DEFAULT_POST_ENTRY_CONFIG.interval_minutes, 15)
        self.assertEqual(DEFAULT_POST_ENTRY_CONFIG.source_directions, ("LONG",))

    def test_invalid_interval_and_horizon_rejected(self):
        for kwargs in (
            {"interval_minutes": 0}, {"interval_minutes": -15},
            {"horizon_minutes": 0}, {"horizon_minutes": -240},
            {"interval_minutes": 17, "horizon_minutes": 240},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                PostEntryConfig(**kwargs)

    def test_bool_as_int_rejected(self):
        for kwargs in ({"interval_minutes": True}, {"horizon_minutes": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(TypeError):
                PostEntryConfig(**kwargs)

    def test_boolean_fields_require_real_bool(self):
        for kwargs in ({"enabled": 1}, {"include_entry_snapshot": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(TypeError):
                PostEntryConfig(**kwargs)

    def test_source_direction_validation(self):
        invalid = [
            {"source_directions": ()},
            {"source_directions": ("LONG", "LONG")},
            {"source_directions": ("SIDEWAYS",)},
            {"source_directions": ["LONG"]},
        ]
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                PostEntryConfig(**kwargs)
        self.assertEqual(PostEntryConfig(source_directions=("LONG", "SHORT")).source_directions, ("LONG", "SHORT"))

    def test_config_hash_is_deterministic_lowercase_hex(self):
        values = {post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG) for _ in range(100)}
        self.assertEqual(len(values), 1)
        value = values.pop()
        self.assertEqual(len(value), 64)
        self.assertRegex(value, r"^[0-9a-f]{64}$")

    def test_config_hash_changes_with_semantic_fields(self):
        baseline = post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG)
        variants = (
            PostEntryConfig(enabled=False),
            PostEntryConfig(interval_minutes=30),
            PostEntryConfig(horizon_minutes=120),
            PostEntryConfig(include_entry_snapshot=False),
            PostEntryConfig(source_directions=("LONG", "SHORT")),
        )
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertNotEqual(post_entry_config_hash(variant), baseline)

    def test_hash_is_json_insertion_order_independent_by_contract(self):
        # to_dict key order is not used by hashing; sorted canonical JSON is.
        expected = post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG)
        shuffled = {
            "sourceDirections": ["LONG"], "enabled": True,
            "includeEntrySnapshot": True, "horizonMinutes": 240, "intervalMinutes": 15,
        }
        canonical = json.dumps(shuffled, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        self.assertEqual(hashlib.sha256(canonical.encode()).hexdigest(), expected)


class PlanningContractTest(unittest.TestCase):
    def test_default_offsets_exact(self):
        self.assertEqual(planned_snapshot_offsets_minutes(), tuple(range(0, 241, 15)))
        self.assertEqual(len(planned_snapshot_offsets_minutes()), 17)

    def test_no_entry_snapshot_offsets_are_15_to_240(self):
        config = PostEntryConfig(include_entry_snapshot=False)
        self.assertEqual(planned_snapshot_offsets_minutes(config), tuple(range(15, 241, 15)))

    def test_default_times_exact(self):
        expected = tuple(ENTRY_TIME + offset * 60_000 for offset in range(0, 241, 15))
        actual = planned_snapshot_times_ms(ENTRY_TIME)
        self.assertEqual(actual, expected)
        self.assertEqual(actual[0], ENTRY_TIME)
        self.assertEqual(actual[-1], ENTRY_TIME + 240 * 60_000)
        self.assertEqual(len(actual), len(set(actual)))
        self.assertEqual(actual, tuple(sorted(actual)))

    def test_entry_time_validation(self):
        for value in (-1, True, 1.5, "123"):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                planned_snapshot_times_ms(value)


class LifecyclePlanContractTest(unittest.TestCase):
    def test_default_plan_exact(self):
        plan = default_plan()
        self.assertEqual(plan.end_time_ms, 1_785_961_800_000)
        self.assertEqual(plan.planned_snapshot_count, 17)
        self.assertEqual(plan.planned_snapshot_times_ms[0], ENTRY_TIME)
        self.assertEqual(plan.planned_snapshot_times_ms[-1], plan.end_time_ms)
        self.assertEqual(plan.source_direction, "LONG")

    def test_plan_to_dict_is_json_safe_and_detached(self):
        plan = default_plan()
        value = plan.to_dict()
        json.dumps(value, allow_nan=False)
        self.assertIsInstance(value["plannedSnapshotTimesMs"], list)
        value["plannedSnapshotTimesMs"][0] = 0
        self.assertEqual(plan.planned_snapshot_times_ms[0], ENTRY_TIME)

    def test_invalid_identity_time_price_rejected(self):
        cases = (
            {"lifecycle_id": "", "symbol": "TESTUSDT", "source_direction": "LONG", "entry_time_ms": ENTRY_TIME, "entry_price": 100},
            {"lifecycle_id": LIFECYCLE_ID, "symbol": "", "source_direction": "LONG", "entry_time_ms": ENTRY_TIME, "entry_price": 100},
            {"lifecycle_id": LIFECYCLE_ID, "symbol": "TEST", "source_direction": "SIDEWAYS", "entry_time_ms": ENTRY_TIME, "entry_price": 100},
            {"lifecycle_id": LIFECYCLE_ID, "symbol": "TEST", "source_direction": "LONG", "entry_time_ms": True, "entry_price": 100},
            {"lifecycle_id": LIFECYCLE_ID, "symbol": "TEST", "source_direction": "LONG", "entry_time_ms": -1, "entry_price": 100},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                build_lifecycle_plan(**kwargs)

    def test_entry_price_must_be_finite_positive_and_not_bool(self):
        for price in (0, -1, float("nan"), float("inf"), float("-inf"), True):
            with self.subTest(price=price), self.assertRaises((TypeError, ValueError)):
                build_lifecycle_plan(LIFECYCLE_ID, "TESTUSDT", "LONG", ENTRY_TIME, price)

    def test_direction_must_be_enabled_by_config(self):
        with self.assertRaises(ValueError):
            build_lifecycle_plan(LIFECYCLE_ID, "TEST", "SHORT", ENTRY_TIME, 100)
        config = PostEntryConfig(source_directions=("SHORT",))
        plan = build_lifecycle_plan("SHORT-L1", "TEST", "SHORT", ENTRY_TIME, 100, config)
        self.assertEqual(plan.source_direction, "SHORT")

    def test_direct_lifecycle_plan_construction_is_rejected(self):
        with self.assertRaises(TypeError):
            PostEntryLifecyclePlan()
        with self.assertRaises(TypeError):
            PostEntryLifecyclePlan(
                lifecycle_id="L",
                symbol="SYM",
                source_direction="LONG",
                entry_time_ms=ENTRY_TIME,
                entry_price=100.0,
                end_time_ms=ENTRY_TIME + 60_000,
                planned_snapshot_count=2,
                planned_snapshot_times_ms=(ENTRY_TIME + 30_000, ENTRY_TIME + 60_000),
            )

    def test_lifecycle_plan_fields_are_immutable_after_builder(self):
        plan = default_plan()
        with self.assertRaises((AttributeError, TypeError)):
            plan.end_time_ms = 0
        with self.assertRaises((AttributeError, TypeError)):
            plan.planned_snapshot_times_ms = ()

    def test_internal_lifecycle_constructor_still_validates_derived_schedule(self):
        with self.assertRaises(ValueError):
            _construct_lifecycle_plan(
                lifecycle_id="L",
                symbol="SYM",
                source_direction="LONG",
                entry_time_ms=ENTRY_TIME,
                entry_price=100.0,
                end_time_ms=ENTRY_TIME + 60_000,
                planned_snapshot_count=2,
                planned_snapshot_times_ms=(ENTRY_TIME + 30_000, ENTRY_TIME + 60_000),
            )

    def test_same_symbol_multiple_lifecycles_remain_isolated(self):
        a = build_lifecycle_plan("TEST-A", "TESTUSDT", "LONG", ENTRY_TIME, 100)
        b = build_lifecycle_plan("TEST-B", "TESTUSDT", "LONG", ENTRY_TIME + 90 * 60_000, 110)
        self.assertEqual(a.symbol, b.symbol)
        self.assertNotEqual(a.lifecycle_id, b.lifecycle_id)
        self.assertNotEqual(a.entry_time_ms, b.entry_time_ms)
        self.assertNotEqual(a.planned_snapshot_times_ms, b.planned_snapshot_times_ms)
        self.assertNotEqual(
            build_path_snapshot_id(a.lifecycle_id, a.planned_snapshot_times_ms[0]),
            build_path_snapshot_id(b.lifecycle_id, b.planned_snapshot_times_ms[0]),
        )


class SnapshotIdentityContractTest(unittest.TestCase):
    def test_direct_snapshot_identity_construction_is_rejected(self):
        with self.assertRaises(TypeError):
            PostEntrySnapshotIdentity()
        with self.assertRaises(TypeError):
            PostEntrySnapshotIdentity(
                path_snapshot_id="WRONG",
                lifecycle_id="L",
                symbol="SYM",
                source_direction="LONG",
                entry_time_ms=ENTRY_TIME,
                entry_price=100.0,
                analysis_time_ms=ENTRY_TIME + 45 * 60_000,
                minutes_since_entry=999,
                bars_since_entry=999,
                is_entry_snapshot=False,
            )

    def test_snapshot_identity_fields_are_immutable_after_builder(self):
        identity = build_snapshot_identity(default_plan(), ENTRY_TIME + 45 * 60_000)
        with self.assertRaises((AttributeError, TypeError)):
            identity.path_snapshot_id = "WRONG"
        with self.assertRaises((AttributeError, TypeError)):
            identity.minutes_since_entry = 999
        with self.assertRaises((AttributeError, TypeError)):
            identity.bars_since_entry = 999

    def test_internal_snapshot_constructor_validates_path_and_elapsed_contract(self):
        common = dict(
            lifecycle_id="L",
            symbol="SYM",
            source_direction="LONG",
            entry_time_ms=ENTRY_TIME,
            entry_price=100.0,
            analysis_time_ms=ENTRY_TIME + 45 * 60_000,
            bars_since_entry=3,
            is_entry_snapshot=False,
        )
        with self.assertRaises(ValueError):
            _construct_snapshot_identity(path_snapshot_id="WRONG", minutes_since_entry=45, **common)
        with self.assertRaises(ValueError):
            _construct_snapshot_identity(
                path_snapshot_id=f"L:{ENTRY_TIME + 45 * 60_000}",
                minutes_since_entry=999,
                **common,
            )

    def test_t0_t45_t240_identities(self):
        plan = default_plan()
        cases = ((0, 0, 0, True), (45, 45, 3, False), (240, 240, 16, False))
        for offset, minutes, bars, is_entry in cases:
            with self.subTest(offset=offset):
                time_ms = ENTRY_TIME + offset * 60_000
                identity = build_snapshot_identity(plan, time_ms)
                self.assertEqual(identity.path_snapshot_id, f"{LIFECYCLE_ID}:{time_ms}")
                self.assertEqual(identity.minutes_since_entry, minutes)
                self.assertEqual(identity.bars_since_entry, bars)
                self.assertEqual(identity.is_entry_snapshot, is_entry)

    def test_path_id_determinism_and_collision_resistance_contract(self):
        first = build_path_snapshot_id("LIFE-A", ENTRY_TIME)
        self.assertEqual(first, build_path_snapshot_id("LIFE-A", ENTRY_TIME))
        self.assertNotEqual(first, build_path_snapshot_id("LIFE-B", ENTRY_TIME))
        self.assertNotEqual(first, build_path_snapshot_id("LIFE-A", ENTRY_TIME + 15 * 60_000))

    def test_unplanned_and_outside_times_rejected(self):
        plan = default_plan()
        for time_ms in (
            ENTRY_TIME - 15 * 60_000,
            ENTRY_TIME + 7 * 60_000,
            ENTRY_TIME + 241 * 60_000,
            ENTRY_TIME + 255 * 60_000,
        ):
            with self.subTest(time_ms=time_ms), self.assertRaises((TypeError, ValueError)):
                build_snapshot_identity(plan, time_ms)

    def test_snapshot_builder_rejects_schedule_config_drift(self):
        plan = default_plan()
        with self.assertRaises(ValueError):
            build_snapshot_identity(plan, ENTRY_TIME + 30 * 60_000, PostEntryConfig(interval_minutes=30))

    def test_identity_serialization_is_detached_and_json_safe(self):
        identity = build_snapshot_identity(default_plan(), ENTRY_TIME + 45 * 60_000)
        value = identity.to_dict()
        json.dumps(value, allow_nan=False)
        value["minutesSinceEntry"] = 999
        self.assertEqual(identity.minutes_since_entry, 45)


class FutureSafetyContractTest(unittest.TestCase):
    def test_clean_contract_has_no_forbidden_path(self):
        self.assertEqual(find_forbidden_future_paths({"price": {"current": 100}}), ())
        assert_future_safe_live_contract({"price": {"current": 100}})

    def test_nested_dict_future_field_is_caught(self):
        value = {"price": {"futureLabels": {}}}
        self.assertEqual(find_forbidden_future_paths(value), ("$.price.futureLabels",))
        with self.assertRaises(ValueError):
            assert_future_safe_live_contract(value)

    def test_nested_list_future_field_is_caught(self):
        value = {"items": [{"ok": 1}, {"futureShortMfe4h": 2.0}]}
        self.assertEqual(find_forbidden_future_paths(value), ("$.items[1].futureShortMfe4h",))

    def test_guard_is_non_vacuous_under_mutation(self):
        live = default_plan().to_dict()
        live["futureLabels"] = {"LEAK": True}
        paths = find_forbidden_future_paths(live)
        self.assertIn("$.futureLabels", paths)
        with self.assertRaises(ValueError):
            assert_future_safe_live_contract(live)

    def test_required_future_key_family_is_reserved(self):
        for key in (
            "postEntryResearch", "futureLabels", "remainingLongMfePct",
            "futureLongMaePct", "futureShortMfe4h", "futureShortMae4h",
            "futureGiveback", "minutesUntilPeak", "minutesUntilOriginalLongPeak",
        ):
            self.assertIn(key, FORBIDDEN_FUTURE_KEYS)


class FixtureContractTest(unittest.TestCase):
    def test_stage1_fixture_matches_current_builders_exactly(self):
        fixture = json.loads((BASE_DIR / "fixtures/post_entry_stage1_contract_v1.json").read_text(encoding="utf-8"))
        plan = default_plan()
        actual = {
            "fixtureVersion": "post-entry-stage1-contract-v1",
            "versions": {
                "schemaVersion": POST_ENTRY_SCHEMA_VERSION,
                "engineVersion": POST_ENTRY_ENGINE_VERSION,
                "researchMode": POST_ENTRY_RESEARCH_MODE,
            },
            "config": DEFAULT_POST_ENTRY_CONFIG.to_dict(),
            "configHash": post_entry_config_hash(DEFAULT_POST_ENTRY_CONFIG),
            "lifecyclePlan": plan.to_dict(),
            "entrySnapshotIdentity": build_snapshot_identity(plan, ENTRY_TIME).to_dict(),
            "middleSnapshotIdentity": build_snapshot_identity(plan, ENTRY_TIME + 45 * 60_000).to_dict(),
            "lastSnapshotIdentity": build_snapshot_identity(plan, ENTRY_TIME + 240 * 60_000).to_dict(),
        }
        self.assertEqual(actual, fixture)

    def test_fixture_is_not_rewritten_during_verification(self):
        path = BASE_DIR / "fixtures/post_entry_stage1_contract_v1.json"
        before = path.read_bytes()
        # Exact comparison above is the verifier; no write API exists in package.
        json.loads(before)
        after = path.read_bytes()
        self.assertEqual(before, after)


class DependencyAndRegressionContractTest(unittest.TestCase):
    def test_core_package_has_no_protected_or_network_imports(self):
        for relative in CORE_PACKAGE_FILES:
            path = BASE_DIR / relative
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            with self.subTest(file=relative):
                self.assertFalse(imported & PROTECTED_IMPORT_ROOTS, imported & PROTECTED_IMPORT_ROOTS)

    def test_reverse_dependency_remains_forbidden_after_stage3_main_integration(self):
        # Stage 3 explicitly permits main/orchestrator -> post_entry_research.
        # Other production engines remain independent, while the post-entry
        # package itself is protected by the AST dependency test above.
        for relative in PRODUCTION_FILES:
            text = (BASE_DIR / relative).read_text(encoding="utf-8")
            with self.subTest(file=relative):
                if relative == "main.py":
                    self.assertIn("post_entry_research", text)
                else:
                    self.assertNotIn("post_entry_research", text)

    def test_package_import_has_no_filesystem_side_effect(self):
        with TemporaryDirectory() as directory:
            env = os.environ.copy()
            inherited_pythonpath = env.get("PYTHONPATH")
            env["PYTHONPATH"] = (
                str(BASE_DIR) if not inherited_pythonpath
                else os.pathsep.join((str(BASE_DIR), inherited_pythonpath))
            )
            before = sorted(Path(directory).iterdir())
            subprocess.run(
                [sys.executable, "-c", "import post_entry_research; print(post_entry_research.POST_ENTRY_SCHEMA_VERSION)"],
                cwd=directory, env=env, check=True, capture_output=True, text=True,
            )
            after = sorted(Path(directory).iterdir())
            self.assertEqual(before, after)

    def test_stage0_semantic_baseline_is_unchanged(self):
        payload = build_current_stage0_payload()
        result = verify_stage0_fixture(payload, load_stage0_fixture())
        self.assertTrue(result["verified"])
        self.assertEqual(result["semanticHash"], EXPECTED_STAGE0_HASH)

    def test_protected_stage0_and_production_hashes_are_unchanged(self):
        for relative, expected in EXPECTED_PROTECTED_SHA.items():
            with self.subTest(file=relative):
                self.assertEqual(sha256_file(BASE_DIR / relative), expected)


if __name__ == "__main__":
    unittest.main()
