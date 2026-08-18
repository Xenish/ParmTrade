import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import post_entry_research.quality_attestation as q


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _sources(dataset_id="ds-phase11"):
    stage4 = [{
        "schemaVersion": q.POST_ENTRY_SCHEMA_VERSION,
        "engineVersion": q.POST_ENTRY_ENGINE_VERSION,
        "pathSnapshotId": "s4-1",
        "analysisTimeMs": 1000,
        "dataQuality": "COMPLETE",
        "qualityByFamily": {"price": "COMPLETE", "spot": "NOT_APPLICABLE"},
        "qualityReasons": [],
        "missingFeatures": [],
        "features": {"spotDataQuality": "NOT_APPLICABLE"},
        "marketStructureSummary": {"status": "AVAILABLE"},
        "latestClosed15mBar": {"openTimeMs": 0, "closeTimeMs": 899},
    }]
    stage5 = [{
        "schemaVersion": q.POST_ENTRY_DERIVED_SCHEMA_VERSION,
        "engineVersion": q.POST_ENTRY_DERIVED_ENGINE_VERSION,
        "pathSnapshotId": "s5-1",
        "analysisTimeMs": 1000,
        "dataQuality": "COMPLETE",
        "derivedQuality": {"runningState": "COMPLETE", "delta30m": "COMPLETE"},
        "missingDerivedFeatures": [],
        "runningState": {
            "runningStateHistoryComplete": True,
            "runningMfePct": 0.0,
            "givebackFromPeakPctPoints": 0.0,
            "givebackRatio": 0.0,
            "minutesSinceRunningPeak": 0.0,
        },
        "deltas": {"30m": {"available": True, "priceChange1hPct": -1.0,
                             "takerBuyShare1hPct": -1.0, "openInterestChange1hPct": -1.0}},
        "temporalMarketPhase": {"quality": "COMPLETE", "phase": "EXPANSION", "reasonCodes": [],
                                 "marketPhaseHistoryComplete": True},
    }]
    universal = [{
        "schemaVersion": q.UNIVERSAL_5M_SCHEMA_VERSION,
        "engineVersion": q.UNIVERSAL_5M_ENGINE_VERSION,
        "pathSnapshotId": "u5-1",
        "analysisTimeMs": 1100,
        "dataQuality": "PARTIAL",
        "qualityByFamily": {"price5m": "UNAVAILABLE", "oiDelta": "UNAVAILABLE"},
        "qualityReasons": ["MISSING_EXPECTED_5M_PRICE_BAR"],
        "missingFeatures": ["closed5mBar"],
        "closed5mBar": None,
        "runningState": {"runningStateHistoryComplete": False},
        "latestKnown15mContext": {"sourceAnalysisTimeMs": 1000, "oiObservedAtMs": 900},
    }]
    resolution_complete = {
        "coverageQuality": "COMPLETE",
        "endpointQuality": "COMPLETE",
        "excursionQuality": "COMPLETE",
        "thresholdQuality": {"mfe1": "COMPLETE"},
        "barrierQuality": {"tp2sl2": "COMPLETE"},
        "missingReason": None,
        "expectedBarCount": 16,
        "observedBarCount": 16,
        "missingBarBoundariesMs": [],
    }
    resolution_unavailable = {
        "coverageQuality": "UNAVAILABLE",
        "endpointQuality": "UNAVAILABLE",
        "excursionQuality": "UNAVAILABLE",
        "thresholdQuality": {"mfe1": "UNAVAILABLE"},
        "barrierQuality": {"tp2sl2": "UNAVAILABLE"},
        "missingReason": "SOURCE_1M_NOT_AVAILABLE_IN_CURRENT_CONTRACT",
        "expectedBarCount": 0,
        "observedBarCount": 0,
        "missingBarBoundariesMs": [],
    }
    phase3 = [{
        "schemaVersion": q.CANONICAL_OUTCOME_SCHEMA_VERSION,
        "engineVersion": q.CANONICAL_OUTCOME_ENGINE_VERSION,
        "labelDefinitionVersion": q.CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION,
        "outcomeRecordId": "o3-1",
        "outcomeHorizonEndMs": 2000,
        "outcome15m": copy.deepcopy(resolution_complete),
        "outcome5m": copy.deepcopy(resolution_complete),
        "outcome1m": copy.deepcopy(resolution_unavailable),
    }]
    triggers = [{
        "schemaVersion": q.V1_TRIGGER_SCHEMA_VERSION,
        "engineVersion": q.V1_TRIGGER_ENGINE_VERSION,
        "stateVersion": q.V1_STATE_VERSION,
        "stateSpecHash": q.V1_STATE_SPEC_HASH,
        "canonicalV1DecisionId": "v1-1",
        "v1FirstTouchAnalysisTimeMs": 1200,
        "triggerStatus": q.TRIGGERED,
        "requiredFeatureQuality": "COMPLETE",
    }]
    micro = [{
        "schemaVersion": q.V1_MICRO_SCHEMA_VERSION,
        "engineVersion": q.V1_MICRO_ENGINE_VERSION,
        "stateVersion": q.V1_STATE_VERSION,
        "stateSpecHash": q.V1_STATE_SPEC_HASH,
        "microSnapshotId": "m1-1",
        "analysisTimeMs": 1250,
        "canonicalV1DecisionId": "v1-1",
        "qualityByFamily": {"price1m": "PARTIAL", "oi": "COMPLETE"},
        "qualityReasons": ["MISSING_PRICE_BAR"],
        "missingFeatures": ["closed1mBar"],
        "closed1mBar": None,
        "runningState": {"runningStateHistoryComplete": False},
        "oiObservedAtMs": 1200,
        "marketPhaseSourceAnalysisTimeMs": 1200,
        "marketContextSourceAnalysisTimeMs": 1200,
    }]
    phase5 = [{
        "schemaVersion": q.LABEL_SCHEMA_VERSION,
        "engineVersion": q.LABEL_ENGINE_VERSION,
        "labelDefinitionVersion": q.LABEL_DEFINITION_VERSION,
        "policySpecHash": q.POLICY_SPEC_HASH,
        "labelRecordId": "l5-1",
        "decisionTimeMs": 1300,
        "canonicalV1DecisionId": "v1-1",
        "qualityByFamily": {"staticTouch": "COMPLETE", "preTouchCounts": "COMPLETE"},
        "preTouchCountQuality": "COMPLETE",
        "qualityReasons": [],
        "staticPeakLock50": {"touch": {"reason": "NO_TOUCH"}},
        "expectedSourceIntervalCount": 10,
        "observedSourceIntervalCount": 10,
        "preTouchObservationCount": 10,
        "preTouchMicroObservationCount": 3,
        "preTouchCompletePriceObservationCount": 10,
        "preTouchCompleteFlowObservationCount": 10,
    }]
    q10_causal = [{
        "schemaVersion": q.Q10_CAUSAL_SCHEMA_VERSION,
        "engineVersion": q.Q10_CAUSAL_ENGINE_VERSION,
        "q10EpisodeId": "q10c-1",
        "episodeTimeMs": 1400,
        "chosenEntry": {"status": q.NO_ENTRY, "featureCutoffTimeMs": None},
        "qualityByFamily": {"frontRun": "COMPLETE", "entry5m": "UNAVAILABLE"},
        "qualityReasons": [],
        "missingFeatures": [],
    }]
    q10_outcomes = [{
        "schemaVersion": q.Q10_OUTCOME_SCHEMA_VERSION,
        "engineVersion": q.Q10_OUTCOME_ENGINE_VERSION,
        "labelDefinitionVersion": q.Q10_OUTCOME_LABEL_DEFINITION_VERSION,
        "q10OutcomeRecordId": "q10y-1",
        "entryTimeMs": 1500,
        "entryFamily": "FAST_GIVEBACK",
        "apiRequestCount": 0,
        "outcome": {"horizons": {"15m": {"quality": "COMPLETE"}, "120m": {"quality": "PARTIAL"}}},
    }]
    phase8 = [
        {
            "schemaVersion": q.STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
            "engineVersion": q.STRUCTURAL_PROVENANCE_ENGINE_VERSION,
            "bindingDefinitionVersion": q.STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
            "bindingSpecHash": q.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
            "bindingRecordId": "p8-none",
            "featureCutoffTimeMs": 1600,
            "genesis": {"applicability": q.GENESIS_BOUND, "genesisQuality": "COMPLETE", "genesisReasonCodes": [], "genesisMissingReason": None},
            "structural": {
                "bindingMode": "STAGE4_FULL_SOURCE_CONTEXT",
                "marketStructureQuality": "AVAILABLE",
                "marketStructureQualityReasons": [],
                "boundStage4AnalysisTimeMs": 1000,
                "sr15m": {"quality": "COMPLETE", "reason": None},
                "sr1h": {"quality": "COMPLETE", "reason": None},
                "roleLifecycle": {
                    "quality": "COMPLETE", "reason": None,
                    "correctedSupport": {
                        "quality": "COMPLETE", "reason": "NO_APPLICABLE_SUPPORT",
                        "selectedSupportId": None, "candidateCount": 0,
                        "selectorOutcome": "NO_APPLICABLE_SUPPORT", "sourceTimeMs": 1550,
                    },
                },
                "targetAware": {"tp2": {"quality": "COMPLETE", "reason": None}, "tp3": {"quality": "COMPLETE", "reason": None}},
            },
        },
        {
            "schemaVersion": q.STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
            "engineVersion": q.STRUCTURAL_PROVENANCE_ENGINE_VERSION,
            "bindingDefinitionVersion": q.STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
            "bindingSpecHash": q.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
            "bindingRecordId": "p8-unavailable",
            "featureCutoffTimeMs": 1601,
            "genesis": {"applicability": q.GENESIS_NOT_APPLICABLE, "genesisQuality": "NOT_APPLICABLE", "genesisReasonCodes": [], "genesisMissingReason": None},
            "structural": {
                "bindingMode": "STAGE4_FULL_SOURCE_CONTEXT",
                "marketStructureQuality": "UNAVAILABLE",
                "marketStructureQualityReasons": ["SOURCE_UNAVAILABLE"],
                "boundStage4AnalysisTimeMs": 1000,
                "sr15m": {"quality": "UNAVAILABLE", "reason": "SOURCE_UNAVAILABLE"},
                "sr1h": {"quality": "UNAVAILABLE", "reason": "SOURCE_UNAVAILABLE"},
                "roleLifecycle": {
                    "quality": "UNAVAILABLE", "reason": "ROLE_POLICY_SOURCE_UNAVAILABLE",
                    "correctedSupport": {
                        "quality": "UNAVAILABLE", "reason": "ROLE_POLICY_SOURCE_UNAVAILABLE",
                        "selectedSupportId": None, "candidateCount": None,
                        "selectorOutcome": None, "sourceTimeMs": None,
                    },
                },
                "targetAware": {"tp2": {"quality": "UNAVAILABLE", "reason": "SOURCE_UNAVAILABLE"}, "tp3": {"quality": "UNAVAILABLE", "reason": "SOURCE_UNAVAILABLE"}},
            },
        },
    ]
    market = [{
        "schemaVersion": q.CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
        "engineVersion": q.CANONICAL_MARKET_CONTEXT_ENGINE_VERSION,
        "datasetId": dataset_id,
        "marketContextRowId": "mc-1",
        "analysisTimeMs": 1700,
        "dataQuality": "PARTIAL",
        "qualityByFamily": {"scannerCounts": "UNAVAILABLE", "btc": "COMPLETE"},
        "qualityReasons": ["SCANNER_COUNTS_UNAVAILABLE"],
        "missingFeatures": ["activeSymbols"],
        "scannerSummarySourceAnalysisTimeMs": 1600,
        "activeSymbols": None,
        "volumeCandidateSymbols": None,
        "phase1PassedSymbols": None,
    }]
    market_manifest = {"preEntryBindingEnabled": True, "preEntryContextVersion": "genesis-v0"}
    return {
        "stage4": stage4, "stage5": stage5, "universal": universal, "phase3": phase3,
        "triggers": triggers, "micro": micro, "phase5": phase5,
        "q10_causal": q10_causal, "q10_outcomes": q10_outcomes,
        "phase8": phase8, "market": market, "market_manifest": market_manifest,
    }


