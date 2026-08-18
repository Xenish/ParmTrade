import hashlib
import json
from pathlib import Path

import pytest

from artifact_catalog import (
    ARTIFACT_LAYOUT_VERSION,
    ARTIFACT_MANIFEST_SCHEMA_VERSION,
    ARTIFACT_SIZE_REPORT_SCHEMA_VERSION,
    ArtifactRepresentationConflict,
    artifact_exists,
    load_artifact_manifest,
    logical_artifact_sha256,
    open_artifact_text,
    recover_incomplete_artifact_seals,
    representation_conflicts,
    rollback_artifact_seals_for_resume,
    seal_completed_run_artifacts,
)
from market_structure_research.payload_store import (
    PayloadStoreCorruptionError,
    ResearchPayloadStore,
    validate_run_artifact_references,
)


def _write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            handle.write("\n")


def test_legacy_and_sealed_reader_logical_parity(tmp_path):
    logical = tmp_path / "post_entry_feature_path.jsonl"
    rows = [{"id": i, "value": "x" * 200} for i in range(25)]
    _write_jsonl(logical, rows)
    before = logical.read_bytes()
    before_sha = hashlib.sha256(before).hexdigest()

    result = seal_completed_run_artifacts(tmp_path)

    assert result["sealedArtifactCount"] == 1
    assert not logical.exists()
    assert (tmp_path / "post_entry_feature_path.jsonl.zst").is_file()
    assert artifact_exists(logical)
    assert logical_artifact_sha256(logical) == before_sha
    with open_artifact_text(logical) as handle:
        assert handle.read().encode("utf-8") == before

    manifest = load_artifact_manifest(tmp_path)
    entry = next(x for x in manifest["artifacts"] if x["logicalPath"] == logical.name)
    assert entry["physicalPath"] == "post_entry_feature_path.jsonl.zst"
    assert entry["sha256"] == before_sha
    assert entry["storedSha256"] == hashlib.sha256(
        (tmp_path / entry["physicalPath"]).read_bytes()
    ).hexdigest()
    assert entry["rowCount"] == len(rows)
    assert entry["uncompressedBytes"] == len(before)
    assert entry["compressedBytes"] == entry["storedBytes"]
    assert entry["codec"] == "zstd"
    assert entry["compressionLevel"] == 6


def test_durable_append_only_files_are_never_sealed_or_mutated(tmp_path):
    durable = {
        "timeline_journal.jsonl": b'{"journal":1}\n',
        "point_checkpoint_metrics.jsonl": b'{"point":1}\n',
        "analysis_source_registry.jsonl": b'{"source":1}\n',
        "analysis_holdout_access_ledger.jsonl": b'{"holdout":1}\n',
        "research_payload_store/manifest_journal.jsonl": b'{"store":1}\n',
    }
    before = {}
    for relative, payload in durable.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        before[relative] = hashlib.sha256(payload).hexdigest()
    _write_jsonl(tmp_path / "timeline.jsonl", [{"x": "compress me" * 100}])

    seal_completed_run_artifacts(tmp_path)

    for relative, expected_sha in before.items():
        path = tmp_path / relative
        assert path.is_file()
        assert not Path(str(path) + ".zst").exists()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected_sha


def test_manifest_and_size_report_are_deterministic_and_versioned(tmp_path):
    _write_jsonl(tmp_path / "post_entry_derived_path.jsonl", [{"x": "a" * 1000} for _ in range(10)])
    first = seal_completed_run_artifacts(tmp_path)
    manifest_path = tmp_path / "manifest/ARTIFACT_MANIFEST.json"
    report_path = tmp_path / "summaries/ARTIFACT_SIZE_REPORT.json"
    first_manifest = manifest_path.read_bytes()
    first_report = report_path.read_bytes()

    second = seal_completed_run_artifacts(tmp_path)

    assert first["artifactManifestSchemaVersion"] == ARTIFACT_MANIFEST_SCHEMA_VERSION
    assert first["artifactSizeReportSchemaVersion"] == ARTIFACT_SIZE_REPORT_SCHEMA_VERSION
    assert first["artifactLayoutVersion"] == ARTIFACT_LAYOUT_VERSION
    assert second["sealedArtifactCount"] == 0
    assert manifest_path.read_bytes() == first_manifest
    assert report_path.read_bytes() == first_report
    report = json.loads(first_report)
    assert report["compressedJsonlRatio"] < 0.10
    assert report["compressionSavedBytes"] > 0


