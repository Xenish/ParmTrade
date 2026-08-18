"""Freeze a deterministic schema-2, 25-point FULL_RUN acceptance archive."""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from collections import Counter
from pathlib import Path

from artifact_catalog import open_artifact_text
from market_structure_research.journal import RUN_STORAGE_SCHEMA_VERSION, TimelineJournal
from market_structure_research.lifecycle_storage import (
    is_normalized_lifecycle_record,
    materialize_lifecycle_tree,
)
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    build_storage_acceptance_report,
    canonical_json_bytes,
    validate_artifact_storage_contract,
    validate_run_artifact_references,
)


ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "fixtures" / "append_only_phase2_full_stage_v1.zip"
ARCHIVE_ROOT = "append_only_phase2_full_stage_v1"
REQUIRED_RESEARCH_FLAGS = (
    "HISTORICAL_STRUCTURE_CONTEXT_ENABLED",
    "MACRO_STRUCTURE_MEMORY_ENABLED",
    "ROLE_LIFECYCLE_RESEARCH_ENABLED",
    "SHADOW_DIRECTIONAL_V2_ENABLED",
    "HISTORICAL_LEVEL_REGISTRY_ENABLED",
)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _jsonl(path: Path) -> list[dict]:
    with open_artifact_text(path) as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _included_files(run_dir: Path) -> list[Path]:
    return [
        path for path in sorted(run_dir.rglob("*"))
        if (
            path.is_file()
            and path.name not in {".store.lock", ".timeline_journal.lock"}
            and not path.name.endswith(".tmp")
            and "__pycache__" not in path.parts
            and ".recovery" not in path.parts
        )
    ]


def _write_entry(archive: zipfile.ZipFile, name: str, source: Path) -> None:
    info = zipfile.ZipInfo(name)
    info.date_time = (1980, 1, 1, 0, 0, 0)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    with source.open("rb") as input_handle, archive.open(info, "w") as output:
        shutil.copyfileobj(input_handle, output, length=1024 * 1024)


def _lifecycle_metrics(run_dir: Path, store: ResearchPayloadStore) -> dict:
    files = [
        run_dir / "lifecycle_history.json",
        run_dir / "long_lifecycle_history.json",
        *sorted((run_dir / "candidate_variants").glob("*/lifecycle_history.json")),
        *sorted((run_dir / "pareto_selection").glob("*/lifecycle_history.json")),
    ]
    core_shas: list[str] = []
    normalized_count = 0

    def visit(value):
        nonlocal normalized_count
        if isinstance(value, dict):
            if is_normalized_lifecycle_record(value):
                normalized_count += 1
                core_shas.append(value["initialSnapshotCoreRef"]["sha256"])
                if "initialSnapshot" in value:
                    raise ValueError("Schema-2 lifecycle inline initialSnapshot içeriyor.")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    for path in files:
        if not path.exists():
            continue
        value = json.loads(path.read_text(encoding="utf-8"))
        visit(value)
        materialize_lifecycle_tree(value, store, mode="FULL")
    counts = Counter(core_shas)
    return {
        "normalizedLifecycleRecordCount": normalized_count,
        "initialSnapshotCoreRefOccurrenceCount": len(core_shas),
        "uniqueInitialSnapshotCoreBlobCount": len(counts),
        "deduplicatedInitialSnapshotCoreOccurrenceCount": (
            len(core_shas) - len(counts)
        ),
    }


