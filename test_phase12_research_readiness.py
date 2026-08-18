import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import post_entry_research.research_readiness as r


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _metadata():
    return {
        "runId": "run-phase12",
        "datasetId": "dataset-phase12",
        "datasetRole": "UNTOUCHED_VALIDATION",
        "codeSourceHash": _sha("code-source"),
        "effectiveFromUtc": "2026-07-28T00:00:00+00:00",
        "effectiveToUtc": "2026-07-31T23:45:00+00:00",
    }


def _phase11_rows(*, include_phase6=False, q10_status="NO_ENTRY"):
    families = [
        r.FAMILY_STAGE4, r.FAMILY_STAGE5, r.FAMILY_UNIVERSAL5M,
        r.FAMILY_PHASE3_OUTCOME, r.FAMILY_PHASE4_V1_EVALUATION,
        r.FAMILY_PHASE4_V1_TRIGGER, r.FAMILY_PHASE4_MICRO,
        r.FAMILY_PHASE5_EXECUTION_LABEL, r.FAMILY_Q10_CAUSAL,
        r.FAMILY_Q10_OUTCOME, r.FAMILY_PHASE8_STRUCTURAL, r.FAMILY_MARKET_CONTEXT,
    ]
    if include_phase6:
        families.append(r.FAMILY_PHASE6_EXECUTION_SIMULATION)
    rows = []
    for i, family in enumerate(families):
        row = {
            "attestationRecordId": _sha(f"att-{family}-{i}"),
            "authorityFamily": family,
            "dependencyDomain": r.DOMAIN_CAUSAL_CONTEXT,
            "qualityProjection": {},
            "reasonProjection": {},
            "coverageProjection": {},
            "applicabilityEvidence": {},
        }
        if family in {r.FAMILY_PHASE3_OUTCOME, r.FAMILY_PHASE5_EXECUTION_LABEL, r.FAMILY_Q10_OUTCOME}:
            row["dependencyDomain"] = r.DOMAIN_FUTURE_LABEL_QUALITY
        if family == r.FAMILY_PHASE6_EXECUTION_SIMULATION:
            row["dependencyDomain"] = r.DOMAIN_EXECUTION_SIMULATION
        if family == r.FAMILY_Q10_CAUSAL:
            row["applicabilityEvidence"] = {"chosenEntryStatus": q10_status}
        if family == r.FAMILY_PHASE8_STRUCTURAL:
            row["applicabilityEvidence"] = {"genesisApplicability": r.GENESIS_BOUND}
        rows.append(row)
    return tuple(rows)


def _authority(*, engineering_ready=True, reasons=(), include_phase6=False, q10_status="NO_ENTRY", registry=(), holdout=(), registry_error=None, holdout_error=None, history_identity=None):
    metadata = _metadata()
    source_identity = {
        "datasetId": metadata["datasetId"], "runId": metadata["runId"],
        "datasetRole": metadata["datasetRole"], "effectiveFromUtc": metadata["effectiveFromUtc"],
        "effectiveToUtc": metadata["effectiveToUtc"], "codeSourceHash": metadata["codeSourceHash"],
        "sourcePackageSha256": None, "runMetadataSha256": _sha("metadata"),
        "artifactManifestSha256": _sha("manifest"), "phase11AttestationLogicalSha256": _sha("p11"),
        "phase11QualityContractSpecHash": r.PHASE11_QUALITY_CONTRACT_SPEC_HASH,
        "phase8ProvenanceLogicalSha256": _sha("p8"), "phase8BindingSpecHash": r.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
    }
    return r.SourceAuthority(
        metadata=metadata,
        source_identity=source_identity,
        source_identity_hash=r._canonical_sha(source_identity),
        engineering_ready=engineering_ready,
        engineering_reasons=tuple(reasons),
        phase11_rows=_phase11_rows(include_phase6=include_phase6, q10_status=q10_status) if engineering_ready else (),
        phase11_summary={"ok": True} if engineering_ready else None,
        phase8_row_count=1 if engineering_ready else None,
        source_registry_rows=tuple(registry),
        holdout_ledger_rows=tuple(holdout),
        source_registry_error=registry_error,
        holdout_ledger_error=holdout_error,
        pristine_history_identity=(history_identity if history_identity is not None else {
            "analysisSourceRegistrySha256": None,
            "analysisHoldoutAccessLedgerSha256": None,
        }),
    )


def _m3_payload(project_root: Path, *, status="PASS", outcomes=("PASSED", "PASSED")):
    frozen = r._validate_frozen_m3_contract_source(project_root)
    payload = {
        "schemaVersion": r.M3_EVIDENCE_SCHEMA_VERSION,
        "gateId": "PHASE_0_RELEASE_GATE_M3",
        "status": status,
        "tests": [
            {"nodeId": node, "outcome": outcome}
            for node, outcome in zip(r.PHASE0_FROZEN_M3_NODE_IDS, outcomes)
        ],
        "passedCount": list(outcomes).count("PASSED"),
        "skippedCount": list(outcomes).count("SKIPPED"),
        "failedCount": list(outcomes).count("FAILED"),
        "runtime": {
            "pythonImplementation": "CPython",
            "pythonVersion": "3.12.4",
            "platform": "linux",
            "pythonExecutable": "/usr/bin/python3",
            "zstandardPythonPackageVersion": "0.25.0",
            "zstandardBackend": "cext",
            "libzstdVersion": "1.5.7",
        },
        "codeSourceHash": _metadata()["codeSourceHash"],
        "packageSha256": None,
        "artifactCatalogImplementationVersion": r.ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
        "artifactLayoutVersion": r.ARTIFACT_LAYOUT_VERSION,
        "codecVersionConstraint": r.ARTIFACT_CODEC_VERSION_CONSTRAINT,
        "phase0TestFileSha256": frozen["phase0TestFileSha256"],
        "phase0ReleaseNotesSha256": frozen["phase0ReleaseNotesSha256"],
        "frozenFixtureIdentities": copy.deepcopy(frozen["frozenFixtureIdentities"]),
    }
    payload["evidenceHash"] = r._canonical_sha(payload)
    return payload


