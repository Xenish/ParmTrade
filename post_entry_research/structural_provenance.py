"""Phase-8 Genesis / S/R provenance bindings.

This module is provenance-only.  It never re-runs MarketStructure or target-aware
semantics for later consumers.  Stage-4 rows are the structural decision source;
later causal consumers bind the latest Stage-4 row at-or-before their cutoff,
including PARTIAL/UNAVAILABLE rows.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from artifact_catalog import artifact_exists, logical_artifact_sha256, open_artifact_text
from genesis import (
    GENESIS_CLASSIFIER_VERSION,
    GENESIS_OUTPUT_FIELDS,
    GENESIS_REQUIRED_FEATURES,
    GENESIS_V1_SPEC_HASH,
    classify_genesis,
)
from market_structure.role_lifecycle_kernel import (
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
    GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    ROLE_LIFECYCLE_KERNEL_VERSION,
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
)
from market_structure.version import ENGINE_VERSION as MARKET_STRUCTURE_ENGINE_VERSION
from market_structure.version import SCHEMA_VERSION as MARKET_STRUCTURE_SCHEMA_VERSION
from market_structure_research import MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH
from market_structure_research.version import MARKET_STRUCTURE_RESEARCH_VERSION, ROLE_LIFECYCLE_VERSION
from post_entry_research.artifacts import _JsonlIdentityStore
from post_entry_research.collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from post_entry_research.derived import load_and_validate_stage4_inputs, load_and_validate_stage5_outputs
from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME, write_json_atomic
from post_entry_research.market_structure_snapshot import (
    MARKET_STRUCTURE_PROJECTION_VERSION,
    MARKET_STRUCTURE_SUMMARY_VERSION,
)
from post_entry_research.profit_management.micro_burst import (
    V1_MICRO_PATH_RELATIVE,
    load_and_validate_v1_micro_1m_outputs,
)
from post_entry_research.q10_reversal_native import (
    Q10_CAUSAL_PATH_RELATIVE,
    load_and_validate_q10_reversal_outputs,
)
from post_entry_research.target_aware_structure import TARGET_AWARE_STRUCTURE_VERSION
from role_policy import (
    POLICY_VERSION as ROLE_POLICY_VERSION,
    ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
    ROLE_POLICY_OBSERVE_MANIFEST_HASH,
)
from post_entry_research.universal_5m import (
    UNIVERSAL_5M_PATH_RELATIVE,
    load_and_validate_universal_5m_outputs,
)

STRUCTURAL_PROVENANCE_SCHEMA_VERSION = "1.1"
STRUCTURAL_PROVENANCE_ENGINE_VERSION = "1.0-provenance-only"
STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION = "1.1"
STRUCTURAL_PROVENANCE_DIR = Path("structural_provenance")
STRUCTURAL_PROVENANCE_PATH_RELATIVE = STRUCTURAL_PROVENANCE_DIR / "genesis_sr_bindings.jsonl"
STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE = STRUCTURAL_PROVENANCE_DIR / "genesis_sr_bindings_summary.json"

CONSUMER_STAGE4 = "STAGE4"
CONSUMER_STAGE5 = "STAGE5"
CONSUMER_UNIVERSAL_5M = "UNIVERSAL_5M"
CONSUMER_PHASE4_MICRO_1M = "PHASE4_MICRO_1M"
CONSUMER_Q10_REVERSAL_CAUSAL = "Q10_REVERSAL_CAUSAL"
CONSUMER_FAMILIES = (
    CONSUMER_STAGE4,
    CONSUMER_STAGE5,
    CONSUMER_UNIVERSAL_5M,
    CONSUMER_PHASE4_MICRO_1M,
    CONSUMER_Q10_REVERSAL_CAUSAL,
)

GENESIS_BOUND = "BOUND"
GENESIS_NOT_APPLICABLE = "NOT_APPLICABLE"
GENESIS_EXPECTED_BUT_MISSING = "EXPECTED_BUT_MISSING"
QUALITY_COMPLETE = "COMPLETE"
QUALITY_PARTIAL = "PARTIAL"
QUALITY_UNAVAILABLE = "UNAVAILABLE"

STRUCTURAL_PROVENANCE_BINDING_MANIFEST = {
    "schemaVersion": STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
    "engineVersion": STRUCTURAL_PROVENANCE_ENGINE_VERSION,
    "bindingDefinitionVersion": STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
    "consumerFamilies": list(CONSUMER_FAMILIES),
    "stage4Lookup": "EXACT_FOR_STAGE4;LATEST_STAGE4_ROW_AT_OR_BEFORE_CUTOFF_FOR_LATER_CONSUMERS",
    "latestStage4AvailabilityFilter": "NONE_DO_NOT_SKIP_PARTIAL_OR_UNAVAILABLE",
    "laterConsumerReselection": False,
    "laterConsumerStructuralRepresentation": "POINTER_TO_EXACT_STAGE4_BINDING_RECORD",
    "targetAwareLaterConsumerRecompute": False,
    "correctedSupportAuthority": (
        "EXACT_DURABLE_ROLE_POLICY_OBSERVATION_SELECTOR_TELEMETRY_NO_RUNTIME_BACKFILL"
    ),
    "correctedSupportRequiredSourceSchema": ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
    "correctedSupportSelectorIdentityVerification": "MATCH_FROZEN_EXPECTED_SEMANTIC_CONTRACT",
    "genesisLookup": "FIXED_AUTHORITATIVE_T0_SOURCE_ROW_ONLY",
    "genesisApplicability": "research_market_context.manifest.preEntryBindingEnabled",
    "genesisStates": [GENESIS_BOUND, GENESIS_NOT_APPLICABLE, GENESIS_EXPECTED_BUT_MISSING],
    "expectedGenesisMissing": "HARD_FAILURE",
    "noneVsUnavailable": {
        "completeNoObstruction": "rawObstructionCount=0",
        "partialOrUnavailableTargetSource": "rawObstructionCount=null",
        "completeNoSupport": (
            "correctedSupport.selectedSupportId=null;"
            "selectorOutcome=NO_APPLICABLE_SUPPORT;quality=COMPLETE"
        ),
        "unavailableSupportSource": (
            "correctedSupport.selectedSupportId=null;selectorOutcome=null;"
            "quality=PARTIAL_OR_UNAVAILABLE"
        ),
    },
    "targetFamilies": ["TP2", "TP3"],
    "futureForbiddenFamilies": [
        "future*", "final*", "eventual*", "remaining*", "postTouch*",
        "postEntryEventual*", "TP_FIRST", "SL_FIRST",
    ],
    "futureAllowedStructuralGeometryPaths": [
        "$.structural.targetAware.tp{2,3}.payload.bearishFvg.levels[*].remainingLower",
        "$.structural.targetAware.tp{2,3}.payload.bearishFvg.levels[*].remainingUpper",
        "$.structural.targetAware.tp{2,3}.payload.bearishFvg.levels[*].remainingDistancePct",
        "$.structural.targetAware.tp{2,3}.payload.bearishFvg.levels[*].remainingDistanceAtr",
        "$.structural.targetAware.tp{2,3}.payload.bearishLiquidityVoid.levels[*].remainingLower",
        "$.structural.targetAware.tp{2,3}.payload.bearishLiquidityVoid.levels[*].remainingUpper",
        "$.structural.targetAware.tp{2,3}.payload.bearishLiquidityVoid.levels[*].remainingDistancePct",
        "$.structural.targetAware.tp{2,3}.payload.bearishLiquidityVoid.levels[*].remainingDistanceAtr",
    ],
    "futureAllowedStructuralGeometryRule": (
        "EXACT_FOUR_REMAINING_GEOMETRY_FIELDS_ONLY;TARGET_TP2_TP3;"
        "BEARISH_FVG_OR_LIQUIDITY_VOID_LEVELS;ALL_OTHER_REMAINING_FIELDS_FORBIDDEN"
    ),
}


def _hash_json(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH = _hash_json(STRUCTURAL_PROVENANCE_BINDING_MANIFEST)


class StructuralProvenanceError(RuntimeError):
    pass


def _nonempty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StructuralProvenanceError(f"{name} non-empty str olmalıdır.")
    return value


def _timestamp(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StructuralProvenanceError(f"{name} non-negative int olmalıdır.")
    return value


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _record_id(dataset_id: str, consumer_family: str, consumer_record_id: str, lifecycle_id: str, cutoff: int) -> str:
    raw = "|".join((dataset_id, consumer_family, consumer_record_id, lifecycle_id, str(cutoff)))
    return "SPB:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _genesis_source_record_id(dataset_id: str, lifecycle_id: str, signal_time_ms: int) -> str:
    raw = "|".join((dataset_id, lifecycle_id, str(signal_time_ms), GENESIS_CLASSIFIER_VERSION))
    return "GENSRC:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _quality_from_ms_status(status: Any) -> str:
    value = str(status or "").upper()
    if value == "AVAILABLE":
        return QUALITY_COMPLETE
    if value == "PARTIAL":
        return QUALITY_PARTIAL
    return QUALITY_UNAVAILABLE


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise StructuralProvenanceError(f"JSON source okunamadı: {path}: {error}") from error
    if not isinstance(value, dict):
        raise StructuralProvenanceError(f"JSON source dict olmalıdır: {path}")
    return value


def _read_jsonl(path: Path) -> list[dict]:
    if not artifact_exists(path):
        return []
    output = []
    with open_artifact_text(path) as handle:
        for line_no, raw in enumerate(handle, 1):
            if not raw.strip():
                raise StructuralProvenanceError(f"{path}:{line_no} boş JSONL satırı")
            try:
                row = json.loads(raw)
            except json.JSONDecodeError as error:
                raise StructuralProvenanceError(f"{path}:{line_no} invalid JSON: {error}") from error
            if not isinstance(row, dict):
                raise StructuralProvenanceError(f"{path}:{line_no} dict olmalıdır")
            output.append(row)
    return output


def _compact_stage4_by_id(root: Path) -> dict[str, dict]:
    rows = _read_jsonl(root / FEATURE_PATH_FILENAME)
    result: dict[str, dict] = {}
    for row in rows:
        key = _nonempty(row.get("pathSnapshotId"), "compact Stage4 pathSnapshotId")
        if key in result:
            raise StructuralProvenanceError(f"Duplicate compact Stage4 row: {key}")
        result[key] = row
    return result


def _target_ref_from_compact(compact_row: Mapping | None) -> Any:
    features = compact_row.get("features") if isinstance(compact_row, Mapping) else None
    if not isinstance(features, Mapping):
        return None
    return copy.deepcopy(features.get("targetAwareStructureRef"))


def _research_ref_from_compact(compact_row: Mapping | None) -> Any:
    features = compact_row.get("features") if isinstance(compact_row, Mapping) else None
    if not isinstance(features, Mapping):
        return None
    return copy.deepcopy(features.get("marketStructureResearchRef"))


def _legacy_research_projection(stage4_row: Mapping, compact_row: Mapping | None) -> dict:
    features = stage4_row.get("features") if isinstance(stage4_row.get("features"), Mapping) else {}
    research = features.get("marketStructureResearch")
    source_ref = _research_ref_from_compact(compact_row)
    if not isinstance(research, Mapping):
        return {
            "quality": QUALITY_UNAVAILABLE,
            "reason": "MARKET_STRUCTURE_RESEARCH_SOURCE_NOT_PERSISTED",
            "sourceRef": source_ref,
            "sourcePayloadHash": None,
            "sourceRecordId": None,
            "sourceTimeMs": int(stage4_row["analysisTimeMs"]),
            "marketStructureResearchVersion": None,
            "semanticManifestHash": None,
            "nearestGeometricSupport": None,
            "nearestGeometricResistance": None,
            "legacyRoleLifecycleClass": None,
            "legacyRoleLifecycleVersion": ROLE_LIFECYCLE_VERSION,
        }
    version = research.get("marketStructureResearchVersion")
    metadata = research.get("metadata") if isinstance(research.get("metadata"), Mapping) else {}
    semantic_hash = metadata.get("semanticManifestHash")
    if version != MARKET_STRUCTURE_RESEARCH_VERSION or semantic_hash != MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH:
        raise StructuralProvenanceError("Mixed/stale market-structure-research semantic source")
    status = str(research.get("status") or "").upper()
    quality = QUALITY_COMPLETE if status == "AVAILABLE" else (QUALITY_PARTIAL if status == "PARTIAL" else QUALITY_UNAVAILABLE)
    role_context = research.get("roleLifecycleContext") if isinstance(research.get("roleLifecycleContext"), Mapping) else {}
    support = copy.deepcopy(role_context.get("nearestGeometricSupport"))
    resistance = copy.deepcopy(role_context.get("nearestGeometricResistance"))
    role_class = support.get("roleLifecycleClass") if isinstance(support, Mapping) else None
    if isinstance(source_ref, Mapping) and isinstance(source_ref.get("sha256"), str):
        record_id = source_ref.get("sha256")
    else:
        record_id = _hash_json({
            "pathSnapshotId": stage4_row["pathSnapshotId"],
            "marketStructureResearchPayloadHash": _hash_json(research),
        })
    return {
        "quality": quality,
        "reason": None if quality == QUALITY_COMPLETE else f"MARKET_STRUCTURE_RESEARCH_{quality}",
        "sourceRef": source_ref,
        "sourcePayloadHash": _hash_json(research),
        "sourceRecordId": str(record_id),
        "sourceTimeMs": int(stage4_row["analysisTimeMs"]),
        "marketStructureResearchVersion": version,
        "semanticManifestHash": semantic_hash,
        "nearestGeometricSupport": support,
        "nearestGeometricResistance": resistance,
        "legacyRoleLifecycleClass": role_class,
        "legacyRoleLifecycleVersion": ROLE_LIFECYCLE_VERSION,
    }


def _target_projection(stage4_row: Mapping, compact_row: Mapping | None, structural_quality: str) -> dict:
    features = stage4_row.get("features") if isinstance(stage4_row.get("features"), Mapping) else {}
    target = features.get("targetAwareStructure")
    target_ref = _target_ref_from_compact(compact_row)
    if not isinstance(target, Mapping):
        return {
            "sourceTargetAwareStructureRef": target_ref,
            "sourceTargetAwarePayloadHash": None,
            "sourceVersion": None,
            "tp2": {"quality": structural_quality if structural_quality != QUALITY_COMPLETE else QUALITY_UNAVAILABLE,
                    "reason": "TARGET_AWARE_SOURCE_UNAVAILABLE", "payload": None},
            "tp3": {"quality": structural_quality if structural_quality != QUALITY_COMPLETE else QUALITY_UNAVAILABLE,
                    "reason": "TARGET_AWARE_SOURCE_UNAVAILABLE", "payload": None},
        }
    if structural_quality != QUALITY_COMPLETE:
        # Canonical target-aware structure is only valid when the Stage4
        # structural search itself is complete.  Do not allow a persisted
        # zero-obstruction payload to mask PARTIAL/UNAVAILABLE source quality.
        raise StructuralProvenanceError(
            "Target-aware payload present for non-COMPLETE Stage4 structural source"
        )
    if target.get("version") != TARGET_AWARE_STRUCTURE_VERSION:
        raise StructuralProvenanceError("Stale/mixed target-aware semantic version")
    targets = target.get("targets")
    if not isinstance(targets, Mapping):
        raise StructuralProvenanceError("targetAwareStructure.targets missing")
    def one(label: str) -> dict:
        payload = targets.get(label)
        if not isinstance(payload, Mapping):
            raise StructuralProvenanceError(f"targetAwareStructure target missing: {label}")
        return {"quality": QUALITY_COMPLETE, "reason": None, "payload": copy.deepcopy(dict(payload))}
    return {
        "sourceTargetAwareStructureRef": target_ref,
        "sourceTargetAwarePayloadHash": _hash_json(target),
        "sourceVersion": target.get("version"),
        "tp2": one("2pct"),
        "tp3": one("3pct"),
    }


def _nearest_projection(summary: Mapping, timeframe: str, quality: str) -> dict:
    semantic = summary.get("semantic") if isinstance(summary.get("semantic"), Mapping) else None
    tf = semantic.get(timeframe) if isinstance(semantic, Mapping) and isinstance(semantic.get(timeframe), Mapping) else None
    if tf is None:
        return {
            "quality": quality if quality != QUALITY_COMPLETE else QUALITY_UNAVAILABLE,
            "reason": "SEMANTIC_SR_SOURCE_UNAVAILABLE",
            "nearestActiveSupport": None, "nearestActiveResistance": None,
            "nearestDirectionalSupport": None, "nearestDirectionalResistance": None,
            "decisionSupportIds": None, "decisionResistanceIds": None,
        }
    return {
        "quality": quality,
        "reason": None if quality == QUALITY_COMPLETE else f"MARKET_STRUCTURE_{quality}",
        "nearestActiveSupport": copy.deepcopy(tf.get("nearestActiveSupport")),
        "nearestActiveResistance": copy.deepcopy(tf.get("nearestActiveResistance")),
        "nearestDirectionalSupport": copy.deepcopy(tf.get("nearestDirectionalSupport")),
        "nearestDirectionalResistance": copy.deepcopy(tf.get("nearestDirectionalResistance")),
        "decisionSupportIds": copy.deepcopy(tf.get("decisionSupportIds")),
        "decisionResistanceIds": copy.deepcopy(tf.get("decisionResistanceIds")),
    }


def _role_policy_sources(root: Path) -> tuple[dict[tuple[str, int], dict], str | None]:
    path = root / "role_policy_observations.jsonl"
    if not artifact_exists(path):
        return {}, None
    rows = _read_jsonl(path)
    result: dict[tuple[str, int], dict] = {}
    for row in rows:
        lifecycle = row.get("marketEpisodeId")
        time_ms = row.get("timeMs")
        if not isinstance(lifecycle, str) or not lifecycle or isinstance(time_ms, bool) or not isinstance(time_ms, int):
            continue
        key = (lifecycle, time_ms)
        if key in result and _canonical(result[key]) != _canonical(row):
            raise StructuralProvenanceError(f"Conflicting role-policy source row: {key}")
        result[key] = copy.deepcopy(row)
    return result, logical_artifact_sha256(path)


def _corrected_support_unavailable(reason: str) -> dict:
    return {
        "selectedSupportId": None,
        "selectedTimeframe": None,
        "selectedDistancePct": None,
        "selectedSignedDistancePct": None,
        "selectedInsideZone": None,
        "candidateCount": None,
        "selectorOutcome": None,
        "geometricSupportSelectorVersion": None,
        "geometricSupportSelectorSemanticManifestHash": None,
        "roleLifecycleKernelVersion": None,
        "roleLifecycleKernelSemanticManifestHash": None,
        "rolePolicyVersion": None,
        "rolePolicySemanticManifestHash": None,
        "sourceRecordId": None,
        "sourceTimeMs": None,
        "quality": QUALITY_UNAVAILABLE,
        "reason": reason,
    }


def _finite_source_number(value: Any, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise StructuralProvenanceError(f"PROVENANCE_INCOMPLETE: {name} finite numeric olmalıdır")


def _corrected_support_from_source(
    source: Mapping, *, source_record_id: str | None, source_time_ms: int,
) -> dict:
    """Copy frozen selector telemetry from the durable role-policy event.

    The durable source is authoritative for what was selected at source time.
    Runtime selector constants are used only as expected semantic identities;
    they are never used to fill missing source fields.
    """

    selector_outcome = source.get("selectorOutcome")
    research_data_error = source.get("researchDataError") is True
    complete_selector_outcome = selector_outcome in {
        "SELECTED", "NO_APPLICABLE_SUPPORT",
    }

    if not research_data_error:
        if not complete_selector_outcome:
            raise StructuralProvenanceError(
                "PROVENANCE_INCOMPLETE: selectorOutcome current corrected-support source için geçersiz"
            )
        required_source_fields = (
            "rolePolicyObservationSchemaVersion",
            "selectedSupportId",
            "selectedTimeframe",
            "selectedDistancePct",
            "selectedSignedDistancePct",
            "selectedInsideZone",
            "candidateCount",
            "selectorOutcome",
            "geometricSupportSelectorVersion",
            "geometricSupportSelectorSemanticManifestHash",
            "roleLifecycleKernelVersion",
            "roleLifecycleKernelSemanticManifestHash",
            "rolePolicyVersion",
            "rolePolicySemanticManifestHash",
            "candidateObservationId",
        )
        missing = [field for field in required_source_fields if field not in source]
        if missing:
            raise StructuralProvenanceError(
                "PROVENANCE_INCOMPLETE: durable role-policy selector telemetry eksik: "
                + ",".join(missing)
            )
        if source.get("rolePolicyObservationSchemaVersion") != ROLE_POLICY_OBSERVATION_SCHEMA_VERSION:
            raise StructuralProvenanceError(
                "PROVENANCE_INCOMPLETE: role-policy observation schema current provenance için desteklenmiyor"
            )
        if (
            source.get("geometricSupportSelectorVersion")
            != GEOMETRIC_SUPPORT_SELECTOR_VERSION
            or source.get("geometricSupportSelectorSemanticManifestHash")
            != GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH
        ):
            raise StructuralProvenanceError(
                "Mixed/stale geometric-support selector source"
            )
        if source.get("rolePolicyVersion") != ROLE_POLICY_VERSION:
            raise StructuralProvenanceError("Mixed/stale role-policy semantic source")
        if source.get("policyVersion") is not None and source.get("policyVersion") != source.get("rolePolicyVersion"):
            raise StructuralProvenanceError(
                "PROVENANCE_INCOMPLETE: policyVersion/rolePolicyVersion source identity mismatch"
            )
        if not isinstance(source_record_id, str) or not source_record_id:
            raise StructuralProvenanceError(
                "PROVENANCE_INCOMPLETE: candidateObservationId required for corrected-support provenance"
            )

        candidate_count = source.get("candidateCount")
        if (
            isinstance(candidate_count, bool)
            or not isinstance(candidate_count, int)
            or candidate_count < 0
        ):
            raise StructuralProvenanceError(
                "PROVENANCE_INCOMPLETE: candidateCount non-negative int olmalıdır"
            )

        if selector_outcome == "SELECTED":
            selected_id = source.get("selectedSupportId")
            timeframe = source.get("selectedTimeframe")
            if not isinstance(selected_id, str) or not selected_id:
                raise StructuralProvenanceError(
                    "PROVENANCE_INCOMPLETE: SELECTED selectedSupportId gerektirir"
                )
            if timeframe not in {"15m", "1h"}:
                raise StructuralProvenanceError(
                    "PROVENANCE_INCOMPLETE: SELECTED selectedTimeframe 15m/1h olmalıdır"
                )
            _finite_source_number(source.get("selectedDistancePct"), "selectedDistancePct")
            _finite_source_number(
                source.get("selectedSignedDistancePct"),
                "selectedSignedDistancePct",
            )
            if not isinstance(source.get("selectedInsideZone"), bool):
                raise StructuralProvenanceError(
                    "PROVENANCE_INCOMPLETE: selectedInsideZone bool olmalıdır"
                )
            if candidate_count < 1:
                raise StructuralProvenanceError(
                    "PROVENANCE_INCOMPLETE: SELECTED candidateCount >= 1 gerektirir"
                )
            reason = None
        else:
            for field in (
                "selectedSupportId", "selectedTimeframe", "selectedDistancePct",
                "selectedSignedDistancePct", "selectedInsideZone",
            ):
                if source.get(field) is not None:
                    raise StructuralProvenanceError(
                        f"PROVENANCE_INCOMPLETE: NO_APPLICABLE_SUPPORT {field}=null gerektirir"
                    )
            if candidate_count != 0:
                raise StructuralProvenanceError(
                    "PROVENANCE_INCOMPLETE: NO_APPLICABLE_SUPPORT candidateCount=0 gerektirir"
                )
            reason = "NO_APPLICABLE_SUPPORT"
        quality = QUALITY_COMPLETE
    else:
        # Error rows may be incomplete by definition.  Preserve only what the
        # durable event actually carries; never manufacture selector provenance.
        for field, expected, label in (
            (
                "geometricSupportSelectorVersion",
                GEOMETRIC_SUPPORT_SELECTOR_VERSION,
                "selector version",
            ),
            (
                "geometricSupportSelectorSemanticManifestHash",
                GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
                "selector semantic manifest",
            ),
        ):
            actual = source.get(field)
            if actual is not None and actual != expected:
                raise StructuralProvenanceError(
                    f"Mixed/stale geometric-support {label} source"
                )
        quality = QUALITY_PARTIAL
        reason = "ROLE_POLICY_RESEARCH_DATA_ERROR"

    return {
        "selectedSupportId": copy.deepcopy(source.get("selectedSupportId")),
        "selectedTimeframe": copy.deepcopy(source.get("selectedTimeframe")),
        "selectedDistancePct": copy.deepcopy(source.get("selectedDistancePct")),
        "selectedSignedDistancePct": copy.deepcopy(
            source.get("selectedSignedDistancePct")
        ),
        "selectedInsideZone": copy.deepcopy(source.get("selectedInsideZone")),
        "candidateCount": copy.deepcopy(source.get("candidateCount")),
        "selectorOutcome": copy.deepcopy(source.get("selectorOutcome")),
        "geometricSupportSelectorVersion": copy.deepcopy(
            source.get("geometricSupportSelectorVersion")
        ),
        "geometricSupportSelectorSemanticManifestHash": copy.deepcopy(
            source.get("geometricSupportSelectorSemanticManifestHash")
        ),
        "roleLifecycleKernelVersion": copy.deepcopy(
            source.get("roleLifecycleKernelVersion")
        ),
        "roleLifecycleKernelSemanticManifestHash": copy.deepcopy(
            source.get("roleLifecycleKernelSemanticManifestHash")
        ),
        "rolePolicyVersion": copy.deepcopy(source.get("rolePolicyVersion")),
        "rolePolicySemanticManifestHash": copy.deepcopy(
            source.get("rolePolicySemanticManifestHash")
        ),
        "sourceRecordId": source_record_id,
        "sourceTimeMs": source_time_ms,
        "quality": quality,
        "reason": reason,
    }


def _role_projection(role_sources: Mapping[tuple[str, int], Mapping], role_sha: str | None, stage4_row: Mapping) -> dict:
    key = (str(stage4_row["lifecycleId"]), int(stage4_row["entryTimeMs"]))
    source = role_sources.get(key)
    if not isinstance(source, Mapping):
        reason = "ROLE_LIFECYCLE_SOURCE_NOT_PERSISTED_AT_T0"
        corrected = _corrected_support_unavailable(reason)
        return {
            "quality": QUALITY_UNAVAILABLE,
            "reason": reason,
            "sourceArtifactSha256": role_sha,
            "sourceRecordId": None,
            "sourceTimeMs": None,
            "selectedSupportId": None,
            "roleLifecycleStage": None,
            "roleLifecycleKernelVersion": None,
            "roleLifecycleKernelSemanticManifestHash": None,
            "geometricSupportSelectorVersion": None,
            "geometricSupportSelectorSemanticManifestHash": None,
            "rolePolicyVersion": None,
            "rolePolicySemanticManifestHash": None,
            "correctedSupport": corrected,
            "legacyRoleLifecycleClass": None,
            "legacyRoleLifecycleVersion": None,
        }
    version = source.get("roleLifecycleKernelVersion")
    manifest_hash = source.get("roleLifecycleKernelSemanticManifestHash")
    if version != ROLE_LIFECYCLE_KERNEL_VERSION or manifest_hash != ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH:
        raise StructuralProvenanceError("Mixed/stale role-lifecycle kernel source")
    # ``policyVersion`` is the pre-existing source identity; the new
    # ``rolePolicyVersion`` alias is separately required by corrected-support
    # provenance for complete selector outcomes.
    if source.get("policyVersion") != ROLE_POLICY_VERSION or source.get("rolePolicySemanticManifestHash") != ROLE_POLICY_OBSERVE_MANIFEST_HASH:
        raise StructuralProvenanceError("Mixed/stale role-policy semantic source")
    record_id_raw = source.get("candidateObservationId")
    record_id = record_id_raw if isinstance(record_id_raw, str) and record_id_raw else None
    corrected = _corrected_support_from_source(
        source,
        source_record_id=record_id,
        source_time_ms=key[1],
    )
    return {
        "quality": corrected["quality"],
        "reason": corrected["reason"],
        "sourceArtifactSha256": role_sha,
        "sourceRecordId": corrected["sourceRecordId"],
        "sourceTimeMs": corrected["sourceTimeMs"],
        "selectedSupportId": copy.deepcopy(corrected["selectedSupportId"]),
        "roleLifecycleStage": copy.deepcopy(source.get("roleLifecycleStage")),
        "roleLifecycleKernelVersion": copy.deepcopy(
            corrected["roleLifecycleKernelVersion"]
        ),
        "roleLifecycleKernelSemanticManifestHash": copy.deepcopy(
            corrected["roleLifecycleKernelSemanticManifestHash"]
        ),
        "geometricSupportSelectorVersion": copy.deepcopy(
            corrected["geometricSupportSelectorVersion"]
        ),
        "geometricSupportSelectorSemanticManifestHash": copy.deepcopy(
            corrected["geometricSupportSelectorSemanticManifestHash"]
        ),
        "rolePolicyVersion": copy.deepcopy(corrected["rolePolicyVersion"]),
        "rolePolicySemanticManifestHash": copy.deepcopy(
            corrected["rolePolicySemanticManifestHash"]
        ),
        "correctedSupport": corrected,
        # Never synthesize the frozen research class from kernel stages.
        "legacyRoleLifecycleClass": None,
        "legacyRoleLifecycleVersion": ROLE_LIFECYCLE_VERSION,
    }

def _validate_current_sr_identity(
    raw: Mapping | None, summary: Mapping, *, is_entry_snapshot: bool,
) -> dict:
    if type(is_entry_snapshot) is not bool:
        raise StructuralProvenanceError("Stage4 isEntrySnapshot identity must be bool")
    if raw is None:
        return {
            "engineVersion": None, "schemaVersion": None, "projectionVersion": None,
            "summaryVersion": summary.get("summaryVersion"), "configHash": None,
        }
    data = raw.get("data") if isinstance(raw.get("data"), Mapping) else {}
    engine = raw.get("engineVersion")
    schema = raw.get("schemaVersion")
    raw_projection = data.get("projectionVersion")
    summary_version = summary.get("summaryVersion")
    if engine != MARKET_STRUCTURE_ENGINE_VERSION or schema != MARKET_STRUCTURE_SCHEMA_VERSION:
        raise StructuralProvenanceError(
            f"Mixed/stale MarketStructure version: {engine}/{schema} expected {MARKET_STRUCTURE_ENGINE_VERSION}/{MARKET_STRUCTURE_SCHEMA_VERSION}"
        )

    entry_representation = f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry"
    if raw_projection == MARKET_STRUCTURE_PROJECTION_VERSION:
        semantic_projection = MARKET_STRUCTURE_PROJECTION_VERSION
    elif raw_projection == entry_representation:
        if not is_entry_snapshot:
            raise StructuralProvenanceError(
                "MarketStructure entry-telemetry representation on non-entry Stage4 row"
            )
        semantic_projection = MARKET_STRUCTURE_PROJECTION_VERSION
    else:
        raise StructuralProvenanceError(
            f"Mixed/stale MarketStructure projection: {raw_projection}"
        )

    if summary_version != MARKET_STRUCTURE_SUMMARY_VERSION:
        raise StructuralProvenanceError(f"Mixed/stale MarketStructure summary: {summary_version}")
    if raw.get("configHash") != data.get("configHash"):
        raise StructuralProvenanceError("MarketStructure configHash source mismatch")
    return {
        "engineVersion": engine, "schemaVersion": schema,
        "projectionVersion": semantic_projection,
        "summaryVersion": summary_version, "configHash": raw.get("configHash"),
    }


_STRUCTURAL_CAUSAL_TIMESTAMP_KEYS = frozenset({
    "originTimeMs", "formedAtMs", "availableAtMs", "confirmedAtMs",
    "firstConfirmedAtMs", "validatedAtMs", "lastUpdatedAtMs", "resolvedAtMs",
    "fullyMitigatedAtMs", "invalidatedAtMs",
    "currentRoleSinceMs", "directionalStateSinceMs",
    "lastRoleFlipAtMs", "lastRoleFlipTimeMs",
    "lastTouchAtMs", "lastTouchTimeMs",
    "lastReactionAtMs", "lastReactionTimeMs",
    "lastBreakAtMs", "lastBreakTimeMs",
    "lastReclaimAtMs", "lastReclaimTimeMs",
})


def _validate_structural_source_times(value: Any, cutoff: int, path: str = "structural") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if key in _STRUCTURAL_CAUSAL_TIMESTAMP_KEYS and nested is not None:
                if isinstance(nested, bool) or not isinstance(nested, int):
                    raise StructuralProvenanceError(f"{path}.{key} causal timestamp invalid")
                if nested > cutoff:
                    raise StructuralProvenanceError(f"Future structural semantic timestamp: {path}.{key}")
            _validate_structural_source_times(nested, cutoff, f"{path}.{key}")
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _validate_structural_source_times(nested, cutoff, f"{path}[{index}]")


def _stage4_projection(
    *, root: Path, row: Mapping, raw_by_ref: Mapping[str, Mapping], compact_row: Mapping | None,
    stage4_feature_sha: str, stage4_raw_sha: str, role_sources: Mapping[tuple[str, int], Mapping], role_sha: str | None,
) -> dict:
    summary = row.get("marketStructureSummary") if isinstance(row.get("marketStructureSummary"), Mapping) else {}
    status = summary.get("status")
    quality = _quality_from_ms_status(status)
    ref = row.get("marketStructureRef")
    raw = raw_by_ref.get(ref) if isinstance(ref, str) else None
    identity = _validate_current_sr_identity(
        raw, summary, is_entry_snapshot=row.get("isEntrySnapshot"),
    ) if raw is not None else {
        "engineVersion": None, "schemaVersion": None, "projectionVersion": None,
        "summaryVersion": summary.get("summaryVersion"), "configHash": None,
    }
    target = _target_projection(row, compact_row, quality)
    projection = {
        "bindingMode": "STAGE4_FULL_SOURCE_CONTEXT",
        "boundStage4PathSnapshotId": row["pathSnapshotId"],
        "boundStage4AnalysisTimeMs": row["analysisTimeMs"],
        "sourceStage4FeatureArtifactSha256": stage4_feature_sha,
        "sourceMarketStructureArtifactSha256": stage4_raw_sha,
        "marketStructureRef": ref,
        "marketStructureStatus": status,
        "marketStructureQuality": quality,
        "marketStructureQualityReasons": copy.deepcopy(summary.get("qualityReasons") or []),
        "sourceSemanticIdentity": identity,
        "sr15m": _nearest_projection(summary, "15m", quality),
        "sr1h": _nearest_projection(summary, "1h", quality),
        "targetAware": target,
        "roleLifecycle": _role_projection(role_sources, role_sha, row),
        "legacyMarketStructureResearch": _legacy_research_projection(row, compact_row),
    }
    _validate_structural_source_times(projection, int(row["analysisTimeMs"]))
    return projection


def _load_genesis_sources(root: Path, dataset_id: str, stage4_lifecycle_ids: set[str]) -> tuple[bool, dict[str, dict], str | None, dict]:
    manifest_path = root / "research_market_context" / "manifest.json"
    if not manifest_path.exists():
        raise StructuralProvenanceError("Phase2 research_market_context manifest missing")
    manifest = _read_json(manifest_path)
    enabled = bool(manifest.get("preEntryBindingEnabled"))
    candidate_path = root / "research_market_context" / "candidate_context_features.jsonl"
    if not enabled:
        if artifact_exists(candidate_path):
            raise StructuralProvenanceError("Genesis NOT_APPLICABLE run unexpectedly has candidate binding artifact")
        return False, {}, None, manifest
    if not artifact_exists(candidate_path):
        raise StructuralProvenanceError(GENESIS_EXPECTED_BUT_MISSING + ": candidate_context_features.jsonl")
    rows = _read_jsonl(candidate_path)
    by_id: dict[str, dict] = {}
    for row in rows:
        lifecycle = row.get("variantLifecycleId")
        if not isinstance(lifecycle, str) or not lifecycle:
            raise StructuralProvenanceError("Genesis source variantLifecycleId missing")
        if lifecycle in by_id:
            raise StructuralProvenanceError(f"Duplicate Genesis source lifecycle: {lifecycle}")
        # Re-run the authoritative classifier only to attest the persisted T0 source.
        replay = classify_genesis({field: row.get(field) for field in GENESIS_REQUIRED_FEATURES})
        for field in GENESIS_OUTPUT_FIELDS:
            if row.get(field) != replay.get(field):
                raise StructuralProvenanceError(f"Genesis authoritative source parity mismatch: {lifecycle}.{field}")
        by_id[lifecycle] = row
    missing = sorted(stage4_lifecycle_ids - set(by_id))
    extra = sorted(set(by_id) - stage4_lifecycle_ids)
    if missing or extra:
        raise StructuralProvenanceError(f"Genesis expected universe mismatch missing={missing[:5]} extra={extra[:5]}")
    return True, by_id, logical_artifact_sha256(candidate_path), manifest


def _genesis_projection(*, applicable: bool, sources: Mapping[str, Mapping], source_sha: str | None, source_context_version: str | None, dataset_id: str, lifecycle_id: str, entry_time_ms: int, consumer_cutoff: int) -> dict:
    if not applicable:
        return {
            "applicability": GENESIS_NOT_APPLICABLE, "genesisState": None,
            "genesisStateVersion": GENESIS_CLASSIFIER_VERSION, "genesisSpecHash": GENESIS_V1_SPEC_HASH,
            "genesisSourceArtifactSha256": None, "genesisSourceRecordId": None,
            "genesisSourceContextVersion": source_context_version,
            "genesisSourceAnalysisTimeMs": None, "genesisFeatureCutoffTimeMs": None,
            "genesisQuality": QUALITY_UNAVAILABLE, "genesisMissingFeatures": [],
            "genesisReasonCodes": ["GENESIS_NOT_APPLICABLE"], "genesisMissingReason": "GENESIS_NOT_APPLICABLE",
        }
    source = sources.get(lifecycle_id)
    if not isinstance(source, Mapping):
        raise StructuralProvenanceError(GENESIS_EXPECTED_BUT_MISSING + f": {lifecycle_id}")
    source_time = _timestamp(source.get("signalTimeMs"), "Genesis signalTimeMs")
    feature_cutoff = _timestamp(source.get("featureCutoffTimeMs"), "Genesis featureCutoffTimeMs")
    if source_time != entry_time_ms:
        raise StructuralProvenanceError(f"Genesis T0 anchor mismatch: {lifecycle_id}")
    if source_time > consumer_cutoff or feature_cutoff > source_time:
        raise StructuralProvenanceError(f"Future Genesis binding: {lifecycle_id}")
    return {
        "applicability": GENESIS_BOUND,
        "genesisState": source.get("genesisState"),
        "genesisStateVersion": source.get("genesisClassifierVersion"),
        "genesisSpecHash": GENESIS_V1_SPEC_HASH,
        "genesisSourceArtifactSha256": source_sha,
        "genesisSourceRecordId": _genesis_source_record_id(dataset_id, lifecycle_id, source_time),
        "genesisSourceContextVersion": source_context_version,
        "genesisSourceAnalysisTimeMs": source_time,
        "genesisFeatureCutoffTimeMs": feature_cutoff,
        "genesisQuality": source.get("genesisDataQuality"),
        "genesisMissingFeatures": copy.deepcopy(source.get("genesisMissingFeatures") or []),
        "genesisReasonCodes": copy.deepcopy(source.get("genesisReasonCodes") or []),
        "genesisMissingReason": None if source.get("genesisDataQuality") == QUALITY_COMPLETE else "GENESIS_REQUIRED_FEATURES_MISSING",
    }


def _latest_stage4(stage4_by_lifecycle: Mapping[str, list[Mapping]], lifecycle_id: str, cutoff: int) -> Mapping:
    rows = stage4_by_lifecycle.get(lifecycle_id) or []
    eligible = [row for row in rows if int(row["analysisTimeMs"]) <= cutoff]
    if not eligible:
        raise StructuralProvenanceError(f"No Stage4 row at-or-before consumer cutoff: {lifecycle_id}@{cutoff}")
    # Deliberately no availability/status filter. A2 requires exact latest row.
    return max(eligible, key=lambda row: int(row["analysisTimeMs"]))


def _consumer_specs(root: Path, stage4_rows: list[Mapping]) -> tuple[dict[str, list[dict]], dict[str, str]]:
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    micro_rows, _ = load_and_validate_v1_micro_1m_outputs(root)
    _tail, q10_rows, _outcome = load_and_validate_q10_reversal_outputs(root)
    specs: dict[str, list[dict]] = {family: [] for family in CONSUMER_FAMILIES}
    for row in stage4_rows:
        specs[CONSUMER_STAGE4].append({
            "recordId": row["pathSnapshotId"], "lifecycleId": row["lifecycleId"], "symbol": row["symbol"],
            "entryTimeMs": row["entryTimeMs"], "featureCutoffTimeMs": row["analysisTimeMs"], "stage4Exact": row,
        })
    for row in stage5_rows:
        specs[CONSUMER_STAGE5].append({
            "recordId": row["pathSnapshotId"], "lifecycleId": row["lifecycleId"], "symbol": row["symbol"],
            "entryTimeMs": row["entryTimeMs"], "featureCutoffTimeMs": row["analysisTimeMs"],
        })
    for row in universal_rows:
        specs[CONSUMER_UNIVERSAL_5M].append({
            "recordId": row["pathSnapshotId"], "lifecycleId": row["lifecycleId"], "symbol": row["symbol"],
            "entryTimeMs": row["entryTimeMs"], "featureCutoffTimeMs": row["featureCutoffTimeMs"],
        })
    for row in micro_rows:
        specs[CONSUMER_PHASE4_MICRO_1M].append({
            "recordId": row["microSnapshotId"], "lifecycleId": row["lifecycleId"], "symbol": row["symbol"],
            "entryTimeMs": row["entryTimeMs"], "featureCutoffTimeMs": row["featureCutoffTimeMs"],
        })
    for row in q10_rows:
        chosen = row.get("chosenEntry") if isinstance(row.get("chosenEntry"), Mapping) else {}
        cutoff = chosen.get("featureCutoffTimeMs")
        if isinstance(cutoff, bool) or not isinstance(cutoff, int):
            cutoff = row["episodeTimeMs"]
        specs[CONSUMER_Q10_REVERSAL_CAUSAL].append({
            "recordId": row["q10EpisodeId"], "lifecycleId": row["lifecycleId"], "symbol": row["symbol"],
            "entryTimeMs": row["longEntryTimeMs"], "featureCutoffTimeMs": cutoff,
        })
    source_hashes = {
        CONSUMER_STAGE4: logical_artifact_sha256(root / FEATURE_PATH_FILENAME),
        CONSUMER_STAGE5: logical_artifact_sha256(root / DERIVED_PATH_FILENAME),
        CONSUMER_UNIVERSAL_5M: logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE),
        CONSUMER_PHASE4_MICRO_1M: logical_artifact_sha256(root / V1_MICRO_PATH_RELATIVE),
        CONSUMER_Q10_REVERSAL_CAUSAL: logical_artifact_sha256(root / Q10_CAUSAL_PATH_RELATIVE),
    }
    return specs, source_hashes


_CAUSAL_REMAINING_GEOMETRY_PATH_RE = re.compile(
    r"^\$\.structural\.targetAware\.tp(?:2|3)\.payload\."
    r"(?:bearishFvg|bearishLiquidityVoid)\.levels\[\d+\]\."
    r"(?:remainingLower|remainingUpper|remainingDistancePct|remainingDistanceAtr)$"
)


def _is_allowed_causal_remaining_geometry_path(path: str) -> bool:
    return _CAUSAL_REMAINING_GEOMETRY_PATH_RE.fullmatch(path) is not None


def _forbidden_paths(value: Any, path: str = "$") -> list[str]:
    forbidden: list[str] = []
    prefixes = ("future", "final", "eventual", "remaining", "posttouch", "postentryeventual")

    def barrier_first(compact: str) -> bool:
        if not compact.startswith(("tp", "sl")) or not compact.endswith("first"):
            return False
        middle = compact[2:-5]
        return middle == "" or middle.isdigit()

    if isinstance(value, Mapping):
        for key, nested in value.items():
            segment = str(key).casefold()
            compact = segment.replace("_", "")
            nested_path = f"{path}.{key}"
            is_forbidden_name = (
                any(segment.startswith(prefix) or compact.startswith(prefix) for prefix in prefixes)
                or barrier_first(compact)
            )
            if is_forbidden_name and not _is_allowed_causal_remaining_geometry_path(nested_path):
                forbidden.append(nested_path)
            forbidden.extend(_forbidden_paths(nested, nested_path))
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            forbidden.extend(_forbidden_paths(nested, f"{path}[{index}]"))
    return forbidden


def validate_structural_provenance_record(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "bindingDefinitionVersion", "bindingSpecHash",
        "bindingRecordId", "datasetId", "consumerFamily", "consumerRecordId", "consumerSourceArtifactSha256",
        "lifecycleId", "symbol", "entryTimeMs", "featureCutoffTimeMs", "genesis", "structural",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("Structural provenance row contract bozuk")
    if row["schemaVersion"] != STRUCTURAL_PROVENANCE_SCHEMA_VERSION or row["engineVersion"] != STRUCTURAL_PROVENANCE_ENGINE_VERSION:
        raise ValueError("Structural provenance version contract bozuk")
    if row["bindingDefinitionVersion"] != STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION or row["bindingSpecHash"] != STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH:
        raise ValueError("Structural provenance binding spec mismatch")
    family = row["consumerFamily"]
    if family not in CONSUMER_FAMILIES:
        raise ValueError("Structural provenance consumer family invalid")
    for name in ("bindingRecordId", "datasetId", "consumerRecordId", "consumerSourceArtifactSha256", "lifecycleId", "symbol"):
        _nonempty(row[name], name)
    cutoff = _timestamp(row["featureCutoffTimeMs"], "featureCutoffTimeMs")
    _timestamp(row["entryTimeMs"], "entryTimeMs")
    if row["bindingRecordId"] != _record_id(row["datasetId"], family, row["consumerRecordId"], row["lifecycleId"], cutoff):
        raise ValueError("Structural provenance deterministic ID mismatch")
    genesis = row["genesis"]
    if not isinstance(genesis, Mapping) or genesis.get("applicability") not in {GENESIS_BOUND, GENESIS_NOT_APPLICABLE}:
        raise ValueError("Genesis provenance applicability invalid")
    if genesis.get("genesisSourceAnalysisTimeMs") is not None and int(genesis["genesisSourceAnalysisTimeMs"]) > cutoff:
        raise ValueError("Future Genesis provenance")
    structural = row["structural"]
    if not isinstance(structural, Mapping) or int(structural["boundStage4AnalysisTimeMs"]) > cutoff:
        raise ValueError("Future Stage4 structural provenance")
    if family == CONSUMER_STAGE4:
        if structural.get("bindingMode") != "STAGE4_FULL_SOURCE_CONTEXT":
            raise ValueError("Stage4 structural provenance must carry full source context")
    else:
        pointer_keys = {
            "bindingMode", "boundStage4BindingRecordId", "boundStage4PathSnapshotId",
            "boundStage4AnalysisTimeMs", "marketStructureStatus", "marketStructureQuality",
        }
        if set(structural) != pointer_keys or structural.get("bindingMode") != "STAGE4_BINDING_POINTER":
            raise ValueError("Later consumer structural provenance must be exact Stage4 pointer")
        _nonempty(structural.get("boundStage4BindingRecordId"), "boundStage4BindingRecordId")
    forbidden = _forbidden_paths(row)
    if forbidden:
        raise ValueError(f"Future/Y field structural provenance'e sızdı: {forbidden}")
    _canonical(row)


class StructuralProvenanceStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="bindingRecordId", validator=validate_structural_provenance_record)


def _authoritative_projection(root: Path) -> tuple[list[dict], dict]:
    metadata = _read_json(root / "run_metadata.json")
    dataset_id = _nonempty(metadata.get("datasetId"), "datasetId")
    stage4_rows, raw_by_ref = load_and_validate_stage4_inputs(root / FEATURE_PATH_FILENAME, root / MARKET_STRUCTURE_RAW_FILENAME)
    if not stage4_rows:
        raise StructuralProvenanceError("Stage4 source rows empty")
    stage4_lifecycle_ids = {str(row["lifecycleId"]) for row in stage4_rows}
    genesis_applicable, genesis_sources, genesis_sha, market_manifest = _load_genesis_sources(root, dataset_id, stage4_lifecycle_ids)
    compact_by_id = _compact_stage4_by_id(root)
    role_sources, role_sha = _role_policy_sources(root)
    stage4_feature_sha = logical_artifact_sha256(root / FEATURE_PATH_FILENAME)
    stage4_raw_sha = logical_artifact_sha256(root / MARKET_STRUCTURE_RAW_FILENAME)
    stage4_by_lifecycle: dict[str, list[Mapping]] = defaultdict(list)
    stage4_projection_by_id: dict[str, dict] = {}
    for row in stage4_rows:
        lifecycle = str(row["lifecycleId"])
        stage4_by_lifecycle[lifecycle].append(row)
        stage4_projection_by_id[str(row["pathSnapshotId"])] = _stage4_projection(
            root=root, row=row, raw_by_ref=raw_by_ref,
            compact_row=compact_by_id.get(str(row["pathSnapshotId"])),
            stage4_feature_sha=stage4_feature_sha, stage4_raw_sha=stage4_raw_sha,
            role_sources=role_sources, role_sha=role_sha,
        )
    for values in stage4_by_lifecycle.values():
        values.sort(key=lambda row: int(row["analysisTimeMs"]))
    specs, consumer_hashes = _consumer_specs(root, stage4_rows)
    rows: list[dict] = []
    expected_sets: dict[str, list[str]] = {}
    for family in CONSUMER_FAMILIES:
        expected_ids = []
        seen_record_ids = set()
        for spec in specs[family]:
            consumer_id = _nonempty(spec["recordId"], "consumerRecordId")
            if consumer_id in seen_record_ids:
                raise StructuralProvenanceError(f"Duplicate consumer ID: {family}:{consumer_id}")
            seen_record_ids.add(consumer_id)
            lifecycle = _nonempty(spec["lifecycleId"], "lifecycleId")
            cutoff = _timestamp(spec["featureCutoffTimeMs"], "featureCutoffTimeMs")
            stage4 = spec.get("stage4Exact") if family == CONSUMER_STAGE4 else _latest_stage4(stage4_by_lifecycle, lifecycle, cutoff)
            if family == CONSUMER_STAGE4 and stage4["pathSnapshotId"] != consumer_id:
                raise StructuralProvenanceError("Stage4 exact consumer/source identity mismatch")
            full_structural = stage4_projection_by_id[str(stage4["pathSnapshotId"])]
            if family == CONSUMER_STAGE4:
                structural = copy.deepcopy(full_structural)
            else:
                stage4_binding_record_id = _record_id(
                    dataset_id, CONSUMER_STAGE4, str(stage4["pathSnapshotId"]),
                    lifecycle, int(stage4["analysisTimeMs"]),
                )
                structural = {
                    "bindingMode": "STAGE4_BINDING_POINTER",
                    "boundStage4BindingRecordId": stage4_binding_record_id,
                    "boundStage4PathSnapshotId": stage4["pathSnapshotId"],
                    "boundStage4AnalysisTimeMs": stage4["analysisTimeMs"],
                    "marketStructureStatus": full_structural["marketStructureStatus"],
                    "marketStructureQuality": full_structural["marketStructureQuality"],
                }
            genesis = _genesis_projection(
                applicable=genesis_applicable, sources=genesis_sources, source_sha=genesis_sha,
                source_context_version=market_manifest.get("preEntryContextVersion"),
                dataset_id=dataset_id, lifecycle_id=lifecycle, entry_time_ms=int(spec["entryTimeMs"]), consumer_cutoff=cutoff,
            )
            row = {
                "schemaVersion": STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
                "engineVersion": STRUCTURAL_PROVENANCE_ENGINE_VERSION,
                "bindingDefinitionVersion": STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
                "bindingSpecHash": STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
                "bindingRecordId": _record_id(dataset_id, family, consumer_id, lifecycle, cutoff),
                "datasetId": dataset_id,
                "consumerFamily": family,
                "consumerRecordId": consumer_id,
                "consumerSourceArtifactSha256": consumer_hashes[family],
                "lifecycleId": lifecycle,
                "symbol": _nonempty(spec["symbol"], "symbol"),
                "entryTimeMs": int(spec["entryTimeMs"]),
                "featureCutoffTimeMs": cutoff,
                "genesis": genesis,
                "structural": structural,
            }
            validate_structural_provenance_record(row)
            rows.append(row)
            expected_ids.append(consumer_id)
        expected_sets[family] = sorted(expected_ids)
    rows.sort(key=lambda row: (CONSUMER_FAMILIES.index(row["consumerFamily"]), row["consumerRecordId"]))
    return rows, {
        "datasetId": dataset_id,
        "genesisApplicable": genesis_applicable,
        "sourceGenesisArtifactSha256": genesis_sha,
        "sourceMarketContextManifestPreEntryBindingEnabled": bool(market_manifest.get("preEntryBindingEnabled")),
        "sourceStage4FeatureArtifactSha256": stage4_feature_sha,
        "sourceStage4MarketStructureArtifactSha256": stage4_raw_sha,
        "sourceRolePolicyObservationArtifactSha256": role_sha,
        "consumerSourceArtifactSha256": consumer_hashes,
        "expectedConsumerIds": expected_sets,
    }


def _atomic_write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    if temp.exists():
        temp.unlink()
    store = StructuralProvenanceStore(temp)
    store.append_many(rows)
    store.ensure_exists()
    os.replace(temp, path)


def _summary_projection(rows: list[dict], authority: Mapping, binding_sha: str) -> dict:
    counts = {family: sum(row["consumerFamily"] == family for row in rows) for family in CONSUMER_FAMILIES}
    return {
        "schemaVersion": STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
        "engineVersion": STRUCTURAL_PROVENANCE_ENGINE_VERSION,
        "bindingDefinitionVersion": STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
        "bindingSpecHash": STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
        "datasetId": authority["datasetId"],
        "persistedBindingCount": len(rows),
        "consumerBindingCounts": counts,
        "expectedConsumerIds": authority["expectedConsumerIds"],
        "genesisApplicable": authority["genesisApplicable"],
        "sourceGenesisArtifactSha256": authority["sourceGenesisArtifactSha256"],
        "sourceStage4FeatureArtifactSha256": authority["sourceStage4FeatureArtifactSha256"],
        "sourceStage4MarketStructureArtifactSha256": authority["sourceStage4MarketStructureArtifactSha256"],
        "sourceRolePolicyObservationArtifactSha256": authority["sourceRolePolicyObservationArtifactSha256"],
        "consumerSourceArtifactSha256": authority["consumerSourceArtifactSha256"],
        "bindingArtifactSha256": binding_sha,
        "marketDataRequestCount": 0,
    }


def run_structural_provenance_artifacts(run_dir: str | Path) -> dict:
    root = Path(run_dir)
    rows, authority = _authoritative_projection(root)
    path = root / STRUCTURAL_PROVENANCE_PATH_RELATIVE
    _atomic_write_rows(path, rows)
    summary = _summary_projection(rows, authority, logical_artifact_sha256(path))
    write_json_atomic(root / STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE, summary)
    # Official re-read immediately after durable write.
    load_and_validate_structural_provenance_outputs(root)
    return summary


def load_and_validate_structural_provenance_outputs(run_dir: str | Path) -> tuple[list[dict], dict]:
    root = Path(run_dir)
    path = root / STRUCTURAL_PROVENANCE_PATH_RELATIVE
    if not artifact_exists(path):
        raise StructuralProvenanceError("Structural provenance artifact missing")
    actual = StructuralProvenanceStore(path).payloads_in_file_order()
    expected, authority = _authoritative_projection(root)
    actual_by_id = {row["bindingRecordId"]: row for row in actual}
    expected_by_id = {row["bindingRecordId"]: row for row in expected}
    if set(actual_by_id) != set(expected_by_id):
        raise StructuralProvenanceError("Structural provenance exact binding universe mismatch")
    for key in sorted(expected_by_id):
        if _canonical(actual_by_id[key]) != _canonical(expected_by_id[key]):
            raise StructuralProvenanceError(f"Structural provenance durable reprojection mismatch: {key}")
    # Exact equality by consumer record ID, independently of binding hash.
    for family in CONSUMER_FAMILIES:
        actual_ids = sorted(row["consumerRecordId"] for row in actual if row["consumerFamily"] == family)
        if actual_ids != authority["expectedConsumerIds"][family]:
            raise StructuralProvenanceError(f"Consumer universe mismatch: {family}")
    summary = _read_json(root / STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE)
    expected_summary = _summary_projection(actual, authority, logical_artifact_sha256(path))
    if _canonical(summary) != _canonical(expected_summary):
        raise StructuralProvenanceError("Structural provenance summary authoritative reprojection mismatch")
    return actual, summary


__all__ = [
    "STRUCTURAL_PROVENANCE_SCHEMA_VERSION", "STRUCTURAL_PROVENANCE_ENGINE_VERSION",
    "STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION", "STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH",
    "STRUCTURAL_PROVENANCE_PATH_RELATIVE", "STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE",
    "CONSUMER_FAMILIES", "GENESIS_BOUND", "GENESIS_NOT_APPLICABLE", "GENESIS_EXPECTED_BUT_MISSING",
    "StructuralProvenanceError", "validate_structural_provenance_record",
    "run_structural_provenance_artifacts", "load_and_validate_structural_provenance_outputs",
]
