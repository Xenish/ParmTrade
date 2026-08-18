"""Canonical run artifact catalog, compatibility resolver and completed-run sealing.

Phase-0 intentionally layers on top of Storage 2.0.  It does not replace the
append-only timeline journal or the content-addressed research payload store.
Only immutable/materialized JSONL artifacts are eligible for completed-run
Zstandard sealing; append-only ledgers remain ordinary JSONL files.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

import zstandard as zstd


ARTIFACT_CATALOG_IMPLEMENTATION_VERSION = "1.1.6"
ARTIFACT_MANIFEST_SCHEMA_VERSION = "1.0"
ARTIFACT_SIZE_REPORT_SCHEMA_VERSION = "1.0"
ARTIFACT_LAYOUT_VERSION = "1.1"
ARTIFACT_MANIFEST_RELATIVE_PATH = Path("manifest") / "ARTIFACT_MANIFEST.json"
ARTIFACT_SIZE_REPORT_RELATIVE_PATH = Path("summaries") / "ARTIFACT_SIZE_REPORT.json"
ARTIFACT_CODEC = "zstd"
ARTIFACT_CODEC_LEVEL = 6
ARTIFACT_CODEC_VERSION_CONSTRAINT = ">=0.23,<1"

AUTHORITATIVE_APPEND_ONLY = "AUTHORITATIVE_APPEND_ONLY"
APPEND_ONLY_LEDGER = "APPEND_ONLY_LEDGER"
MATERIALIZED_REBUILDABLE = "MATERIALIZED_REBUILDABLE"
RESEARCH_IMMUTABLE = "RESEARCH_IMMUTABLE"
CONTROL_METADATA = "CONTROL_METADATA"
CONTENT_ADDRESSED_STORE = "CONTENT_ADDRESSED_STORE"

# Frozen durable semantics: never seal these files.  The payload-store journal
# is listed as a relative path because it lives below the store directory.
DURABLE_UNCOMPRESSED_PATHS = frozenset({
    "timeline_journal.jsonl",
    "point_checkpoint_metrics.jsonl",
    "research_payload_store/manifest_journal.jsonl",
    "analysis_source_registry.jsonl",
    "analysis_holdout_access_ledger.jsonl",
})

# Completed-run immutable/materialized JSONL artifacts selected for Phase-0.
# This list is deliberately explicit: new research families are not silently
# compressed until their readers are resolver-aware.
SEALABLE_JSONL_PATHS = (
    "timeline.jsonl",
    "snapshot_outcomes.jsonl",
    "lifecycle_tp_sl_simulations.jsonl",
    "snapshot_tp_sl_simulations.jsonl",
    "post_entry_feature_path.jsonl",
    "post_entry_market_structure_raw.jsonl",
    "post_entry_derived_path.jsonl",
    "post_entry_future_labels.jsonl",
    "post_entry_reversal_v02_path.jsonl",
    "micro_reversal_5m_path.jsonl",
    "micro_reversal_signals.jsonl",
    "reversal_5m_research_path.jsonl",
    "v02_reversal_5m_outcomes.jsonl",
    "universal_5m/universal_5m_path.jsonl",
    "canonical_lifecycle_outcomes.jsonl",
    "profit_management_v1_triggers.jsonl",
    "micro_1m/v1_micro_1m_path.jsonl",
    "micro_1m/v1_micro_execution_labels.jsonl",
    "reversal_native/q10_reversal_5m_tail.jsonl",
    "reversal_native/q10_reversal_causal.jsonl",
    "reversal_native/q10_reversal_outcomes.jsonl",
    "structural_provenance/genesis_sr_bindings.jsonl",
    "quality_attestation/phase11_quality_attestation.jsonl",
)

# These mutable control files are intentionally excluded from content manifest
# hashing because finalization status is written after the seal stage returns.
# Their paths remain documented in the manifest contract.
MUTABLE_CONTROL_PATHS = frozenset({"run_metadata.json", "progress.json"})

_CONTROL_OUTPUTS = frozenset({
    ARTIFACT_MANIFEST_RELATIVE_PATH.as_posix(),
    ARTIFACT_SIZE_REPORT_RELATIVE_PATH.as_posix(),
})

_SCHEMA_KEYS = (
    "schemaVersion", "postEntrySchemaVersion", "snapshotOutcomeVersion",
    "tpSlSimulationVersion", "derivedSchemaVersion", "futureLabelSchemaVersion",
    "reversalResearchSchemaVersion", "microSchemaVersion",
)
_ENGINE_KEYS = (
    "engineVersion", "postEntryEngineVersion", "marketStructureEngineVersion",
    "derivedEngineVersion", "futureLabelEngineVersion",
    "reversalResearchEngineVersion", "microEngineVersion",
)


class ArtifactCatalogError(RuntimeError):
    pass


class ArtifactResolutionError(ArtifactCatalogError):
    pass


class ArtifactRepresentationConflict(ArtifactCatalogError):
    pass


class ArtifactSealIntegrityError(ArtifactCatalogError):
    pass


def codec_implementation_provenance() -> dict[str, Any]:
    """Attest the concrete Python Zstandard implementation used physically.

    Scientific identity is deliberately independent of these values; they only
    scope byte-level determinism of the stored representation.
    """
    backend_version = getattr(zstd, "ZSTD_VERSION", None)
    if isinstance(backend_version, tuple):
        backend_version = ".".join(str(part) for part in backend_version)
    elif backend_version is not None:
        backend_version = str(backend_version)
    return {
        "pythonPackage": "zstandard",
        "pythonPackageVersion": str(getattr(zstd, "__version__", "UNKNOWN")),
        "backend": str(getattr(zstd, "backend", "UNKNOWN")),
        "libzstdVersion": backend_version,
    }


def artifact_catalog_contract() -> dict[str, Any]:
    return {
        "implementationVersion": ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
        "manifestSchemaVersion": ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "sizeReportSchemaVersion": ARTIFACT_SIZE_REPORT_SCHEMA_VERSION,
        "artifactLayoutVersion": ARTIFACT_LAYOUT_VERSION,
        "codec": ARTIFACT_CODEC,
        "codecVersionConstraint": ARTIFACT_CODEC_VERSION_CONSTRAINT,
        "codecImplementation": codec_implementation_provenance(),
        "compressionLevel": ARTIFACT_CODEC_LEVEL,
        "frameChecksum": True,
        "frameContentSize": True,
        "manifestPath": ARTIFACT_MANIFEST_RELATIVE_PATH.as_posix(),
        "sizeReportPath": ARTIFACT_SIZE_REPORT_RELATIVE_PATH.as_posix(),
        "scientificIdentity": "SHA256_UNCOMPRESSED_LOGICAL_CONTENT",
        "physicalIdentity": "SHA256_STORED_BYTES",
        "physicalDeterminismScope": (
            "SAME_LOGICAL_CONTENT_PROJECT_CONFIG_AND_CODEC_IMPLEMENTATION_VERSION"
        ),
        "differentSupportedCodecVersionMayChangeStoredSha256": True,
        "differentSupportedCodecVersionMustNotChangeLogicalSha256": True,
        "resolverPrecedence": [
            "MANIFEST_PHYSICAL_PATH", "SEALED_JSONL_ZST", "LEGACY_JSONL",
        ],
        "durableUncompressedPaths": sorted(DURABLE_UNCOMPRESSED_PATHS),
        "mutableControlPathsExcludedFromManifestHashing": sorted(
            MUTABLE_CONTROL_PATHS
        ),
    }


def _canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    encoded = _canonical_json_bytes(value)
    try:
        with temporary.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sealed_path(path: Path) -> Path:
    if path.name.endswith(".jsonl.zst"):
        return path
    if path.suffix != ".jsonl":
        raise ValueError(f"JSONL artifact bekleniyordu: {path}")
    return path.with_name(path.name + ".zst")


def _is_sealed_jsonl(path: Path) -> bool:
    return path.name.endswith(".jsonl.zst")


def _find_run_root(path: Path) -> Path:
    start = path if path.is_dir() else path.parent
    for candidate in (start, *start.parents):
        if (candidate / ARTIFACT_MANIFEST_RELATIVE_PATH).is_file():
            return candidate
    # For legacy runs without a Phase-0 manifest, use the caller's parent.
    return start


def load_artifact_manifest(run_dir: str | Path) -> dict[str, Any] | None:
    path = Path(run_dir) / ARTIFACT_MANIFEST_RELATIVE_PATH
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ArtifactCatalogError(f"Artifact manifest okunamadı: {path}: {error}") from error
    if not isinstance(value, dict) or value.get("schemaVersion") != ARTIFACT_MANIFEST_SCHEMA_VERSION:
        raise ArtifactCatalogError("Artifact manifest schemaVersion uyuşmuyor.")
    artifacts = value.get("artifacts")
    if not isinstance(artifacts, list):
        raise ArtifactCatalogError("Artifact manifest artifacts listesi eksik.")
    return value


def _manifest_entry_for(manifest: Mapping[str, Any] | None, logical_path: str) -> Mapping[str, Any] | None:
    if not manifest:
        return None
    for entry in manifest.get("artifacts", []):
        if isinstance(entry, Mapping) and entry.get("logicalPath") == logical_path:
            return entry
    return None


def resolve_artifact_path(path: str | Path, *, require_exists: bool = False) -> Path:
    """Resolve manifest physical path -> .jsonl.zst -> legacy .jsonl.

    The caller passes the historical logical path (normally ``foo.jsonl``).
    Direct ``*.jsonl.zst`` paths are accepted unchanged.
    """
    logical = Path(path)
    if _is_sealed_jsonl(logical):
        if require_exists and not logical.is_file():
            raise ArtifactResolutionError(f"Artifact bulunamadı: {logical}")
        return logical
    if logical.suffix != ".jsonl":
        if require_exists and not logical.exists():
            raise ArtifactResolutionError(f"Artifact bulunamadı: {logical}")
        return logical

    run_root = _find_run_root(logical)
    try:
        relative = logical.relative_to(run_root).as_posix()
    except ValueError:
        relative = logical.name
    manifest = load_artifact_manifest(run_root)
    entry = _manifest_entry_for(manifest, relative)
    sealed = _sealed_path(logical)

    if entry is not None:
        physical_value = entry.get("physicalPath")
        if not isinstance(physical_value, str) or not physical_value:
            raise ArtifactResolutionError(f"Manifest physicalPath geçersiz: {relative}")
        physical = run_root / physical_value
        if sealed.is_file() and logical.is_file():
            raise ArtifactRepresentationConflict(
                f"Aynı logical artifact için legacy ve sealed representation birlikte mevcut: {relative}"
            )
        if physical.is_file():
            return physical
        # Once a logical artifact has a manifest entry, the manifest is the
        # canonical source of truth.  Falling through to an unmanifested sibling
        # would silently mask a torn/mutated completed run.
        raise ArtifactResolutionError(
            f"Manifest artifact physical path bulunamadı: {physical_value}"
        )

    if sealed.is_file() and logical.is_file():
        raise ArtifactRepresentationConflict(
            f"Aynı logical artifact için .jsonl ve .jsonl.zst birlikte mevcut: {relative}"
        )
    if sealed.is_file():
        return sealed
    if logical.is_file():
        return logical
    if require_exists:
        raise ArtifactResolutionError(f"Artifact bulunamadı: {logical}")
    return logical


def artifact_exists(path: str | Path) -> bool:
    try:
        return resolve_artifact_path(path, require_exists=False).is_file()
    except ArtifactRepresentationConflict:
        raise


@contextmanager
def open_artifact_binary(path: str | Path, *, resolve: bool = True):
    physical = resolve_artifact_path(path, require_exists=True) if resolve else Path(path)
    if _is_sealed_jsonl(physical):
        source = physical.open("rb")
        reader = zstd.ZstdDecompressor().stream_reader(source, closefd=False)
        try:
            yield reader
        finally:
            reader.close()
            source.close()
    else:
        with physical.open("rb") as handle:
            yield handle


@contextmanager
def open_artifact_text(
    path: str | Path, *, encoding: str = "utf-8", resolve: bool = True,
):
    with open_artifact_binary(path, resolve=resolve) as binary:
        text = io.TextIOWrapper(binary, encoding=encoding, newline="")
        try:
            yield text
        finally:
            # Detach so the outer binary context owns closure.
            try:
                text.detach()
            except (ValueError, OSError):
                pass


def iter_jsonl_lines(path: str | Path) -> Iterator[str]:
    with open_artifact_text(path) as handle:
        for line in handle:
            yield line


def read_jsonl_rows(path: str | Path) -> list[Any]:
    rows = []
    with open_artifact_text(path) as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise ArtifactCatalogError(
                    f"{Path(path).name}:{line_number} bozuk JSON: {error}"
                ) from error
    return rows


def logical_artifact_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open_artifact_binary(path) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def logical_artifact_size(path: str | Path) -> int:
    total = 0
    with open_artifact_binary(path) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            total += len(chunk)
    return total


def _logical_group(relative: str) -> str:
    if relative.startswith("quality_attestation/"):
        return "QUALITY_ATTESTATION"
    if relative.startswith("structural_provenance/"):
        return "STRUCTURAL_PROVENANCE"
    if relative in {
        "micro_1m/v1_micro_execution_labels.jsonl",
        "reversal_native/q10_reversal_outcomes.jsonl",
    }:
        return "FUTURE_LABELS"
    if relative.startswith("reversal_native/"):
        return "REVERSAL"
    if relative.startswith("micro_1m/") or relative == "profit_management_v1_triggers.jsonl":
        return "MICRO_1M"
    if relative.startswith("universal_5m/"):
        return "UNIVERSAL_5M"
    if relative.startswith("summaries/") or Path(relative).name.endswith(("_summary.json", "_report.json")):
        return "SUMMARIES"
    if relative.startswith("research_payload_store/"):
        return "STRUCTURE"
    if relative.startswith("research_market_context/"):
        return "MARKET_CONTEXT"
    if relative.startswith("candidate_variants/") or relative.startswith("pareto_selection/"):
        return "CORE"
    if relative.startswith("mfe_path/"):
        return "FUTURE_LABELS"
    name = Path(relative).name
    if name.startswith("post_entry_"):
        if "future_label" in name:
            return "FUTURE_LABELS"
        if "reversal" in name:
            return "REVERSAL"
        return "POST_ENTRY_15M"
    if "reversal" in name or name.startswith("micro_"):
        return "REVERSAL"
    if "tp_sl" in name or "outcome" in name:
        return "FUTURE_LABELS"
    if name.startswith("market_structure"):
        return "STRUCTURE"
    return "CORE"


def _durability_class(relative: str) -> str:
    if relative == "timeline_journal.jsonl":
        return AUTHORITATIVE_APPEND_ONLY
    if relative in DURABLE_UNCOMPRESSED_PATHS:
        return APPEND_ONLY_LEDGER
    if relative == "timeline.jsonl":
        return MATERIALIZED_REBUILDABLE
    if relative.startswith("research_payload_store/"):
        return CONTENT_ADDRESSED_STORE
    if relative in SEALABLE_JSONL_PATHS or relative.endswith(".jsonl.zst"):
        return RESEARCH_IMMUTABLE
    if relative.endswith((".json", ".csv", ".txt", ".md")):
        return CONTROL_METADATA
    return RESEARCH_IMMUTABLE


def _artifact_type(relative: str) -> str:
    if relative.endswith(".jsonl.zst") or relative.endswith(".jsonl"):
        return "JSONL"
    if relative.endswith(".json"):
        return "JSON"
    if relative.endswith(".csv"):
        return "CSV"
    return "BINARY"


def _first_jsonl_object(path: Path) -> Mapping[str, Any] | None:
    if not (path.name.endswith(".jsonl") or path.name.endswith(".jsonl.zst")):
        return None
    try:
        with open_artifact_text(path, resolve=False) as handle:
            for raw in handle:
                if not raw.strip():
                    continue
                value = json.loads(raw)
                return value if isinstance(value, Mapping) else None
    except (OSError, UnicodeError, json.JSONDecodeError, zstd.ZstdError):
        return None
    return None


def _version_hints(path: Path) -> tuple[Any, Any]:
    first = _first_jsonl_object(path)
    if first is None and path.suffix == ".json":
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            first = value if isinstance(value, Mapping) else None
        except (OSError, UnicodeError, json.JSONDecodeError):
            first = None
    if not first:
        return None, None
    schema_version = next((first.get(key) for key in _SCHEMA_KEYS if first.get(key) is not None), None)
    engine_version = next((first.get(key) for key in _ENGINE_KEYS if first.get(key) is not None), None)
    return schema_version, engine_version


def _jsonl_metrics(path: Path) -> tuple[int, int, str]:
    digest = hashlib.sha256()
    newline_count = 0
    logical_bytes = 0
    last_byte = None
    with open_artifact_binary(path, resolve=False) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            logical_bytes += len(chunk)
            newline_count += chunk.count(b"\n")
            last_byte = chunk[-1:]
    row_count = newline_count + (1 if logical_bytes and last_byte != b"\n" else 0)
    return row_count, logical_bytes, digest.hexdigest()


def _plain_metrics(path: Path) -> tuple[int | None, int, str]:
    size = path.stat().st_size
    return None, size, _sha256_file(path)


def _iter_catalog_files(run_dir: Path) -> Iterable[Path]:
    for path in sorted(run_dir.rglob("*"), key=lambda item: item.relative_to(run_dir).as_posix()):
        if not path.is_file():
            continue
        relative = path.relative_to(run_dir).as_posix()
        if relative in _CONTROL_OUTPUTS or relative in MUTABLE_CONTROL_PATHS:
            continue
        if path.name.endswith(".tmp") or path.name in {".store.lock", ".timeline_journal.lock"}:
            continue
        if "/.recovery/" in f"/{relative}/" or relative.startswith(".recovery/"):
            continue
        # Blob membership is already authoritatively catalogued by the existing
        # payload-store manifest.  Do not duplicate hundreds of blob entries.
        if relative.startswith("research_payload_store/blobs/"):
            continue
        yield path


def _content_addressed_store_summary(run_dir: Path) -> dict[str, Any] | None:
    root = run_dir / "research_payload_store"
    if not root.is_dir():
        return None
    file_count = 0
    stored_bytes = 0
    blob_count = 0
    blob_bytes = 0
    for path in root.rglob("*"):
        if not path.is_file() or path.name == ".store.lock":
            continue
        file_count += 1
        size = path.stat().st_size
        stored_bytes += size
        if "blobs" in path.parts:
            blob_count += 1
            blob_bytes += size
    manifest = root / "manifest.json"
    storage_schema = None
    payload_kind_membership: dict[str, dict[str, int]] = {}
    if manifest.is_file():
        try:
            value = json.loads(manifest.read_text(encoding="utf-8"))
            storage_schema = value.get("storageSchemaVersion") if isinstance(value, Mapping) else None
            blob_index = value.get("blobIndex") if isinstance(value, Mapping) else None
            if isinstance(blob_index, Mapping):
                for blob in blob_index.values():
                    if not isinstance(blob, Mapping):
                        continue
                    kinds = blob.get("payloadKinds")
                    if not isinstance(kinds, list):
                        legacy_kind = blob.get("payloadKind")
                        kinds = [legacy_kind] if isinstance(legacy_kind, str) else []
                    for kind in sorted({str(item) for item in kinds if isinstance(item, str) and item}):
                        bucket = payload_kind_membership.setdefault(kind, {
                            "blobCount": 0, "rawBytes": 0, "compressedBytes": 0,
                        })
                        bucket["blobCount"] += 1
                        bucket["rawBytes"] += int(blob.get("rawBytes") or 0)
                        bucket["compressedBytes"] += int(blob.get("compressedBytes") or 0)
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "path": "research_payload_store",
        "storageSchemaVersion": storage_schema,
        "fileCount": file_count,
        "storedBytes": stored_bytes,
        "blobCount": blob_count,
        "blobStoredBytes": blob_bytes,
        "manifestSha256": _sha256_file(manifest) if manifest.is_file() else None,
        "byPayloadKindMembership": dict(sorted(payload_kind_membership.items())),
        "payloadKindMembershipMayOverlap": True,
    }


def build_artifact_manifest(run_dir: str | Path) -> dict[str, Any]:
    root = Path(run_dir)
    physical_by_logical: dict[str, Path] = {}
    for candidate in _iter_catalog_files(root):
        relative = candidate.relative_to(root).as_posix()
        logical = relative[:-4] if relative.endswith(".jsonl.zst") else relative
        previous = physical_by_logical.get(logical)
        if previous is None:
            physical_by_logical[logical] = candidate
            continue
        previous_is_sealed = previous.name.endswith(".jsonl.zst")
        candidate_is_sealed = candidate.name.endswith(".jsonl.zst")
        if previous_is_sealed != candidate_is_sealed:
            # During the documented seal transaction both representations exist
            # briefly; the new sealed representation is the manifest candidate.
            physical_by_logical[logical] = candidate if candidate_is_sealed else previous
            continue
        raise ArtifactRepresentationConflict(
            f"Manifest logicalPath duplicate physical representation: {logical}"
        )

    artifacts = []
    for logical_relative, physical in sorted(physical_by_logical.items()):
        physical_relative = physical.relative_to(root).as_posix()
        artifact_type = _artifact_type(physical_relative)
        codec = ARTIFACT_CODEC if physical_relative.endswith(".jsonl.zst") else "none"
        if artifact_type == "JSONL":
            row_count, logical_bytes, logical_sha = _jsonl_metrics(physical)
        else:
            row_count, logical_bytes, logical_sha = _plain_metrics(physical)
        stored_bytes = physical.stat().st_size
        stored_sha = _sha256_file(physical)
        schema_version, engine_version = _version_hints(physical)
        artifacts.append({
            "artifactId": logical_relative.upper().replace("/", "__").replace(".", "_").replace("-", "_"),
            "filename": Path(physical_relative).name,
            "logicalFilename": Path(logical_relative).name,
            "logicalPath": logical_relative,
            "logicalGroup": _logical_group(logical_relative),
            "physicalPath": physical_relative,
            "artifactType": artifact_type,
            "durabilityClass": _durability_class(logical_relative),
            "codec": codec,
            "codecImplementation": (
                codec_implementation_provenance() if codec == ARTIFACT_CODEC else None
            ),
            "compressionLevel": ARTIFACT_CODEC_LEVEL if codec == ARTIFACT_CODEC else None,
            "rowCount": row_count,
            "uncompressedBytes": logical_bytes,
            "compressedBytes": stored_bytes if codec == ARTIFACT_CODEC else None,
            "storedBytes": stored_bytes,
            "sha256": logical_sha,
            "storedSha256": stored_sha,
            "schemaVersion": schema_version,
            "engineVersion": engine_version,
        })
    artifacts.sort(key=lambda item: (item["logicalPath"], item["physicalPath"]))
    return {
        "schemaVersion": ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "artifactLayoutVersion": ARTIFACT_LAYOUT_VERSION,
        "implementationVersion": ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
        "contract": artifact_catalog_contract(),
        "artifactCount": len(artifacts),
        "artifacts": artifacts,
        "contentAddressedStore": _content_addressed_store_summary(root),
        "excludedMutableControlPaths": sorted(MUTABLE_CONTROL_PATHS),
        "payloadStoreBlobsDelegatedToExistingManifest": True,
    }


def write_artifact_manifest(run_dir: str | Path) -> dict[str, Any]:
    root = Path(run_dir)
    manifest = build_artifact_manifest(root)
    _write_json_atomic(root / ARTIFACT_MANIFEST_RELATIVE_PATH, manifest)
    return manifest


def _artifact_family_bytes(manifest: Mapping[str, Any]) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in manifest.get("artifacts", []):
        group = str(item.get("logicalGroup") or "UNKNOWN")
        result[group] = result.get(group, 0) + int(item.get("storedBytes") or 0)
    return dict(sorted(result.items()))


def _persistent_run_bytes_excluding_self_report(
    run_dir: Path, *, exclude_relative_paths: Iterable[str] = (),
) -> int:
    total = 0
    size_report = ARTIFACT_SIZE_REPORT_RELATIVE_PATH.as_posix()
    excluded = frozenset(str(value) for value in exclude_relative_paths)
    for path in run_dir.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(run_dir).as_posix()
        if relative == size_report or relative in excluded or path.name.endswith(".tmp"):
            continue
        if path.name in {".store.lock", ".timeline_journal.lock"}:
            continue
        if "/.recovery/" in f"/{relative}/" or relative.startswith(".recovery/"):
            continue
        total += path.stat().st_size
    return total


def build_artifact_size_report(
    run_dir: str | Path, manifest: Mapping[str, Any], *,
    pending_legacy_deletions: Iterable[str] = (),
) -> dict[str, Any]:
    root = Path(run_dir)
    artifacts = [item for item in manifest.get("artifacts", []) if isinstance(item, Mapping)]
    logical_bytes = sum(int(item.get("uncompressedBytes") or 0) for item in artifacts)
    stored_bytes = sum(int(item.get("storedBytes") or 0) for item in artifacts)
    compressed_logical = sum(
        int(item.get("uncompressedBytes") or 0)
        for item in artifacts if item.get("codec") == ARTIFACT_CODEC
    )
    compressed_stored = sum(
        int(item.get("storedBytes") or 0)
        for item in artifacts if item.get("codec") == ARTIFACT_CODEC
    )
    content_store = manifest.get("contentAddressedStore") or {}
    content_store_bytes = int(content_store.get("storedBytes") or 0)
    # Blob files are delegated out of per-artifact entries, so add only their
    # bytes not already represented by store manifest/journal entries.
    delegated_blob_bytes = int(content_store.get("blobStoredBytes") or 0)
    physical_total = stored_bytes + delegated_blob_bytes
    largest = sorted(
        (
            {
                "logicalPath": item.get("logicalPath"),
                "physicalPath": item.get("physicalPath"),
                "storedBytes": int(item.get("storedBytes") or 0),
                "uncompressedBytes": int(item.get("uncompressedBytes") or 0),
                "codec": item.get("codec"),
            }
            for item in artifacts
        ),
        key=lambda item: (-item["storedBytes"], str(item["logicalPath"])),
    )[:20]
    by_codec: dict[str, int] = {}
    by_durability: dict[str, int] = {}
    for item in artifacts:
        codec_key = str(item.get("codec") or "none")
        by_codec[codec_key] = by_codec.get(codec_key, 0) + int(item.get("storedBytes") or 0)
        key = str(item.get("durabilityClass") or "UNKNOWN")
        by_durability[key] = by_durability.get(key, 0) + int(item.get("storedBytes") or 0)
    if delegated_blob_bytes:
        by_codec["content-addressed-zstd"] = (
            by_codec.get("content-addressed-zstd", 0) + delegated_blob_bytes
        )
        by_durability[CONTENT_ADDRESSED_STORE] = (
            by_durability.get(CONTENT_ADDRESSED_STORE, 0) + delegated_blob_bytes
        )
    by_logical_group = _artifact_family_bytes(manifest)
    if delegated_blob_bytes:
        by_logical_group["STRUCTURE"] = (
            by_logical_group.get("STRUCTURE", 0) + delegated_blob_bytes
        )
        by_logical_group = dict(sorted(by_logical_group.items()))
    return {
        "schemaVersion": ARTIFACT_SIZE_REPORT_SCHEMA_VERSION,
        "artifactLayoutVersion": ARTIFACT_LAYOUT_VERSION,
        "manifestSchemaVersion": ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "codecImplementation": codec_implementation_provenance(),
        "totalLogicalBytesCatalogued": logical_bytes,
        "totalStoredBytesCatalogued": physical_total,
        "persistentRunBytesExcludingThisSizeReport": _persistent_run_bytes_excluding_self_report(
            root, exclude_relative_paths=pending_legacy_deletions
        ),
        "contentAddressedStoreBytes": content_store_bytes,
        "contentAddressedBlobBytesDelegated": delegated_blob_bytes,
        "contentAddressedStoreByPayloadKindMembership": content_store.get("byPayloadKindMembership") or {},
        "payloadKindMembershipMayOverlap": bool(content_store.get("payloadKindMembershipMayOverlap")),
        "compressedJsonlLogicalBytes": compressed_logical,
        "compressedJsonlStoredBytes": compressed_stored,
        "compressionSavedBytes": compressed_logical - compressed_stored,
        "compressedJsonlRatio": (
            compressed_stored / compressed_logical if compressed_logical else None
        ),
        "byLogicalGroupStoredBytes": by_logical_group,
        "byCodecStoredBytes": dict(sorted(by_codec.items())),
        "byDurabilityClassStoredBytes": dict(sorted(by_durability.items())),
        "largestArtifacts": largest,
    }


def write_artifact_size_report(
    run_dir: str | Path, manifest: Mapping[str, Any], *,
    pending_legacy_deletions: Iterable[str] = (),
) -> dict[str, Any]:
    root = Path(run_dir)
    report = build_artifact_size_report(
        root, manifest, pending_legacy_deletions=pending_legacy_deletions
    )
    _write_json_atomic(root / ARTIFACT_SIZE_REPORT_RELATIVE_PATH, report)
    return report


class _DigestingReader:
    def __init__(self, handle):
        self.handle = handle
        self.digest = hashlib.sha256()
        self.bytes_read = 0
        self.newline_count = 0
        self.last_byte = None

    @property
    def row_count(self) -> int:
        return self.newline_count + (
            1 if self.bytes_read and self.last_byte != b"\n" else 0
        )

    def read(self, size=-1):
        chunk = self.handle.read(size)
        if chunk:
            self.digest.update(chunk)
            self.bytes_read += len(chunk)
            self.newline_count += chunk.count(b"\n")
            self.last_byte = chunk[-1:]
        return chunk


def _verify_zstd_against_expected(
    compressed_path: Path, *, expected_sha: str, expected_bytes: int, expected_rows: int,
) -> tuple[str, int]:
    """Verify a Zstd file directly, including temporary pre-publication paths."""
    digest = hashlib.sha256()
    total = 0
    newline_count = 0
    last_byte = None
    try:
        with compressed_path.open("rb") as source:
            with zstd.ZstdDecompressor().stream_reader(source, closefd=False) as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
                    total += len(chunk)
                    newline_count += chunk.count(b"\n")
                    last_byte = chunk[-1:]
    except (OSError, zstd.ZstdError) as error:
        raise ArtifactSealIntegrityError(
            f"Zstd decompress doğrulaması başarısız: {compressed_path}: {error}"
        ) from error
    actual_sha = digest.hexdigest()
    rows = newline_count + (1 if total and last_byte != b"\n" else 0)
    if actual_sha != expected_sha or total != expected_bytes or rows != expected_rows:
        raise ArtifactSealIntegrityError(
            f"Zstd logical parity bozuk: {compressed_path.name}; "
            f"sha={actual_sha}/{expected_sha}, bytes={total}/{expected_bytes}, "
            f"rows={rows}/{expected_rows}"
        )
    return _sha256_file(compressed_path), compressed_path.stat().st_size


def _seal_one_jsonl(source: Path) -> dict[str, Any]:
    if source.suffix != ".jsonl" or not source.is_file():
        raise ArtifactSealIntegrityError(f"Seal source JSONL bulunamadı: {source}")
    target = _sealed_path(source)
    temporary = target.with_name(target.name + ".tmp")
    source_size = source.stat().st_size
    digesting = None
    try:
        with source.open("rb") as input_handle, temporary.open("wb") as output_handle:
            digesting = _DigestingReader(input_handle)
            compressor = zstd.ZstdCompressor(
                level=ARTIFACT_CODEC_LEVEL,
                write_checksum=True,
                write_content_size=True,
            )
            compressor.copy_stream(
                digesting, output_handle, size=source_size,
                read_size=1024 * 1024, write_size=1024 * 1024,
            )
            output_handle.flush()
            os.fsync(output_handle.fileno())
        logical_sha = digesting.digest.hexdigest()
        if digesting.bytes_read != source_size:
            raise ArtifactSealIntegrityError(
                f"Seal source byte sayısı değişti: {source.name}"
            )

        # Frozen M1 ordering: only a fully verified temporary representation may
        # ever become the canonical final .jsonl.zst path.
        stored_sha, stored_bytes = _verify_zstd_against_expected(
            temporary,
            expected_sha=logical_sha,
            expected_bytes=source_size,
            expected_rows=digesting.row_count,
        )
        os.replace(temporary, target)
        _fsync_directory(target.parent)
        return {
            "source": source,
            "target": target,
            "sha256": logical_sha,
            "storedSha256": stored_sha,
            "rowCount": digesting.row_count,
            "uncompressedBytes": source_size,
            "compressedBytes": stored_bytes,
        }
    finally:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass


def _manifest_logical_hash(manifest: Mapping[str, Any] | None, logical_relative: str) -> str | None:
    entry = _manifest_entry_for(manifest, logical_relative)
    value = entry.get("sha256") if entry else None
    return value if isinstance(value, str) else None


def _restore_sealed_to_legacy(
    sealed: Path, source: Path, *, expected_sha: str | None = None,
) -> str:
    """Atomically restore one sealed logical JSONL to its writable legacy path."""
    temporary = source.with_name(source.name + ".phase0-rollback.tmp")
    digest = hashlib.sha256()
    try:
        with open_artifact_binary(sealed, resolve=False) as input_handle, temporary.open("wb") as output_handle:
            for chunk in iter(lambda: input_handle.read(1024 * 1024), b""):
                digest.update(chunk)
                output_handle.write(chunk)
            output_handle.flush()
            os.fsync(output_handle.fileno())
        actual_sha = digest.hexdigest()
        if expected_sha is not None and actual_sha != expected_sha:
            raise ArtifactSealIntegrityError(
                f"Resume rollback manifest/logical SHA uyuşmuyor: {source.name}"
            )
        os.replace(temporary, source)
        _fsync_directory(source.parent)
        return actual_sha
    except (OSError, zstd.ZstdError) as error:
        raise ArtifactSealIntegrityError(
            f"Sealed artifact resume için restore edilemedi: {sealed}: {error}"
        ) from error
    finally:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass


def rollback_artifact_seals_for_resume(run_dir: str | Path) -> dict[str, int]:
    """Restore a non-completed Phase-0 seal to writable legacy JSONL.

    Batch finalization stages are intentionally replayable.  If the process
    dies after the Phase-0 manifest commit but before the run reaches COMPLETED,
    earlier stages may need to rewrite their JSONL outputs.  A resume therefore
    rolls the terminal sealing layer back *after verifying* manifest/logical
    identity, without changing Storage-2.0 journals or payload-store state.
    """
    root = Path(run_dir)
    manifest = load_artifact_manifest(root)
    restored = 0
    discarded_uncommitted = 0
    for relative in SEALABLE_JSONL_PATHS:
        source = root / relative
        sealed = _sealed_path(source)
        if not sealed.is_file():
            continue
        committed_sha = _manifest_logical_hash(manifest, relative)
        if source.is_file():
            source_sha = _sha256_file(source)
            sealed_sha = logical_artifact_sha256(sealed)
            if source_sha != sealed_sha:
                raise ArtifactRepresentationConflict(
                    f"Resume rollback legacy/sealed logical content farklı: {relative}"
                )
            if committed_sha is not None and committed_sha != source_sha:
                raise ArtifactRepresentationConflict(
                    f"Resume rollback manifest/legacy/sealed SHA uyuşmuyor: {relative}"
                )
            sealed.unlink()
            _fsync_directory(sealed.parent)
            discarded_uncommitted += 1
            continue
        if manifest is None or committed_sha is None:
            raise ArtifactRepresentationConflict(
                f"Manifest olmadan source'suz sealed artifact resume edilemez: {relative}"
            )
        actual_sha = _restore_sealed_to_legacy(
            sealed, source, expected_sha=committed_sha
        )
        if actual_sha != committed_sha:
            raise ArtifactSealIntegrityError(
                f"Resume rollback logical SHA uyuşmuyor: {relative}"
            )
        sealed.unlink()
        _fsync_directory(sealed.parent)
        restored += 1

    # A non-completed resume must never keep a terminal artifact catalog that
    # points at representations we just made writable again.  Remove only the
    # Phase-0 control outputs; Storage 2.0 metadata/journals remain untouched.
    for relative in (ARTIFACT_SIZE_REPORT_RELATIVE_PATH, ARTIFACT_MANIFEST_RELATIVE_PATH):
        path = root / relative
        if path.is_file():
            path.unlink()
            _fsync_directory(path.parent)
    return {
        "restoredCommittedSeals": restored,
        "discardedSealedCopiesWithLegacySource": discarded_uncommitted,
    }


def recover_incomplete_artifact_seals(run_dir: str | Path) -> dict[str, int]:
    """Idempotently recover only provable Phase-0 seal crash windows.

    Post-manifest source deletion is recoverable only when *both* canonical
    control artifacts were durably committed *and* the same final pre-delete
    integrity/conflict gate can be recomputed successfully.  If a manifest
    exists without the size report, a non-completed resume must use
    ``rollback_artifact_seals_for_resume``.
    """
    root = Path(run_dir)
    manifest = load_artifact_manifest(root)
    manifest_path = root / ARTIFACT_MANIFEST_RELATIVE_PATH
    report_path = root / ARTIFACT_SIZE_REPORT_RELATIVE_PATH
    report_payload: dict[str, Any] | None = None
    if report_path.is_file():
        try:
            parsed_report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ArtifactSealIntegrityError(
                f"Artifact size report recovery doğrulaması başarısız: {error}"
            ) from error
        if (
            not isinstance(parsed_report, dict)
            or parsed_report.get("schemaVersion") != ARTIFACT_SIZE_REPORT_SCHEMA_VERSION
            or parsed_report.get("manifestSchemaVersion") != ARTIFACT_MANIFEST_SCHEMA_VERSION
        ):
            raise ArtifactSealIntegrityError(
                "Artifact size report recovery schema contract uyuşmuyor."
            )
        report_payload = parsed_report

    committed_records: list[dict[str, Any]] = []
    discarded_uncommitted = 0
    for relative in SEALABLE_JSONL_PATHS:
        source = root / relative
        sealed = _sealed_path(source)
        if not (source.is_file() and sealed.is_file()):
            continue
        source_sha = _sha256_file(source)
        sealed_sha = logical_artifact_sha256(sealed)
        if source_sha != sealed_sha:
            raise ArtifactRepresentationConflict(
                f"Legacy/sealed logical content farklı: {relative}"
            )
        committed_sha = _manifest_logical_hash(manifest, relative)
        if committed_sha is None:
            # Pre-manifest publication crash: sealed copy was never canonical.
            sealed.unlink()
            _fsync_directory(sealed.parent)
            discarded_uncommitted += 1
            continue
        if committed_sha != source_sha:
            raise ArtifactRepresentationConflict(
                f"Manifest/legacy/sealed logical SHA uyuşmuyor: {relative}"
            )
        if report_payload is None:
            raise ArtifactSealIntegrityError(
                "Manifest commit var fakat ARTIFACT_SIZE_REPORT durable commit yok; "
                "legacy source silinemez. Non-completed resume rollback gerektirir."
            )
        entry = _manifest_entry_for(manifest, relative)
        if entry is None:
            raise ArtifactSealIntegrityError(
                f"Committed seal manifest entry eksik: {relative}"
            )
        committed_records.append({
            "source": source,
            "target": sealed,
            "sha256": source_sha,
            "storedSha256": str(entry.get("storedSha256") or ""),
            "rowCount": int(entry.get("rowCount") or 0),
            "uncompressedBytes": int(entry.get("uncompressedBytes") or 0),
            "compressedBytes": int(entry.get("compressedBytes") or entry.get("storedBytes") or 0),
        })

    if committed_records:
        # Recompute the same M2 gate before completing a crash-window deletion.
        # A manifest+report pair alone is not sufficient evidence that final
        # conflict/integrity validation had succeeded before the crash.
        if manifest is None or report_payload is None:
            raise ArtifactSealIntegrityError(
                "Committed seal recovery control artifacts eksik."
            )
        _verify_durable_json_commit(manifest_path, manifest)
        _verify_durable_json_commit(report_path, report_payload)
        _verify_pre_delete_seal_state(
            root,
            sealed_records=committed_records,
            manifest=manifest,
            size_report=report_payload,
        )
        from post_entry_research.artifact_conflicts import assert_no_numbered_conflict_copies
        assert_no_numbered_conflict_copies(root)

        # Same frozen M2 rule as normal sealing: legacy deletion is the last
        # destructive action; no scientific/catalog state is rewritten after.
        for record in committed_records:
            source = record["source"]
            source.unlink()
            _fsync_directory(source.parent)

    return {
        "completedPostManifestDeletes": len(committed_records),
        "discardedPreManifestSeals": discarded_uncommitted,
    }


def representation_conflicts(run_dir: str | Path) -> tuple[tuple[str, str], ...]:
    root = Path(run_dir)
    conflicts = []
    for relative in SEALABLE_JSONL_PATHS:
        source = root / relative
        sealed = _sealed_path(source)
        if source.is_file() and sealed.is_file():
            conflicts.append((relative, sealed.relative_to(root).as_posix()))
    return tuple(conflicts)


def _verify_durable_json_commit(path: Path, expected: Mapping[str, Any]) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        parsed = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ArtifactSealIntegrityError(
            f"Durable JSON commit doğrulanamadı: {path}: {error}"
        ) from error
    expected_bytes = _canonical_json_bytes(expected)
    if raw != expected_bytes or parsed != expected:
        raise ArtifactSealIntegrityError(
            f"Durable JSON commit canonical bytes uyuşmuyor: {path}"
        )
    return parsed


def _verify_pre_delete_seal_state(
    root: Path, *, sealed_records: Iterable[Mapping[str, Any]],
    manifest: Mapping[str, Any], size_report: Mapping[str, Any],
) -> None:
    records = list(sealed_records)
    expected_conflicts = {
        (record["source"].relative_to(root).as_posix(),
         record["target"].relative_to(root).as_posix())
        for record in records
    }
    actual_conflicts = set(representation_conflicts(root))
    if actual_conflicts != expected_conflicts:
        raise ArtifactRepresentationConflict(
            "Pre-delete representation conflict set seal transaction ile uyuşmuyor: "
            f"actual={sorted(actual_conflicts)}, expected={sorted(expected_conflicts)}"
        )
    manifest_by_logical = {
        entry["logicalPath"]: entry
        for entry in manifest.get("artifacts", [])
        if isinstance(entry, Mapping) and isinstance(entry.get("logicalPath"), str)
    }
    for record in records:
        source = record["source"]
        target = record["target"]
        relative = source.relative_to(root).as_posix()
        if not source.is_file() or not target.is_file():
            raise ArtifactSealIntegrityError(
                f"Pre-delete source/target eksik: {relative}"
            )
        if _sha256_file(source) != record["sha256"]:
            raise ArtifactSealIntegrityError(
                f"Pre-delete legacy logical SHA değişti: {relative}"
            )
        stored_sha, stored_bytes = _verify_zstd_against_expected(
            target, expected_sha=record["sha256"],
            expected_bytes=int(record["uncompressedBytes"]),
            expected_rows=int(record["rowCount"]),
        )
        if stored_sha != record["storedSha256"] or stored_bytes != int(record["compressedBytes"]):
            raise ArtifactSealIntegrityError(
                f"Pre-delete stored identity değişti: {relative}"
            )
        entry = manifest_by_logical.get(relative)
        if not entry or entry.get("physicalPath") != target.relative_to(root).as_posix():
            raise ArtifactSealIntegrityError(
                f"Pre-delete manifest physicalPath uyuşmuyor: {relative}"
            )
        if entry.get("sha256") != record["sha256"] or entry.get("storedSha256") != record["storedSha256"]:
            raise ArtifactSealIntegrityError(
                f"Pre-delete manifest hashes uyuşmuyor: {relative}"
            )
    pending = [record["source"].relative_to(root).as_posix() for record in records]
    rebuilt_report = build_artifact_size_report(
        root, manifest, pending_legacy_deletions=pending
    )
    if rebuilt_report != size_report:
        raise ArtifactSealIntegrityError(
            "Pre-delete ARTIFACT_SIZE_REPORT final-state projection uyuşmuyor."
        )


def seal_completed_run_artifacts(
    run_dir: str | Path, *, precommit_validator: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Seal immutable JSONL artifacts without changing Storage 2.0 semantics.

    Frozen M2 transaction order:
      seal/verify temp -> publish sealed -> external validation -> durable manifest
      -> manifest verification -> durable size report -> report verification
      -> final conflict/integrity validation -> legacy source deletion LAST.
    No canonical manifest/report rewrite occurs after source deletion.
    """
    root = Path(run_dir)
    if not root.is_dir():
        raise ArtifactCatalogError(f"Run klasörü bulunamadı: {root}")
    recovery = recover_incomplete_artifact_seals(root)
    conflicts = representation_conflicts(root)
    if conflicts:
        raise ArtifactRepresentationConflict(
            "Seal öncesi representation conflict: "
            + ", ".join(f"{a} + {b}" for a, b in conflicts)
        )

    sealed_records = []
    for relative in SEALABLE_JSONL_PATHS:
        source = root / relative
        target = _sealed_path(source)
        if source.is_file():
            sealed_records.append(_seal_one_jsonl(source))
        elif target.is_file():
            # Already sealed completed representation.
            pass

    validation_result = precommit_validator() if precommit_validator is not None else None

    # Canonical manifest points at sealed physical paths while legacy sources
    # still exist as the rollback-safe copy. build_artifact_manifest explicitly
    # selects sealed representation during this documented transaction window.
    manifest = write_artifact_manifest(root)
    _verify_durable_json_commit(root / ARTIFACT_MANIFEST_RELATIVE_PATH, manifest)

    pending_deletions = [
        record["source"].relative_to(root).as_posix() for record in sealed_records
    ]
    report = write_artifact_size_report(
        root, manifest, pending_legacy_deletions=pending_deletions
    )
    _verify_durable_json_commit(root / ARTIFACT_SIZE_REPORT_RELATIVE_PATH, report)

    # All scientific/catalog state is durable and verified before the only
    # destructive operation.  Dual representation is expected *only* for the
    # exact records in this transaction.
    _verify_pre_delete_seal_state(
        root, sealed_records=sealed_records, manifest=manifest, size_report=report
    )
    # Numbered sync/copy conflicts are a separate existing fail-closed surface.
    # Import lazily to avoid introducing a new subsystem or module cycle; dual
    # legacy+sealed representations are already validated above as the exact
    # transaction-local set expected immediately before deletion.
    from post_entry_research.artifact_conflicts import assert_no_numbered_conflict_copies
    assert_no_numbered_conflict_copies(root)

    # Frozen M2: source deletion is the final destructive operation. Nothing
    # rewrites manifest/report/scientific state after this block.
    for record in sealed_records:
        source = record["source"]
        source.unlink()
        _fsync_directory(source.parent)

    raw_total = sum(int(item["uncompressedBytes"]) for item in sealed_records)
    stored_total = sum(int(item["compressedBytes"]) for item in sealed_records)
    return {
        "status": "COMPLETED",
        "artifactCatalogImplementationVersion": ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
        "artifactManifestSchemaVersion": ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "artifactSizeReportSchemaVersion": ARTIFACT_SIZE_REPORT_SCHEMA_VERSION,
        "artifactLayoutVersion": ARTIFACT_LAYOUT_VERSION,
        "codecImplementation": codec_implementation_provenance(),
        "sealedArtifactCount": len(sealed_records),
        "sealedUncompressedBytes": raw_total,
        "sealedCompressedBytes": stored_total,
        "sealedCompressionRatio": stored_total / raw_total if raw_total else None,
        "manifestPath": ARTIFACT_MANIFEST_RELATIVE_PATH.as_posix(),
        "sizeReportPath": ARTIFACT_SIZE_REPORT_RELATIVE_PATH.as_posix(),
        "recovery": recovery,
        "phase1Universal5mAdded": artifact_exists(root / "universal_5m" / "universal_5m_path.jsonl"),
        "precommitValidationResult": validation_result,
        "sizeReport": {
            "compressedJsonlLogicalBytes": report.get("compressedJsonlLogicalBytes"),
            "compressedJsonlStoredBytes": report.get("compressedJsonlStoredBytes"),
            "compressionSavedBytes": report.get("compressionSavedBytes"),
        },
    }