def _fixture_protocol_data(project_root: Path):
    fixture = project_root / "fixtures" / "post_entry_stage8_analysis_lab_v1"
    hypothesis = json.loads((fixture / "frozen_hypothesis_example.json").read_text())
    split = json.loads((fixture / "split_manifest.json").read_text())
    config = json.loads((fixture / "analysis_config.json").read_text())
    source = json.loads((fixture / "source_manifest.json").read_text())
    protocol = {
        "protocolRef": "PROTO-FROZEN-1",
        "hypothesisId": hypothesis["hypothesisId"],
        "hypothesisRevision": hypothesis["revision"],
        "hypothesisSpecHash": hypothesis["specHash"],
        "splitManifest": split,
        "analysisConfig": config,
        "sourceManifest": source,
    }
    protocol["protocolHash"] = r._canonical_sha(protocol)
    draft = copy.deepcopy(hypothesis)
    draft["hypothesisId"] = "UNRELATED-DRAFT"
    draft["status"] = "DRAFT"
    draft["frozenAt"] = None
    draft.pop("specHash")
    draft["specHash"] = r.stable_hash({k: draft[k] for k in draft})
    return hypothesis, draft, protocol


def _pristine_payload(project_root: Path):
    hypothesis, draft, protocol = _fixture_protocol_data(project_root)
    payload = {
        "schemaVersion": r.PRISTINE_DECLARATION_SCHEMA_VERSION,
        "datasetId": _metadata()["datasetId"],
        "runId": _metadata()["runId"],
        "effectiveFromUtc": _metadata()["effectiveFromUtc"],
        "effectiveToUtc": _metadata()["effectiveToUtc"],
        "timezone": "UTC",
        "sourcePackageSha256": None,
        "capabilities": [
            {
                "capabilityId": cap,
                "requiredHypothesisIds": [hypothesis["hypothesisId"]],
                "requiredProtocolRefs": [protocol["protocolRef"]],
                "runPurpose": f"PRISTINE_CONFIRMATION_{cap}",
            }
            for cap in r.RESEARCH_CAPABILITY_ORDER
        ],
        "hypotheses": [hypothesis, draft],
        "protocols": [protocol],
    }
    payload["declarationHash"] = r._canonical_sha(payload)
    return payload


def _ledger_row(capability_id: str, hypothesis: dict, run_purpose: str, *, status="PRISTINE", start=None, end=None, result=None):
    row = {
        "schemaVersion": r.MINIMUM_OOS_LEDGER_SCHEMA_VERSION,
        "ledgerRecordId": "x" * 64,
        "consumptionKey": "x" * 64,
        "datasetId": _metadata()["datasetId"],
        "effectiveFromUtc": start or _metadata()["effectiveFromUtc"],
        "effectiveToUtc": end or _metadata()["effectiveToUtc"],
        "timezone": "UTC",
        "capabilityId": capability_id,
        "hypothesisRefs": [{"hypothesisId": hypothesis["hypothesisId"], "revision": hypothesis["revision"], "specHash": hypothesis["specHash"]}],
        "runPurpose": run_purpose,
        "knowledgeStatus": status,
        "codeSourceHash": _metadata()["codeSourceHash"],
        "sourcePackageSha256": None,
        "resultArtifactHash": result,
    }
    row["consumptionKey"] = r._ledger_consumption_key(row)
    row["ledgerRecordId"] = r._ledger_record_id(row)
    row["recordHash"] = r._canonical_sha(row)
    return row


def _ledger_payload(project_root: Path):
    hypothesis, _draft, _protocol = _fixture_protocol_data(project_root)
    return [
        _ledger_row(cap, hypothesis, f"PRISTINE_CONFIRMATION_{cap}")
        for cap in r.RESEARCH_CAPABILITY_ORDER
    ]


def _write_external(root: Path, project_root: Path, *, with_m3=True, with_pristine=True, with_ledger=True, ledger_rows=None):
    root.mkdir(parents=True, exist_ok=True)
    if with_m3:
        (root / r.PHASE0_M3_EVIDENCE_FILENAME).write_text(json.dumps(_m3_payload(project_root), sort_keys=True), encoding="utf-8")
    if with_pristine:
        (root / r.PRISTINE_DECLARATION_FILENAME).write_text(json.dumps(_pristine_payload(project_root), sort_keys=True), encoding="utf-8")
    if with_ledger:
        rows = ledger_rows if ledger_rows is not None else _ledger_payload(project_root)
        (root / r.MINIMUM_OOS_LEDGER_FILENAME).write_text("".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows), encoding="utf-8")


def _external(project_root: Path, tmp_path: Path, *, ledger_rows=None):
    e = tmp_path / "evidence"
    _write_external(e, project_root, ledger_rows=ledger_rows)
    return r._load_external_evidence(e, run_metadata=_metadata(), source_package_sha256=None, project_root=project_root)


def test_a1_frozen_m3_exact_nodes_and_fixture_dependency(project_root=Path(__file__).resolve().parent):
    frozen = r._validate_frozen_m3_contract_source(project_root)
    assert tuple(frozen["nodeIds"]) == (
        "test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance",
        "test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic",
    )
    assert frozen["phase0TestFileSha256"] == r.PHASE0_FROZEN_TEST_FILE_SHA256
    assert frozen["phase0ReleaseNotesSha256"] == r.PHASE0_FROZEN_RELEASE_NOTES_SHA256
    assert frozen["frozenFixtureIdentities"] == [
        {
            "path": "fixtures/append_only_phase2_full_stage_v1.zip",
            "sha256": "a50f32168b9a0e2d26af2e42423dcafe141d8e012751e31cc921f650cc553468",
        }
    ]
    assert "test_phase0_fix_audit.py::test_m4_codec_provenance_is_attested_in_manifest_and_size_report" not in frozen["nodeIds"]


def test_a1_wrong_tests_pass_is_not_m3_pass(tmp_path):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["tests"][1]["nodeId"] = "test_phase0_fix_audit.py::test_m4_codec_provenance_is_attested_in_manifest_and_size_report"
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3.json"; path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="frozen Phase0"):
        r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=None, project_root=project)


def test_a7_m3_pass_requires_per_test_2_0_0_runtime_and_canonical_hash(tmp_path):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project, status="PASS", outcomes=("PASSED", "SKIPPED"))
    path = tmp_path / "m3.json"; path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="PASS declaration"):
        r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=None, project_root=project)


def test_a6_strict_external_evidence_no_type_coercion_even_hash_rebound(tmp_path):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["passedCount"] = "2"
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3.json"; path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="int"):
        r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=None, project_root=project)

    hyp, _, _ = _fixture_protocol_data(project)
    row = _ledger_row(r.CAP_Q08_DYNAMIC_ORDERING, hyp, "X")
    row["hypothesisRefs"][0]["revision"] = True
    row["consumptionKey"] = r._ledger_consumption_key(row)
    row["ledgerRecordId"] = r._ledger_record_id(row)
    row["recordHash"] = r._canonical_sha({k: v for k, v in row.items() if k != "recordHash"})
    ledger = tmp_path / "ledger.jsonl"; ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="int"):
        r._validate_minimum_ledger(ledger)