def _source_sha_map():
    paths = {
        q.FEATURE_PATH_FILENAME,
        q.DERIVED_PATH_FILENAME,
        q.UNIVERSAL_5M_PATH_RELATIVE.as_posix(),
        q.CANONICAL_LIFECYCLE_OUTCOMES_FILENAME,
        q.V1_TRIGGER_FILENAME,
        q.V1_MICRO_PATH_RELATIVE.as_posix(),
        q.LABEL_PATH_RELATIVE.as_posix(),
        q.Q10_CAUSAL_PATH_RELATIVE.as_posix(),
        q.Q10_OUTCOME_PATH_RELATIVE.as_posix(),
        q.STRUCTURAL_PROVENANCE_PATH_RELATIVE.as_posix(),
        "research_market_context/market_context_summary.jsonl",
        q.MARKET_STRUCTURE_RAW_FILENAME,
        "research_market_context/manifest.json",
    }
    return {path: _sha(path) for path in sorted(paths)}


def _write_metadata(root: Path, dataset_id="ds-phase11"):
    (root / "run_metadata.json").write_text(json.dumps({"datasetId": dataset_id}), encoding="utf-8")


def _authority_patches(sources, *, source_sha_side_effect=None):
    sha_map = _source_sha_map()
    return [
        patch.object(q, "load_and_validate_stage4_inputs", return_value=(sources["stage4"], [])),
        patch.object(q, "load_and_validate_stage5_outputs", return_value=(sources["stage5"], {})),
        patch.object(q, "load_and_validate_universal_5m_outputs", return_value=(sources["universal"], {})),
        patch.object(q, "load_and_validate_canonical_lifecycle_outcome_outputs", return_value=(sources["phase3"], {})),
        patch.object(q, "load_and_validate_v1_trigger_outputs", return_value=(sources["triggers"], {})),
        patch.object(q, "load_and_validate_v1_micro_1m_outputs", return_value=(sources["micro"], {})),
        patch.object(q, "load_and_validate_v1_micro_execution_label_outputs", return_value=(sources["phase5"], {})),
        patch.object(q, "load_and_validate_q10_reversal_outputs", return_value=([], sources["q10_causal"], sources["q10_outcomes"])),
        patch.object(q, "load_and_validate_structural_provenance_outputs", return_value=(sources["phase8"], {})),
        patch.object(q, "_load_market_context", return_value=(sources["market"], sources["market_manifest"])),
        patch.object(q, "_source_sha_map", side_effect=source_sha_side_effect) if source_sha_side_effect is not None else patch.object(q, "_source_sha_map", return_value=sha_map),
    ]