def test_compressed_jsonl_payload_refs_are_validated_fail_closed(tmp_path):
    store = ResearchPayloadStore(tmp_path, create=True)
    ref = store.put("postEntryMarketStructureData", {"payload": [1, 2, 3]})
    _write_jsonl(tmp_path / "post_entry_feature_path.jsonl", [{"dataRef": ref}])
    store.materialize_manifest(observed_point_count=1)

    seal_completed_run_artifacts(
        tmp_path,
        precommit_validator=lambda: validate_run_artifact_references(
            tmp_path, payload_store=store
        ),
    )
    assert validate_run_artifact_references(tmp_path, payload_store=store) >= 1

    blob = store._blob_path(ref["sha256"])
    blob.unlink()
    with pytest.raises(PayloadStoreCorruptionError):
        validate_run_artifact_references(tmp_path, payload_store=store)


def test_normal_completed_state_rejects_dual_representation(tmp_path):
    logical = tmp_path / "timeline.jsonl"
    _write_jsonl(logical, [{"x": 1}])
    seal_completed_run_artifacts(tmp_path)
    sealed = tmp_path / "timeline.jsonl.zst"
    logical.write_text('{"x":1}\n', encoding="utf-8")

    assert representation_conflicts(tmp_path)
    with pytest.raises(ArtifactRepresentationConflict):
        artifact_exists(logical)

    recovery = recover_incomplete_artifact_seals(tmp_path)
    assert recovery["completedPostManifestDeletes"] == 1
    assert not logical.exists()
    assert sealed.exists()


def test_recovery_fails_closed_if_legacy_and_sealed_contents_differ(tmp_path):
    logical = tmp_path / "timeline.jsonl"
    _write_jsonl(logical, [{"x": 1}])
    seal_completed_run_artifacts(tmp_path)
    logical.write_text('{"x":999}\n', encoding="utf-8")

    with pytest.raises(ArtifactRepresentationConflict):
        recover_incomplete_artifact_seals(tmp_path)


def test_noncompleted_resume_rolls_committed_seals_back_to_writable_legacy(tmp_path):
    logical = tmp_path / "post_entry_feature_path.jsonl"
    _write_jsonl(logical, [{"x": "resume" * 500} for _ in range(8)])
    expected = logical.read_bytes()
    seal_completed_run_artifacts(tmp_path)
    assert not logical.exists()
    assert (tmp_path / "post_entry_feature_path.jsonl.zst").exists()

    result = rollback_artifact_seals_for_resume(tmp_path)

    assert result["restoredCommittedSeals"] == 1
    assert logical.read_bytes() == expected
    assert not (tmp_path / "post_entry_feature_path.jsonl.zst").exists()
    assert not (tmp_path / "manifest/ARTIFACT_MANIFEST.json").exists()
    assert not (tmp_path / "summaries/ARTIFACT_SIZE_REPORT.json").exists()
    # The legacy artifact is writable again for replayed finalization stages.
    with logical.open("ab") as handle:
        handle.write(b'{"resume":true}\n')


def test_row_count_includes_valid_final_jsonl_record_without_trailing_newline(tmp_path):
    path = tmp_path / "snapshot_outcomes.jsonl"
    path.write_bytes(b'{"a":1}\n{"a":2}')
    seal_completed_run_artifacts(tmp_path)
    manifest = load_artifact_manifest(tmp_path)
    entry = next(x for x in manifest["artifacts"] if x["logicalPath"] == path.name)
    assert entry["rowCount"] == 2


def test_phase11_quality_attestation_is_explicit_sealable_quality_group(tmp_path):
    from artifact_catalog import ARTIFACT_CATALOG_IMPLEMENTATION_VERSION, SEALABLE_JSONL_PATHS, _logical_group
    logical = "quality_attestation/phase11_quality_attestation.jsonl"
    assert ARTIFACT_CATALOG_IMPLEMENTATION_VERSION == "1.1.6"
    assert logical in SEALABLE_JSONL_PATHS
    assert _logical_group(logical) == "QUALITY_ATTESTATION"


def test_phase11_quality_attestation_seals_and_resolves_logically(tmp_path):
    logical = tmp_path / "quality_attestation" / "phase11_quality_attestation.jsonl"
    _write_jsonl(logical, [{"schemaVersion": "1.0", "engineVersion": "1.0-source-native-reprojection", "id": "a"}])
    before_sha = logical_artifact_sha256(logical)
    result = seal_completed_run_artifacts(tmp_path)
    assert result["sealedArtifactCount"] == 1
    assert not logical.exists()
    assert (logical.parent / "phase11_quality_attestation.jsonl.zst").is_file()
    assert logical_artifact_sha256(logical) == before_sha
    manifest = load_artifact_manifest(tmp_path)
    entry = next(row for row in manifest["artifacts"] if row["logicalPath"] == "quality_attestation/phase11_quality_attestation.jsonl")
    assert entry["logicalGroup"] == "QUALITY_ATTESTATION"