def test_exact_19_row_universe_m3_pending_and_a8_zero_resolved_not_policy(tmp_path):
    project = Path(__file__).resolve().parent
    external = {"m3": {"present": False, "valid": False, "pass": False}, "pristine": {"present": False, "valid": False}, "ledger": {"present": False, "valid": False, "rows": []}}
    rows = r._project_readiness_rows(_authority(q10_status="NO_ENTRY"), external, source_package_sha256=None)
    assert len(rows) == 19
    assert len({row["readinessRecordId"] for row in rows}) == 19
    engineering = rows[0]
    assert engineering["verdict"] == r.VERDICT_READY
    seen = [row for row in rows if row["profileId"] == r.PROFILE_SEEN_DATE_REHEARSAL]
    seen_by_capability = {row["capabilityId"]: row for row in seen}
    for capability_id, row in seen_by_capability.items():
        if capability_id == r.CAP_EXECUTION_SIMULATION:
            assert row["verdict"] == r.VERDICT_BLOCKED
            assert row["blockerReasons"] == [r.R_OPTIONAL_PRODUCER_ABSENT]
        else:
            assert row["verdict"] == r.VERDICT_BLOCKED_EXTERNAL_GATE
            assert row["blockerReasons"] == [r.R_M3_PENDING]
    q10 = seen_by_capability[r.CAP_Q10_REVERSAL_NATIVE]
    assert q10["capabilityEvidence"]["resolvedRecordCount"] == 0
    assert q10["sampleSizePolicyApplied"] is False


def test_a3_global_integrity_corruption_blocks_every_capability_not_isolated():
    authority = _authority(engineering_ready=False, reasons=(r.R_PHASE11_FAILED,))
    external = {"m3": {"present": True, "valid": True, "pass": True, "evidenceHash": _sha("m3"), "artifactSha256": _sha("m3-file")}, "pristine": {"present": False, "valid": False}, "ledger": {"present": False, "valid": False, "rows": []}}
    rows = r._project_readiness_rows(authority, external, source_package_sha256=None)
    assert rows[0]["verdict"] == r.VERDICT_BLOCKED
    for row in rows[1:]:
        assert row["verdict"] == r.VERDICT_BLOCKED
        assert row["blockerReasons"] == [r.R_PHASE11_FAILED]