def build(source_run: str | Path, target: str | Path = TARGET) -> Path:
    source_run = Path(source_run).resolve()
    target = Path(target)
    metadata = json.loads((source_run / "run_metadata.json").read_text())
    if metadata.get("status") != "COMPLETED":
        raise ValueError("Phase-2 acceptance source COMPLETED olmalıdır.")
    if metadata.get("benchmarkScope") != "FULL_RUN":
        raise ValueError("Phase-2 acceptance source FULL_RUN olmalıdır.")
    if metadata.get("datasetRole") != "SMOKE_INTEGRITY_RERUN":
        raise ValueError("Phase-2 acceptance source SMOKE_INTEGRITY_RERUN olmalıdır.")
    if metadata.get("runStorage", {}).get("schemaVersion") != RUN_STORAGE_SCHEMA_VERSION:
        raise ValueError("Phase-2 acceptance source storage schema 2.0 olmalıdır.")
    if int(metadata.get("resumeCount") or 0) < 1:
        raise ValueError("Phase-2 acceptance source gerçek resume içermelidir.")
    flags = metadata.get("modelMetadata", {}).get(
        "marketStructureResearchFeatureFlags", {}
    )
    if any(flags.get(name) is not True for name in REQUIRED_RESEARCH_FLAGS):
        raise ValueError("Phase-2 acceptance source beş research flag'i açmalıdır.")
    validate_artifact_storage_contract(metadata.get("artifactStorage"))
    store = ResearchPayloadStore(source_run, create=False)
    replay = TimelineJournal(source_run, create=False).replay(
        recover_tail=False, payload_store=store
    )
    if len(replay.timeline) != 25:
        raise ValueError("Phase-2 acceptance source tam 25 point olmalıdır.")
    completed = [item for item in replay.envelopes if item["recordStatus"] == "COMPLETED"]
    if len(completed) != 25:
        raise ValueError("Phase-2 acceptance journal 25 COMPLETED attempt içermelidir.")
    metrics = _jsonl(source_run / "point_checkpoint_metrics.jsonl")
    if len(metrics) != 25:
        raise ValueError("Phase-2 acceptance 25 checkpoint metrics satırı içermelidir.")
    completed_shas = {item["entrySha256"] for item in completed}
    if {item.get("timelineEntrySha256") for item in metrics} != completed_shas:
        raise ValueError("Checkpoint metrics/timeline SHA kapsamı uyuşmuyor.")
    manifest_rows = _jsonl(
        source_run / "research_payload_store" / "manifest_journal.jsonl"
    )
    point_manifest_rows = [row for row in manifest_rows if row.get("checkpoint")]
    if len(point_manifest_rows) != 25 or {
        row["checkpoint"]["timelineEntrySha256"] for row in point_manifest_rows
    } != completed_shas:
        raise ValueError("Manifest/timeline point checkpoint kapsamı uyuşmuyor.")
    point_count_seen = 0
    interruption_after = None
    for index, row in enumerate(manifest_rows):
        if row.get("checkpoint") is not None:
            point_count_seen += 1
            continue
        if point_count_seen and any(
            later.get("checkpoint") is not None for later in manifest_rows[index + 1:]
        ):
            interruption_after = point_count_seen
            break
    if interruption_after != 10:
        raise ValueError(
            "Phase-2 acceptance ilk controlled boundary tam 10 point sonrası olmalıdır."
        )

    checked_refs = validate_run_artifact_references(source_run, payload_store=store)
    storage = build_storage_acceptance_report(
        source_run, payload_store=store, observed_point_count=25
    )
    lifecycle = _lifecycle_metrics(source_run, store)
    source_record_bytes = sum(
        len(canonical_json_bytes(item["record"])) for item in completed
    )
    checkpoint_bytes = sum(
        (source_run / name).stat().st_size
        for name in (
            "timeline_journal.jsonl",
            "point_checkpoint_metrics.jsonl",
            "research_payload_store/manifest_journal.jsonl",
        )
    )
    files = _included_files(source_run)
    attestation = {
        "schemaVersion": "2.0",
        "sourceRunId": source_run.name,
        "datasetId": metadata.get("datasetId"),
        "datasetRole": metadata.get("datasetRole"),
        "benchmarkScope": metadata.get("benchmarkScope"),
        "status": metadata.get("status"),
        "resumeCount": metadata.get("resumeCount"),
        "codeSourceHash": metadata.get("codeSourceHash"),
        "researchFeatureFlags": {name: flags[name] for name in REQUIRED_RESEARCH_FLAGS},
        "timelineJournalEntryCount": len(replay.envelopes),
        "completedPointCount": len(completed),
        "retryAttemptCount": len(replay.envelopes) - len(replay.timeline),
        "interruptedAfterDurablePointCount": interruption_after,
        "manifestJournalEntryCount": len(manifest_rows),
        "pointLinkedManifestEntryCount": len(point_manifest_rows),
        "checkpointMetricsEntryCount": len(metrics),
        "timelineJournalSha256": _sha(source_run / "timeline_journal.jsonl"),
        "manifestJournalSha256": _sha(
            source_run / "research_payload_store" / "manifest_journal.jsonl"
        ),
        "checkpointMetricsSha256": _sha(
            source_run / "point_checkpoint_metrics.jsonl"
        ),
        "checkpointBytes": checkpoint_bytes,
        "scannerSourceRecordBytes": source_record_bytes,
        "checkpointByteAmplification": (
            checkpoint_bytes / source_record_bytes if source_record_bytes else None
        ),
        "checkedReferenceOccurrenceCount": checked_refs,
        "lifecycleNormalization": lifecycle,
        "storageAcceptance": storage,
        "stage4FeatureRowCount": len(_jsonl(source_run / "post_entry_feature_path.jsonl")),
        "stage4RawRowCount": len(
            _jsonl(source_run / "post_entry_market_structure_raw.jsonl")
        ),
        "stage5DerivedRowCount": len(
            _jsonl(source_run / "post_entry_derived_path.jsonl")
        ),
        "stage6LabelRowCount": len(
            _jsonl(source_run / "post_entry_future_labels.jsonl")
        ),
        "finalizationStages": metadata.get("finalization", {}).get("stages", {}),
        "fileSha256": {
            path.relative_to(source_run).as_posix(): _sha(path) for path in files
        },
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            _write_entry(
                archive,
                f"{ARCHIVE_ROOT}/{path.relative_to(source_run).as_posix()}",
                path,
            )
        info = zipfile.ZipInfo(f"{ARCHIVE_ROOT}/acceptance_attestation.json")
        info.date_time = (1980, 1, 1, 0, 0, 0)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o100644 << 16
        archive.writestr(
            info,
            (json.dumps(attestation, sort_keys=True, indent=2) + "\n").encode(),
        )
    temporary.replace(target)
    return target


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("source_run")
    parser.add_argument("--target", default=str(TARGET))
    arguments = parser.parse_args()
    print(build(arguments.source_run, arguments.target))
