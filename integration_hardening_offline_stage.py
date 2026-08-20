"""Test-only stage runner for POST_ENGINEERING_ALL_FLAGS_INTEGRATION_HARDENING.

Each invocation executes exactly one official production finalization segment in
a fresh Python process. No network, no real smoke/backtest/OOS/M3.
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import main
from api_quota import QUOTA_OBSERVE_ONLY, TELEMETRY_FULL_TRACE, RateLimitTelemetry
from artifact_catalog import (
    SEALABLE_JSONL_PATHS,
    logical_artifact_sha256,
    representation_conflicts,
    seal_completed_run_artifacts,
)
from post_entry_research.acquisition import FrozenMarketDataProvider
from post_entry_research.collector import run_post_entry_collection_pass
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.future_labels import run_canonical_lifecycle_outcome_pass
from post_entry_research.micro_integration import run_micro_reversal_research_pass
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.q10_reversal_native import Q10FiveMinuteSource, run_q10_reversal_native_artifacts
from post_entry_research.research_readiness import (
    load_and_validate_phase12_research_readiness,
    run_phase12_research_readiness,
)
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.universal_5m import run_universal_5m_artifacts
from test_post_entry_stage4 import thresholds
from test_post_engineering_all_flags_integration_hardening import (
    CUTOFF,
    ROOT,
    _offline_all_flags_observations,
    _synthetic_market_history,
    _write_offline_market_context,
)

MINUTE = 60_000


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def setup(run_dir: Path, fixture_5m: Path) -> None:
    raw_5m, raw_15m, raw_1h = _synthetic_market_history()
    fixture_5m.write_text(json.dumps(raw_5m, separators=(",", ":")), encoding="utf-8")
    observations = _offline_all_flags_observations(raw_15m, raw_1h)
    entry_price = float(observations[("TESTUSDT", CUTOFF)]["featureCore"]["analysisPrice"])
    repo = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
    repo.register_plan(build_lifecycle_plan("L1", "TESTUSDT", "LONG", CUTOFF, entry_price, DEFAULT_POST_ENTRY_CONFIG))
    state = PostEntryTrackerStateStore(run_dir / "post_entry_tracker_state.json")
    state.save(repo)
    result = run_post_entry_collection_pass(
        repository=repo,
        state_store=state,
        timeline=[],
        provider=FrozenMarketDataProvider(observations),
        run_dir=run_dir,
        scan_end_ms=CUTOFF,
        collection_as_of_ms=CUTOFF + 240 * MINUTE,
        thresholds=thresholds(),
        request_counts={},
    )
    assert result["writtenSnapshotCount"] == 17
    iso = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
    metadata = {
        "datasetId": "ALLFLAGS-OFFLINE",
        "runId": "allflags-offline",
        "datasetRole": "SMOKE_INTEGRITY_RERUN",
        "status": "FINALIZING",
        "effectiveFromUtc": iso(CUTOFF),
        "effectiveToUtc": iso(CUTOFF),
        "serverTimeAtRunUtc": iso(CUTOFF + 241 * MINUTE),
        "codeSourceHash": "a" * 64,
        "telemetryMode": "FULL_TRACE",
        "prod4EnforcementEnabled": False,
        "finalization": {"status": "FINALIZING", "stages": {}},
    }
    _write_json(run_dir / "run_metadata.json", metadata)


def universal_stage5_phase3(run_dir: Path, fixture_5m: Path) -> None:
    raw_5m = _read_json(fixture_5m)
    repo = PostEntryTrackerStateStore(run_dir / "post_entry_tracker_state.json").load()

    def provider(_symbol: str, start_ms: int, end_ms: int, _as_of_ms: int):
        return copy.deepcopy([r for r in raw_5m if int(r[0]) >= start_ms and int(r[0]) < end_ms])

    universal = run_universal_5m_artifacts(
        run_dir, repository=repo, provider=provider, as_of_time_ms=CUTOFF + 241 * MINUTE
    )
    assert universal["persistedRowCount"] == 49
    assert main.run_post_entry_stage5_artifacts(run_dir)["derivedRowCount"] == 17
    assert run_canonical_lifecycle_outcome_pass(run_dir=run_dir)["persistedRecordCount"] == 6
    _write_offline_market_context(run_dir)
    telemetry = RateLimitTelemetry(
        telemetry_mode=TELEMETRY_FULL_TRACE,
        quota_mode=QUOTA_OBSERVE_ONLY,
        run_id="allflags-offline",
    )
    telemetry.attach_run_directory(run_dir)
    trace = telemetry.begin_request("offline://fixture", "/none", {}, stage="OFFLINE_FIXTURE")
    telemetry.begin_attempt(trace, admission_wait=False)
    telemetry.record_attempt_result(trace, http_status=200, headers={}, latency_ms=0)
    telemetry.finish_request(trace)
    telemetry.finalize()
    assert (run_dir / "api_quota_telemetry.jsonl").exists()


def phase4(run_dir: Path) -> None:
    with patch.object(main, "get_v1_micro_1m_klines", side_effect=AssertionError("NETWORK_NOT_ALLOWED")):
        result = main.run_post_entry_phase4_v1_micro_artifacts(
            run_dir, as_of_time_ms=CUTOFF + 241 * MINUTE
        )
    assert result["microSummary"]["micro1mRequestCount"] == 0


def stage6_phase5(run_dir: Path) -> None:
    stage6 = main.run_post_entry_stage6_artifacts(run_dir, canonical_outcome_required=True)
    assert stage6["canonicalOutcomeSummary"]["apiRequestCount"] == 0
    phase5 = main.run_post_entry_phase5_v1_execution_labels(run_dir)
    assert phase5["apiRequestCount"] == 0


def q10(run_dir: Path) -> None:
    def trap(*_a, **_k):
        raise AssertionError("NETWORK_NOT_ALLOWED")

    source = Q10FiveMinuteSource(run_dir, trap)
    micro = run_micro_reversal_research_pass(
        timeline=[], run_dir=run_dir, provider=source,
        outcome_as_of_time_ms=CUTOFF + 241 * MINUTE,
    )
    assert sum(micro.values()) == 0
    result = run_q10_reversal_native_artifacts(
        run_dir, source=source, as_of_time_ms=CUTOFF + 241 * MINUTE
    )
    assert result["tailSummary"]["tail5mRequestCount"] == 0
    assert result["outcomeSummary"]["apiRequestCount"] == 0


def phase8(run_dir: Path) -> None:
    result = main.run_phase8_genesis_sr_provenance_artifacts(run_dir)
    assert result["persistedBindingCount"] == 83
    assert result["marketDataRequestCount"] == 0


def phase11(run_dir: Path) -> None:
    result = main.run_phase11_quality_missingness_attestation(run_dir)
    assert result["persistedAttestationCount"] == 192
    assert result["marketDataRequestCount"] == 0


def seal(run_dir: Path, seal_result: Path) -> None:
    before = {
        p: logical_artifact_sha256(run_dir / p)
        for p in SEALABLE_JSONL_PATHS
        if (run_dir / p).exists() or (run_dir / (p + ".zst")).exists()
    }
    result = seal_completed_run_artifacts(
        run_dir, precommit_validator=lambda: {"validatedPayloadReferenceCount": 0}
    )
    assert result["sealedArtifactCount"] == len(before)
    assert result["sealedCompressedBytes"] < result["sealedUncompressedBytes"]
    assert not representation_conflicts(run_dir)
    after = {p: logical_artifact_sha256(run_dir / p) for p in before}
    assert before == after
    _write_json(seal_result, result)

    metadata = _read_json(run_dir / "run_metadata.json")
    stages = (
        "POST_ENTRY_STAGE_4", "POST_ENTRY_UNIVERSAL_5M", "POST_ENTRY_STAGE_5",
        "POST_ENTRY_STAGE_6", "POST_ENTRY_V1_MICRO_1M", "POST_ENTRY_V1_EXECUTION_LABELS",
        "MICRO_REVERSAL", "Q10_REVERSAL_NATIVE", "GENESIS_SR_PROVENANCE",
        "QUALITY_MISSINGNESS_ATTESTATION",
    )
    metadata["status"] = "COMPLETED"
    metadata["finalization"] = {
        "status": "COMPLETED", "stages": {name: {"status": "COMPLETED"} for name in stages},
    }
    metadata["finalization"]["stages"]["PHASE_0_ARTIFACT_SEAL"] = {
        "status": "COMPLETED", "result": result,
    }
    _write_json(run_dir / "run_metadata.json", metadata)


def phase12(run_dir: Path, readiness_root: Path) -> None:
    summary = run_phase12_research_readiness(
        run_dir, output_root=readiness_root, project_root=ROOT
    )
    assert summary["readinessRowCount"] == 19
    assert summary["marketDataRequestCount"] == 0
    assert summary["sourcePrePostShaParity"] == "PASS"
    assert summary["profileVerdictCounts"]["ENGINEERING_INTEGRITY"] == {"READY": 1}
    rows, _summary, _manifest = load_and_validate_phase12_research_readiness(
        run_dir, output_root=readiness_root, project_root=ROOT
    )
    assert len(rows) == 19


def report(run_dir: Path, readiness_root: Path, seal_result: Path) -> None:
    summary = _read_json(readiness_root / "research_readiness" / "phase12_research_readiness_summary.json")
    seal_data = _read_json(seal_result)
    phase8_summary = _read_json(run_dir / "structural_provenance" / "genesis_sr_bindings_summary.json")
    phase11_summary = _read_json(run_dir / "quality_attestation" / "phase11_quality_attestation_summary.json")
    output = {
        "status": "PASS",
        "stage4Rows": 17,
        "universalRows": 49,
        "phase8Bindings": phase8_summary["persistedBindingCount"],
        "phase11Attestations": phase11_summary["persistedAttestationCount"],
        "phase12ReadinessRows": summary["readinessRowCount"],
        "marketDataRequestCount": summary["marketDataRequestCount"],
        "sealedArtifactCount": seal_data["sealedArtifactCount"],
        "sealedUncompressedBytes": seal_data["sealedUncompressedBytes"],
        "sealedCompressedBytes": seal_data["sealedCompressedBytes"],
        "plainSealedLogicalParity": True,
    }
    print(json.dumps(output, sort_keys=True, separators=(",", ":")))


def main_cli(argv: list[str]) -> None:
    if len(argv) < 3:
        raise SystemExit("usage: stage run_dir [extra]")
    stage = argv[1]
    run_dir = Path(argv[2])
    if stage == "setup":
        setup(run_dir, Path(argv[3]))
    elif stage == "universal":
        universal_stage5_phase3(run_dir, Path(argv[3]))
    elif stage == "phase4":
        phase4(run_dir)
    elif stage == "stage6":
        stage6_phase5(run_dir)
    elif stage == "q10":
        q10(run_dir)
    elif stage == "phase8":
        phase8(run_dir)
    elif stage == "phase11":
        phase11(run_dir)
    elif stage == "seal":
        seal(run_dir, Path(argv[3]))
    elif stage == "phase12":
        phase12(run_dir, Path(argv[3]))
    elif stage == "report":
        report(run_dir, Path(argv[3]), Path(argv[4]))
    else:
        raise SystemExit(f"unknown stage {stage}")


if __name__ == "__main__":
    main_cli(sys.argv)
