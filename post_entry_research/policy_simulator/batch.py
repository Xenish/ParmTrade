"""Offline Stage-7 simulation pass. Intentionally does not import Stage-6 future labels."""
from __future__ import annotations

import json
from pathlib import Path

from artifact_catalog import open_artifact_text
from typing import Any, Mapping, Sequence

from ..collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from ..derived import load_and_validate_stage4_inputs, load_and_validate_stage5_outputs
from ..derived_artifacts import DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME, sha256_file, write_json_atomic
from .artifacts import (
    POLICY_EVENTS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_SUMMARY_FILENAME,
    PolicyEventArtifactStore, PolicySimulationArtifactStore,
)
from .config import (
    DEFAULT_POLICY_SIMULATION_CONFIG, POST_ENTRY_POLICY_ENGINE_VERSION,
    POST_ENTRY_POLICY_SCHEMA_VERSION, PolicySimulationConfig,
    policy_execution_config_hash, validate_policy_source_schedule,
)
from .execution import (
    simulate_policy_for_lifecycle, validate_policy_event_record,
    validate_policy_event_sequence, validate_policy_simulation_record,
    validate_simulation_against_source_events,
)
from .models import ResearchPolicy, canonical_policy_config_hash
from .registry import validate_policy_registry


class PolicySimulationIntegrityError(RuntimeError):
    pass


