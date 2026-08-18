import copy
import hashlib
import json
import zipfile
from pathlib import Path

import pytest

import artifact_catalog
from artifact_catalog import (
    ARTIFACT_MANIFEST_RELATIVE_PATH,
    ARTIFACT_SIZE_REPORT_RELATIVE_PATH,
    SEALABLE_JSONL_PATHS,
    ArtifactCatalogError,
    ArtifactSealIntegrityError,
    codec_implementation_provenance,
    logical_artifact_sha256,
    recover_incomplete_artifact_seals,
    rollback_artifact_seals_for_resume,
    seal_completed_run_artifacts,
)
from post_entry_research.micro_fast_giveback import (
    MICRO_REVERSAL_SIGNALS_FILENAME,
    MicroReversalSignalStore,
)
from post_entry_research.micro_reversal import (
    MICRO_REVERSAL_5M_PATH_FILENAME,
    MicroReversal5mArtifactStore,
)
from post_entry_research.reversal_5m_research import (
    REVERSAL_5M_RESEARCH_PATH_FILENAME,
    Reversal5mResearchPathStore,
)
from post_entry_research.v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
)
from post_entry_research.micro_comparison import (
    read_v02_comparison_source,
    write_micro_reversal_comparison,
)
from post_entry_research.micro_no_stall_counterfactual import (
    build_no_stall_counterfactual,
)
from post_entry_research.v02_reversal import V02_PATH_FILENAME


FIXTURE_ZIP = Path(__file__).parent / "fixtures" / "append_only_phase2_full_stage_v1.zip"
FIXTURE_ROOT = "append_only_phase2_full_stage_v1"


def _extract_frozen_fixture(destination: Path) -> Path:
    with zipfile.ZipFile(FIXTURE_ZIP) as archive:
        archive.extractall(destination)
    return destination / FIXTURE_ROOT


def _reader_snapshot(root: Path):
    paths = {
        "micro": root / MICRO_REVERSAL_5M_PATH_FILENAME,
        "signals": root / MICRO_REVERSAL_SIGNALS_FILENAME,
        "research": root / REVERSAL_5M_RESEARCH_PATH_FILENAME,
        "outcomes": root / V02_REVERSAL_5M_OUTCOMES_FILENAME,
        "v02": root / V02_PATH_FILENAME,
    }
    rows = {
        "micro": MicroReversal5mArtifactStore(paths["micro"]).rows(),
        "signals": MicroReversalSignalStore(paths["signals"]).rows(),
        "research": Reversal5mResearchPathStore(paths["research"]).rows(),
        "outcomes": V02Reversal5mOutcomeStore(paths["outcomes"]).rows(),
    }
    events, stalls, v02_sha = read_v02_comparison_source(paths["v02"])
    return {
        "rows": rows,
        "sha": {name: logical_artifact_sha256(path) for name, path in paths.items()},
        "events": events,
        "stalls": stalls,
        "v02_sha": v02_sha,
        "comparison": write_micro_reversal_comparison(root),
        "noStallCounterfactual": build_no_stall_counterfactual(root),
    }


def test_b1_frozen_reproduction_legacy_vs_sealed_rows_sha_and_semantics(tmp_path):
    root = _extract_frozen_fixture(tmp_path / "fixture")
    legacy = _reader_snapshot(root)

    # Audit reproduction row counts: signals=5, research=336, outcomes=5, path=25.
    assert len(legacy["rows"]["signals"]) == 5
    assert len(legacy["rows"]["research"]) == 336
    assert len(legacy["rows"]["outcomes"]) == 5
    assert len(legacy["rows"]["micro"]) == 25

    seal_completed_run_artifacts(root)
    sealed = _reader_snapshot(root)

    assert sealed["rows"] == legacy["rows"]
    assert sealed["sha"] == legacy["sha"]
    assert sealed["events"] == legacy["events"]
    assert sealed["stalls"] == legacy["stalls"]
    assert sealed["v02_sha"] == legacy["v02_sha"]
    assert sealed["comparison"] == legacy["comparison"]
    assert sealed["noStallCounterfactual"] == legacy["noStallCounterfactual"]

    assert len(sealed["rows"]["signals"]) == 5
    assert len(sealed["rows"]["research"]) == 336
    assert len(sealed["rows"]["outcomes"]) == 5
    assert len(sealed["rows"]["micro"]) == 25


