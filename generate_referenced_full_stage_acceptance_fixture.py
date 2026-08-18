"""Freeze a deterministic archive from a real 25-point FULL_RUN artifact."""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from pathlib import Path

from artifact_catalog import open_artifact_text
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    build_storage_acceptance_report,
    validate_artifact_storage_contract,
    validate_run_artifact_references,
)


ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "fixtures" / "referenced_backtest_full_stage_v1.zip"
ARCHIVE_ROOT = "referenced_backtest_full_stage_v1"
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


def _write_streamed_entry(
    archive: zipfile.ZipFile, archive_name: str, source_path: Path
) -> None:
    info = zipfile.ZipInfo(archive_name)
    info.date_time = (1980, 1, 1, 0, 0, 0)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    with source_path.open("rb") as source, archive.open(info, "w") as target:
        shutil.copyfileobj(source, target, length=1024 * 1024)


def _included_files(run_dir: Path) -> list[Path]:
    return [
        path for path in sorted(run_dir.rglob("*"))
        if (
            path.is_file()
            and path.name != ".store.lock"
            and not path.name.endswith(".tmp")
            and "__pycache__" not in path.parts
        )
    ]


def build(source_run: str | Path, target: str | Path = TARGET) -> Path:
    source_run = Path(source_run).resolve()
    target = Path(target)
    metadata = json.loads(
        (source_run / "run_metadata.json").read_text(encoding="utf-8")
    )
    if metadata.get("status") != "COMPLETED":
        raise ValueError("Acceptance source COMPLETED olmalıdır.")
    if metadata.get("benchmarkScope") != "FULL_RUN":
        raise ValueError("Acceptance source gerçek FULL_RUN olmalıdır.")
    feature_flags = (
        metadata.get("modelMetadata", {})
        .get("marketStructureResearchFeatureFlags", {})
    )
    if any(feature_flags.get(flag) is not True for flag in REQUIRED_RESEARCH_FLAGS):
        raise ValueError("Acceptance source bütün research flag'leri açık olmalıdır.")
    if not isinstance(metadata.get("codeSourceHash"), str):
        raise ValueError("Acceptance source codeSourceHash içermelidir.")
    validate_artifact_storage_contract(metadata.get("artifactStorage"))
    with open_artifact_text(source_run / "timeline.jsonl") as timeline_handle:
        timeline_count = sum(1 for line in timeline_handle if line.strip())
    if timeline_count != 25:
        raise ValueError("Acceptance source tam 25 timeline point içermelidir.")
    if int(metadata.get("resumeCount") or 0) < 1:
        raise ValueError("Acceptance source en az bir gerçek resume içermelidir.")
    store = ResearchPayloadStore(source_run, create=False)
    checked_refs = validate_run_artifact_references(
        source_run, payload_store=store
    )
    storage_report = build_storage_acceptance_report(
        source_run, payload_store=store, observed_point_count=timeline_count
    )
    files = _included_files(source_run)
    attestation = {
        "schemaVersion": "1.0",
        "sourceRunId": source_run.name,
        "datasetId": metadata.get("datasetId"),
        "benchmarkScope": metadata.get("benchmarkScope"),
        "status": metadata.get("status"),
        "resumeCount": metadata.get("resumeCount"),
        "codeSourceHash": metadata["codeSourceHash"],
        "researchFeatureFlags": {
            flag: feature_flags[flag] for flag in REQUIRED_RESEARCH_FLAGS
        },
        "pointCount": timeline_count,
        "checkedReferenceOccurrenceCount": checked_refs,
        "storageAcceptance": storage_report,
        "fileSha256": {
            path.relative_to(source_run).as_posix(): _sha(path)
            for path in files
        },
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(
        temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9,
    ) as archive:
        for path in files:
            relative = path.relative_to(source_run).as_posix()
            _write_streamed_entry(
                archive, f"{ARCHIVE_ROOT}/{relative}", path
            )
        info = zipfile.ZipInfo(f"{ARCHIVE_ROOT}/acceptance_attestation.json")
        info.date_time = (1980, 1, 1, 0, 0, 0)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o100644 << 16
        archive.writestr(
            info,
            (json.dumps(attestation, sort_keys=True, indent=2) + "\n").encode(
                "utf-8"
            ),
            compress_type=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        )
    temporary.replace(target)
    return target


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("source_run")
    parser.add_argument("--target", default=str(TARGET))
    args = parser.parse_args()
    print(build(args.source_run, args.target))