def test_a3_optional_phase6_absence_is_capability_isolated(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    rows = r._project_readiness_rows(_authority(include_phase6=False), external, source_package_sha256=None)
    seen = {row["capabilityId"]: row for row in rows if row["profileId"] == r.PROFILE_SEEN_DATE_REHEARSAL}
    assert seen[r.CAP_Q08_DYNAMIC_ORDERING]["verdict"] == r.VERDICT_READY
    assert seen[r.CAP_EXECUTION_SIMULATION]["verdict"] == r.VERDICT_BLOCKED
    assert seen[r.CAP_EXECUTION_SIMULATION]["blockerReasons"] == [r.R_OPTIONAL_PRODUCER_ABSENT]


def test_a4_capability_specific_pristine_refs_unrelated_draft_does_not_block(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    rows = r._project_readiness_rows(_authority(include_phase6=True), external, source_package_sha256=None)
    pristine = [row for row in rows if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["verdict"] == r.VERDICT_READY for row in pristine)
    assert all(row["pristineBinding"]["requiredHypothesisIds"] == ["STAGE8-FIXTURE-001"] for row in pristine)
    # The declaration deliberately includes an unrelated DRAFT hypothesis.
    assert "UNRELATED-DRAFT" in external["pristine"]["hypotheses"]


def test_a4_unrelated_capability_draft_only_blocks_that_capability(tmp_path):
    project = Path(__file__).resolve().parent
    e = tmp_path / "evidence"; _write_external(e, project)
    declaration_path = e / r.PRISTINE_DECLARATION_FILENAME
    declaration = json.loads(declaration_path.read_text())
    target = next(x for x in declaration["capabilities"] if x["capabilityId"] == r.CAP_Q02_GENESIS)
    target["requiredHypothesisIds"] = ["UNRELATED-DRAFT"]
    # Add a coherent protocol for the draft hypothesis so the only blocker is frozen status.
    draft = next(x for x in declaration["hypotheses"] if x["hypothesisId"] == "UNRELATED-DRAFT")
    base = copy.deepcopy(declaration["protocols"][0])
    base["protocolRef"] = "PROTO-DRAFT"
    base["hypothesisId"] = draft["hypothesisId"]
    base["hypothesisRevision"] = draft["revision"]
    base["hypothesisSpecHash"] = draft["specHash"]
    # protocol config/split/source still match the draft because copied fields are unchanged.
    base["protocolHash"] = r._canonical_sha({k: v for k, v in base.items() if k != "protocolHash"})
    declaration["protocols"].append(base)
    target["requiredProtocolRefs"] = ["PROTO-DRAFT"]
    declaration["declarationHash"] = r._canonical_sha({k: v for k, v in declaration.items() if k != "declarationHash"})
    declaration_path.write_text(json.dumps(declaration), encoding="utf-8")
    external = r._load_external_evidence(e, run_metadata=_metadata(), source_package_sha256=None, project_root=project)
    rows = r._project_readiness_rows(_authority(include_phase6=True), external, source_package_sha256=None)
    pristine = {row["capabilityId"]: row for row in rows if row["profileId"] == r.PROFILE_PRISTINE_OOS}
    assert pristine[r.CAP_Q02_GENESIS]["verdict"] == r.VERDICT_BLOCKED_EXTERNAL_PREREQUISITE
    assert pristine[r.CAP_Q02_GENESIS]["blockerReasons"] == [r.R_HYPOTHESES_NOT_FROZEN]
    assert pristine[r.CAP_Q08_DYNAMIC_ORDERING]["verdict"] == r.VERDICT_READY


def test_a5_overlap_aware_any_seen_consumed_interval_blocks_pristine_even_different_key(tmp_path):
    project = Path(__file__).resolve().parent
    rows = _ledger_payload(project)
    hyp, _, _ = _fixture_protocol_data(project)
    historical = _ledger_row(
        r.CAP_Q04_TARGET_CAPACITY, hyp, "OLD_RESEARCH", status=r.KNOWLEDGE_SEEN,
        start="2026-07-29T00:00:00+00:00", end="2026-07-29T12:00:00+00:00",
    )
    assert historical["consumptionKey"] != rows[0]["consumptionKey"]
    external = _external(project, tmp_path, ledger_rows=[*rows, historical])
    projected = r._project_readiness_rows(_authority(include_phase6=True), external, source_package_sha256=None)
    pristine = [row for row in projected if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["verdict"] == r.VERDICT_BLOCKED_EXTERNAL_PREREQUISITE for row in pristine)
    assert all(row["blockerReasons"] == [r.R_OOS_OVERLAP_PREVIOUSLY_SEEN] for row in pristine)


def test_a5_source_registry_and_holdout_exact_source_access_cross_checks(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    protocol = next(iter(external["pristine"]["protocols"].values()))
    source_run = protocol["sourceManifest"]["sourceRuns"][0]
    registry_row = {
        "sourceKey": source_run["sourceKey"],
        "sourceHashes": {k: source_run[k] for k in (
            "stage4FeatureSha256", "stage4MarketStructureSha256", "stage5DerivedSha256", "stage6FutureLabelSha256"
        )},
        "knowledgeStatus": "PREVIOUSLY_SEEN", "registeredAt": "2000-01-01T00:00:00Z",
    }
    authority = _authority(include_phase6=True, registry=(registry_row,))
    projected = r._project_readiness_rows(authority, external, source_package_sha256=None)
    pristine = [row for row in projected if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["blockerReasons"] == [r.R_SOURCE_REGISTRY_PREVIOUSLY_SEEN] for row in pristine)

    holdout = ({"sourceManifestHash": protocol["sourceManifest"]["sourceManifestHash"]},)
    authority = _authority(include_phase6=True, holdout=holdout)
    projected = r._project_readiness_rows(authority, external, source_package_sha256=None)
    pristine = [row for row in projected if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["blockerReasons"] == [r.R_HOLDOUT_LEDGER_PREVIOUSLY_ACCESSED] for row in pristine)


def test_a8_no_minimum_n_or_zero_resolved_policy_even_with_valid_m3(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    rows = r._project_readiness_rows(_authority(q10_status="NO_ENTRY", include_phase6=True), external, source_package_sha256=None)
    seen_q10 = next(row for row in rows if row["profileId"] == r.PROFILE_SEEN_DATE_REHEARSAL and row["capabilityId"] == r.CAP_Q10_REVERSAL_NATIVE)
    assert seen_q10["verdict"] == r.VERDICT_READY
    assert seen_q10["capabilityEvidence"]["resolvedRecordCount"] == 0
    assert seen_q10["sampleSizePolicyApplied"] is False


def test_a2_workspace_is_standalone_deterministic_manifest_non_authoritative_and_tamper_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"; source.mkdir(); (source / "sentinel.bin").write_bytes(b"immutable-source")
    output = tmp_path / "workspace"
    evidence = tmp_path / "evidence"; _write_external(evidence, project)
    authority = _authority(include_phase6=True)
    before = (source / "sentinel.bin").read_bytes()
    with patch.object(r, "_collect_source_authority", return_value=authority):
        summary = r.run_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)
        rows, loaded_summary, manifest = r.load_and_validate_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)
    assert summary == loaded_summary
    assert len(rows) == 19
    assert manifest["workspaceContract"] == {
        "sourceRunReadOnly": True, "standaloneManifestAuthority": False,
        "artifactCatalogSubsystem": False, "sealedWorkspaceParityClaim": False,
    }
    assert (source / "sentinel.bin").read_bytes() == before
    first_bytes = (output / r.READINESS_PATH_RELATIVE).read_bytes()

    output2 = tmp_path / "workspace2"
    with patch.object(r, "_collect_source_authority", return_value=authority):
        r.run_phase12_research_readiness(source, output_root=output2, evidence_root=evidence, project_root=project)
    assert first_bytes == (output2 / r.READINESS_PATH_RELATIVE).read_bytes()

    # Coordinated row+summary+manifest rebound still loses to source-first reprojection.
    path = output / r.READINESS_PATH_RELATIVE
    tampered = [json.loads(line) for line in path.read_text().splitlines()]
    tampered[0]["verdict"] = r.VERDICT_BLOCKED
    tampered[0]["blockerReasons"] = [r.R_SOURCE_VALIDATION_FAILED]
    path.write_text("".join(r._canonical_json(row) + "\n" for row in tampered), encoding="utf-8")
    rows_bytes = path.read_bytes()
    fake_summary = r._summary_projection(tampered, rows_sha=hashlib.sha256(rows_bytes).hexdigest(), source_pre_post="PASS")
    summary_bytes = (r._canonical_json(fake_summary) + "\n").encode()
    (output / r.READINESS_SUMMARY_RELATIVE).write_bytes(summary_bytes)
    fake_manifest = r._workspace_manifest_projection(rows_bytes, summary_bytes, tampered)
    (output / r.READINESS_MANIFEST_RELATIVE).write_text(r._canonical_json(fake_manifest) + "\n", encoding="utf-8")
    with patch.object(r, "_collect_source_authority", return_value=authority):
        with pytest.raises(r.Phase12ReadinessError, match="REPROJECTION_MISMATCH"):
            r.load_and_validate_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)


def test_zero_network_and_no_backtest_producer_paths_are_not_called(tmp_path):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"; source.mkdir(); output = tmp_path / "out"; evidence = tmp_path / "evidence"
    _write_external(evidence, project)
    authority = _authority(include_phase6=True)
    trap = RuntimeError("PRODUCER_NETWORK_OR_BACKTEST_CALLED")
    with patch.object(r, "_collect_source_authority", return_value=authority), \
         patch("post_entry_research.universal_5m.run_universal_5m_artifacts", side_effect=trap), \
         patch("post_entry_research.q10_reversal_native.run_q10_reversal_native_artifacts", side_effect=trap), \
         patch("market_breadth.run_analysis", side_effect=trap):
        summary = r.run_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)
    assert summary["marketDataRequestCount"] == 0


def test_output_workspace_must_be_outside_source_run(tmp_path):
    source = tmp_path / "source"; source.mkdir()
    with pytest.raises(r.Phase12ReadinessError, match="outside source run"):
        r.run_phase12_research_readiness(source, output_root=source / "readiness")


