"""Read-only Stage 4--7 source validation and SHA manifests for Stage-8."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
from typing import Any, Mapping, Sequence

from artifact_catalog import artifact_exists

from ..collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from ..derived import DERIVED_PATH_FILENAME, DERIVED_SUMMARY_FILENAME, load_and_validate_stage4_inputs, load_and_validate_stage5_outputs
from ..future_label_artifacts import FUTURE_LABEL_PATH_FILENAME
from ..future_labels import FUTURE_LABEL_SUMMARY_FILENAME, load_and_validate_stage6_outputs
from ..derived_artifacts import sha256_file
from ..policy_simulator.artifacts import POLICY_EVENTS_FILENAME, POLICY_EVALUATIONS_FILENAME, POLICY_SIMULATIONS_FILENAME
from ..policy_simulator.batch import load_and_validate_policy_simulation_outputs
from ..policy_simulator.config import PolicySimulationConfig
from ..policy_simulator.evaluation import load_and_validate_policy_evaluation_outputs
from .config import STAGE7B_RECONCILIATION_VERSION
from .source_registry import KNOWLEDGE_STATUSES, canonical_source_key, register_sources


class AnalysisSourceIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AnalysisSourceSpec:
    run_dir: str | Path
    knowledge_status: str

    def __post_init__(self) -> None:
        if self.knowledge_status not in KNOWLEDGE_STATUSES:
            raise ValueError("AnalysisSourceSpec knowledge_status geçersiz.")
        if not isinstance(self.run_dir, (str, Path)):
            raise TypeError("AnalysisSourceSpec run_dir path olmalıdır.")


def normalize_source_specs(
    sources: Sequence[str | Path | AnalysisSourceSpec], *, default_knowledge_status: str,
) -> list[AnalysisSourceSpec]:
    if default_knowledge_status not in KNOWLEDGE_STATUSES:
        raise ValueError("Geçersiz Stage8 source knowledge status.")
    if not sources:
        raise ValueError("Stage8 en az bir source run gerektirir.")
    has_specs = any(isinstance(source, AnalysisSourceSpec) for source in sources)
    if has_specs and not all(isinstance(source, AnalysisSourceSpec) for source in sources):
        raise ValueError("Stage8 plain run path ve AnalysisSourceSpec aynı çağrıda karıştırılamaz.")
    return [
        source if isinstance(source, AnalysisSourceSpec) else AnalysisSourceSpec(source, default_knowledge_status)
        for source in sources
    ]


def _hashes(run_dir: Path, names: Sequence[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name in names:
        path = run_dir / name
        if not artifact_exists(path):
            raise AnalysisSourceIntegrityError(f"Stage8 source artifact eksik: {path}")
        result[name] = sha256_file(path)
    return result


def validate_stage4_to_6_sources(run_dir: str | Path) -> tuple[list[dict], list[dict], list[dict], dict[str, str]]:
    """Run existing source validators; do not reconstruct or write any source artifact."""
    root = Path(run_dir)
    before = _hashes(root, (
        FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME, DERIVED_PATH_FILENAME,
        DERIVED_SUMMARY_FILENAME, FUTURE_LABEL_PATH_FILENAME, FUTURE_LABEL_SUMMARY_FILENAME,
    ))
    try:
        features, _raw = load_and_validate_stage4_inputs(root / FEATURE_PATH_FILENAME, root / MARKET_STRUCTURE_RAW_FILENAME)
        derived, _derived_summary = load_and_validate_stage5_outputs(run_dir=root)
        labels, _label_summary = load_and_validate_stage6_outputs(run_dir=root)
    except Exception as error:  # Preserve source module's diagnostic as the cause.
        raise AnalysisSourceIntegrityError(f"Stage4/5/6 source validation failed: {error}") from error
    after = _hashes(root, tuple(before))
    if before != after:
        raise AnalysisSourceIntegrityError("Stage8 source validation kaynak artifact'leri mutate etti.")
    return features, derived, labels, before


def validate_stage7b_policy_sources(run_dir: str | Path) -> tuple[list[dict], list[dict], list[dict], dict[str, str]]:
    """Hard gate policy ingestion behind the Stage-7B canonical replay validator."""
    root = Path(run_dir)
    names = (POLICY_EVENTS_FILENAME, POLICY_SIMULATIONS_FILENAME, POLICY_EVALUATIONS_FILENAME)
    before = _hashes(root, names)
    try:
        raw_simulations = [json.loads(line) for line in (root / POLICY_SIMULATIONS_FILENAME).read_text(encoding="utf-8").splitlines() if line.strip()]
        if not raw_simulations:
            raise AnalysisSourceIntegrityError("Stage7 policy simulation artifact boş.")
        payload = dict(raw_simulations[0]["executionConfig"]); payload.pop("executionConfigVersion", None)
        config = PolicySimulationConfig(
            source_interval_minutes=payload["sourceIntervalMinutes"], tracked_horizon_minutes=payload["trackedHorizonMinutes"],
            execution_mode=payload["executionMode"], ambiguity_policy=payload["ambiguityPolicy"],
            allow_partials=payload["allowPartials"], allow_short=payload["allowShort"], cost_model=payload["costModel"],
            entry_bps=payload["entryBps"], exit_bps=payload["exitBps"],
        )
        simulations, events, _summary = load_and_validate_policy_simulation_outputs(run_dir=root, config=config)
        evaluations = load_and_validate_policy_evaluation_outputs(run_dir=root, config=config)
    except Exception as error:
        raise AnalysisSourceIntegrityError(
            "Stage7B canonical simulation reconciliation PASS olmadan policy dataset ingest edilemez: "
            f"{error}"
        ) from error
    after = _hashes(root, names)
    if before != after:
        raise AnalysisSourceIntegrityError("Stage8 policy source validation kaynak artifact'leri mutate etti.")
    return simulations, events, evaluations, before


def build_source_manifest(run_dirs: Sequence[str | Path | AnalysisSourceSpec], *, knowledge_status: str = "DEVELOPMENT",
                          source_registry_path: str | Path | None = None) -> dict[str, Any]:
    if source_registry_path is None:
        raise ValueError("Stage8 dataset access persistent source_registry_path gerektirir.")
    source_specs = normalize_source_specs(run_dirs, default_knowledge_status=knowledge_status)
    runs: list[dict[str, Any]] = []
    all_lifecycles: set[str] = set()
    all_paths: set[str] = set()
    for source_spec in source_specs:
        root = Path(source_spec.run_dir).resolve()
        features, derived, labels, hashes = validate_stage4_to_6_sources(root)
        path_ids = {row["pathSnapshotId"] for row in features}
        lifecycle_ids = {row["lifecycleId"] for row in features}
        if path_ids & all_paths or lifecycle_ids & all_lifecycles:
            raise AnalysisSourceIntegrityError("Birden çok Stage8 source run duplicate lifecycle/path içeremez.")
        all_paths.update(path_ids); all_lifecycles.update(lifecycle_ids)
        run = {
            "sourceOrdinal": len(runs), "knowledgeStatus": source_spec.knowledge_status,
            "stage4FeatureSha256": hashes[FEATURE_PATH_FILENAME],
            "stage4MarketStructureSha256": hashes[MARKET_STRUCTURE_RAW_FILENAME],
            "stage5DerivedSha256": hashes[DERIVED_PATH_FILENAME],
            "stage6FutureLabelSha256": hashes[FUTURE_LABEL_PATH_FILENAME],
            "snapshotCount": len(features), "lifecycleCount": len(lifecycle_ids),
            "schema": {
                "stage4": [features[0]["schemaVersion"], features[0]["engineVersion"]] if features else None,
                "stage5": [derived[0]["schemaVersion"], derived[0]["engineVersion"]] if derived else None,
                "stage6": [labels[0]["schemaVersion"], labels[0]["engineVersion"]] if labels else None,
            },
        }
        run["sourceKey"] = canonical_source_key(run)
        runs.append(run)
    # One run has three schema pairs; compare same stage across runs instead.
    for stage in ("stage4", "stage5", "stage6"):
        if len({tuple(item["schema"][stage]) for item in runs}) != 1:
            raise AnalysisSourceIntegrityError(f"Multi-run {stage} schema/engine mismatch.")
    for run in runs:
        register_sources(source_registry_path, [run], knowledge_status=run["knowledgeStatus"])
    statuses = {run["knowledgeStatus"] for run in runs}
    aggregate_status = next(iter(statuses)) if len(statuses) == 1 else "MIXED"
    return {"sourceRuns": runs, "lifecycleCount": len(all_lifecycles), "snapshotCount": len(all_paths), "knowledgeStatus": aggregate_status}