def test_b1_sealed_writable_stores_fail_closed_read_only(tmp_path):
    root = _extract_frozen_fixture(tmp_path / "fixture")
    seal_completed_run_artifacts(root)

    micro = MicroReversal5mArtifactStore(root / MICRO_REVERSAL_5M_PATH_FILENAME)
    signals = MicroReversalSignalStore(root / MICRO_REVERSAL_SIGNALS_FILENAME)
    research = Reversal5mResearchPathStore(root / REVERSAL_5M_RESEARCH_PATH_FILENAME)
    outcomes = V02Reversal5mOutcomeStore(root / V02_REVERSAL_5M_OUTCOMES_FILENAME)

    with pytest.raises(ArtifactCatalogError, match="read-only"):
        micro.append_if_absent(micro.rows()[0])
    with pytest.raises(ArtifactCatalogError, match="read-only"):
        signals.append_signal_if_absent(signals.rows()[0])
    with pytest.raises(ArtifactCatalogError, match="read-only"):
        research.upsert_many([research.rows()[0]])
    with pytest.raises(ArtifactCatalogError, match="read-only"):
        outcomes.replace_outcome(outcomes.rows()[0])


def test_m1_temp_zstd_is_verified_before_final_path_publication(tmp_path, monkeypatch):
    source = tmp_path / "post_entry_feature_path.jsonl"
    source.write_text('{"x":"' + ('a' * 2000) + '"}\n', encoding="utf-8")
    target = tmp_path / "post_entry_feature_path.jsonl.zst"
    observed = []
    original = artifact_catalog._verify_zstd_against_expected

    def verifying(path, **kwargs):
        observed.append(path.name)
        assert path.name.endswith(".jsonl.zst.tmp")
        assert path.is_file()
        assert not target.exists()
        return original(path, **kwargs)

    monkeypatch.setattr(artifact_catalog, "_verify_zstd_against_expected", verifying)
    record = artifact_catalog._seal_one_jsonl(source)

    assert observed == ["post_entry_feature_path.jsonl.zst.tmp"]
    assert target.is_file()
    assert record["target"] == target


def test_m1_verification_failure_never_publishes_final_path(tmp_path, monkeypatch):
    source = tmp_path / "post_entry_feature_path.jsonl"
    source.write_text('{"x":"' + ('z' * 2000) + '"}\n', encoding="utf-8")
    target = tmp_path / "post_entry_feature_path.jsonl.zst"

    def reject_temp(*args, **kwargs):
        raise ArtifactSealIntegrityError("forced temp verification failure")

    monkeypatch.setattr(artifact_catalog, "_verify_zstd_against_expected", reject_temp)
    with pytest.raises(ArtifactSealIntegrityError, match="forced temp verification failure"):
        artifact_catalog._seal_one_jsonl(source)

    assert source.is_file()
    assert not target.exists()
    assert not (tmp_path / "post_entry_feature_path.jsonl.zst.tmp").exists()


def test_m2_manifest_and_report_commit_once_before_source_delete(tmp_path, monkeypatch):
    source = tmp_path / "post_entry_feature_path.jsonl"
    source.write_text('{"x":"' + ('b' * 2000) + '"}\n', encoding="utf-8")
    writes = []
    original_write = artifact_catalog._write_json_atomic
    original_pre_delete = artifact_catalog._verify_pre_delete_seal_state

    def observed_write(path, value):
        if path.name in {"ARTIFACT_MANIFEST.json", "ARTIFACT_SIZE_REPORT.json"}:
            assert source.exists()
            writes.append(path.name)
        return original_write(path, value)

    def observed_pre_delete(*args, **kwargs):
        assert source.exists()
        assert (tmp_path / ARTIFACT_MANIFEST_RELATIVE_PATH).is_file()
        assert (tmp_path / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).is_file()
        return original_pre_delete(*args, **kwargs)

    monkeypatch.setattr(artifact_catalog, "_write_json_atomic", observed_write)
    monkeypatch.setattr(artifact_catalog, "_verify_pre_delete_seal_state", observed_pre_delete)

    seal_completed_run_artifacts(tmp_path)

    assert writes == ["ARTIFACT_MANIFEST.json", "ARTIFACT_SIZE_REPORT.json"]
    assert not source.exists()
    assert (tmp_path / "post_entry_feature_path.jsonl.zst").is_file()