def test_a6_strict_pristine_hypothesis_split_and_source_types_reject_hash_valid_malformed(tmp_path):
    project = Path(__file__).resolve().parent
    hypothesis, _draft, protocol = _fixture_protocol_data(project)

    malformed_hyp = copy.deepcopy(hypothesis)
    malformed_hyp["featureSpec"]["features"] = [123]
    malformed_hyp["specHash"] = r.stable_hash({k: v for k, v in malformed_hyp.items() if k != "specHash"})
    with pytest.raises(r.Phase12ExternalEvidenceError, match="native string list"):
        r._strict_hypothesis(malformed_hyp, where="hyp")

    malformed_split = copy.deepcopy(protocol["splitManifest"])
    malformed_split["splitSpec"]["devEndTimeMs"] = True
    malformed_split["splitSpecHash"] = r.stable_hash(malformed_split["splitSpec"])
    malformed_split["splitHash"] = r.stable_hash({k: v for k, v in malformed_split.items() if k != "splitHash"})
    with pytest.raises(r.Phase12ExternalEvidenceError, match="int"):
        r._validate_split_manifest_self(malformed_split)

    malformed_source = copy.deepcopy(protocol["sourceManifest"])
    malformed_source["sourceRuns"][0]["sourceOrdinal"] = True
    malformed_source["sourceManifestHash"] = r._canonical_sha({k: v for k, v in malformed_source.items() if k != "sourceManifestHash"})
    with pytest.raises(r.Phase12ExternalEvidenceError, match="int"):
        r._validate_source_manifest_self(malformed_source)


def test_a6_duplicate_external_ids_and_caller_consumption_key_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    declaration = _pristine_payload(project)
    declaration["capabilities"].append(copy.deepcopy(declaration["capabilities"][0]))
    declaration["declarationHash"] = r._canonical_sha({k: v for k, v in declaration.items() if k != "declarationHash"})
    path = tmp_path / "pristine.json"; path.write_text(json.dumps(declaration), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="duplicate capabilityId"):
        r._validate_pristine_declaration(path, run_metadata=_metadata(), source_package_sha256=None)

    hyp, _, _ = _fixture_protocol_data(project)
    row = _ledger_row(r.CAP_Q08_DYNAMIC_ORDERING, hyp, "X")
    row["consumptionKey"] = _sha("caller-arbitrary")
    row["ledgerRecordId"] = r._ledger_record_id(row)
    row["recordHash"] = r._canonical_sha({k: v for k, v in row.items() if k != "recordHash"})
    ledger = tmp_path / "ledger.jsonl"; ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="noncanonical consumptionKey"):
        r._validate_minimum_ledger(ledger)


def test_a7_m3_bool_count_and_unknown_runtime_rejected_even_with_rebound_hash(tmp_path):
    project = Path(__file__).resolve().parent
    for mutator, pattern in (
        (lambda p: p.__setitem__("passedCount", True), "int"),
        (lambda p: p["runtime"].__setitem__("zstandardBackend", "UNKNOWN"), "UNKNOWN"),
    ):
        payload = _m3_payload(project)
        mutator(payload)
        payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
        path = tmp_path / f"m3-{pattern}.json"; path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(r.Phase12ExternalEvidenceError, match=pattern):
            r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=None, project_root=project)


def test_a2_workspace_manifest_self_hash_and_exact_universe_missing_extra_duplicate_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"; source.mkdir(); output = tmp_path / "out"; evidence = tmp_path / "evidence"
    _write_external(evidence, project)
    authority = _authority(include_phase6=True)
    with patch.object(r, "_collect_source_authority", return_value=authority):
        r.run_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)
    manifest = json.loads((output / r.READINESS_MANIFEST_RELATIVE).read_text())
    manifest_hash = manifest.pop("manifestHash")
    assert manifest_hash == r._canonical_sha(manifest)

    original = (output / r.READINESS_PATH_RELATIVE).read_text()
    originals = [json.loads(line) for line in original.splitlines()]
    for label, rows, pattern in (
        ("missing", originals[:-1], "EXACT_19"),
        ("extra", [*originals, copy.deepcopy(originals[-1]) | {"readinessRecordId": _sha("extra")}], "EXACT_19"),
        ("duplicate", [*originals[:-1], copy.deepcopy(originals[0])], "DUPLICATE_ID"),
    ):
        case = tmp_path / f"case-{label}"
        case.mkdir()
        rows_bytes = "".join(r._canonical_json(row) + "\n" for row in rows).encode()
        (case / r.READINESS_PATH_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
        (case / r.READINESS_PATH_RELATIVE).write_bytes(rows_bytes)
        # Rebound summary/manifest deliberately; exact source-first universe still wins first.
        fake_summary = {"attacker": "rebound"}
        (case / r.READINESS_SUMMARY_RELATIVE).write_text(json.dumps(fake_summary), encoding="utf-8")
        (case / r.READINESS_MANIFEST_RELATIVE).write_text(json.dumps({"attacker": "rebound"}), encoding="utf-8")
        with patch.object(r, "_collect_source_authority", return_value=authority):
            with pytest.raises(r.Phase12ReadinessError, match=pattern):
                r.load_and_validate_phase12_research_readiness(source, output_root=case, evidence_root=evidence, project_root=project)


def test_source_mutation_during_validation_is_hard_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"; source.mkdir(); output = tmp_path / "out"; evidence = tmp_path / "evidence"
    (source / "run_metadata.json").write_text('{"anchor":1}\n', encoding="utf-8")
    _write_external(evidence, project)
    authority = _authority(include_phase6=True)

    def mutate_and_return(*_args, **_kwargs):
        (source / "run_metadata.json").write_text('{"anchor":2}\n', encoding="utf-8")
        return authority

    with patch.object(r, "_collect_source_authority", side_effect=mutate_and_return):
        with pytest.raises(r.Phase12ReadinessError, match="SOURCE_MUTATED_DURING_VALIDATION"):
            r.run_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)