def _canonical_json(value: Mapping) -> str:
    return json.dumps(dict(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        with open_artifact_text(path) as handle:
            for line_no, line in enumerate(handle, 1):
                if not line.strip():
                    raise PolicySimulationIntegrityError(f"{path.name}:{line_no} empty row")
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise PolicySimulationIntegrityError(f"{path.name}:{line_no} root dict olmalıdır.")
                rows.append(value)
    except (OSError, json.JSONDecodeError) as error:
        raise PolicySimulationIntegrityError(f"{path.name} okunamadı: {error}") from error
    return rows


def load_stage7_simulation_sources(*, run_dir: str | Path) -> tuple[list[dict], list[dict], dict]:
    """Load Stage4+5 only. Stage6 is deliberately not touched."""
    run_dir = Path(run_dir)
    feature_path = run_dir / FEATURE_PATH_FILENAME
    raw_path = run_dir / MARKET_STRUCTURE_RAW_FILENAME
    feature_rows, _ = load_and_validate_stage4_inputs(feature_path, raw_path)
    derived_rows, derived_summary = load_and_validate_stage5_outputs(run_dir=run_dir)
    if derived_summary["inputFeatureArtifactSha256"] != sha256_file(feature_path):
        raise PolicySimulationIntegrityError("Stage5 summary Stage4 feature SHA mismatch.")
    if derived_summary["derivedArtifactSha256"] != sha256_file(run_dir / DERIVED_PATH_FILENAME):
        raise PolicySimulationIntegrityError("Stage5 derived SHA mismatch.")
    if [r["pathSnapshotId"] for r in feature_rows] != [r["pathSnapshotId"] for r in derived_rows]:
        raise PolicySimulationIntegrityError("Stage4/5 path row order mismatch.")
    return feature_rows, derived_rows, derived_summary


def _group(rows: Sequence[Mapping]) -> dict[str, list[Mapping]]:
    result: dict[str, list[Mapping]] = {}
    for row in rows:
        result.setdefault(str(row["lifecycleId"]), []).append(row)
    for group in result.values():
        group.sort(key=lambda r: (int(r["analysisTimeMs"]), str(r["pathSnapshotId"])))
    return result


def _simulation_summary(*, simulations: Sequence[Mapping], feature_path: Path, derived_path: Path,
                        event_path: Path, simulation_path: Path, config: PolicySimulationConfig) -> dict[str, Any]:
    policies: dict[str, dict[str, int]] = {}
    complete = failed = partial = 0
    for sim in simulations:
        policies.setdefault(sim["policyId"], {"simulationCount": 0})["simulationCount"] += 1
        complete += sim["simulationQuality"] == "COMPLETE"
        failed += sim["simulationQuality"] == "FAILED"
        partial += sim["simulationQuality"] == "PARTIAL"
    return {
        "schemaVersion": POST_ENTRY_POLICY_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_POLICY_ENGINE_VERSION,
        "executionConfigHash": policy_execution_config_hash(config),
        "simulationCount": len(simulations),
        "completeCount": complete,
        "partialCount": partial,
        "failedCount": failed,
        "policies": {key: policies[key] for key in sorted(policies)},
        "inputFeatureArtifactSha256": sha256_file(feature_path),
        "inputDerivedArtifactSha256": sha256_file(derived_path),
        "simulationArtifactSha256": sha256_file(simulation_path),
        "eventArtifactSha256": sha256_file(event_path),
        "apiRequestCount": 0,
    }


def validate_policy_summary(summary: Mapping, *, simulations: Sequence[Mapping], feature_path: Path,
                            derived_path: Path, event_path: Path, simulation_path: Path,
                            config: PolicySimulationConfig) -> None:
    expected_execution_hash = policy_execution_config_hash(config)
    expected_execution_payload = config.to_dict()
    for sim in simulations:
        if sim.get("executionConfigHash") != expected_execution_hash:
            raise PolicySimulationIntegrityError("Simulation executionConfigHash summary/current batch config ile uyuşmuyor.")
        if _canonical_json(sim.get("executionConfig", {})) != _canonical_json(expected_execution_payload):
            raise PolicySimulationIntegrityError("Simulation executionConfig current batch config ile exact uyuşmuyor.")
    expected = _simulation_summary(
        simulations=simulations, feature_path=feature_path, derived_path=derived_path,
        event_path=event_path, simulation_path=simulation_path, config=config,
    )
    if _canonical_json(summary) != _canonical_json(expected):
        raise PolicySimulationIntegrityError("Policy summary durable simulation rows'dan canonical rebuild ile uyuşmuyor.")


def run_policy_simulation_batch(*, run_dir: str | Path, policies: Sequence[ResearchPolicy],
                                config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG) -> dict[str, Any]:
    validate_policy_source_schedule(config)
    policies = validate_policy_registry(policies)
    run_dir = Path(run_dir)
    feature_path = run_dir / FEATURE_PATH_FILENAME
    raw_path = run_dir / MARKET_STRUCTURE_RAW_FILENAME
    derived_path = run_dir / DERIVED_PATH_FILENAME
    derived_summary_path = run_dir / DERIVED_SUMMARY_FILENAME
    before = {p.name: sha256_file(p) for p in (feature_path, raw_path, derived_path, derived_summary_path)}
    feature_rows, derived_rows, _ = load_stage7_simulation_sources(run_dir=run_dir)
    fg = _group(feature_rows); dg = _group(derived_rows)
    if set(fg) != set(dg):
        raise PolicySimulationIntegrityError("Stage4/5 lifecycle set mismatch.")
    event_path = run_dir / POLICY_EVENTS_FILENAME
    sim_path = run_dir / POLICY_SIMULATIONS_FILENAME
    event_store = PolicyEventArtifactStore(event_path, validator=validate_policy_event_record)
    sim_store = PolicySimulationArtifactStore(sim_path, validator=validate_policy_simulation_record)
    feature_sha = sha256_file(feature_path); derived_sha = sha256_file(derived_path)
    generated: list[dict] = []
    for lifecycle_id in sorted(fg):
        for policy in policies:
            sim, events = simulate_policy_for_lifecycle(
                fg[lifecycle_id], dg[lifecycle_id], policy, config=config,
                input_feature_sha256=feature_sha, input_derived_sha256=derived_sha,
            )
            validate_policy_event_sequence(events, sim["simulationId"])
            for event in events:
                event_store.append_if_absent(event)
            sim_store.append_if_absent(sim)
            generated.append(sim)
    durable_sims = _load_jsonl(sim_path)
    durable_events = _load_jsonl(event_path)
    if len(durable_sims) != len(generated):
        raise PolicySimulationIntegrityError("Durable simulation count generated count ile uyuşmuyor.")
    by_sim: dict[str, list[dict]] = {}
    for event in durable_events:
        by_sim.setdefault(event["simulationId"], []).append(event)
    simulation_ids = {str(sim["simulationId"]) for sim in durable_sims}
    event_simulation_ids = set(by_sim)
    if event_simulation_ids != simulation_ids:
        raise PolicySimulationIntegrityError("Durable event/simulation simulationId set mismatch; orphan veya eventsiz simulation var.")
    source_by_lifecycle = _group(feature_rows)
    expected_execution_hash = policy_execution_config_hash(config)
    expected_execution_payload = config.to_dict()
    for sim in durable_sims:
        validate_policy_simulation_record(sim)
        if sim["executionConfigHash"] != expected_execution_hash or _canonical_json(sim["executionConfig"]) != _canonical_json(expected_execution_payload):
            raise PolicySimulationIntegrityError("Persisted simulation current batch execution config ile uyuşmuyor.")
        if sim["lifecycleId"] not in source_by_lifecycle:
            raise PolicySimulationIntegrityError("Simulation lifecycleId Stage4 source'da yok.")
        events = sorted(by_sim.get(sim["simulationId"], []), key=lambda e: e["sequence"])
        validate_policy_event_sequence(events, sim["simulationId"])
        if len(events) != sim["eventCount"]:
            raise PolicySimulationIntegrityError("Persisted simulation eventCount mismatch.")
        validate_simulation_against_source_events(sim, events, source_by_lifecycle[sim["lifecycleId"]])
    after = {p.name: sha256_file(p) for p in (feature_path, raw_path, derived_path, derived_summary_path)}
    if before != after:
        raise PolicySimulationIntegrityError("Stage7 simulation Stage4/5 source artifact mutate etti.")
    summary = _simulation_summary(
        simulations=durable_sims, feature_path=feature_path, derived_path=derived_path,
        event_path=event_path, simulation_path=sim_path, config=config,
    )
    write_json_atomic(run_dir / POLICY_SUMMARY_FILENAME, summary)
    return summary


def load_and_validate_policy_simulation_outputs(*, run_dir: str | Path,
                                                 config: PolicySimulationConfig = DEFAULT_POLICY_SIMULATION_CONFIG) -> tuple[list[dict], list[dict], dict]:
    validate_policy_source_schedule(config)
    run_dir = Path(run_dir)
    # Validates source SHA chain without Stage6.
    load_stage7_simulation_sources(run_dir=run_dir)
    event_path = run_dir / POLICY_EVENTS_FILENAME
    sim_path = run_dir / POLICY_SIMULATIONS_FILENAME
    PolicyEventArtifactStore(event_path, validator=validate_policy_event_record)
    PolicySimulationArtifactStore(sim_path, validator=validate_policy_simulation_record)
    events = _load_jsonl(event_path); sims = _load_jsonl(sim_path)
    by_sim: dict[str, list[dict]] = {}
    for event in events:
        by_sim.setdefault(event["simulationId"], []).append(event)
    simulation_ids = {str(sim["simulationId"]) for sim in sims}
    event_simulation_ids = set(by_sim)
    if event_simulation_ids != simulation_ids:
        raise PolicySimulationIntegrityError("Durable event/simulation simulationId set mismatch; orphan veya eventsiz simulation var.")
    feature_rows, _, _ = load_stage7_simulation_sources(run_dir=run_dir)
    source_by_lifecycle = _group(feature_rows)
    expected_execution_hash = policy_execution_config_hash(config)
    expected_execution_payload = config.to_dict()
    for sim in sims:
        validate_policy_simulation_record(sim)
        if sim["executionConfigHash"] != expected_execution_hash or _canonical_json(sim["executionConfig"]) != _canonical_json(expected_execution_payload):
            raise PolicySimulationIntegrityError("Persisted simulation current batch execution config ile uyuşmuyor.")
        if sim["lifecycleId"] not in source_by_lifecycle:
            raise PolicySimulationIntegrityError("Simulation lifecycleId Stage4 source'da yok.")
        group = sorted(by_sim.get(sim["simulationId"], []), key=lambda e: e["sequence"])
        validate_policy_event_sequence(group, sim["simulationId"])
        if len(group) != sim["eventCount"]:
            raise PolicySimulationIntegrityError("Persisted eventCount mismatch.")
        validate_simulation_against_source_events(sim, group, source_by_lifecycle[sim["lifecycleId"]])
        if sim["inputFeatureArtifactSha256"] != sha256_file(run_dir / FEATURE_PATH_FILENAME):
            raise PolicySimulationIntegrityError("Simulation Stage4 SHA binding mismatch.")
        if sim["inputDerivedArtifactSha256"] != sha256_file(run_dir / DERIVED_PATH_FILENAME):
            raise PolicySimulationIntegrityError("Simulation Stage5 SHA binding mismatch.")
    summary_path = run_dir / POLICY_SUMMARY_FILENAME
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PolicySimulationIntegrityError(f"Policy summary okunamadı: {error}") from error
    validate_policy_summary(
        summary, simulations=sims, feature_path=run_dir / FEATURE_PATH_FILENAME,
        derived_path=run_dir / DERIVED_PATH_FILENAME, event_path=event_path,
        simulation_path=sim_path, config=config,
    )
    return sims, events, summary


__all__ = [
    "PolicySimulationIntegrityError", "load_stage7_simulation_sources",
    "run_policy_simulation_batch", "load_and_validate_policy_simulation_outputs",
    "validate_policy_summary",
]