def test_m2_manifest_without_size_report_never_deletes_source_and_resume_rolls_back(tmp_path):
    source = tmp_path / "post_entry_feature_path.jsonl"
    source.write_text('{"x":"' + ('r' * 2000) + '"}\n', encoding="utf-8")
    expected = source.read_bytes()

    # Build a fully valid sealed state, then reconstruct the documented crash
    # window: committed manifest + legacy source + sealed target, but no size
    # report durable commit yet.
    seal_completed_run_artifacts(tmp_path)
    sealed = tmp_path / "post_entry_feature_path.jsonl.zst"
    with artifact_catalog.open_artifact_binary(sealed, resolve=False) as handle:
        source.write_bytes(handle.read())
    (tmp_path / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).unlink()

    with pytest.raises(ArtifactSealIntegrityError, match="ARTIFACT_SIZE_REPORT"):
        recover_incomplete_artifact_seals(tmp_path)
    assert source.read_bytes() == expected
    assert sealed.is_file()

    rollback = rollback_artifact_seals_for_resume(tmp_path)
    assert rollback["discardedSealedCopiesWithLegacySource"] == 1
    assert source.read_bytes() == expected
    assert not sealed.exists()
    assert not (tmp_path / ARTIFACT_MANIFEST_RELATIVE_PATH).exists()
    assert not (tmp_path / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).exists()


def test_m2_final_conflict_failure_keeps_legacy_source_until_recovery_revalidates(tmp_path):
    source = tmp_path / "post_entry_feature_path.jsonl"
    source.write_text('{"x":"' + ('q' * 2000) + '"}\n', encoding="utf-8")
    conflict = tmp_path / "timeline 2.jsonl"
    conflict.write_text('', encoding="utf-8")

    with pytest.raises(RuntimeError, match="conflict artifact"):
        seal_completed_run_artifacts(tmp_path)

    sealed = tmp_path / "post_entry_feature_path.jsonl.zst"
    assert source.is_file()
    assert sealed.is_file()
    assert (tmp_path / ARTIFACT_MANIFEST_RELATIVE_PATH).is_file()
    assert (tmp_path / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).is_file()

    conflict.unlink()
    recovered = recover_incomplete_artifact_seals(tmp_path)
    assert recovered["completedPostManifestDeletes"] == 1
    assert not source.exists()
    assert sealed.is_file()


def test_m3_actual_python_zstandard_codec_acceptance(tmp_path):
    zstd = artifact_catalog.zstd
    module_origin = str(getattr(zstd, "__file__", ""))
    version = str(getattr(zstd, "__version__", "UNKNOWN"))
    if "phase0_testshim" in module_origin or version.startswith("TEST_ONLY"):
        pytest.skip("actual supported Python zstandard package required")

    provenance = codec_implementation_provenance()
    assert provenance["pythonPackage"] == "zstandard"
    assert provenance["pythonPackageVersion"] not in {"", "UNKNOWN"}
    assert provenance["backend"] not in {"", "UNKNOWN"}
    assert provenance["libzstdVersion"] not in {None, "", "UNKNOWN"}

    source = tmp_path / "post_entry_feature_path.jsonl"
    payload = b'{"row":1}\n{"row":2}\n{"row":3}\n'
    source.write_bytes(payload)
    expected_logical_sha = hashlib.sha256(payload).hexdigest()
    record = artifact_catalog._seal_one_jsonl(source)
    target = record["target"]

    assert record["rowCount"] == 3
    assert record["sha256"] == expected_logical_sha
    assert record["storedSha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    stored_sha, stored_bytes = artifact_catalog._verify_zstd_against_expected(
        target,
        expected_sha=expected_logical_sha,
        expected_bytes=len(payload),
        expected_rows=3,
    )
    assert stored_sha == record["storedSha256"]
    assert stored_bytes == record["compressedBytes"]
    print(json.dumps({
        "pythonZstandardVersion": provenance["pythonPackageVersion"],
        "backend": provenance["backend"],
        "libzstdVersion": provenance["libzstdVersion"],
        "rowCount": record["rowCount"],
        "logicalSha256": record["sha256"],
        "storedSha256": record["storedSha256"],
        "decompressVerification": "PASS",
    }, sort_keys=True))