def test_native_genesis_not_applicable_blocks_only_q02_capability_not_global_integrity(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    base = _authority(include_phase6=True)
    rows = [copy.deepcopy(row) for row in base.phase11_rows]
    for row in rows:
        if row["authorityFamily"] == r.FAMILY_PHASE8_STRUCTURAL:
            row["applicabilityEvidence"] = {"genesisApplicability": "NOT_APPLICABLE"}
    authority = r.SourceAuthority(
        metadata=base.metadata, source_identity=base.source_identity,
        source_identity_hash=base.source_identity_hash,
        engineering_ready=True, engineering_reasons=(),
        phase11_rows=tuple(rows), phase11_summary=base.phase11_summary,
        phase8_row_count=base.phase8_row_count,
        source_registry_rows=base.source_registry_rows,
        holdout_ledger_rows=base.holdout_ledger_rows,
    )
    projected = r._project_readiness_rows(authority, external, source_package_sha256=None)
    seen = {row["capabilityId"]: row for row in projected if row["profileId"] == r.PROFILE_SEEN_DATE_REHEARSAL}
    assert projected[0]["verdict"] == r.VERDICT_READY
    assert seen[r.CAP_Q02_GENESIS]["verdict"] == r.VERDICT_BLOCKED
    assert seen[r.CAP_Q02_GENESIS]["blockerReasons"] == [r.R_REQUIRED_NATIVE_APPLICABILITY_UNSATISFIED]
    assert seen[r.CAP_Q08_DYNAMIC_ORDERING]["verdict"] == r.VERDICT_READY


def test_a2_workspace_exact_three_file_universe_rejects_untracked_extra(tmp_path):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"; source.mkdir(); output = tmp_path / "out"; evidence = tmp_path / "evidence"
    _write_external(evidence, project)
    authority = _authority(include_phase6=True)
    with patch.object(r, "_collect_source_authority", return_value=authority):
        r.run_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)
    (output / r.READINESS_DIR / "untracked.json").write_text("{}\n", encoding="utf-8")
    with patch.object(r, "_collect_source_authority", return_value=authority):
        with pytest.raises(r.Phase12ReadinessError, match="WORKSPACE_FILE_UNIVERSE_MISMATCH"):
            r.load_and_validate_phase12_research_readiness(source, output_root=output, evidence_root=evidence, project_root=project)


def test_a7_m3_binds_code_and_package_identity_when_package_available(tmp_path):
    project = Path(__file__).resolve().parent
    package_sha = _sha("package-current")
    payload = _m3_payload(project)
    payload["packageSha256"] = package_sha
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3.json"; path.write_text(json.dumps(payload), encoding="utf-8")
    valid = r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=package_sha, project_root=project)
    assert valid["pass"] is True
    with pytest.raises(r.Phase12ExternalEvidenceError, match="packageSha256"):
        r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=_sha("other"), project_root=project)

    payload = _m3_payload(project)
    payload["codeSourceHash"] = _sha("wrong-code")
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="codeSourceHash"):
        r._validate_m3_evidence(path, run_metadata=_metadata(), source_package_sha256=None, project_root=project)


def test_external_evidence_root_must_not_be_inside_source_run(tmp_path):
    source = tmp_path / "source"; source.mkdir()
    with pytest.raises(r.Phase12ReadinessError, match="external evidence root must be outside"):
        r.run_phase12_research_readiness(source, output_root=tmp_path / "out", evidence_root=source / "phase12_prerequisites")


def test_a5_legacy_seen_or_holdout_history_without_interval_fails_closed_when_nonmatching(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    source_hashes = {
        "stage4FeatureSha256": _sha("legacy-s4"),
        "stage4MarketStructureSha256": _sha("legacy-ms"),
        "stage5DerivedSha256": _sha("legacy-s5"),
        "stage6FutureLabelSha256": _sha("legacy-s6"),
    }
    registry_row = {
        "sourceKey": r.canonical_source_key(source_hashes),
        "sourceHashes": source_hashes,
        "knowledgeStatus": "PREVIOUSLY_SEEN",
        "registeredAt": "2026-01-01T00:00:00Z",
    }
    authority = _authority(include_phase6=True, registry=(registry_row,))
    projected = r._project_readiness_rows(authority, external, source_package_sha256=None)
    pristine = [row for row in projected if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["blockerReasons"] == [r.R_LEGACY_ACCESS_INTERVAL_UNRESOLVED] for row in pristine)

    authority = _authority(include_phase6=True, holdout=({"sourceManifestHash": _sha("legacy-other-manifest")},))
    projected = r._project_readiness_rows(authority, external, source_package_sha256=None)
    pristine = [row for row in projected if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["blockerReasons"] == [r.R_LEGACY_ACCESS_INTERVAL_UNRESOLVED] for row in pristine)


def test_m1_frozen_fixture_identity_missing_wrong_hash_duplicate_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    cases = []

    missing = _m3_payload(project)
    missing["frozenFixtureIdentities"] = []
    cases.append(("missing", missing, "fixture identity set mismatch"))

    wrong_path = _m3_payload(project)
    wrong_path["frozenFixtureIdentities"][0]["path"] = "fixtures/not_the_frozen_fixture.zip"
    cases.append(("wrong-path", wrong_path, "fixture identity set mismatch"))

    wrong_sha = _m3_payload(project)
    wrong_sha["frozenFixtureIdentities"][0]["sha256"] = _sha("wrong-fixture")
    cases.append(("wrong-sha", wrong_sha, "fixture identity set mismatch"))

    duplicate = _m3_payload(project)
    duplicate["frozenFixtureIdentities"].append(copy.deepcopy(duplicate["frozenFixtureIdentities"][0]))
    cases.append(("duplicate", duplicate, "duplicate frozen fixture identity"))

    for label, payload, pattern in cases:
        payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
        path = tmp_path / f"{label}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(r.Phase12ExternalEvidenceError, match=pattern):
            r._validate_m3_evidence(
                path, run_metadata=_metadata(), source_package_sha256=None,
                project_root=project,
            )


def test_m1_frozen_phase0_source_identity_is_not_function_presence_authorized(tmp_path):
    project = Path(__file__).resolve().parent
    fake = tmp_path / "project"
    (fake / "fixtures").mkdir(parents=True)
    (fake / "test_phase0_fix_audit.py").write_bytes((project / "test_phase0_fix_audit.py").read_bytes() + b"\n# tamper\n")
    (fake / "POST_ENTRY_RELEASE_NOTES.md").write_bytes((project / "POST_ENTRY_RELEASE_NOTES.md").read_bytes())
    (fake / "fixtures" / "append_only_phase2_full_stage_v1.zip").write_bytes(
        (project / "fixtures" / "append_only_phase2_full_stage_v1.zip").read_bytes()
    )
    with pytest.raises(r.Phase12SourceIdentityError, match="test source identity mismatch"):
        r._validate_frozen_m3_contract_source(fake)


@pytest.mark.parametrize(
    "field,value,pattern",
    [
        ("pythonImplementation", "FAKE_RUNTIME", "pythonImplementation"),
        ("pythonVersion", "totally-not-python", "pythonVersion"),
        ("platform", "FAKE", "platform"),
        ("pythonExecutable", "not/a/real/python", "pythonExecutable"),
        ("zstandardBackend", "banana", "zstandardBackend"),
        ("libzstdVersion", "fake-lib", "libzstdVersion"),
    ],
)
def test_m2_runtime_provenance_semantically_rejects_hash_valid_fake_values(tmp_path, field, value, pattern):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"][field] = value
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / f"m3-{field}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match=pattern):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None,
            project_root=project,
        )


