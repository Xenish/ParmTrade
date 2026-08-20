from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

import main
from api_quota import TELEMETRY_FULL_TRACE, TELEMETRY_SUMMARY, QUOTA_OBSERVE_ONLY, RateLimitTelemetry
from market_structure_projection import MARKET_STRUCTURE_FULL_HISTORY_SCOPE, MARKET_STRUCTURE_PROJECTION_VERSION
from market_structure_research.config import MarketStructureResearchConfig
from post_entry_research.collector import (
    OBSERVATION_POINT_IN_TIME_FETCH,
    _build_feature_row,
    validate_market_structure_raw_record,
    validate_post_entry_feature_record,
)
from post_entry_research.market_structure_snapshot import (
    MARKET_STRUCTURE_SUMMARY_VERSION,
    build_market_structure_raw_record,
    build_post_entry_market_structure_summary,
)
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.scheduler import get_due_snapshot_obligations
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.target_aware_structure import (
    TARGET_AWARE_STRUCTURE_VERSION,
    build_target_aware_structure,
    validate_target_aware_structure,
)
from post_entry_research import structural_provenance as sp
from post_entry_research import q10_reversal_native as q10
from post_entry_research.profit_management import micro_burst
from post_entry_research.profit_management.micro_burst import build_v1_micro_rows
from post_entry_research.policy_simulator import models as policy_models
from post_entry_research import derived
from test_post_entry_stage4 import observation, thresholds
from test_q10_reversal_native import build as build_q10_fixture
from test_v1_micro_1m import micro_inputs
from test_structural_provenance_phase8 import _causal_target_aware_shadow

ROOT = Path(__file__).resolve().parent
KOMA = ROOT / "validation_data" / "KOMAUSDT_2026-07-27_2026-08-10"
CUTOFF = 1_786_320_000_000
SYMBOL = "KOMAUSDT"
LIFECYCLE = "ALLFLAGS-L1"


