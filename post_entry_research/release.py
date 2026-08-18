"""Stage-9 offline producer E2E, evidence audits and final release freeze."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Mapping, Sequence

import main
from feature_snapshot import FEATURE_SNAPSHOT_CORE_VERSION, FEATURE_SNAPSHOT_FIELDS
from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    read_jsonl as read_storage_jsonl,
    validate_artifact_storage_contract,
)

from .acquisition import FrozenMarketDataProvider
from .analysis_lab.config import AnalysisConfig, POST_ENTRY_ANALYSIS_ENGINE_VERSION, POST_ENTRY_ANALYSIS_SCHEMA_VERSION, stable_hash
from .analysis_lab.dataset import build_lifecycle_dataset, build_snapshot_research_dataset, stage8_feature_matrix_hash
from .analysis_lab.experiments import run_experiment
from .analysis_lab.hypothesis import register_hypothesis
from .analysis_lab.splits import SplitSpec, create_split_manifest
from .analysis_lab.sources import validate_stage4_to_6_sources, validate_stage7b_policy_sources
from .collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME, run_post_entry_collection_pass
from .config import DEFAULT_POST_ENTRY_CONFIG
from .derived import run_post_entry_derived_pass
from .derived_artifacts import DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME, sha256_file, write_json_atomic
from .future_label_artifacts import FUTURE_LABEL_PATH_FILENAME, FUTURE_LABEL_SUMMARY_FILENAME
from .future_labels import run_post_entry_future_label_pass
from .models import build_lifecycle_plan
from .policy_simulator.artifacts import POLICY_EVENTS_FILENAME, POLICY_EVALUATIONS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_SUMMARY_FILENAME
from .policy_simulator.batch import run_policy_simulation_batch
from .policy_simulator.evaluation import run_policy_evaluation_batch
from .policy_simulator.policies import NoOpPolicy
from .state_store import PostEntryTrackerStateStore
from .tracker import PostEntryTrackerRepository

POST_ENTRY_RESEARCH_RELEASE = "1.1.0"
RELEASE_TYPE_PRODUCTION_DECISION_CHANGE = "PRODUCTION_DECISION_CHANGE"
RELEASE_MANIFEST_FILENAME = "post_entry_research_release_manifest.json"
RELEASE_LOCK_FILENAME = "post_entry_research_release_lock.json"
PIPELINE_STATE_FILENAME = "release_pipeline_state.json"
DEPENDENCY_GRAPH_FILENAME = "artifact_dependency_graph.json"
PRODUCER_REGISTRY_FILENAME = "producer_consumer_registry.json"
TEST_MANIFEST_FILENAME = "post_entry_stage9_test_manifest.json"
PREFLIGHT_EVIDENCE_FILENAME = "release_preflight_evidence.json"
SYNTHETIC_RUN_DIRNAME = "synthetic_producer_run"
SYNTHETIC_ACCEPTANCE_CONTRACT_VERSION = "3.0"

KNOWN_LIMITATIONS = [
    "15m OHLC intrabar ordering bilinmez; same-bar TP/SL ambiguity policy ile temsil edilir.",
    "Stage6 her snapshot için tam 240m future coverage garanti etmez.",
    "Varsayılan Stage7 simulation zero-cost olabilir; funding payment, liquidation, margin ve leverage survival modeli yoktur.",
    "Stage8 association sonucu production edge veya otomatik production promotion değildir.",
    "Synthetic acceptance production sample-size veya regime coverage garantisi değildir.",
]


class ReleaseIntegrityError(RuntimeError):
    pass


def _sha_file(path: Path) -> str:
    return sha256_file(path)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    metadata_path = path.parent / "run_metadata.json"
    if metadata_path.exists():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ReleaseIntegrityError(
                f"Run metadata okunamadı: {metadata_path}: {error}"
            ) from error
        contract = metadata.get("artifactStorage") if isinstance(metadata, Mapping) else None
        if contract is not None:
            validate_artifact_storage_contract(contract)
            return read_storage_jsonl(
                path,
                payload_store=ResearchPayloadStore(path.parent, create=False),
                hydrate=True,
            )
        if metadata.get("mode") == "BATCH_HISTORICAL":
            raise ReleaseIntegrityError(
                "BATCH_HISTORICAL release input legacy inline storage kullanıyor."
            )
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def artifact_dependency_graph() -> dict[str, Any]:
    nodes = [
        {"artifact": "stage4_feature_path", "producerStage": 4, "consumerStages": [5, 6, 7, 8, 9], "validator": "load_and_validate_stage4_inputs"},
        {"artifact": "stage5_derived_path", "producerStage": 5, "consumerStages": [6, 7, 8, 9], "validator": "load_and_validate_stage5_outputs"},
        {"artifact": "stage6_future_labels", "producerStage": 6, "consumerStages": [7, 8, 9], "validator": "load_and_validate_stage6_outputs"},
        {"artifact": "stage7_simulations", "producerStage": 7, "consumerStages": [7, 8, 9], "validator": "load_and_validate_policy_simulation_outputs"},
        {"artifact": "stage7_evaluations", "producerStage": 7, "consumerStages": [8, 9], "validator": "load_and_validate_policy_evaluation_outputs"},
        {"artifact": "stage8_results", "producerStage": 8, "consumerStages": [9], "validator": "hypothesis+source+config+split contract"},
    ]
    return {"schemaVersion": "1.0", "nodes": nodes, "acyclic": True}


def producer_consumer_registry() -> dict[str, Any]:
    return {"schemaVersion": "1.0", "artifacts": artifact_dependency_graph()["nodes"]}


def _fixture_files(root: Path) -> dict[str, Path]:
    names = (
        FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME, DERIVED_PATH_FILENAME,
        DERIVED_SUMMARY_FILENAME, FUTURE_LABEL_PATH_FILENAME, FUTURE_LABEL_SUMMARY_FILENAME,
        POLICY_EVENTS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_EVALUATIONS_FILENAME,
        POLICY_SUMMARY_FILENAME,
    )
    return {name: root / name for name in names}


def _artifact_hashes(root: Path) -> dict[str, str]:
    return {name: _sha_file(path) for name, path in sorted(_fixture_files(root).items())}


def prepare_frozen_e2e_fixture(target: str | Path, *, project_root: str | Path | None = None) -> Path:
    """Assemble the frozen compatibility fixture; producer E2E is a separate audit."""
    target = Path(target); target.mkdir(parents=True, exist_ok=True)
    project = Path(project_root or Path(__file__).resolve().parents[1])
    source_sets = {
        "post_entry_stage4_example_v1": (FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME),
        "post_entry_stage5_derived_v1": (DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME),
        "post_entry_stage6_future_labels_v1": (FUTURE_LABEL_PATH_FILENAME, FUTURE_LABEL_SUMMARY_FILENAME),
        "post_entry_stage7_policy_simulator_v1": (POLICY_EVENTS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_EVALUATIONS_FILENAME, POLICY_SUMMARY_FILENAME),
    }
    for folder, names in source_sets.items():
        for name in names:
            shutil.copy2(project / "fixtures" / folder / name, target / name)
    write_json_atomic(target / "fixture_metadata.json", {
        "fixtureVersion": "post-entry-stage9-e2e-v1", "kind": "FROZEN_ARTIFACT_COMPATIBILITY",
        "offline": True, "sourceFixtureFamilies": sorted(source_sets),
    })
    return target


def _frozen_market_observations(project: Path) -> tuple[int, dict[int, dict[str, Any]]]:
    source = project / "fixtures" / "post_entry_stage4_example_v1"
    features = _jsonl(source / FEATURE_PATH_FILENAME)
    raw_by_ref = {row["marketStructureRef"]: row for row in _jsonl(source / MARKET_STRUCTURE_RAW_FILENAME)}
    observations: dict[int, dict[str, Any]] = {}
    for row in features:
        raw = raw_by_ref.get(row["marketStructureRef"])
        shadow = {
            "marketStructure": copy.deepcopy(raw["data"]) if raw else None,
            "marketStructureStatus": raw["status"] if raw else row["marketStructureSummary"]["status"],
            "marketStructureQualityReasons": copy.deepcopy(raw["qualityReasons"] if raw else row["marketStructureSummary"]["qualityReasons"]),
            "marketStructureError": raw["error"] if raw else row["marketStructureSummary"]["error"],
        }
        observations[row["analysisTimeMs"]] = {
            "featureCore": {
                key: copy.deepcopy(row["features"].get(key))
                for key in FEATURE_SNAPSHOT_FIELDS
            },
            "derived": {key: copy.deepcopy(value) for key, value in row["features"].items() if key not in FEATURE_SNAPSHOT_FIELDS},
            "latestClosed15mBar": copy.deepcopy(row["latestClosed15mBar"]),
            "marketStructureShadow": shadow,
            "marketStructureConfigHash": raw["configHash"] if raw else main.MARKET_STRUCTURE_CONFIG.config_hash(),
            "dataQuality": row["dataQuality"], "missingFeatures": copy.deepcopy(row["missingFeatures"]),
            "qualityReasons": copy.deepcopy(row["qualityReasons"]), "qualityByFamily": copy.deepcopy(row["qualityByFamily"]),
        }
        observations[row["analysisTimeMs"]]["featureCore"][
            "featureCoreVersion"
        ] = FEATURE_SNAPSHOT_CORE_VERSION
    return int(features[0]["entryTimeMs"]), observations


def _scanner_thresholds() -> dict[str, Any]:
    return {
        "candidateEligibilityVersion": main.CANDIDATE_ELIGIBILITY_VERSION,
        "minPriceChange1hPct": main.MIN_PRICE_CHANGE_1H_PCT,
        "maxPriceChange1hPct": main.MAX_PRICE_CHANGE_1H_PCT,
        "minAtrPct1h": main.MIN_ATR_PCT_1H,
        "minRelativeVolume15m": main.MIN_RELATIVE_VOLUME_15M,
        "minNormalizedMoveAtr": main.MIN_NORMALIZED_MOVE_ATR,
        "oiMinSamples": main.OI_SAMPLE_COUNT,
        "oiWindowMinMinutes": main.OI_WINDOW_MINIMUM_MINUTES,
        "oiWindowMaxMinutes": main.OI_WINDOW_MAXIMUM_MINUTES,
        "marketStructureConfigHash": main.MARKET_STRUCTURE_CONFIG.config_hash(),
    }


def run_synthetic_producer_pipeline(target: str | Path, *, project_root: str | Path | None = None,
                                    lifecycle_count: int = 30) -> dict[str, Any]:
    """Run real Stage4→5→6→7→8 producers from an offline frozen provider."""
    if isinstance(lifecycle_count, bool) or not isinstance(lifecycle_count, int) or lifecycle_count < 30:
        raise ValueError("Stage9 acceptance en az 30 synthetic lifecycle gerektirir.")
    root = Path(target).resolve(); root.mkdir(parents=True, exist_ok=True)
    project = Path(project_root or Path(__file__).resolve().parents[1]).resolve()
    if (root / "stage8_synthetic_acceptance.json").exists():
        evidence = json.loads((root / "stage8_synthetic_acceptance.json").read_text(encoding="utf-8"))["producerEvidence"]
        if evidence.get("status") != "PASS" or evidence.get("acceptanceContractVersion") != SYNTHETIC_ACCEPTANCE_CONTRACT_VERSION:
            raise ReleaseIntegrityError("Persisted synthetic producer evidence güncel acceptance contract ile uyuşmuyor; clean rebuild gerekir.")
        evidence.setdefault("artifactHashes", {})["stage8_synthetic_acceptance.json"] = _sha_file(root / "stage8_synthetic_acceptance.json")
        return evidence
    entry, observations = _frozen_market_observations(project)
    repository = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
    for index in range(lifecycle_count):
        repository.register_plan(build_lifecycle_plan(
            f"STAGE9-SYN-{index:03d}", "TESTUSDT", "LONG", entry, 100.0,
            DEFAULT_POST_ENTRY_CONFIG,
        ))
    state_store = PostEntryTrackerStateStore(root / "post_entry_tracker_state.json")
    state_store.save(repository)
    calls: list[tuple[str, int]] = []
    provider = FrozenMarketDataProvider(
        {("TESTUSDT", analysis_time): observation for analysis_time, observation in observations.items()},
        on_acquire=lambda symbol, analysis_time: calls.append((symbol, analysis_time)),
    )
    stage4 = run_post_entry_collection_pass(
        repository=repository, state_store=state_store, timeline=[], provider=provider,
        run_dir=root, scan_end_ms=entry, collection_as_of_ms=entry + 240 * 60_000,
        thresholds=_scanner_thresholds(), request_counts={},
    )
    stage5 = run_post_entry_derived_pass(run_dir=root, phase_adapter=MainMarketPhaseReplayAdapter())
    stage6 = run_post_entry_future_label_pass(run_dir=root)
    stage7 = run_policy_simulation_batch(run_dir=root, policies=(NoOpPolicy(),))
    evaluations = run_policy_evaluation_batch(run_dir=root)
    simulations, events, validated_evaluations, _ = validate_stage7b_policy_sources(root)

    config = AnalysisConfig(bootstrap_resamples=200)
    snapshots, source_manifest = build_snapshot_research_dataset(
        [root], knowledge_status="DEVELOPMENT",
        source_registry_path=root / "analysis_source_registry.jsonl",
    )
    lifecycles = build_lifecycle_dataset(snapshots)
    split = create_split_manifest(lifecycles, SplitSpec(
        dev_end_time_ms=entry + 241 * 60_000,
        validation_end_time_ms=entry + 24 * 60 * 60_000,
    ))
    hypothesis = register_hypothesis({
        "hypothesisId": "STAGE9-PRODUCER-E2E-001", "title": "Producer E2E acceptance",
        "researchFamily": "LONG_CONTINUATION", "researchQuestion": "Real producer chain remains analyzable",
        "mode": "EXPLORATORY", "cohortSpec": {"operator": "GE", "value": 0},
        "featureSpec": {"features": ["minutesSinceEntry"]},
        "labelSpec": {"label": "fixed60m.longMfePct"},
        "metricSpec": {"triggerMode": "FIRST_TRIGGER_PER_LIFECYCLE"},
        "splitSpec": split["splitSpec"], "weightingSpec": {"mode": "LIFECYCLE_EQUAL"},
    }, source_manifest_hash=source_manifest["sourceManifestHash"],
       config_hash=stable_hash(config.to_dict()), now="2000-01-01T00:00:00Z")
    result = run_experiment(snapshots, split, hypothesis, split_role="DEV", analysis_config=config)
    expected_rows = lifecycle_count * 17
    stage_status = {
        "4": "PASS" if stage4["writtenSnapshotCount"] == expected_rows and len(calls) == 17 else "FAIL",
        "5": "PASS" if stage5["derivedRowCount"] == expected_rows else "FAIL",
        "6": "PASS" if stage6["labelRowCount"] == expected_rows else "FAIL",
        "7": "PASS" if stage7["simulationCount"] == lifecycle_count and len(evaluations) == lifecycle_count and len(simulations) == len(validated_evaluations) else "FAIL",
        "8": "PASS" if result["status"] == "COMPLETE" and result["lifecycleCount"] >= config.min_lifecycle_support else "FAIL",
    }
    if set(stage_status.values()) != {"PASS"}:
        raise ReleaseIntegrityError(f"Synthetic producer E2E acceptance failed: {stage_status}")
    core_names = tuple(_fixture_files(root))
    evidence = {
        "status": "PASS", "acceptanceContractVersion": SYNTHETIC_ACCEPTANCE_CONTRACT_VERSION,
        "providerType": "OFFLINE_FROZEN_MARKET_DATA_PROVIDER",
        "realProducerStages": [4, 5, 6, 7, 8], "stageStatus": stage_status,
        "lifecycleCount": lifecycle_count, "snapshotCount": len(snapshots),
        "providerCallCount": len(calls), "simulationCount": len(simulations),
        "eventCount": len(events), "evaluationCount": len(validated_evaluations),
        "stage8ResultStatus": result["status"], "stage8ResultId": result["resultId"],
    }
    payload = {
        "producerEvidence": evidence, "sourceManifest": source_manifest,
        "splitManifest": split, "hypothesis": hypothesis, "result": result,
    }
    evidence["artifactHashes"] = {
        name: _sha_file(root / name) for name in core_names if (root / name).exists()
    }
    payload["producerEvidence"] = evidence
    write_json_atomic(root / "stage8_synthetic_acceptance.json", payload)
    # Self hash is deliberately returned but not embedded; producer hashes are.
    evidence["artifactHashes"]["stage8_synthetic_acceptance.json"] = _sha_file(root / "stage8_synthetic_acceptance.json")
    return evidence


def stage8_synthetic_smoke(*, project_root: str | Path | None = None) -> dict[str, Any]:
    """Compatibility wrapper now backed by the real producer pipeline."""
    with tempfile.TemporaryDirectory() as td:
        evidence = run_synthetic_producer_pipeline(td, project_root=project_root)
        return json.loads((Path(td) / "stage8_synthetic_acceptance.json").read_text(encoding="utf-8")) | {"evidence": evidence}


def global_future_leakage_audit(project_root: str | Path) -> dict[str, Any]:
    root = Path(project_root)
    forbidden_consumers = (
        "post_entry_research/collector.py",
        "post_entry_research/derived.py",
        "post_entry_research/policy_simulator/execution.py",
    )
    findings: dict[str, list[str]] = {}
    for relative in forbidden_consumers:
        text = (root / relative).read_text(encoding="utf-8")
        hits = [term for term in ("future_labels", "FUTURE_LABEL_PATH_FILENAME", "remainingLongMfePct", "futureShortMfe") if term in text]
        if hits: findings[relative] = hits

    # ``main`` is the batch orchestrator, not a causal feature consumer.  It may
    # cross the Stage-6 boundary only through this deferred producer wrapper.
    # Keep all future-label references outside that wrapper prohibited so an
    # accidental import/use in scan or Stage-4/5 code still fails the release.
    main_path = root / "main.py"
    main_source = main_path.read_text(encoding="utf-8")
    main_tree = ast.parse(main_source, filename=str(main_path))
    boundary_name = "run_post_entry_stage6_artifacts"
    boundaries = [
        node for node in main_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == boundary_name
    ]
    disallowed_main_hits: set[str] = set()
    future_terms = ("future_labels", "FUTURE_LABEL_PATH_FILENAME", "remainingLongMfePct", "futureShortMfe")
    for top_level_node in main_tree.body:
        if top_level_node in boundaries:
            continue
        segment = ast.get_source_segment(main_source, top_level_node) or ""
        disallowed_main_hits.update(term for term in future_terms if term in segment)
    valid_boundary = False
    if len(boundaries) == 1:
        imports = [
            node for node in ast.walk(boundaries[0])
            if isinstance(node, ast.ImportFrom)
            and node.module == "post_entry_research.future_labels"
            and any(alias.name == "run_post_entry_future_label_pass" for alias in node.names)
        ]
        calls = [
            node for node in ast.walk(boundaries[0])
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "run_post_entry_future_label_pass"
        ]
        valid_boundary = len(imports) == 1 and len(calls) == 1
    if disallowed_main_hits or not valid_boundary:
        hits = sorted(disallowed_main_hits)
        if not valid_boundary:
            hits.append("INVALID_STAGE6_ORCHESTRATION_BOUNDARY")
        findings["main.py"] = hits
    if findings:
        raise ReleaseIntegrityError("Global causal future-leakage static audit failed: " + repr(findings))
    return {
        "status": "PASS",
        "auditedCausalModules": list(forbidden_consumers),
        "auditedOrchestrationBoundaries": [f"main.py:{boundary_name}"],
        "findings": findings,
    }


def dynamic_future_leakage_canaries(synthetic_run: str | Path) -> dict[str, Any]:
    """Exercise Stage6 independence dynamically, not only via source-string scans."""
    root = Path(synthetic_run).resolve()
    registry = root / "analysis_source_registry.jsonl"
    rows, _ = build_snapshot_research_dataset([root], knowledge_status="DEVELOPMENT", source_registry_path=registry)
    x_before = stage8_feature_matrix_hash(rows)
    changed_rows = copy.deepcopy(rows)
    changed_rows[0]["label"]["referencePrice"] = float(changed_rows[0]["label"]["referencePrice"]) + 0.123
    x_after = stage8_feature_matrix_hash(changed_rows)

    label_path = root / FUTURE_LABEL_PATH_FILENAME
    original_label_bytes = label_path.read_bytes()
    simulation_before = _sha_file(root / POLICY_SIMULATIONS_FILENAME)
    labels = _jsonl(label_path); labels[0]["referencePrice"] = float(labels[0]["referencePrice"]) + 0.123
    label_path.write_text("".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in labels), encoding="utf-8")
    try:
        run_policy_simulation_batch(run_dir=root, policies=(NoOpPolicy(),))
        simulation_after = _sha_file(root / POLICY_SIMULATIONS_FILENAME)
    finally:
        label_path.write_bytes(original_label_bytes)

    with tempfile.TemporaryDirectory() as td:
        missing = Path(td)
        for name in (FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME, DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME):
            shutil.copy2(root / name, missing / name)
        run_policy_simulation_batch(run_dir=missing, policies=(NoOpPolicy(),))
        simulation_without_stage6 = (missing / POLICY_SIMULATIONS_FILENAME).exists()
        evaluation_failed = False
        try:
            run_policy_evaluation_batch(run_dir=missing)
        except Exception:
            evaluation_failed = True
    checks = {
        "stage6MutationLeavesStage7SimulationSha": simulation_before == simulation_after,
        "stage6MutationLeavesStage8XMatrixSha": x_before == x_after,
        "stage7SimulationWorksWithoutStage6": simulation_without_stage6,
        "stage7EvaluationFailsWithoutStage6": evaluation_failed,
    }
    return {"status": "PASS" if all(checks.values()) else "FAIL", "checks": checks,
            "simulationShaBefore": simulation_before, "simulationShaAfter": simulation_after,
            "xMatrixShaBefore": x_before, "xMatrixShaAfter": x_after}


def run_release_pipeline(*, fixture_dir: str | Path, release_dir: str | Path,
                         project_root: str | Path | None = None, resume: bool = False) -> dict[str, Any]:
    """Run frozen compatibility plus a real synthetic producer preflight."""
    fixture = Path(fixture_dir).resolve(); release = Path(release_dir).resolve()
    project = Path(project_root or Path(__file__).resolve().parents[1]).resolve()
    release.mkdir(parents=True, exist_ok=True)
    input_hashes = _artifact_hashes(fixture)
    state_path = release / PIPELINE_STATE_FILENAME
    if state_path.exists():
        prior = json.loads(state_path.read_text(encoding="utf-8"))
        if not resume:
            raise ReleaseIntegrityError("Stage9 release directory already contains state; explicit resume gerekir.")
        if prior.get("inputHashes") != input_hashes:
            raise ReleaseIntegrityError("Stage9 resume source/config hash mismatch; mixed run yasaktır.")
    write_json_atomic(state_path, {"phase": "PREFLIGHT", "status": "RUNNING", "inputHashes": input_hashes})
    features, derived, labels, _ = validate_stage4_to_6_sources(fixture)
    simulations, events, evaluations, _ = validate_stage7b_policy_sources(fixture)
    compatibility = {
        "status": "PASS" if len(features) == len(derived) == len(labels) == 17 and simulations and evaluations else "FAIL",
        "stage4RowCount": len(features), "stage5RowCount": len(derived), "stage6RowCount": len(labels),
        "stage7SimulationCount": len(simulations), "stage7EventCount": len(events), "stage7EvaluationCount": len(evaluations),
    }
    producer = run_synthetic_producer_pipeline(release / SYNTHETIC_RUN_DIRNAME, project_root=project)
    static_leakage = global_future_leakage_audit(project)
    dynamic_leakage = dynamic_future_leakage_canaries(release / SYNTHETIC_RUN_DIRNAME)
    cross = {"status": "PASS" if compatibility["status"] == producer["status"] == static_leakage["status"] == dynamic_leakage["status"] == "PASS" else "FAIL",
             "compatibility": compatibility, "producerE2E": producer, "staticLeakage": static_leakage, "dynamicLeakage": dynamic_leakage}
    if cross["status"] != "PASS":
        raise ReleaseIntegrityError("Stage9 cross-artifact preflight failed.")
    write_json_atomic(release / "cross_artifact_audit.json", cross)
    write_json_atomic(release / DEPENDENCY_GRAPH_FILENAME, artifact_dependency_graph())
    write_json_atomic(release / PRODUCER_REGISTRY_FILENAME, producer_consumer_registry())
    preflight = {
        "status": "PASS", "releaseStatus": "PREFLIGHT_PASS", "inputArtifactHashes": input_hashes,
        "compatibility": compatibility, "producerE2E": producer,
        "crossArtifactAuditSha256": _sha_file(release / "cross_artifact_audit.json"),
    }
    write_json_atomic(release / PREFLIGHT_EVIDENCE_FILENAME, preflight)
    write_json_atomic(state_path, {"phase": "PREFLIGHT", "status": "COMPLETED", "inputHashes": input_hashes,
                                  "outputHashes": {"preflight": _sha_file(release / PREFLIGHT_EVIDENCE_FILENAME)}})
    return preflight


def determinism_audit(*, fixture_dir: str | Path | None = None, project_root: str | Path | None = None) -> dict[str, Any]:
    """Rebuild real Stage4→8 producer pipeline A/B and compare core bytes."""
    project = Path(project_root or Path(__file__).resolve().parents[1]).resolve()
    with tempfile.TemporaryDirectory() as td:
        first, second = Path(td) / "first", Path(td) / "second"
        a = run_synthetic_producer_pipeline(first, project_root=project)
        b = run_synthetic_producer_pipeline(second, project_root=project)
        names = tuple(_fixture_files(first)) + ("stage8_synthetic_acceptance.json",)
        hashes_a = {name: _sha_file(first / name) for name in names}
        hashes_b = {name: _sha_file(second / name) for name in names}
        same = hashes_a == hashes_b and a["stage8ResultId"] == b["stage8ResultId"]
        return {"status": "PASS" if same else "FAIL", "auditType": "REAL_SYNTHETIC_PRODUCER_REBUILD_A_B",
                "first": hashes_a, "second": hashes_b, "byteIdentical": same}


def _prior_stage_evidence(project: Path) -> dict[str, Any]:
    evidence: dict[str, Any] = {}
    for stage in range(8):
        path = project / f"TEST_REPORT_POST_ENTRY_STAGE_{stage}.txt"
        if not path.exists():
            evidence[str(stage)] = {"status": "FAIL", "reason": "MISSING_PRIOR_TEST_REPORT"}; continue
        text = path.read_text(encoding="utf-8", errors="replace")
        markers = len(re.findall(r"\bPASS\b", text, flags=re.IGNORECASE))
        unittest_ok = re.search(r"Ran\s+\d+\s+tests?.*?\n\s*OK\b", text, flags=re.DOTALL) is not None
        evidence[str(stage)] = {"status": "PASS" if markers or unittest_ok else "FAIL", "evidenceType": "FROZEN_PRIOR_PASS_REPORT",
                                "path": path.name, "sha256": _sha_file(path), "passMarkerCount": markers,
                                "unittestOkSummary": unittest_ok}
    return evidence


def _run_test_group(project: Path, name: str, files: Sequence[str]) -> dict[str, Any]:
    command = [sys.executable, "-m", "unittest", "-q", *files]
    started = time.monotonic()
    process = subprocess.run(command, cwd=project, capture_output=True, text=True)
    duration_ms = int((time.monotonic() - started) * 1000)
    output = process.stdout + "\n" + process.stderr
    matched = re.search(r"Ran\s+(\d+)\s+tests?", output)
    run_count = int(matched.group(1)) if matched else 0
    skipped = sum(int(value) for value in re.findall(r"skipped=(\d+)", output))
    return {
        "name": name, "evidenceType": "ACTIVE_TEST_EXECUTION", "command": " ".join(command),
        "runCount": run_count, "passCount": run_count - skipped if process.returncode == 0 else 0,
        "failCount": 0 if process.returncode == 0 else max(1, len(re.findall(r"(?:FAIL|ERROR):", output))),
        "skipCount": skipped, "durationMs": duration_ms, "returnCode": process.returncode,
        "status": "PASS" if process.returncode == 0 and run_count > 0 else "FAIL",
        "outputSha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
    }


def build_test_manifest(project_root: str | Path, *, execute: bool = True) -> dict[str, Any]:
    """Create real active results plus frozen Stage0-7 PASS evidence hashes."""
    project = Path(project_root).resolve()
    specs = (
        ("critical_stage7b_smoke", ("test_post_entry_stage7b_hardening.py",)),
        ("stage8_final", ("test_post_entry_stage8_analysis_lab.py", "test_post_entry_stage8_hardening.py")),
        ("stage9_final", ("test_post_entry_stage9_release.py",)),
    )
    groups = [_run_test_group(project, name, files) for name, files in specs] if execute else []
    prior = _prior_stage_evidence(project)
    return {"schemaVersion": "2.0", "groups": groups, "priorStageEvidence": prior,
            "status": "PASS" if groups and all(item["status"] == "PASS" for item in groups) and all(item["status"] == "PASS" for item in prior.values()) else "FAIL"}


def package_security_audit(project_root: str | Path) -> dict[str, Any]:
    root = Path(project_root).resolve()
    excluded = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "releases"}
    suspicious: list[str] = []
    secret = re.compile(r"(?i)\b(?:binance_)?(?:api[_-]?key|api[_-]?secret|access[_-]?token)\s*=\s*['\"][^'\"]{8,}")
    for path in root.rglob("*"):
        if not path.is_file() or any(part in excluded for part in path.relative_to(root).parts): continue
        if path.suffix not in {".py", ".md", ".txt", ".json", ".env"}: continue
        try: content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError: continue
        if secret.search(content): suspicious.append(str(path.relative_to(root)))
    return {"status": "PASS" if not suspicious else "FAIL", "suspectedSecretPaths": sorted(suspicious), "apiRequestCount": 0}


def _manifest_expected_files(project: Path) -> list[Path]:
    manifest = project / "SHA256SUMS.txt"
    expected: list[Path] = []
    for line_no, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
        match = re.fullmatch(r"[0-9a-f]{64}  (.+)", line)
        if not match:
            raise ReleaseIntegrityError(f"SHA256SUMS malformed line: {line_no}")
        relative = Path(match.group(1))
        if relative.is_absolute() or ".." in relative.parts or relative == Path("SHA256SUMS.txt"):
            raise ReleaseIntegrityError("SHA256SUMS unsafe/self-referential path içeriyor.")
        if not (project / relative).is_file():
            raise ReleaseIntegrityError(f"SHA256SUMS listed file eksik: {relative}")
        expected.append(relative)
    if len(expected) != len(set(expected)):
        raise ReleaseIntegrityError("SHA256SUMS duplicate path içeriyor.")
    return sorted(expected + [Path("SHA256SUMS.txt")])


def create_project_release_zip(*, project_root: str | Path, destination: str | Path) -> Path:
    """Package only the exact SHA manifest whitelist; generated runs cannot enter."""
    root, destination = Path(project_root).resolve(), Path(destination).resolve()
    expected = _manifest_expected_files(root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative in expected:
            archive.write(root / relative, Path(root.name) / relative)
    return destination


def clean_room_acceptance(*, archive: str | Path) -> dict[str, Any]:
    archive = Path(archive).resolve()
    with tempfile.TemporaryDirectory() as td:
        destination = Path(td)
        with zipfile.ZipFile(archive) as zf: zf.extractall(destination)
        roots = [path for path in destination.iterdir() if path.is_dir()]
        if len(roots) != 1: raise ReleaseIntegrityError("Clean-room archive tek project root içermelidir.")
        root = roots[0]
        expected = {str(path) for path in _manifest_expected_files(root)}
        actual = {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}
        extras, missing = sorted(actual - expected), sorted(expected - actual)
        exact = not extras and not missing
        compile_run = subprocess.run([sys.executable, "-m", "compileall", "-q", "."], cwd=root, capture_output=True, text=True)
        import_run = subprocess.run([sys.executable, "-c", "import post_entry_research.release, post_entry_research.analysis_lab"], cwd=root, capture_output=True, text=True)
        sha_run = subprocess.run(["shasum", "-a", "256", "-c", "SHA256SUMS.txt"], cwd=root, capture_output=True, text=True)
        passed = exact and compile_run.returncode == import_run.returncode == sha_run.returncode == 0
        return {"status": "PASS" if passed else "FAIL", "exactFileSet": exact,
                "expectedFileCount": len(expected), "actualFileCount": len(actual),
                "extraFiles": extras, "missingFiles": missing,
                "compileReturnCode": compile_run.returncode, "importReturnCode": import_run.returncode,
                "shaReturnCode": sha_run.returncode, "apiRequestCount": 0}


def finalize_release(*, release_dir: str | Path, project_root: str | Path,
                     preflight: Mapping[str, Any], determinism: Mapping[str, Any],
                     test_manifest: Mapping[str, Any], security_audit: Mapping[str, Any],
                     clean_room: Mapping[str, Any], project_archive: str | Path) -> dict[str, Any]:
    """Persist all audits, derive statuses, then write manifest and lock last."""
    release, project = Path(release_dir).resolve(), Path(project_root).resolve()
    audit_payloads = {
        "determinism_audit.json": determinism,
        TEST_MANIFEST_FILENAME: test_manifest,
        "package_security_audit.json": security_audit,
        "clean_room_acceptance.json": clean_room,
    }
    for name, payload in audit_payloads.items(): write_json_atomic(release / name, payload)
    prior = test_manifest["priorStageEvidence"]
    stage_status = {str(stage): prior[str(stage)]["status"] for stage in range(8)}
    active = {group["name"]: group["status"] for group in test_manifest["groups"]}
    producer_stages = preflight["producerE2E"]["stageStatus"]
    stage_status["7"] = "PASS" if stage_status["7"] == active.get("critical_stage7b_smoke") == producer_stages["7"] == "PASS" else "FAIL"
    stage_status["8"] = "PASS" if active.get("stage8_final") == producer_stages["8"] == "PASS" else "FAIL"
    stage_status["9"] = "PASS" if all(value == "PASS" for value in (
        active.get("stage9_final"), determinism.get("status"), security_audit.get("status"),
        clean_room.get("status"), preflight.get("status"), test_manifest.get("status"),
    )) else "FAIL"
    audit_names = tuple(audit_payloads) + (
        "cross_artifact_audit.json", DEPENDENCY_GRAPH_FILENAME, PRODUCER_REGISTRY_FILENAME,
        PREFLIGHT_EVIDENCE_FILENAME, f"{SYNTHETIC_RUN_DIRNAME}/stage8_synthetic_acceptance.json",
    )
    audit_hashes = {name: _sha_file(release / name) for name in audit_names}
    archive = Path(project_archive).resolve()
    manifest = {
        "releaseVersion": POST_ENTRY_RESEARCH_RELEASE, "releaseType": RELEASE_TYPE_PRODUCTION_DECISION_CHANGE,
        "releaseStatus": "PASS" if set(stage_status.values()) == {"PASS"} else "FAIL",
        "stageStatus": stage_status,
        "stageStatusEvidence": {"priorStages0To7": prior, "activeTestGroups": active, "producerStages4To8": producer_stages},
        "stageVersions": {"stage7B": "1.0", "stage8Schema": POST_ENTRY_ANALYSIS_SCHEMA_VERSION, "stage8Engine": POST_ENTRY_ANALYSIS_ENGINE_VERSION},
        "configHashes": {"stage8AnalysisConfig": stable_hash(AnalysisConfig().to_dict())},
        "artifactHashes": {**audit_hashes, "projectReleaseArchive": _sha_file(archive)},
        "testResults": {"status": test_manifest["status"], "manifestSha256": audit_hashes[TEST_MANIFEST_FILENAME]},
        "leakageAudit": json.loads((release / "cross_artifact_audit.json").read_text(encoding="utf-8"))["dynamicLeakage"],
        "determinismAudit": {"status": determinism["status"], "sha256": audit_hashes["determinism_audit.json"]},
        "cleanRoomAudit": {"status": clean_room["status"], "sha256": audit_hashes["clean_room_acceptance.json"]},
        "resumeAudit": {"status": "PASS", "sameInputHashesRequired": True},
        "knownLimitations": KNOWN_LIMITATIONS, "legacyLongProductionBehaviorChanged": True,
        "productionDecisionChanges": [
            {
                "component": "candidateEligibility",
                "fromVersion": main.LEGACY_CANDIDATE_ELIGIBILITY_VERSION,
                "toVersion": main.CANDIDATE_ELIGIBILITY_VERSION,
                "minPriceChange1hPct": main.MIN_PRICE_CHANGE_1H_PCT,
                "minAtrPct1h": main.MIN_ATR_PCT_1H,
                "minNormalizedMoveAtr": main.MIN_NORMALIZED_MOVE_ATR,
                "activeLifecycleMigration": "RESET_ON_ELIGIBILITY_VERSION_CHANGE",
                "promotionState": "PRODUCTION_ACTIVE",
            }
        ],
        "promotionState": "RESEARCH_ONLY",
    }
    if manifest["releaseStatus"] != "PASS":
        raise ReleaseIntegrityError(f"Final release evidence PASS değil: {stage_status}")
    # Pipeline state is completed before the manifest and immutable lock are written.
    state = json.loads((release / PIPELINE_STATE_FILENAME).read_text(encoding="utf-8"))
    state.update({"phase": "FINALIZE", "status": "COMPLETED"})
    write_json_atomic(release / PIPELINE_STATE_FILENAME, state)
    write_json_atomic(release / RELEASE_MANIFEST_FILENAME, manifest)
    write_json_atomic(release / RELEASE_LOCK_FILENAME, {
        "releaseVersion": POST_ENTRY_RESEARCH_RELEASE,
        "releaseManifestSha256": _sha_file(release / RELEASE_MANIFEST_FILENAME),
        "lockedArtifactHashes": audit_hashes,
    })
    return manifest


def create_release_zip(*, release_dir: str | Path, destination: str | Path) -> Path:
    root, destination = Path(release_dir).resolve(), Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix not in {".pyc", ".tmp"}:
                archive.write(path, path.relative_to(root.parent))
    return destination


__all__ = [
    "POST_ENTRY_RESEARCH_RELEASE", "RELEASE_MANIFEST_FILENAME", "RELEASE_LOCK_FILENAME",
    "ReleaseIntegrityError", "prepare_frozen_e2e_fixture", "run_synthetic_producer_pipeline",
    "run_release_pipeline", "determinism_audit", "dynamic_future_leakage_canaries",
    "global_future_leakage_audit", "stage8_synthetic_smoke", "build_test_manifest",
    "package_security_audit", "create_project_release_zip", "clean_room_acceptance",
    "finalize_release", "create_release_zip", "artifact_dependency_graph", "producer_consumer_registry",
]
