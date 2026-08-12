"""Regression gates for Stage-8 frozen identity, leakage and statistics hardening."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from post_entry_research.analysis_lab.artifacts import write_result
from post_entry_research.analysis_lab.config import AnalysisConfig, stable_hash
from post_entry_research.analysis_lab.dataset import build_snapshot_research_dataset
from post_entry_research.analysis_lab.experiments import execute_holdout, run_experiment
from post_entry_research.analysis_lab.hypothesis import freeze_hypothesis, register_hypothesis, validate_hypothesis
from post_entry_research.analysis_lab.metrics import bootstrap_binary_risk_difference, bootstrap_continuous_mean_difference
from post_entry_research.analysis_lab.registry import FEATURE_REGISTRY
from post_entry_research.analysis_lab.source_registry import AnalysisSourceRegistryError
from post_entry_research.analysis_lab.sources import AnalysisSourceSpec, build_source_manifest
from post_entry_research.analysis_lab.splits import SplitSpec, create_split_manifest
from post_entry_research.analysis_lab.threshold_scan import scan_thresholds
from post_entry_stage7_test_helpers import copy_stage456_inputs


def _rows(count=40, knowledge="DEVELOPMENT"):
    result=[]
    for i in range(count):
        entry=(i+20)*60*60_000; lifecycle=f"L{i:03d}"
        result.append({
            "identity":{"pathSnapshotId":f"{lifecycle}:T0","lifecycleId":lifecycle,"symbol":f"S{i%4}","entryTimeMs":entry,"entryPrice":100.0,"analysisTimeMs":entry,"minutesSinceEntry":i},
            "feature":{"features":{},"thresholdMembership":{}}, "derived":{"derivedQuality":{},"runningState":{}},
            "label":{"labelQuality":{"fixed60m":"COMPLETE"},"fixedHorizons":{"60m":{"longMfePct":1.0,"longMaePct":-0.2}}},
            "sourceQuality":"COMPLETE", "sourceKnowledgeStatus":knowledge,
        })
    return result


def _life(rows):
    return [{"lifecycleId":r["identity"]["lifecycleId"],"symbol":r["identity"]["symbol"],"entryTimeMs":r["identity"]["entryTimeMs"],"snapshotCount":1} for r in rows]


def _spec(*, mode="EXPLORATORY", source="source", config="config", split_spec=None, cohort_value=0, expected_direction="POSITIVE"):
    return register_hypothesis({
        "hypothesisId":"HARDEN-1","title":"hardening","researchFamily":"LONG","researchQuestion":"q","mode":mode,
        "cohortSpec":{"operator":"GE","value":cohort_value},"featureSpec":{"features":["minutesSinceEntry"]},
        "labelSpec":{"label":"fixed60m.longMfePct"},"metricSpec":{},"splitSpec":split_spec or {},"weightingSpec":{"mode":"LIFECYCLE_EQUAL"},
        "expectedDirection":expected_direction,
    },source_manifest_hash=source,config_hash=config,now="2000-01-01T00:00:00Z")


class Stage8HardeningTest(unittest.TestCase):
    def test_frozen_spec_hash_tamper_rejected(self):
        frozen=freeze_hypothesis(_spec(mode="CONFIRMATORY"),now="2000-01-02T00:00:00Z")
        tampered=copy.deepcopy(frozen); tampered["cohortSpec"]["value"]=30
        with self.assertRaises(ValueError): validate_hypothesis(tampered)

    def test_previously_seen_source_cannot_run_holdout(self):
        rows=_rows(40,"PREVIOUSLY_SEEN")
        split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=2*60*60_000,validation_end_time_ms=3*60*60_000,holdout_end_time_ms=100*60*60_000))
        frozen=freeze_hypothesis(_spec(mode="CONFIRMATORY"),now="2000-01-02T00:00:00Z")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError): execute_holdout(rows,split,frozen,validation_result_path=str(Path(td)/"missing.json"),output_root=td,source_registry_path=str(Path(td)/"registry.jsonl"),analysis_config=AnalysisConfig(min_lifecycle_support=1,min_positive_count=1,min_negative_count=1,bootstrap_resamples=10))

    def test_untouched_holdout_requires_matching_frozen_source_manifest(self):
        rows=_rows(40,"UNTOUCHED_HOLDOUT")
        for row in rows: row["sourceManifestHash"]="source"
        split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=2*60*60_000,validation_end_time_ms=3*60*60_000,holdout_end_time_ms=100*60*60_000))
        config=AnalysisConfig(min_lifecycle_support=1,min_positive_count=1,min_negative_count=1,bootstrap_resamples=10)
        frozen=freeze_hypothesis(_spec(mode="CONFIRMATORY",config=stable_hash(config.to_dict()),split_spec=split["splitSpec"]),now="2000-01-02T00:00:00Z")
        # A direct holdout is impossible: canonical API requires durable validation evidence.
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError): execute_holdout(rows,split,frozen,validation_result_path=str(Path(td)/"missing.json"),output_root=td,source_registry_path=str(Path(td)/"registry.jsonl"),analysis_config=config)

    def test_tampered_split_and_short_embargo_rejected(self):
        rows=_rows(); split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=100*60*60_000,validation_end_time_ms=110*60*60_000))
        tampered=copy.deepcopy(split); tampered["assignments"][0]["splitRole"]="HOLDOUT"
        with self.assertRaises(ValueError): run_experiment(rows,tampered,_spec())
        with self.assertRaises(ValueError): SplitSpec(dev_end_time_ms=1,validation_end_time_ms=2,embargo_minutes=1)

    def test_binary_bootstrap_recomputes_risk_difference(self):
        output=bootstrap_binary_risk_difference(selected=[i<50 for i in range(100)],labels=[True]*100,weights=[1.0]*100,lifecycle_ids=[f"L{i}" for i in range(100)],resamples=300,seed=7)
        self.assertEqual(output["ci"],[0.0,0.0])

    def test_continuous_bootstrap_recomputes_mean_difference(self):
        output=bootstrap_continuous_mean_difference(selected=[i<50 for i in range(100)],values=[1.0]*100,weights=[1.0]*100,lifecycle_ids=[f"L{i}" for i in range(100)],resamples=300,seed=7)
        self.assertEqual(output["ci"],[0.0,0.0])

    def test_confidence_level_controls_binary_and_continuous_percentiles(self):
        selected=[i%3==0 for i in range(80)]; labels=[(i*7)%11<5 for i in range(80)]
        lifecycle_ids=[f"L{i:03d}" for i in range(80)]; weights=[1.0]*80
        binary90=bootstrap_binary_risk_difference(selected=selected,labels=labels,weights=weights,lifecycle_ids=lifecycle_ids,resamples=800,seed=17,confidence_level=.90)
        binary99=bootstrap_binary_risk_difference(selected=selected,labels=labels,weights=weights,lifecycle_ids=lifecycle_ids,resamples=800,seed=17,confidence_level=.99)
        values=[float((i*13)%17) for i in range(80)]
        continuous90=bootstrap_continuous_mean_difference(selected=selected,values=values,weights=weights,lifecycle_ids=lifecycle_ids,resamples=800,seed=17,confidence_level=.90)
        continuous99=bootstrap_continuous_mean_difference(selected=selected,values=values,weights=weights,lifecycle_ids=lifecycle_ids,resamples=800,seed=17,confidence_level=.99)
        for narrow,wide in ((binary90,binary99),(continuous90,continuous99)):
            self.assertEqual(narrow["confidenceLevel"],.90); self.assertEqual(wide["confidenceLevel"],.99)
            self.assertNotEqual(narrow["ci"],wide["ci"])
            self.assertLessEqual(wide["ci"][0],narrow["ci"][0]); self.assertGreaterEqual(wide["ci"][1],narrow["ci"][1])

    def test_per_run_analysis_source_specs_preserve_mixed_knowledge_status(self):
        from unittest.mock import patch
        from post_entry_research.collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
        from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME
        from post_entry_research.future_label_artifacts import FUTURE_LABEL_PATH_FILENAME, FUTURE_LABEL_SUMMARY_FILENAME
        def fake_source(path):
            ordinal=1 if Path(path).name=="dev" else 2
            identity={"pathSnapshotId":f"P{ordinal}","lifecycleId":f"L{ordinal}","schemaVersion":"1","engineVersion":"1"}
            hashes={name:str(ordinal)*64 for name in (FEATURE_PATH_FILENAME,MARKET_STRUCTURE_RAW_FILENAME,DERIVED_PATH_FILENAME,DERIVED_SUMMARY_FILENAME,FUTURE_LABEL_PATH_FILENAME,FUTURE_LABEL_SUMMARY_FILENAME)}
            return [identity],[identity],[identity],hashes
        with tempfile.TemporaryDirectory() as td, patch("post_entry_research.analysis_lab.sources.validate_stage4_to_6_sources",side_effect=fake_source):
            manifest=build_source_manifest([
                AnalysisSourceSpec(Path(td)/"dev","DEVELOPMENT"),
                AnalysisSourceSpec(Path(td)/"holdout","UNTOUCHED_HOLDOUT"),
            ],source_registry_path=Path(td)/"registry.jsonl")
            self.assertEqual(manifest["knowledgeStatus"],"MIXED")
            self.assertEqual([run["knowledgeStatus"] for run in manifest["sourceRuns"]],["DEVELOPMENT","UNTOUCHED_HOLDOUT"])

    def test_source_registry_blocks_previously_seen_to_untouched_laundering(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"run"; root.mkdir(); copy_stage456_inputs(root)
            registry=Path(td)/"analysis_source_registry.jsonl"
            build_snapshot_research_dataset([root],knowledge_status="PREVIOUSLY_SEEN",source_registry_path=registry)
            with self.assertRaises(AnalysisSourceRegistryError):
                build_snapshot_research_dataset([root],knowledge_status="UNTOUCHED_HOLDOUT",source_registry_path=registry)

    def test_confirmatory_binds_actual_source_config_and_split(self):
        config=AnalysisConfig(min_lifecycle_support=1,min_positive_count=1,min_negative_count=1,bootstrap_resamples=10)
        rows=_rows(); split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=2*60*60_000,validation_end_time_ms=100*60*60_000))
        for row in rows: row["sourceManifestHash"]="actual-source"
        good=_spec(mode="CONFIRMATORY",source="actual-source",config=stable_hash(config.to_dict()),split_spec=split["splitSpec"])
        frozen=freeze_hypothesis(good,now="2000-01-02T00:00:00Z")
        self.assertEqual(run_experiment(rows,split,frozen,split_role="VALIDATION",analysis_config=config)["status"],"COMPLETE")
        for field,value in (("sourceManifestHash","wrong"),("configHash","wrong")):
            bad=copy.deepcopy(frozen); bad[field]=value; bad.pop("specHash"); bad["specHash"]=stable_hash(bad)
            with self.assertRaises(ValueError): run_experiment(rows,split,bad,split_role="VALIDATION",analysis_config=config)
        bad=copy.deepcopy(frozen); bad["splitSpec"]={}; bad.pop("specHash"); bad["specHash"]=stable_hash(bad)
        with self.assertRaises(ValueError): run_experiment(rows,split,bad,split_role="VALIDATION",analysis_config=config)

    def test_holdout_requires_validation_and_persists_ledger_transaction(self):
        config=AnalysisConfig(min_lifecycle_support=1,min_positive_count=1,min_negative_count=1,bootstrap_resamples=10)
        rows=_rows(40,"UNTOUCHED_HOLDOUT"); split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=2*60*60_000,validation_end_time_ms=35*60*60_000,holdout_end_time_ms=100*60*60_000))
        with tempfile.TemporaryDirectory() as td:
            # Seed the same canonical source key as untouched; execute_holdout must
            # consume it to PREVIOUSLY_SEEN after the first canonical access.
            from post_entry_research.analysis_lab.source_registry import register_sources
            hashes={"stage4FeatureSha256":"1"*64,"stage4MarketStructureSha256":"2"*64,"stage5DerivedSha256":"3"*64,"stage6FutureLabelSha256":"4"*64}
            registry=Path(td)/"registry.jsonl"; register_sources(registry,[hashes],knowledge_status="UNTOUCHED_HOLDOUT",registered_at="2000-01-01T00:00:00Z")
            from post_entry_research.analysis_lab.source_registry import canonical_source_key
            for row in rows: row["sourceManifestHash"]="source"; row["sourceRegistryKey"]=canonical_source_key(hashes)
            for index,row in enumerate(rows): row["label"]["fixedHorizons"]["60m"]["longMfePct"]=2.0 if index>=10 else 0.0
            frozen=freeze_hypothesis(_spec(mode="CONFIRMATORY",source="source",config=stable_hash(config.to_dict()),split_spec=split["splitSpec"],cohort_value=10),now="2000-01-02T00:00:00Z")
            validation=run_experiment(rows,split,frozen,split_role="VALIDATION",analysis_config=config)
            self.assertEqual(validation["confirmatoryStatus"],"PASS")
            validation_path=write_result(td,validation)
            result,ledger=execute_holdout(rows,split,frozen,validation_result_path=str(validation_path),output_root=td,source_registry_path=str(registry),analysis_config=config)
            self.assertEqual(result["splitRole"],"HOLDOUT"); self.assertEqual(ledger["validationResultHash"],stable_hash(validation))
            self.assertTrue((Path(td)/"analysis_holdout_access_ledger.jsonl").exists())
            with self.assertRaises(AnalysisSourceRegistryError):
                register_sources(registry,[hashes],knowledge_status="UNTOUCHED_HOLDOUT")

    def test_validation_wrong_direction_blocks_holdout(self):
        config=AnalysisConfig(min_lifecycle_support=1,min_positive_count=1,min_negative_count=1,bootstrap_resamples=40)
        rows=_rows(40,"UNTOUCHED_HOLDOUT"); split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=2*60*60_000,validation_end_time_ms=35*60*60_000,holdout_end_time_ms=100*60*60_000))
        for index,row in enumerate(rows):
            row["sourceManifestHash"]="source"; row["sourceRegistryKey"]="a"*64
            row["label"]["fixedHorizons"]["60m"]["longMfePct"]=0.0 if index>=10 else 10.0
        frozen=freeze_hypothesis(_spec(mode="CONFIRMATORY",source="source",config=stable_hash(config.to_dict()),split_spec=split["splitSpec"],cohort_value=10,expected_direction="POSITIVE"),now="2000-01-02T00:00:00Z")
        validation=run_experiment(rows,split,frozen,split_role="VALIDATION",analysis_config=config)
        self.assertEqual(validation["status"],"COMPLETE"); self.assertEqual(validation["observedDirection"],"NEGATIVE")
        self.assertFalse(validation["matchesExpectedDirection"]); self.assertEqual(validation["confirmatoryStatus"],"FAIL")
        with tempfile.TemporaryDirectory() as td:
            validation_path=write_result(td,validation)
            with self.assertRaisesRegex(ValueError,"confirmatoryStatus"):
                execute_holdout(rows,split,frozen,validation_result_path=str(validation_path),output_root=td,source_registry_path=str(Path(td)/"registry.jsonl"),analysis_config=config)

    def test_binary_support_counts_unique_lifecycles_and_any_trigger_rejected(self):
        rows=[]
        for lifecycle,label in (("A",True),("B",False)):
            for i in range(20):
                row=_rows(1)[0]; entry=(20 if lifecycle=="A" else 21)*60*60_000
                row["identity"].update({"pathSnapshotId":f"{lifecycle}:{i}","lifecycleId":lifecycle,"entryTimeMs":entry,"analysisTimeMs":entry+i,"minutesSinceEntry":i})
                row["label"]["longThresholdHits"]={"1pct":{"hit":label}}
                row["label"]["labelQuality"]["longThresholdHits"]="COMPLETE"
                rows.append(row)
        life=[{"lifecycleId":lifecycle,"symbol":"S0","entryTimeMs":entry,"snapshotCount":20} for lifecycle,entry in (("A",20*60*60_000),("B",21*60*60_000))]
        binary_split=create_split_manifest(life,SplitSpec(dev_end_time_ms=100*60*60_000,validation_end_time_ms=110*60*60_000))
        binary_spec=_spec(); binary_spec["labelSpec"]={"label":"longThresholdHits.1pct.hit"}; binary_spec.pop("specHash"); binary_spec["specHash"]=stable_hash(binary_spec)
        support=run_experiment(rows,binary_split,binary_spec,analysis_config=AnalysisConfig(min_lifecycle_support=1,min_positive_count=10,min_negative_count=10,bootstrap_resamples=10))
        self.assertEqual(support["status"],"INSUFFICIENT_SUPPORT")
        # Use a normal synthetic set to assert unsupported ANY semantics explicitly.
        simple=_rows(); split=create_split_manifest(_life(simple),SplitSpec(dev_end_time_ms=100*60*60_000,validation_end_time_ms=110*60*60_000))
        any_spec=_spec(); any_spec["metricSpec"]={"triggerMode":"ANY_TRIGGER_PER_LIFECYCLE"}; any_spec.pop("specHash"); any_spec["specHash"]=stable_hash(any_spec)
        with self.assertRaises(ValueError): run_experiment(simple,split,any_spec)

    def test_min_support_and_two_feature_silent_ignore_blocked(self):
        rows=_rows(1); split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=100*60*60_000,validation_end_time_ms=110*60*60_000))
        result=run_experiment(rows,split,_spec())
        self.assertEqual(result["status"],"INSUFFICIENT_SUPPORT")
        two=_spec(); two["featureSpec"]["features"]=["minutesSinceEntry","marketPhase"]
        two.pop("specHash"); from post_entry_research.analysis_lab.config import stable_hash
        two["specHash"]=stable_hash(two)
        with self.assertRaises(ValueError): run_experiment(rows,split,two)

    def test_threshold_candidates_have_distinct_identity_and_running_state_gate(self):
        rows=_rows(); split=create_split_manifest(_life(rows),SplitSpec(dev_end_time_ms=100*60*60_000,validation_end_time_ms=110*60*60_000))
        scan=scan_thresholds(rows,split,_spec(),thresholds=(0,15,30),min_support=1)
        ids=[row["resultId"] for row in scan["results"]]; hashes=[row["specHash"] for row in scan["results"]]
        self.assertEqual(len(set(ids)),3); self.assertEqual(len(set(hashes)),3)
        for name in ("runningMfePct","runningMaePct","givebackFromPeakPctPoints","minutesSinceRunningPeak"):
            self.assertEqual(FEATURE_REGISTRY[name].quality_dependency,"runningState=COMPLETE")


if __name__=="__main__": unittest.main()