def _load(name: str):
    return json.loads((KOMA / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=16)
def _shadow_for_flags(bits: tuple[bool, bool, bool, bool, bool]):
    candles_15m = _load("KOMAUSDT_binance_futures_15m_raw.json")
    candles_1h = _load("KOMAUSDT_binance_futures_1h_raw.json")
    price = float(candles_15m[-1][4])
    cfg = MarketStructureResearchConfig(
        historical_structure_context_enabled=bits[0],
        macro_structure_memory_enabled=bits[1],
        role_lifecycle_research_enabled=bits[2],
        shadow_directional_v2_enabled=bits[3],
        historical_level_registry_enabled=bits[4],
    )
    return main.build_market_structure_shadow_from_history(
        candles_15m,
        candles_1h,
        CUTOFF,
        price,
        history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        research_config=cfg,
    )


@lru_cache(maxsize=1)
def _all_on_shadow():
    return _shadow_for_flags((True, True, True, True, True))


def _walk_paths(value, path="$"):
    out = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            out.append((child_path, str(key), child))
            out.extend(_walk_paths(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            child_path = f"{path}[{index}]"
            out.extend(_walk_paths(child, child_path))
    return out


def _path_set(value):
    return {path for path, _key, _child in _walk_paths(value)}


def _entry_obligation(entry_price: float):
    repo = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
    repo.register_plan(build_lifecycle_plan(
        LIFECYCLE, SYMBOL, "LONG", CUTOFF, float(entry_price), DEFAULT_POST_ENTRY_CONFIG
    ))
    obligations = get_due_snapshot_obligations(repo, CUTOFF)
    assert len(obligations) == 1
    assert obligations[0].identity.is_entry_snapshot is True
    return obligations[0]


def _non_entry_obligation(entry_price: float):
    repo = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
    repo.register_plan(build_lifecycle_plan(
        LIFECYCLE + "-N", SYMBOL, "LONG", CUTOFF, float(entry_price), DEFAULT_POST_ENTRY_CONFIG
    ))
    obligations = get_due_snapshot_obligations(repo, CUTOFF + 15 * 60_000)
    assert len(obligations) >= 2
    result = obligations[1]
    assert result.identity.is_entry_snapshot is False
    return result


def _real_stage4_row(*, entry: bool, partial: bool = False, shadow=None):
    price = float(_load("KOMAUSDT_binance_futures_15m_raw.json")[-1][4])
    obligation = _entry_obligation(price) if entry else _non_entry_obligation(price)
    if shadow is None:
        candles_15m_all = _load("KOMAUSDT_binance_futures_15m_raw.json")
        candles_1h_all = _load("KOMAUSDT_binance_futures_1h_raw.json")
        candles_15m = [row for row in candles_15m_all if int(row[6]) < obligation.analysis_time_ms]
        candles_1h = [row for row in candles_1h_all if int(row[6]) < obligation.analysis_time_ms]
        if obligation.analysis_time_ms > CUTOFF and max(int(row[6]) + 1 for row in candles_15m) < obligation.analysis_time_ms:
            # Deterministic, already-closed 15m continuation solely for the non-entry fixture.
            prev = candles_15m[-1]
            px = float(prev[4])
            open_ms = CUTOFF
            candles_15m.append([
                open_ms, str(px), str(px + 0.01), str(px - 0.01), str(px),
                str(prev[5]), open_ms + 900_000 - 1, str(prev[7]),
                str(prev[8]), str(prev[9]), str(prev[10]),
            ])
        reference_price = float(candles_15m[-1][4])
        shadow = main.build_market_structure_shadow_from_history(
            candles_15m, candles_1h, obligation.analysis_time_ms, reference_price,
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
            research_config=MarketStructureResearchConfig(),
        )
    else:
        shadow = copy.deepcopy(shadow)
    obs = observation(SYMBOL, obligation.analysis_time_ms, partial=partial, market_structure=shadow)
    # Match the real Stage4 obligation identity while keeping the feature fixture deterministic.
    core = obs["featureCore"]
    core["analysisTimeMs"] = obligation.analysis_time_ms
    core["analysisPrice"] = float(obligation.entry_price)
    core["currentPrice"] = float(obligation.entry_price)
    core["signalCandleOpenTime"] = obligation.analysis_time_ms - 900_000
    core["signalCandleCloseTime"] = obligation.analysis_time_ms - 1
    obs["latestClosed15mBar"]["openTimeMs"] = obligation.analysis_time_ms - 900_000
    obs["latestClosed15mBar"]["closeTimeMs"] = obligation.analysis_time_ms - 1
    px = float(obligation.entry_price)
    high = px * 1.001
    low = px * 0.999
    obs["latestClosed15mBar"].update({
        "open": px, "high": high, "low": low, "close": px,
    })
    core.update({
        "latestOpen": px, "latestHigh": high, "latestLow": low, "latestClose": px,
        "candleRange": high - low, "upperWickRatio": 0.5, "lowerWickRatio": 0.5,
        "closeLocation": 0.5,
    })
    obs["marketStructureConfigHash"] = main.MARKET_STRUCTURE_CONFIG.config_hash()
    row, raw = _build_feature_row(
        obligation,
        obs,
        observation_source=OBSERVATION_POINT_IN_TIME_FETCH,
        thresholds=thresholds(),
    )
    validate_post_entry_feature_record(row)
    if raw is not None:
        validate_market_structure_raw_record(raw)
    return row, raw


def test_version_representation_entry_matrix_real_current_producer():
    entry_row, entry_raw = _real_stage4_row(entry=True)
    non_entry_row, non_entry_raw = _real_stage4_row(entry=False)
    assert entry_raw is not None and non_entry_raw is not None
    assert entry_raw["data"]["projectionVersion"] == f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry"
    assert non_entry_raw["data"]["projectionVersion"] == MARKET_STRUCTURE_PROJECTION_VERSION
    assert entry_row["marketStructureSummary"]["summaryVersion"] == MARKET_STRUCTURE_SUMMARY_VERSION

    entry_identity = sp._validate_current_sr_identity(
        entry_raw, entry_row["marketStructureSummary"], is_entry_snapshot=True,
    )
    non_entry_identity = sp._validate_current_sr_identity(
        non_entry_raw, non_entry_row["marketStructureSummary"], is_entry_snapshot=False,
    )
    assert entry_identity["projectionVersion"] == MARKET_STRUCTURE_PROJECTION_VERSION
    assert non_entry_identity["projectionVersion"] == MARKET_STRUCTURE_PROJECTION_VERSION

    for bad in (
        "2.7-shadow+anything",
        "2.7-shadow+entry-telemetry-extra",
        "2.6-shadow",
        "2.8-shadow",
    ):
        tampered = copy.deepcopy(entry_raw)
        tampered["data"]["projectionVersion"] = bad
        with pytest.raises(sp.StructuralProvenanceError):
            sp._validate_current_sr_identity(
                tampered, entry_row["marketStructureSummary"], is_entry_snapshot=True,
            )

    with pytest.raises(sp.StructuralProvenanceError):
        sp._validate_current_sr_identity(
            entry_raw, entry_row["marketStructureSummary"], is_entry_snapshot=False,
        )


def test_entry_non_entry_partial_unavailable_stage4_matrix():
    entry, entry_raw = _real_stage4_row(entry=True)
    non_entry, non_entry_raw = _real_stage4_row(entry=False)
    partial, partial_raw = _real_stage4_row(entry=True, partial=True)
    unavailable_shadow = {
        "marketStructure": None,
        "marketStructureStatus": "UNAVAILABLE",
        "marketStructureQualityReasons": ["TEST_UNAVAILABLE"],
        "marketStructureError": None,
    }
    unavailable, unavailable_raw = _real_stage4_row(entry=True, shadow=unavailable_shadow)

    assert entry["isEntrySnapshot"] is True
    assert non_entry["isEntrySnapshot"] is False
    assert partial["dataQuality"] == "PARTIAL"
    assert unavailable["marketStructureSummary"]["status"] == "UNAVAILABLE"
    assert unavailable_raw is None
    assert partial_raw is not None
    assert entry_raw["data"]["projectionVersion"].endswith("+entry-telemetry")
    assert non_entry_raw["data"]["projectionVersion"] == MARKET_STRUCTURE_PROJECTION_VERSION

    # Phase8 current-source identity accepts all legitimate current Stage4 representations.
    for row, raw in ((entry, entry_raw), (non_entry, non_entry_raw), (partial, partial_raw), (unavailable, unavailable_raw)):
        identity = sp._validate_current_sr_identity(
            raw, row["marketStructureSummary"], is_entry_snapshot=row["isEntrySnapshot"],
        )
        if raw is None:
            assert identity["projectionVersion"] is None
        else:
            assert identity["projectionVersion"] == MARKET_STRUCTURE_PROJECTION_VERSION


def test_five_research_flag_matrix_has_no_missing_source_masquerading_as_flag_off():
    vectors = [
        (False, False, False, False, False),
        (True, True, True, True, True),
        (True, False, False, False, False),
        (False, True, False, False, False),
        (False, False, True, False, False),
        (False, False, False, True, False),
        (False, False, False, False, True),
        # dependency-relevant combinations
        (True, True, False, False, True),
        (False, False, True, True, False),
    ]
    names = (
        "HISTORICAL_STRUCTURE_CONTEXT_ENABLED",
        "MACRO_STRUCTURE_MEMORY_ENABLED",
        "ROLE_LIFECYCLE_RESEARCH_ENABLED",
        "SHADOW_DIRECTIONAL_V2_ENABLED",
        "HISTORICAL_LEVEL_REGISTRY_ENABLED",
    )
    for bits in vectors:
        shadow = _shadow_for_flags(bits)
        assert shadow["marketStructureStatus"] in {"AVAILABLE", "PARTIAL"}
        assert "marketStructureRolePolicy" in shadow  # frozen OBSERVE telemetry is decision-neutral/always collected
        cfg_any = any(bits)
        if cfg_any:
            research = shadow.get("marketStructureResearch")
            assert research is not None
            assert research["marketStructureResearchVersion"] == "1.1-shadow"
            assert research["featureFlags"] == dict(zip(names, bits))
            registry = research["historicalLevelRegistry"]
            if bits[4]:
                assert registry["status"] in {"AVAILABLE", "PARTIAL"}
            else:
                assert registry == {
                    "registryVersion": "1.0",
                    "status": "DISABLED",
                    "decisionImpact": "SHADOW_ONLY",
                    "productionConsumersAllowed": False,
                }
        else:
            assert shadow.get("marketStructureResearch") is None
        # Disabled research is represented by absence of the research projection, not by degrading core structure.
        if not cfg_any:
            assert shadow["marketStructureStatus"] == "AVAILABLE"


def test_full_trace_adds_only_trace_artifact_not_market_structure_semantics(tmp_path):
    # FULL_TRACE is quota observability. It must not alter structural producer semantics.
    summary_telemetry = RateLimitTelemetry(
        telemetry_mode=TELEMETRY_SUMMARY, quota_mode=QUOTA_OBSERVE_ONLY, run_id="summary"
    )
    full_telemetry = RateLimitTelemetry(
        telemetry_mode=TELEMETRY_FULL_TRACE, quota_mode=QUOTA_OBSERVE_ONLY, run_id="full"
    )
    for telemetry in (summary_telemetry, full_telemetry):
        trace = telemetry.begin_request(
            "https://fapi.binance.com", "/fapi/v1/time", {}, stage="OFFLINE_FIXTURE"
        )
        telemetry.begin_attempt(trace, admission_wait=False)
        telemetry.record_attempt_result(trace, http_status=200, headers={}, latency_ms=1)
        telemetry.finish_request(trace)
    full_dir = tmp_path / "full"
    summary_dir = tmp_path / "summary"
    full_telemetry.attach_run_directory(full_dir)
    summary_telemetry.attach_run_directory(summary_dir)
    full_telemetry.finalize()
    summary_telemetry.finalize()
    assert (full_dir / "api_quota_telemetry.jsonl").exists()
    assert not (summary_dir / "api_quota_telemetry.jsonl").exists()

    shadow = _all_on_shadow()
    normal = build_market_structure_raw_record(
        symbol=SYMBOL, analysis_time_ms=CUTOFF, shadow=shadow,
        config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(), include_telemetry=False,
    )
    enriched = build_market_structure_raw_record(
        symbol=SYMBOL, analysis_time_ms=CUTOFF, shadow=shadow,
        config_hash=main.MARKET_STRUCTURE_CONFIG.config_hash(), include_telemetry=True,
    )
    assert normal is not None and enriched is not None
    assert normal["data"]["summary"]["summaryVersion"] == enriched["data"]["summary"]["summaryVersion"]
    assert enriched["data"]["projectionVersion"] == normal["data"]["projectionVersion"] + "+entry-telemetry"
    added = _path_set(enriched["data"]["summary"]) - _path_set(normal["data"]["summary"])
    assert added
    assert all(".telemetry" in path for path in added)


def test_target_aware_full_shape_current_fields_and_future_guard_collision_zero():
    shadow = _all_on_shadow()
    entry_price = float(_load("KOMAUSDT_binance_futures_15m_raw.json")[-1][4])
    target = build_target_aware_structure(shadow, entry_price=entry_price, direction="LONG")
    assert target is not None
    assert target["version"] == TARGET_AWARE_STRUCTURE_VERSION
    validate_target_aware_structure(target, entry_price=entry_price, direction="LONG")

    projected = {
        "structural": {
            "targetAware": {
                "tp2": {"payload": copy.deepcopy(target["targets"]["2pct"])},
                "tp3": {"payload": copy.deepcopy(target["targets"]["3pct"])},
            }
        }
    }
    assert sp._forbidden_paths(projected) == []

    legitimate_remaining = []
    for path, key, _value in _walk_paths(projected):
        if key.startswith("remaining"):
            legitimate_remaining.append(path)
            assert sp._is_allowed_causal_remaining_geometry_path(path)
            assert key in {
                "remainingLower", "remainingUpper", "remainingDistancePct", "remainingDistanceAtr"
            }
    assert legitimate_remaining, "real target-aware fixture must exercise remaining causal geometry"

    negative_paths = {
        "remainingTrackedPath": [],
        "remainingLongMfePct": 1.0,
        "remainingLongMaePct": 1.0,
        "remainingShortMfePct": 1.0,
        "remainingFromV1Decision": {},
        "remainingExcursion": 1.0,
    }
    for field, value in negative_paths.items():
        bad = copy.deepcopy(projected)
        bad["structural"][field] = value
        assert sp._forbidden_paths(bad)

    for field in ("remainingLongMfePct", "remainingFuturePeak"):
        bad = copy.deepcopy(projected)
        fvg = bad["structural"]["targetAware"]["tp2"]["payload"].get("bearishFvg")
        if fvg and fvg.get("levels"):
            fvg["levels"][0][field] = 123
            assert sp._forbidden_paths(bad)


def test_target_aware_liquidity_void_remaining_geometry_paths_are_bounded():
    # The synthetic causal source exercises the alternate allowed level context even when
    # the real KOMA source has no current void with remaining geometry.
    shadow = _causal_target_aware_shadow()
    target = build_target_aware_structure(shadow, entry_price=100.0, direction="LONG")
    assert target is not None
    projected = {
        "structural": {
            "targetAware": {
                "tp2": {"payload": copy.deepcopy(target["targets"]["2pct"])},
                "tp3": {"payload": copy.deepcopy(target["targets"]["3pct"])},
            }
        }
    }
    assert sp._forbidden_paths(projected) == []
    void_remaining = [
        path for path, key, _ in _walk_paths(projected)
        if ".bearishLiquidityVoid.levels[" in path and key.startswith("remaining")
    ]
    assert void_remaining
    assert all(sp._is_allowed_causal_remaining_geometry_path(path) for path in void_remaining)


def test_recursive_guard_current_causal_rows_have_zero_false_positive_collisions():
    # Q10: current real builder output must pass its own recursive guard.
    q10_row = build_q10_fixture(trigger=False)
    assert q10._forbidden_paths(q10_row) == ()

    # Stage4 current feature row includes target-aware structure and entry telemetry ref,
    # yet causal feature namespaces must not collide with policy/derived guard families.
    stage4, _raw = _real_stage4_row(entry=True)
    assert not any(derived._is_forbidden_derived_key(key) for key in stage4["features"])
    # PolicyObservation consumes the entire Stage4 feature namespace; legitimate current
    # target-aware remaining geometry is therefore a real consumer collision and is
    # allowed only at exact target/FVG/void level paths.
    wrapped_stage4 = {"stage4": {"features": copy.deepcopy(stage4["features"])}}
    assert policy_models.find_policy_observation_leakage(wrapped_stage4) == ()
    bad_policy = copy.deepcopy(wrapped_stage4)
    bad_policy["stage4"]["features"]["targetAwareStructure"]["targets"]["2pct"]["remainingFuturePath"] = []
    assert policy_models.find_policy_observation_leakage(bad_policy)
    bad_policy2 = copy.deepcopy(wrapped_stage4)
    level = bad_policy2["stage4"]["features"]["targetAwareStructure"]["targets"]["2pct"]["bearishFvg"]["levels"][0]
    level["remainingLongMfePct"] = 99
    assert policy_models.find_policy_observation_leakage(bad_policy2)

    # Structural current projection is covered by its path-aware exception test above.
    structural = {
        "structural": {
            "targetAware": {
                "tp2": {"payload": copy.deepcopy(stage4["features"]["targetAwareStructure"]["targets"]["2pct"])},
                "tp3": {"payload": copy.deepcopy(stage4["features"]["targetAwareStructure"]["targets"]["3pct"])},
            }
        }
    }
    assert sp._forbidden_paths(structural) == []




def test_policy_observation_real_stage4_stage5_target_geometry_compatibility():
    from post_entry_research.derived import build_post_entry_derived_rows
    entry, raw0 = _real_stage4_row(entry=True)
    non_entry, raw1 = _real_stage4_row(entry=False)
    raw_by_ref = {
        raw["marketStructureRef"]: raw for raw in (raw0, raw1) if raw is not None
    }
    stage5 = build_post_entry_derived_rows(
        [entry, non_entry], raw_by_ref, phase_adapter=None
    )
    assert len(stage5) == 2
    for feature, derived_row in zip((entry, non_entry), stage5):
        obs = policy_models.PolicyObservation.from_source_rows(feature, derived_row)
        assert obs.lifecycle_id == feature["lifecycleId"]

    bad = copy.deepcopy(entry)
    level = bad["features"]["targetAwareStructure"]["targets"]["2pct"]["bearishFvg"]["levels"][0]
    level["remainingFuturePeak"] = 999.0
    with pytest.raises(ValueError, match="future-label leakage"):
        policy_models.PolicyObservation.from_source_rows(bad, stage5[0])


def test_v1_micro_current_producer_has_no_recursive_guard_collision():
    triggers, stage5, universal, market_context, provider = micro_inputs()
    rows, summary = build_v1_micro_rows(
        trigger_rows=triggers, stage5_rows=stage5, universal_rows=universal,
        market_context_rows=market_context, provider=provider,
        as_of_time_ms=triggers[0]["v1FirstTouchAnalysisTimeMs"] + 15 * 60_000,
        source_stage5_sha="a" * 64, source_trigger_sha="b" * 64,
        source_universal_sha="c" * 64,
    )
    assert len(rows) == 15
    assert all(micro_burst._forbidden_paths(row) == () for row in rows)
    assert summary["requestCount"] == 1

def test_quality_missingness_native_distinctions_are_preserved_at_stage4_and_q10():
    complete, _ = _real_stage4_row(entry=True)
    partial, _ = _real_stage4_row(entry=True, partial=True)
    unavailable_shadow = {
        "marketStructure": None,
        "marketStructureStatus": "UNAVAILABLE",
        "marketStructureQualityReasons": ["TEST_UNAVAILABLE"],
        "marketStructureError": None,
    }
    unavailable, _ = _real_stage4_row(entry=True, shadow=unavailable_shadow)
    assert complete["dataQuality"] == "COMPLETE"
    assert partial["dataQuality"] == "PARTIAL"
    assert complete["features"]["spotDataQuality"] == "NOT_APPLICABLE"
    assert unavailable["marketStructureSummary"]["status"] == "UNAVAILABLE"
    assert unavailable["marketStructureSummary"]["status"] != "AVAILABLE"

    qrow = build_q10_fixture(trigger=False)
    qmissing = build_q10_fixture(missing=11_100_000)
    assert qrow["frontRun"]["status"] == q10.NOT_TRIGGERED
    assert qrow["frontRun"]["quality"] == q10.COMPLETE
    assert qmissing["frontRun"]["status"] == q10.NOT_EVALUABLE
    assert qmissing["frontRun"]["quality"] == q10.PARTIAL


def test_source_bound_identity_fields_have_no_runtime_backfill_patterns():
    # Regression sweep for the class: missing persisted provenance -> current runtime constant.
    files = {
        "phase8": (ROOT / "post_entry_research" / "structural_provenance.py").read_text(encoding="utf-8"),
        "phase11": (ROOT / "post_entry_research" / "quality_attestation.py").read_text(encoding="utf-8"),
        "phase12": (ROOT / "post_entry_research" / "research_readiness.py").read_text(encoding="utf-8"),
    }
    # High-value source identities must not use source.get(field, CURRENT_CONSTANT) or `or CURRENT_CONSTANT`.
    high_value = (
        "projectionVersion", "summaryVersion", "roleLifecycleKernelVersion",
        "roleLifecycleKernelSemanticManifestHash", "geometricSupportSelectorVersion",
        "geometricSupportSelectorSemanticManifestHash", "rolePolicyVersion",
        "rolePolicySemanticManifestHash", "bindingDefinitionVersion", "bindingSpecHash",
        "labelDefinitionVersion", "stateVersion", "stateSpecHash", "policySpecHash",
    )
    for filename, text in files.items():
        for field in high_value:
            pattern = re.compile(rf"\.get\(\s*[\"']{re.escape(field)}[\"']\s*,\s*[A-Z][A-Z0-9_]+")
            assert not pattern.search(text), f"{filename} runtime default backfill for {field}"


def test_version_constants_and_phase11_adapter_expectations_are_current():
    from post_entry_research import quality_attestation as qa
    from post_entry_research.version import POST_ENTRY_SCHEMA_VERSION, POST_ENTRY_ENGINE_VERSION
    from post_entry_research.derived_config import POST_ENTRY_DERIVED_SCHEMA_VERSION, POST_ENTRY_DERIVED_ENGINE_VERSION
    from post_entry_research.universal_5m import UNIVERSAL_5M_SCHEMA_VERSION, UNIVERSAL_5M_ENGINE_VERSION
    from post_entry_research.future_label_config import (
        CANONICAL_OUTCOME_SCHEMA_VERSION, CANONICAL_OUTCOME_ENGINE_VERSION,
        CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION,
    )
    from post_entry_research.profit_management.v1_state import V1_STATE_VERSION, V1_STATE_SPEC_HASH
    from post_entry_research.profit_management.micro_labels import LABEL_DEFINITION_VERSION, POLICY_SPEC_HASH

    expected = qa._SOURCE_ADAPTER_EXPECTATIONS
    assert expected[qa.FAMILY_STAGE4]["schemaVersions"] == [POST_ENTRY_SCHEMA_VERSION]
    assert expected[qa.FAMILY_STAGE4]["engineVersions"] == [POST_ENTRY_ENGINE_VERSION]
    assert expected[qa.FAMILY_STAGE5]["schemaVersions"] == [POST_ENTRY_DERIVED_SCHEMA_VERSION]
    assert expected[qa.FAMILY_STAGE5]["engineVersions"] == [POST_ENTRY_DERIVED_ENGINE_VERSION]
    assert expected[qa.FAMILY_UNIVERSAL5M]["schemaVersions"] == [UNIVERSAL_5M_SCHEMA_VERSION]
    assert expected[qa.FAMILY_UNIVERSAL5M]["engineVersions"] == [UNIVERSAL_5M_ENGINE_VERSION]
    assert expected[qa.FAMILY_PHASE3_OUTCOME]["schemaVersions"] == [CANONICAL_OUTCOME_SCHEMA_VERSION]
    assert expected[qa.FAMILY_PHASE3_OUTCOME]["engineVersions"] == [CANONICAL_OUTCOME_ENGINE_VERSION]
    assert expected[qa.FAMILY_PHASE3_OUTCOME]["semanticVersions"] == [CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION]
    assert expected[qa.FAMILY_PHASE4_V1_TRIGGER]["semanticVersions"] == [V1_STATE_VERSION]
    assert expected[qa.FAMILY_PHASE4_V1_TRIGGER]["specHashes"] == [V1_STATE_SPEC_HASH]
    assert expected[qa.FAMILY_PHASE5_EXECUTION_LABEL]["semanticVersions"] == [LABEL_DEFINITION_VERSION]
    assert expected[qa.FAMILY_PHASE5_EXECUTION_LABEL]["specHashes"] == [POLICY_SPEC_HASH]
    assert expected[qa.FAMILY_PHASE8_STRUCTURAL]["semanticVersions"] == [sp.STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION]
    assert expected[qa.FAMILY_PHASE8_STRUCTURAL]["specHashes"] == [sp.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH]

    from post_entry_research.policy_simulator.config import (
        POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION,
        POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION,
    )
    from post_entry_research.q10_reversal_native import (
        Q10_CAUSAL_SCHEMA_VERSION, Q10_CAUSAL_ENGINE_VERSION,
        Q10_OUTCOME_SCHEMA_VERSION, Q10_OUTCOME_ENGINE_VERSION, Q10_OUTCOME_LABEL_DEFINITION_VERSION,
    )
    from market_breadth import CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION, CANONICAL_MARKET_CONTEXT_ENGINE_VERSION
    from post_entry_research import research_readiness as rr
    from artifact_catalog import (
        ARTIFACT_CATALOG_IMPLEMENTATION_VERSION, ARTIFACT_MANIFEST_SCHEMA_VERSION,
        ARTIFACT_SIZE_REPORT_SCHEMA_VERSION, ARTIFACT_LAYOUT_VERSION, ARTIFACT_CODEC_VERSION_CONSTRAINT,
    )
    from market_structure.role_lifecycle_kernel import (
        ROLE_LIFECYCLE_KERNEL_VERSION, ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        GEOMETRIC_SUPPORT_SELECTOR_VERSION, GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
    )
    from role_policy.episodes import ROLE_POLICY_OBSERVATION_SCHEMA_VERSION
    from role_policy.policy import POLICY_VERSION as ROLE_POLICY_VERSION
    from role_policy.manifest import ROLE_POLICY_OBSERVE_MANIFEST_HASH

    assert expected[qa.FAMILY_PHASE6_EXECUTION_SIMULATION]["schemaVersions"] == [
        POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION,
    ]
    assert expected[qa.FAMILY_PHASE6_EXECUTION_SIMULATION]["engineVersions"] == [
        POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION,
    ]
    assert expected[qa.FAMILY_Q10_CAUSAL]["schemaVersions"] == [Q10_CAUSAL_SCHEMA_VERSION]
    assert expected[qa.FAMILY_Q10_CAUSAL]["engineVersions"] == [Q10_CAUSAL_ENGINE_VERSION]
    assert expected[qa.FAMILY_Q10_OUTCOME]["schemaVersions"] == [Q10_OUTCOME_SCHEMA_VERSION]
    assert expected[qa.FAMILY_Q10_OUTCOME]["engineVersions"] == [Q10_OUTCOME_ENGINE_VERSION]
    assert expected[qa.FAMILY_Q10_OUTCOME]["semanticVersions"] == [Q10_OUTCOME_LABEL_DEFINITION_VERSION]
    assert expected[qa.FAMILY_MARKET_CONTEXT]["schemaVersions"] == [CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION]
    assert expected[qa.FAMILY_MARKET_CONTEXT]["engineVersions"] == [CANONICAL_MARKET_CONTEXT_ENGINE_VERSION]

    assert rr._PHASE12_SEMANTIC_MANIFEST["phase11SpecHash"] == qa.PHASE11_QUALITY_CONTRACT_SPEC_HASH
    assert rr._PHASE12_SEMANTIC_MANIFEST["phase8BindingSpecHash"] == sp.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH
    assert rr.PHASE12_READINESS_SCHEMA_VERSION == "1.0"
    assert rr.PHASE12_READINESS_CONTRACT_VERSION == "1.0"
    assert rr.M3_EVIDENCE_SCHEMA_VERSION == "1.1"

    assert ARTIFACT_CATALOG_IMPLEMENTATION_VERSION == "1.1.6"
    assert ARTIFACT_MANIFEST_SCHEMA_VERSION == "1.0"
    assert ARTIFACT_SIZE_REPORT_SCHEMA_VERSION == "1.0"
    assert ARTIFACT_LAYOUT_VERSION == "1.1"
    assert ARTIFACT_CODEC_VERSION_CONSTRAINT == ">=0.23,<1"

    assert ROLE_POLICY_OBSERVATION_SCHEMA_VERSION == "role-policy-observation-v1.1.0"
    assert ROLE_LIFECYCLE_KERNEL_VERSION == "1.0.0-observe"
    assert len(ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH) == 64
    assert GEOMETRIC_SUPPORT_SELECTOR_VERSION == "SIGNED_DOWNSIDE_SUPPORT_V3_PARAMETRIC_COUNT"
    assert len(GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH) == 64
    assert ROLE_POLICY_VERSION == "role-lifecycle-policy-observe-v1.1"
    assert len(ROLE_POLICY_OBSERVE_MANIFEST_HASH) == 64




def _synthetic_market_history():
    minute = 60_000
    interval_5m = 5 * minute
    interval_15m = 15 * minute
    interval_1h = 60 * minute
    start = CUTOFF - 800 * interval_15m
    end = CUTOFF + 240 * minute
    raw_5m = []
    close = 100.0
    index = 0
    current = start
    while current < end:
        open_price = close
        close = open_price + 0.02 * math.sin(index / 7.0) + 0.003
        high = max(open_price, close) + 0.08
        low = min(open_price, close) - 0.08
        raw_5m.append([
            current, str(open_price), str(high), str(low), str(close), "10",
            current + interval_5m - 1, "1000", "10", "5", "500", "0",
        ])
        index += 1
        current += interval_5m

    def aggregate(interval_ms):
        group_size = interval_ms // interval_5m
        output = []
        for offset in range(0, len(raw_5m) - group_size + 1, group_size):
            group = raw_5m[offset:offset + group_size]
            open_ms = int(group[0][0])
            output.append([
                open_ms,
                str(float(group[0][1])),
                str(max(float(row[2]) for row in group)),
                str(min(float(row[3]) for row in group)),
                str(float(group[-1][4])),
                str(sum(float(row[5]) for row in group)),
                open_ms + interval_ms - 1,
                str(sum(float(row[7]) for row in group)),
                str(sum(int(row[8]) for row in group)),
                str(sum(float(row[9]) for row in group)),
                str(sum(float(row[10]) for row in group)),
                "0",
            ])
        return output

    return raw_5m, aggregate(interval_15m), aggregate(interval_1h)


def _offline_all_flags_observations(raw_15m, raw_1h):
    cfg = MarketStructureResearchConfig(
        historical_structure_context_enabled=True,
        macro_structure_memory_enabled=True,
        role_lifecycle_research_enabled=True,
        shadow_directional_v2_enabled=True,
        historical_level_registry_enabled=True,
    )
    result = {}
    for index in range(17):
        analysis_time = CUTOFF + index * 15 * 60_000
        candles_15m = [row for row in raw_15m if int(row[6]) < analysis_time]
        candles_1h = [row for row in raw_1h if int(row[6]) < analysis_time]
        latest = candles_15m[-1]
        price = float(latest[4])
        shadow = main.build_market_structure_shadow_from_history(
            candles_15m, candles_1h, analysis_time, price,
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
            research_config=cfg,
        )
        assert shadow["marketStructureStatus"] == "AVAILABLE"
        assert shadow.get("marketStructureResearch") is not None
        obs = observation("TESTUSDT", analysis_time, market_structure=shadow)
        core = obs["featureCore"]
        core.update({
            "analysisTimeMs": analysis_time,
            "analysisPrice": price,
            "currentPrice": price,
            "signalCandleOpenTime": int(latest[0]),
            "signalCandleCloseTime": int(latest[6]),
        })
        latest_bar = {
            "openTimeMs": int(latest[0]), "closeTimeMs": int(latest[6]),
            "open": float(latest[1]), "high": float(latest[2]),
            "low": float(latest[3]), "close": float(latest[4]),
            "volume": float(latest[5]), "quoteVolume": float(latest[7]),
        }
        obs["latestClosed15mBar"].update(latest_bar)
        candle_range = latest_bar["high"] - latest_bar["low"]
        core.update({
            "latestOpen": latest_bar["open"], "latestHigh": latest_bar["high"],
            "latestLow": latest_bar["low"], "latestClose": latest_bar["close"],
            "candleRange": candle_range,
            "upperWickRatio": (
                (latest_bar["high"] - max(latest_bar["open"], latest_bar["close"])) / candle_range
            ),
            "lowerWickRatio": (
                (min(latest_bar["open"], latest_bar["close"]) - latest_bar["low"]) / candle_range
            ),
            "closeLocation": (latest_bar["close"] - latest_bar["low"]) / candle_range,
        })
        result[("TESTUSDT", analysis_time)] = obs
    return result


def _write_offline_market_context(run_dir: Path):
    import market_breadth
    fixture = json.loads((ROOT / "fixtures" / "canonical_market_context_v1.json").read_text(encoding="utf-8"))
    shift = CUTOFF - max(int(row["effectiveTimeMs"]) for row in fixture["rows"])
    source_rows = []
    for row in copy.deepcopy(fixture["rows"]):
        for field in (
            "effectiveTimeMs", "featureCutoffTimeMs",
            "latestClosed15mCloseTimeMs", "openInterestTimestampMs",
        ):
            if row.get(field) is not None:
                row[field] = int(row[field]) + shift
        source_rows.append(row)
    scanner = {
        int(key) + shift: copy.deepcopy(value)
        for key, value in fixture["scannerSummaries"].items()
    }
    rows = market_breadth.build_market_context_summary(
        source_rows, dataset_id="ALLFLAGS-OFFLINE", scanner_point_summaries=scanner,
    )
    target = run_dir / "research_market_context" / "market_context_summary.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
    )
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    manifest = {
        "status": "COMPLETE",
        "canonicalMarketContextSchemaVersion": market_breadth.CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
        "canonicalMarketContextEngineVersion": market_breadth.CANONICAL_MARKET_CONTEXT_ENGINE_VERSION,
        "marketContextSummarySha256": digest,
        "preEntryBindingEnabled": False,
        "preEntryContextVersion": None,
        "marketContextRequestCount": 0,
        "cacheHitCount": 0,
        "cacheMissCount": 0,
    }
    (target.parent / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8",
    )


def test_phase11_phase8_pointer_binding_shape_is_native_and_not_repaired():
    from post_entry_research import quality_attestation as qa
    source = {
        "bindingRecordId": "bind-pointer",
        "featureCutoffTimeMs": CUTOFF,
        "schemaVersion": sp.STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
        "engineVersion": sp.STRUCTURAL_PROVENANCE_ENGINE_VERSION,
        "bindingDefinitionVersion": sp.STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
        "bindingSpecHash": sp.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
        "structural": {
            "bindingMode": "STAGE4_BINDING_POINTER",
            "boundStage4BindingRecordId": "stage4-bind",
            "boundStage4PathSnapshotId": "snap",
            "boundStage4AnalysisTimeMs": CUTOFF,
            "marketStructureStatus": "AVAILABLE",
            "marketStructureQuality": "COMPLETE",
        },
        "genesis": {
            "applicability": "NOT_APPLICABLE", "genesisState": None,
            "genesisQuality": "UNAVAILABLE",
            "genesisReasonCodes": ["GENESIS_NOT_APPLICABLE"],
            "genesisMissingReason": "GENESIS_NOT_APPLICABLE",
        },
    }
    rows = qa._phase8_rows("D", "a" * 64, [source])
    assert len(rows) == 1
    assert "marketStructureQualityReasons" not in rows[0]["reasonProjection"]
    broken = copy.deepcopy(source)
    broken["structural"]["bindingMode"] = "UNKNOWN_POINTER_MODE"
    with pytest.raises(qa.Phase11QualityAttestationError):
        qa._phase8_rows("D", "a" * 64, [broken])



def test_storage2_real_stage4_pair_has_unique_content_addressed_blobs(tmp_path):
    from market_structure_research.payload_store import ResearchPayloadStore
    from post_entry_research.artifacts import (
        PostEntryFeatureArtifactStore, PostEntryMarketStructureArtifactStore,
    )
    store = ResearchPayloadStore(tmp_path, create=True)
    store.checkpoint_manifest(observed_point_count=0)
    entry, raw_entry = _real_stage4_row(entry=True)
    non_entry, raw_non_entry = _real_stage4_row(entry=False)
    feature_store = PostEntryFeatureArtifactStore(
        tmp_path / "post_entry_feature_path.jsonl",
        validator=validate_post_entry_feature_record, payload_store=store,
    )
    raw_store = PostEntryMarketStructureArtifactStore(
        tmp_path / "post_entry_market_structure_raw.jsonl",
        validator=validate_market_structure_raw_record, payload_store=store,
    )
    assert feature_store.append_many([entry, non_entry]) == 2
    assert raw_store.append_many([raw_entry, raw_non_entry]) == 2
    store.checkpoint_manifest(observed_point_count=2)
    manifest = json.loads((tmp_path / "research_payload_store" / "manifest.json").read_text(encoding="utf-8"))
    blob_files = list((tmp_path / "research_payload_store" / "blobs").rglob("*.json.zst"))
    assert manifest["uniqueBlobCount"] == len(blob_files)
    assert len({path.name for path in blob_files}) == len(blob_files)
    assert manifest["sizeProjection"]["observedPointCount"] == 2
    assert manifest["sizeProjection"]["projected385Under1GiB"] is True
    compact_features = feature_store.compact_payloads_in_file_order()
    compact_raw = raw_store.compact_payloads_in_file_order()
    assert all("marketStructureResearchRef" in row or "marketStructureSummary" in row for row in compact_features)
    assert all("dataRef" in row and "data" not in row for row in compact_raw)