def test_m4_codec_provenance_is_attested_in_manifest_and_size_report(tmp_path):
    source = tmp_path / "post_entry_feature_path.jsonl"
    source.write_text('{"x":"' + ('c' * 2000) + '"}\n', encoding="utf-8")
    seal_completed_run_artifacts(tmp_path)

    provenance = codec_implementation_provenance()
    assert provenance["pythonPackage"] == "zstandard"
    assert provenance["pythonPackageVersion"] not in {"", "UNKNOWN"}

    manifest = json.loads((tmp_path / ARTIFACT_MANIFEST_RELATIVE_PATH).read_text(encoding="utf-8"))
    report = json.loads((tmp_path / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).read_text(encoding="utf-8"))
    assert manifest["contract"]["codecImplementation"] == provenance
    entry = next(row for row in manifest["artifacts"] if row["logicalPath"] == source.name)
    assert entry["codecImplementation"] == provenance
    assert report["codecImplementation"] == provenance
    assert manifest["contract"]["differentSupportedCodecVersionMayChangeStoredSha256"] is True
    assert manifest["contract"]["differentSupportedCodecVersionMustNotChangeLogicalSha256"] is True


def test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic(tmp_path):
    root_a = _extract_frozen_fixture(tmp_path / "a")
    root_b = _extract_frozen_fixture(tmp_path / "b")

    seal_completed_run_artifacts(root_a)
    seal_completed_run_artifacts(root_b)

    sealed_names = [
        relative + ".zst" for relative in SEALABLE_JSONL_PATHS
        if (root_a / (relative + ".zst")).is_file()
    ]
    assert len(sealed_names) == 13
    assert sealed_names == [
        relative + ".zst" for relative in SEALABLE_JSONL_PATHS
        if (root_b / (relative + ".zst")).is_file()
    ]
    for relative in sealed_names:
        a = root_a / relative
        b = root_b / relative
        assert a.read_bytes() == b.read_bytes(), relative
        assert hashlib.sha256(a.read_bytes()).hexdigest() == hashlib.sha256(b.read_bytes()).hexdigest()

    assert (root_a / ARTIFACT_MANIFEST_RELATIVE_PATH).read_bytes() == (
        root_b / ARTIFACT_MANIFEST_RELATIVE_PATH
    ).read_bytes()
    assert (root_a / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).read_bytes() == (
        root_b / ARTIFACT_SIZE_REPORT_RELATIVE_PATH
    ).read_bytes()
    print(json.dumps({
        "codecImplementation": codec_implementation_provenance(),
        "sealedArtifactCount": len(sealed_names),
        "byteIdenticalArtifactCount": len(sealed_names),
        "artifactManifestByteIdentical": True,
        "artifactSizeReportByteIdentical": True,
        "artifactManifestSha256": hashlib.sha256(
            (root_a / ARTIFACT_MANIFEST_RELATIVE_PATH).read_bytes()
        ).hexdigest(),
        "artifactSizeReportSha256": hashlib.sha256(
            (root_a / ARTIFACT_SIZE_REPORT_RELATIVE_PATH).read_bytes()
        ).hexdigest(),
    }, sort_keys=True))