def test_m2_valid_runtime_domain_accepts_cext_and_cffi(tmp_path):
    project = Path(__file__).resolve().parent
    for backend in ("cext", "cffi"):
        payload = _m3_payload(project)
        payload["runtime"]["zstandardBackend"] = backend
        payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
        path = tmp_path / f"m3-{backend}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        validated = r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None,
            project_root=project,
        )
        assert validated["pass"] is True


def test_m2_runtime_accepts_plain_sys_platform_family(tmp_path):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["platform"] = "linux"
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-platform-linux.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert r._validate_m3_evidence(
        path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
    )["pass"] is True


@pytest.mark.parametrize(
    "platform_value",
    [
        "linux-FAKE_RUNTIME",
        "linux-x86_64-anything-goes",
        "darwin-arm64-garbage",
        "win32-anything",
    ],
)
def test_m2_platform_requires_exact_sys_platform_family(tmp_path, platform_value):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["platform"] = platform_value
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-platform-invalid.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="platform"):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
        )


@pytest.mark.parametrize("platform_value", ["linux", "darwin", "win32"])
def test_m2_platform_exact_families_are_valid(tmp_path, platform_value):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["platform"] = platform_value
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / f"m3-platform-{platform_value}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert r._validate_m3_evidence(
        path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
    )["pass"] is True


@pytest.mark.parametrize(
    "executable",
    [
        "/tmp/python-malware",
        "/opt/pypy-evil",
        "/usr/bin/python3.11-hacked",
        "/usr/bin/pypy3evil",
    ],
)
def test_m2_python_executable_rejects_prefix_suffix_fail_open(tmp_path, executable):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["pythonExecutable"] = executable
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-executable-invalid.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="pythonExecutable"):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
        )


@pytest.mark.parametrize(
    "implementation,executable,python_version,backend",
    [
        ("CPython", "/usr/bin/python", "3.12.4", "cext"),
        ("CPython", "/usr/bin/python3", "3.12.4", "cffi"),
        ("CPython", "/usr/bin/python3.12", "3.12.4", "cext"),
        ("CPython", r"C:\Python312\python.exe", "3.12.4", "cext"),
        ("CPython", r"C:\Python312\python3.exe", "3.12.4", "cffi"),
        ("CPython", r"C:\Python312\python3.12.exe", "3.12.4", "cext"),
        ("PyPy", "/usr/bin/pypy", "3.11.9", "cffi"),
        ("PyPy", "/usr/bin/pypy3", "3.11.9", "cffi"),
        ("PyPy", "/usr/bin/pypy3.11", "3.11.9", "cffi"),
        ("PyPy", r"C:\PyPy\pypy.exe", "3.11.9", "cffi"),
        ("PyPy", r"C:\PyPy\pypy3.exe", "3.11.9", "cffi"),
        ("PyPy", r"C:\PyPy\pypy3.11.exe", "3.11.9", "cffi"),
    ],
)
def test_m2_python_executable_canonical_positive_matrix(
    tmp_path, implementation, executable, python_version, backend
):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["pythonImplementation"] = implementation
    payload["runtime"]["pythonExecutable"] = executable
    payload["runtime"]["pythonVersion"] = python_version
    payload["runtime"]["zstandardBackend"] = backend
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-executable-valid.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert r._validate_m3_evidence(
        path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
    )["pass"] is True


@pytest.mark.parametrize(
    "implementation,executable,backend",
    [
        ("CPython", "/usr/bin/pypy3", "cffi"),
        ("PyPy", "/usr/bin/python3.11", "cffi"),
    ],
)
def test_m2_python_implementation_executable_cross_field_mismatch_rejected(
    tmp_path, implementation, executable, backend
):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["pythonImplementation"] = implementation
    payload["runtime"]["pythonExecutable"] = executable
    payload["runtime"]["zstandardBackend"] = backend
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-implementation-executable-mismatch.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="pythonExecutable"):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
        )


@pytest.mark.parametrize(
    "executable,python_version",
    [
        ("/usr/bin/python3.11", "3.12.4"),
        ("/usr/bin/pypy3.12", "3.11.9"),
        (r"C:\Python\python3.11.exe", "3.12.4"),
    ],
)
def test_m2_versioned_executable_major_minor_must_match_python_version(
    tmp_path, executable, python_version
):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    if "pypy" in executable.lower():
        payload["runtime"]["pythonImplementation"] = "PyPy"
        payload["runtime"]["zstandardBackend"] = "cffi"
    payload["runtime"]["pythonExecutable"] = executable
    payload["runtime"]["pythonVersion"] = python_version
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-executable-version-mismatch.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="version suffix"):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
        )


def test_m2_python_version_rejects_arbitrary_suffix_even_with_valid_prefix(tmp_path):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["pythonVersion"] = "3.12.4garbage"
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-version-garbage.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="pythonVersion"):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None, project_root=project
        )


def test_m2_pypy_cext_cross_field_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    payload = _m3_payload(project)
    payload["runtime"]["pythonImplementation"] = "PyPy"
    payload["runtime"]["pythonExecutable"] = "/usr/bin/pypy3"
    payload["runtime"]["zstandardBackend"] = "cext"
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path = tmp_path / "m3-pypy-cext.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(r.Phase12ExternalEvidenceError, match="PyPy.*cffi"):
        r._validate_m3_evidence(
            path, run_metadata=_metadata(), source_package_sha256=None,
            project_root=project,
        )


