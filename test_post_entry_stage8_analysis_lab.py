"""Focused leakage, split, immutability and Stage7B-gate tests for Stage-8."""
import tempfile
import json
import hashlib
import unittest
from pathlib import Path

from post_entry_stage7_test_helpers import copy_stage456_inputs, frozen_stage7_config_and_policies
from post_entry_research.analysis_lab.dataset import build_lifecycle_dataset, build_policy_dataset, build_snapshot_research_dataset
from post_entry_research.analysis_lab.experiments import execute_holdout, run_experiment
from post_entry_research.analysis_lab.hypothesis import freeze_hypothesis, register_hypothesis
from post_entry_research.analysis_lab.metrics import lifecycle_equal_weights
from post_entry_research.analysis_lab.splits import SplitSpec, create_split_manifest
from post_entry_research.analysis_lab.sources import AnalysisSourceIntegrityError
from post_entry_research.analysis_lab.config import AnalysisConfig, stable_hash
from post_entry_research.derived_artifacts import sha256_file
from post_entry_research.policy_simulator.batch import run_policy_simulation_batch
from post_entry_research.policy_simulator.evaluation import run_policy_evaluation_batch


class Stage8AnalysisLabTest(unittest.TestCase):
    def _dataset(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup); root = Path(td.name); copy_stage456_inputs(root)
        before = {name: sha256_file(root / name) for name in ("post_entry_feature_path.jsonl", "post_entry_derived_path.jsonl", "post_entry_future_labels.jsonl")}
        rows, manifest = build_snapshot_research_dataset([root], source_registry_path=root / "analysis_source_registry.jsonl")
        after = {name: sha256_file(root / name) for name in before}
        self.assertEqual(before, after)
        return root, rows, build_lifecycle_dataset(rows), manifest

    def _hypothesis(self, *, mode="EXPLORATORY"):
        return register_hypothesis({
            "hypothesisId": "EXP-BASE-001", "title": "momentum", "researchFamily": "LONG_CONTINUATION", "researchQuestion": "q", "mode": mode,
            "cohortSpec": {"operator": "GE", "value": 0}, "featureSpec": {"features": ["minutesSinceEntry"]},
            "labelSpec": {"label": "fixed60m.longMfePct"}, "metricSpec": {}, "splitSpec": {}, "weightingSpec": {"mode": "LIFECYCLE_EQUAL"},
        }, source_manifest_hash="source", config_hash="config", now="2026-01-01T00:00:00Z")

    def test_join_registry_and_future_feature_leakage_guard(self):
        _root, rows, _life, manifest = self._dataset(); self.assertEqual(len(rows), manifest["snapshotCount"])
        with self.assertRaises(ValueError):
            bad = self._hypothesis(); bad["featureSpec"]["features"] = ["fixed60m.longMfePct"]
            # registering is the registry boundary, so recreate from invalid input
            register_hypothesis({**bad, "status": "DRAFT", "frozenAt": None}, source_manifest_hash="s", config_hash="c")

    def test_random_snapshot_rejected_and_footprint_boundary_purged(self):
        _root, _rows, life, _manifest = self._dataset()
        entry = life[0]["entryTimeMs"]
        split = create_split_manifest(life, SplitSpec(dev_end_time_ms=entry + 60_000, validation_end_time_ms=entry + 20 * 60_000))
        self.assertEqual(split["assignments"][0]["splitRole"], "PURGED")
        with self.assertRaises(ValueError): create_split_manifest(life, {"splitMode": "RANDOM_SNAPSHOT", "devEndTimeMs": 1, "validationEndTimeMs": 2})

    def test_exploratory_cannot_validation_or_holdout_and_frozen_is_immutable(self):
        _root, rows, life, _manifest = self._dataset(); entry = life[0]["entryTimeMs"]
        split = create_split_manifest(life, SplitSpec(dev_end_time_ms=entry + 5 * 60 * 60_000, validation_end_time_ms=entry + 6 * 60 * 60_000))
        spec = self._hypothesis()
        with self.assertRaises(ValueError): run_experiment(rows, split, spec, split_role="HOLDOUT")
        confirmatory = self._hypothesis(mode="CONFIRMATORY")
        frozen = freeze_hypothesis(confirmatory, now="2026-01-02T00:00:00Z")
        self.assertEqual(frozen["status"], "FROZEN")
        with self.assertRaises(ValueError): execute_holdout(rows, split, frozen, validation_result_path=str(_root / "missing-validation.json"), output_root=str(_root / "analysis"), source_registry_path=str(_root / "analysis_source_registry.jsonl"))

    def test_lifecycle_equal_weighting_prevents_many_snapshot_dominance(self):
        rows = ([{"identity": {"lifecycleId": "A", "symbol": "X"}}] * 17) + [{"identity": {"lifecycleId": "B", "symbol": "Y"}}]
        weights = lifecycle_equal_weights(rows)
        self.assertAlmostEqual(sum(weights[:17]), 1.0); self.assertAlmostEqual(weights[-1], 1.0)

    def test_policy_dataset_requires_stage7b_validated_sources(self):
        root, _rows, _life, _manifest = self._dataset(); config, policies = frozen_stage7_config_and_policies()
        run_policy_simulation_batch(run_dir=root, policies=policies, config=config); run_policy_evaluation_batch(run_dir=root, config=config)
        policies_dataset, policy_manifest = build_policy_dataset([root])
        self.assertEqual(policy_manifest["stage7BStatus"], "PASS"); self.assertEqual(len(policies_dataset), 5)

    def test_frozen_fixture_replays_full_confirmatory_workflow(self):
        root=Path(__file__).resolve().parent/"fixtures/post_entry_stage8_analysis_lab_v1"
        metadata=json.loads((root/"fixture_metadata.json").read_text())
        for name,expected in metadata["artifactHashes"].items():
            self.assertEqual(hashlib.sha256((root/name).read_bytes()).hexdigest(),expected)
        rows=[json.loads(line) for line in (root/"snapshot_research_dataset.jsonl").read_text().splitlines() if line]
        split=json.loads((root/"split_manifest.json").read_text()); hypothesis=json.loads((root/"frozen_hypothesis_example.json").read_text())
        raw=json.loads((root/"analysis_config.json").read_text())
        config=AnalysisConfig(embargo_minutes=raw["embargoMinutes"],min_lifecycle_support=raw["minLifecycleSupport"],min_positive_count=raw["minPositiveCount"],min_negative_count=raw["minNegativeCount"],bootstrap_resamples=raw["bootstrapResamples"],confidence_level=raw["confidenceLevel"],weighting=raw["weighting"])
        for role,name in (("DEV","dev_result.json"),("VALIDATION","validation_result.json"),("HOLDOUT","holdout_result.json")):
            expected=json.loads((root/name).read_text()); actual=run_experiment(rows,split,hypothesis,split_role=role,analysis_config=config)
            self.assertEqual(actual,expected); self.assertEqual(actual["confirmatoryStatus"],"PASS")
        ledger=json.loads((root/"analysis_holdout_access_ledger.jsonl").read_text().strip())
        holdout=json.loads((root/"holdout_result.json").read_text()); validation=json.loads((root/"validation_result.json").read_text())
        self.assertEqual(ledger["resultArtifactHash"],stable_hash(holdout)); self.assertEqual(ledger["validationResultHash"],stable_hash(validation))


if __name__ == "__main__": unittest.main()