class _PatchStack:
    def __init__(self, patches): self.patches = patches; self.started = []
    def __enter__(self):
        for item in self.patches: self.started.append(item.start())
        return self
    def __exit__(self, exc_type, exc, tb):
        for item in reversed(self.patches): item.stop()


def _read_rows(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_rows(path: Path, rows):
    path.write_text("".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows), encoding="utf-8")


def test_phase11_exact_universe_native_applicability_domains_and_none_vs_unavailable(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    with _PatchStack(_authority_patches(sources)):
        summary = q.run_phase11_quality_attestation_artifacts(tmp_path)
        rows, loaded_summary = q.load_and_validate_phase11_quality_attestation_outputs(tmp_path)

    assert summary == loaded_summary
    assert summary["marketDataRequestCount"] == 0
    assert "globalQualityScore" not in summary
    assert "researchReady" not in summary
    ids = [row["attestationRecordId"] for row in rows]
    assert len(ids) == len(set(ids))
    assert all(not isinstance(value, float) for row in rows for value in _walk(row))

    stage4 = next(row for row in rows if row["authorityFamily"] == q.FAMILY_STAGE4)
    assert stage4["applicabilityEvidence"] == {
        "spotDataQuality": "NOT_APPLICABLE", "spotFamilyQuality": "NOT_APPLICABLE", "nativeOnly": True,
    }
    phase4_eval = next(row for row in rows if row["authorityFamily"] == q.FAMILY_PHASE4_V1_EVALUATION)
    assert phase4_eval["qualityProjection"] == {"evaluationStatus": q.NOT_TRIGGERED}

    q10 = next(row for row in rows if row["authorityFamily"] == q.FAMILY_Q10_CAUSAL)
    assert q10["applicabilityEvidence"]["chosenEntryStatus"] == q.NO_ENTRY
    assert q10["applicabilityEvidence"]["noPhase11ApplicabilityRemap"] is True
    assert "NOT_APPLICABLE" not in q10["applicabilityEvidence"].values()

    assert summary["optionalAuthorityFamiliesAbsent"] == [q.FAMILY_PHASE6_EXECUTION_SIMULATION]
    assert not any(row["authorityFamily"] == q.FAMILY_PHASE6_EXECUTION_SIMULATION for row in rows)

    p8 = {row["sourceRecordId"]: row for row in rows if row["authorityFamily"] == q.FAMILY_PHASE8_STRUCTURAL}
    assert p8["p8-none"]["qualityProjection"]["correctedSupport"] == "COMPLETE"
    assert p8["p8-none"]["coverageProjection"]["correctedSupportCandidateCount"] == 0
    assert p8["p8-none"]["applicabilityEvidence"]["correctedSupportSelectorOutcome"] == "NO_APPLICABLE_SUPPORT"
    assert p8["p8-unavailable"]["qualityProjection"]["correctedSupport"] == "UNAVAILABLE"
    assert p8["p8-unavailable"]["coverageProjection"]["correctedSupportCandidateCount"] is None
    assert p8["p8-unavailable"]["applicabilityEvidence"]["correctedSupportSelectorOutcome"] is None

    domains = {row["authorityFamily"]: row["dependencyDomain"] for row in rows}
    assert domains[q.FAMILY_STAGE4] == q.DOMAIN_CAUSAL_CONTEXT
    assert domains[q.FAMILY_PHASE3_OUTCOME] == q.DOMAIN_FUTURE_LABEL_QUALITY
    assert domains[q.FAMILY_Q10_OUTCOME] == q.DOMAIN_FUTURE_LABEL_QUALITY


def _walk(value):
    if isinstance(value, dict):
        for child in value.values(): yield from _walk(child)
    elif isinstance(value, list):
        for child in value: yield from _walk(child)
    else:
        yield value


def test_exact_id_universe_rejects_missing_extra_and_duplicate(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    with _PatchStack(_authority_patches(sources)):
        q.run_phase11_quality_attestation_artifacts(tmp_path)
        path = tmp_path / q.QUALITY_ATTESTATION_PATH_RELATIVE
        original = _read_rows(path)

        _write_rows(path, original[:-1])
        with pytest.raises(q.Phase11QualityAttestationError, match="EXACT_ATTESTATION_UNIVERSE_MISMATCH"):
            q.load_and_validate_phase11_quality_attestation_outputs(tmp_path)

        extra = copy.deepcopy(original[0]); extra["sourceRecordId"] = "extra-source"; extra["attestationRecordId"] = q._attestation_id(extra["datasetId"], extra["authorityFamily"], extra["sourceRecordId"])
        _write_rows(path, original + [extra])
        with pytest.raises(q.Phase11QualityAttestationError, match="EXACT_ATTESTATION_UNIVERSE_MISMATCH"):
            q.load_and_validate_phase11_quality_attestation_outputs(tmp_path)

        _write_rows(path, original + [copy.deepcopy(original[0])])
        with pytest.raises(Exception, match="DUPLICATE|duplicate|Duplicate"):
            q.load_and_validate_phase11_quality_attestation_outputs(tmp_path)


def test_record_local_temporal_projection_ignores_whole_artifact_sha_only():
    source = _sources()["stage4"]
    row_a = q._stage4_rows("ds-phase11", Path("."), _sha("artifact-before"), source)[0]
    row_b = q._stage4_rows("ds-phase11", Path("."), _sha("artifact-after-future-append"), source)[0]
    assert row_a["sourceArtifactLogicalSha256"] != row_b["sourceArtifactLogicalSha256"]
    assert q.record_local_semantic_projection(row_a) == q.record_local_semantic_projection(row_b)


def test_source_semantic_versions_fail_closed():
    sources = _sources()
    stale = copy.deepcopy(sources["stage4"])
    stale[0]["schemaVersion"] = "stale-stage4-schema"
    with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_STALE_SOURCE_SCHEMA"):
        q._stage4_rows("ds-phase11", Path("."), _sha("stage4"), stale)

    stale_trigger = copy.deepcopy(sources["triggers"])
    stale_trigger[0]["stateSpecHash"] = _sha("tampered-spec")
    with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_STALE_SOURCE_SPEC"):
        q._phase4_trigger_rows("ds-phase11", _sha("trigger"), stale_trigger)


def test_y_mutation_cannot_change_causal_projection():
    sources = _sources()
    causal_before = q._q10_causal_rows("ds-phase11", _sha("q10-causal"), sources["q10_causal"])
    mutated_y = copy.deepcopy(sources["q10_outcomes"])
    mutated_y[0]["outcome"]["horizons"]["15m"]["quality"] = "PARTIAL"
    causal_after = q._q10_causal_rows("ds-phase11", _sha("q10-causal"), sources["q10_causal"])
    y_before = q._q10_outcome_rows("ds-phase11", _sha("q10-y"), sources["q10_outcomes"])
    y_after = q._q10_outcome_rows("ds-phase11", _sha("q10-y-after"), mutated_y)
    assert [q.record_local_semantic_projection(r) for r in causal_before] == [q.record_local_semantic_projection(r) for r in causal_after]
    assert q.record_local_semantic_projection(y_before[0]) != q.record_local_semantic_projection(y_after[0])


def test_pure_validation_does_not_call_producers_or_network_paths(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    trap = RuntimeError("PRODUCER_OR_NETWORK_CALLED")
    with _PatchStack(_authority_patches(sources)), \
         patch("post_entry_research.universal_5m.run_universal_5m_artifacts", side_effect=trap), \
         patch("post_entry_research.profit_management.micro_burst.run_v1_micro_1m_artifacts", side_effect=trap), \
         patch("post_entry_research.q10_reversal_native.run_q10_reversal_native_artifacts", side_effect=trap), \
         patch("market_breadth.run_analysis", side_effect=trap):
        summary = q.run_phase11_quality_attestation_artifacts(tmp_path)
    assert summary["marketDataRequestCount"] == 0


def test_mandatory_source_loader_failure_is_hard_not_unavailable(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    patches = _authority_patches(sources)
    # Replace universal loader patch with a mandatory-source failure.
    patches[2] = patch.object(q, "load_and_validate_universal_5m_outputs", side_effect=RuntimeError("UNIVERSAL_REQUIRED_SOURCE_MISSING"))
    with _PatchStack(patches):
        with pytest.raises(RuntimeError, match="UNIVERSAL_REQUIRED_SOURCE_MISSING"):
            q.run_phase11_quality_attestation_artifacts(tmp_path)


def test_pre_post_sha_parity_and_source_mutation_rejection(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    stable = _source_sha_map()
    with _PatchStack(_authority_patches(sources, source_sha_side_effect=[stable, stable, stable, stable, stable])):
        summary = q.run_phase11_quality_attestation_artifacts(tmp_path)
    assert summary["sourcePrePostShaParity"] == "PASS"

    tmp2 = tmp_path / "mutated"; tmp2.mkdir(); _write_metadata(tmp2)
    changed = dict(stable); changed[q.FEATURE_PATH_FILENAME] = _sha("mutated")
    with _PatchStack(_authority_patches(sources, source_sha_side_effect=[stable, stable, changed])):
        with pytest.raises(q.Phase11QualityAttestationError, match="SOURCE_MUTATED"):
            q.run_phase11_quality_attestation_artifacts(tmp2)


def test_row_and_summary_coordinated_tamper_is_rejected(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    with _PatchStack(_authority_patches(sources)):
        q.run_phase11_quality_attestation_artifacts(tmp_path)
        path = tmp_path / q.QUALITY_ATTESTATION_PATH_RELATIVE
        rows = _read_rows(path)
        rows[0]["qualityProjection"] = {"dataQuality": "COMPLETE", "qualityByFamily": {"price": "UNAVAILABLE", "spot": "NOT_APPLICABLE"}}
        _write_rows(path, rows)
        # Attacker also rebinds summary to the tampered artifact SHA.
        summary_path = tmp_path / q.QUALITY_ATTESTATION_SUMMARY_RELATIVE
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["attestationArtifactSha256"] = q.logical_artifact_sha256(path)
        summary_path.write_text(json.dumps(summary, sort_keys=True), encoding="utf-8")
        with pytest.raises(q.Phase11QualityAttestationError, match="QUALITY_REPROJECTION_MISMATCH"):
            q.load_and_validate_phase11_quality_attestation_outputs(tmp_path)


def test_attestation_id_is_stable_and_string_only():
    a = q._attestation_id("dataset", q.FAMILY_STAGE4, "record")
    b = q._attestation_id("dataset", q.FAMILY_STAGE4, "record")
    assert a == b and len(a) == 64
    with pytest.raises(q.Phase11QualityAttestationError):
        q._attestation_id("dataset", q.FAMILY_STAGE4, 1.25)


def test_main_finalization_orders_phase11_after_phase8_before_phase0_seal():
    main_source = (Path(__file__).resolve().parent / "main.py").read_text(encoding="utf-8")
    phase8 = main_source.index('"GENESIS_SR_PROVENANCE"')
    phase11 = main_source.index('"QUALITY_MISSINGNESS_ATTESTATION"')
    seal = main_source.index('"PHASE_0_ARTIFACT_SEAL"', phase11)
    assert phase8 < phase11 < seal
    assert "run_phase11_quality_missingness_attestation" in main_source


def test_mandatory_source_path_absence_fails_closed_before_projection(tmp_path):
    _write_metadata(tmp_path)
    with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_SOURCE_MISSING_REQUIRED"):
        q._source_sha_map(tmp_path)

@pytest.mark.parametrize(
    "native_reasons",
    [[], ["A"], ["A", "B"], ["B", "A"]],
)
def test_m1_native_reason_lists_preserve_exact_value_and_order(native_reasons):
    sources = _sources()
    sources["stage4"][0]["qualityReasons"] = copy.deepcopy(native_reasons)
    row = q._stage4_rows("ds-phase11", Path("."), _sha("stage4"), sources["stage4"])[0]
    assert row["reasonProjection"]["qualityReasons"] == native_reasons


@pytest.mark.parametrize(
    "malformed",
    [
        ["A", "A"],
        [123],
        [None],
        [{"x": 1}],
        "A",
        123,
        {},
        None,
    ],
)
def test_m1_native_reason_malformed_source_fails_closed_even_with_rebound_sha(tmp_path, malformed):
    _write_metadata(tmp_path)
    sources = _sources()
    sources["stage4"][0]["qualityReasons"] = copy.deepcopy(malformed)
    # Authoritative-loader and logical-SHA boundaries are deliberately patched
    # as already accepted/rebound. Phase11 must still reject malformed native
    # semantic evidence in its own projection layer.
    with _PatchStack(_authority_patches(sources)):
        with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_NATIVE_REASON_"):
            q.run_phase11_quality_attestation_artifacts(tmp_path)


def test_m1_native_reason_missing_required_field_fails_closed(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    del sources["stage4"][0]["qualityReasons"]
    with _PatchStack(_authority_patches(sources)):
        with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_NATIVE_REASON_FIELD_MISSING"):
            q.run_phase11_quality_attestation_artifacts(tmp_path)


@pytest.mark.parametrize("native_bool", [True, False])
def test_m2_exact_boolean_applicability_evidence_is_copied_exactly(native_bool):
    sources = _sources()
    manifest = copy.deepcopy(sources["market_manifest"])
    manifest["preEntryBindingEnabled"] = native_bool
    row = q._market_context_rows(
        "ds-phase11", _sha("market-context"), sources["market"], manifest
    )[0]
    assert row["applicabilityEvidence"]["preEntryBindingEnabled"] is native_bool


@pytest.mark.parametrize(
    "malformed",
    ["true", "false", 1, 0, None, [], {}],
)
def test_m2_non_boolean_applicability_evidence_fails_closed_even_with_rebound_sha(tmp_path, malformed):
    _write_metadata(tmp_path)
    sources = _sources()
    sources["market_manifest"]["preEntryBindingEnabled"] = copy.deepcopy(malformed)
    with _PatchStack(_authority_patches(sources)):
        with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_NATIVE_BOOLEAN_FIELD_TYPE"):
            q.run_phase11_quality_attestation_artifacts(tmp_path)


def test_m2_missing_required_boolean_applicability_evidence_fails_closed(tmp_path):
    _write_metadata(tmp_path)
    sources = _sources()
    del sources["market_manifest"]["preEntryBindingEnabled"]
    with _PatchStack(_authority_patches(sources)):
        with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_NATIVE_BOOLEAN_FIELD_MISSING"):
            q.run_phase11_quality_attestation_artifacts(tmp_path)


def test_a1_native_applicability_regression_matrix_remains_source_native():
    sources = _sources()
    stage4 = q._stage4_rows("ds-phase11", Path("."), _sha("s4"), sources["stage4"])[0]
    assert stage4["applicabilityEvidence"] == {
        "spotDataQuality": "NOT_APPLICABLE",
        "spotFamilyQuality": "NOT_APPLICABLE",
        "nativeOnly": True,
    }

    phase4_eval = q._phase4_evaluation_rows("ds-phase11", _sha("s5"), sources["stage5"])[0]
    assert phase4_eval["qualityProjection"]["evaluationStatus"] in {
        q.TRIGGERED, q.NOT_TRIGGERED, q.NOT_EVALUABLE
    }
    phase5 = q._phase5_rows("ds-phase11", _sha("p5"), sources["phase5"])[0]
    assert phase5["applicabilityEvidence"] == {
        "canonicalV1DecisionId": "v1-1", "nativeOnly": True
    }
    q10 = q._q10_causal_rows("ds-phase11", _sha("q10"), sources["q10_causal"])[0]
    assert q10["applicabilityEvidence"] == {
        "chosenEntryStatus": q.NO_ENTRY,
        "nativeOnly": True,
        "noPhase11ApplicabilityRemap": True,
    }
    phase8_rows = q._phase8_rows("ds-phase11", _sha("p8"), sources["phase8"])
    assert {row["applicabilityEvidence"]["genesisApplicability"] for row in phase8_rows} == {
        q.GENESIS_BOUND, q.GENESIS_NOT_APPLICABLE
    }
    market = q._market_context_rows(
        "ds-phase11", _sha("mc"), sources["market"], sources["market_manifest"]
    )[0]
    assert type(market["applicabilityEvidence"]["preEntryBindingEnabled"]) is bool
    assert q._SOURCE_ADAPTER_EXPECTATIONS[q.FAMILY_PHASE6_EXECUTION_SIMULATION]["optional"] is True


def test_a5_frozen_source_semantic_identity_matrix_fails_closed_on_missing_or_stale():
    sources = _sources()

    cases = []
    phase3 = copy.deepcopy(sources["phase3"])
    phase3[0]["labelDefinitionVersion"] = "stale"
    cases.append(lambda: q._phase3_rows("ds-phase11", _sha("p3"), phase3))

    trigger = copy.deepcopy(sources["triggers"])
    del trigger[0]["stateVersion"]
    cases.append(lambda: q._phase4_trigger_rows("ds-phase11", _sha("p4"), trigger))

    phase5 = copy.deepcopy(sources["phase5"])
    phase5[0]["policySpecHash"] = _sha("stale-policy")
    cases.append(lambda: q._phase5_rows("ds-phase11", _sha("p5"), phase5))

    q10_y = copy.deepcopy(sources["q10_outcomes"])
    q10_y[0]["labelDefinitionVersion"] = "stale"
    cases.append(lambda: q._q10_outcome_rows("ds-phase11", _sha("q10y"), q10_y))

    phase8 = copy.deepcopy(sources["phase8"])
    phase8[0]["bindingSpecHash"] = _sha("stale-binding")
    cases.append(lambda: q._phase8_rows("ds-phase11", _sha("p8"), phase8))

    for invoke in cases:
        with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_STALE_SOURCE_(SEMANTIC|SPEC)"):
            invoke()


@pytest.mark.parametrize("malformed_version", [1.0, 1, True, {}, []])
def test_a5_semantic_identity_is_not_string_coerced(malformed_version):
    sources = _sources()
    phase3 = copy.deepcopy(sources["phase3"])
    phase3[0]["labelDefinitionVersion"] = malformed_version
    with pytest.raises(q.Phase11QualityAttestationError, match="PHASE11_STALE_SOURCE_SEMANTIC"):
        q._phase3_rows("ds-phase11", _sha("p3"), phase3)