def test_m2_malformed_m3_is_profile_local_not_global_crash(tmp_path):
    project = Path(__file__).resolve().parent
    evidence = tmp_path / "evidence"
    _write_external(evidence, project)
    path = evidence / r.PHASE0_M3_EVIDENCE_FILENAME
    payload = json.loads(path.read_text())
    payload["runtime"]["pythonImplementation"] = "FAKE_RUNTIME"
    payload["evidenceHash"] = r._canonical_sha({k: v for k, v in payload.items() if k != "evidenceHash"})
    path.write_text(json.dumps(payload), encoding="utf-8")

    external = r._load_external_evidence(
        evidence, run_metadata=_metadata(), source_package_sha256=None,
        project_root=project,
    )
    assert external["m3"]["present"] is True
    assert external["m3"]["valid"] is False
    authority = _authority(include_phase6=True)
    rows = r._project_readiness_rows(authority, external, source_package_sha256=None)
    assert rows[0]["verdict"] == r.VERDICT_READY
    seen = [row for row in rows if row["profileId"] == r.PROFILE_SEEN_DATE_REHEARSAL]
    pristine = [row for row in rows if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["verdict"] == r.VERDICT_BLOCKED_EXTERNAL_GATE for row in seen)
    assert all(row["blockerReasons"] == [r.R_M3_EVIDENCE_INVALID] for row in seen)
    assert all(row["verdict"] == r.VERDICT_BLOCKED_EXTERNAL_GATE for row in pristine)
    assert all(row["blockerReasons"] == [r.R_M3_EVIDENCE_INVALID] for row in pristine)


def test_m3_stage8_history_malformed_is_pristine_local_only(tmp_path):
    project = Path(__file__).resolve().parent
    external = _external(project, tmp_path)
    authority = _authority(
        include_phase6=True,
        registry_error="Phase12ReadinessError:malformed registry",
        history_identity={
            "analysisSourceRegistrySha256": _sha("malformed-registry-bytes"),
            "analysisHoldoutAccessLedgerSha256": None,
        },
    )
    rows = r._project_readiness_rows(authority, external, source_package_sha256=None)
    assert rows[0]["verdict"] == r.VERDICT_READY
    seen = [row for row in rows if row["profileId"] == r.PROFILE_SEEN_DATE_REHEARSAL]
    pristine = [row for row in rows if row["profileId"] == r.PROFILE_PRISTINE_OOS]
    assert all(row["verdict"] == r.VERDICT_READY for row in seen)
    assert all(row["verdict"] == r.VERDICT_BLOCKED_EXTERNAL_PREREQUISITE for row in pristine)
    assert all(row["blockerReasons"] == [r.R_PRISTINE_HISTORY_INVALID] for row in pristine)


@pytest.mark.parametrize(
    "history_file,identity_key",
    [
        ("analysis_source_registry.jsonl", "analysisSourceRegistrySha256"),
        ("analysis_holdout_access_ledger.jsonl", "analysisHoldoutAccessLedgerSha256"),
    ],
)
def test_m4_history_byte_change_stales_old_readiness_even_same_semantic_verdict(tmp_path, history_file, identity_key):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"
    source.mkdir()
    output = tmp_path / "out"
    evidence = tmp_path / "evidence"
    _write_external(evidence, project)
    history_path = source / history_file
    history_path.write_text('{"history":"A"}\n', encoding="utf-8")

    def current_authority(*_args, **_kwargs):
        identity = {
            "analysisSourceRegistrySha256": None,
            "analysisHoldoutAccessLedgerSha256": None,
        }
        identity[identity_key] = r._file_sha(history_path)
        return _authority(include_phase6=True, history_identity=identity)

    with patch.object(r, "_collect_source_authority", side_effect=current_authority):
        r.run_phase12_research_readiness(
            source, output_root=output, evidence_root=evidence, project_root=project,
        )
    old_rows = [json.loads(line) for line in (output / r.READINESS_PATH_RELATIVE).read_text().splitlines()]
    old_eval = old_rows[0]["readinessEvaluationId"]

    history_path.write_text('{"history":"B"}\n', encoding="utf-8")
    new_authority = current_authority()
    new_rows = r._project_readiness_rows(
        new_authority,
        r._load_external_evidence(
            evidence, run_metadata=_metadata(), source_package_sha256=None,
            project_root=project,
        ),
        source_package_sha256=None,
    )
    assert new_rows[0]["readinessEvaluationId"] != old_eval
    # Engineering verdict remains semantically identical; identity must still stale.
    assert new_rows[0]["verdict"] == old_rows[0]["verdict"] == r.VERDICT_READY

    with patch.object(r, "_collect_source_authority", side_effect=current_authority):
        with pytest.raises(r.Phase12ReadinessError, match="EXACT_19_ROW_UNIVERSE_MISMATCH"):
            r.load_and_validate_phase12_research_readiness(
                source, output_root=output, evidence_root=evidence, project_root=project,
            )


def test_m4_history_mutation_during_validation_is_hard_rejected(tmp_path):
    project = Path(__file__).resolve().parent
    source = tmp_path / "source"
    source.mkdir()
    output = tmp_path / "out"
    evidence = tmp_path / "evidence"
    _write_external(evidence, project)
    history = source / "analysis_source_registry.jsonl"
    history.write_text('{"history":"A"}\n', encoding="utf-8")

    def mutate_and_return(*_args, **_kwargs):
        history.write_text('{"history":"B"}\n', encoding="utf-8")
        return _authority(
            include_phase6=True,
            history_identity={
                "analysisSourceRegistrySha256": r._file_sha(history),
                "analysisHoldoutAccessLedgerSha256": None,
            },
        )

    with patch.object(r, "_collect_source_authority", side_effect=mutate_and_return):
        with pytest.raises(r.Phase12ReadinessError, match="SOURCE_MUTATED_DURING_VALIDATION"):
            r.run_phase12_research_readiness(
                source, output_root=output, evidence_root=evidence, project_root=project,
            )


def test_m3_collect_source_authority_does_not_promote_malformed_optional_stage8_history_to_global(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    metadata = _metadata() | {"status": "COMPLETED", "finalization": {"status": "COMPLETED"}}
    (source / "run_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    (source / "analysis_source_registry.jsonl").write_text('{"malformed":true}\n', encoding="utf-8")
    with (
        patch.object(r, "_validate_manifest_integrity", return_value={}),
        patch.object(r, "load_and_validate_structural_provenance_outputs", return_value=([{"ok": True}], {})),
        patch.object(r, "load_and_validate_phase11_quality_attestation_outputs", return_value=([{"ok": True}], {"ok": True})),
    ):
        authority = r._collect_source_authority(source, source_package_sha256=None)
    assert authority.engineering_ready is True
    assert authority.engineering_reasons == ()
    assert authority.source_registry_error is not None
    assert authority.pristine_history_identity["analysisSourceRegistrySha256"] == r._file_sha(source / "analysis_source_registry.jsonl")
