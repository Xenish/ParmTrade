"""Phase-11 quality/missingness attestation over existing durable sources.

This module is deliberately validation-only.  It does not call market-data
providers, producers, refetch paths or source rebuild entry points.  Existing
source-family semantics remain authoritative; Phase-11 projects only quality,
reason, coverage and native applicability evidence from already validated
canonical records.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Callable

from artifact_catalog import (
    artifact_exists,
    logical_artifact_sha256,
    open_artifact_text,
)
from market_breadth import (
    CANONICAL_MARKET_CONTEXT_ENGINE_VERSION,
    CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
    validate_canonical_market_context_rows,
)
from post_entry_research.artifacts import _JsonlIdentityStore
from post_entry_research.collector import (
    FEATURE_PATH_FILENAME,
    MARKET_STRUCTURE_RAW_FILENAME,
)
from post_entry_research.derived import (
    load_and_validate_stage4_inputs,
    load_and_validate_stage5_outputs,
)
from post_entry_research.derived_artifacts import (
    DERIVED_PATH_FILENAME,
    write_json_atomic,
)
from post_entry_research.derived_config import (
    POST_ENTRY_DERIVED_ENGINE_VERSION,
    POST_ENTRY_DERIVED_SCHEMA_VERSION,
)
from post_entry_research.future_label_artifacts import (
    CANONICAL_LIFECYCLE_OUTCOMES_FILENAME,
)
from post_entry_research.future_label_config import (
    CANONICAL_OUTCOME_ENGINE_VERSION,
    CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION,
    CANONICAL_OUTCOME_SCHEMA_VERSION,
)
from post_entry_research.future_labels import (
    load_and_validate_canonical_lifecycle_outcome_outputs,
)
from post_entry_research.policy_simulator.artifacts import (
    POLICY_SIMULATIONS_FILENAME,
)
from post_entry_research.policy_simulator.batch import (
    load_and_validate_policy_simulation_outputs,
)
from post_entry_research.policy_simulator.config import (
    POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION,
    POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION,
    POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION,
    POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION,
)
from post_entry_research.profit_management.micro_burst import (
    V1_MICRO_ENGINE_VERSION,
    V1_MICRO_PATH_RELATIVE,
    V1_MICRO_SCHEMA_VERSION,
    load_and_validate_v1_micro_1m_outputs,
)
from post_entry_research.profit_management.micro_labels import (
    LABEL_DEFINITION_VERSION,
    LABEL_ENGINE_VERSION,
    LABEL_PATH_RELATIVE,
    LABEL_SCHEMA_VERSION,
    POLICY_SPEC_HASH,
    load_and_validate_v1_micro_execution_label_outputs,
)
from post_entry_research.profit_management.v1_state import (
    NOT_EVALUABLE,
    NOT_TRIGGERED,
    TRIGGERED,
    V1_STATE_SPEC_HASH,
    V1_STATE_VERSION,
    V1_TRIGGER_ENGINE_VERSION,
    V1_TRIGGER_FILENAME,
    V1_TRIGGER_SCHEMA_VERSION,
    evaluate_v1_stage5_row,
    load_and_validate_v1_trigger_outputs,
)
from post_entry_research.q10_reversal_native import (
    NO_ENTRY,
    Q10_CAUSAL_ENGINE_VERSION,
    Q10_CAUSAL_PATH_RELATIVE,
    Q10_CAUSAL_SCHEMA_VERSION,
    Q10_OUTCOME_ENGINE_VERSION,
    Q10_OUTCOME_LABEL_DEFINITION_VERSION,
    Q10_OUTCOME_PATH_RELATIVE,
    Q10_OUTCOME_SCHEMA_VERSION,
    RESOLVED,
    UNRESOLVED,
    load_and_validate_q10_reversal_outputs,
)
from post_entry_research.structural_provenance import (
    GENESIS_BOUND,
    GENESIS_NOT_APPLICABLE,
    STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION,
    STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
    STRUCTURAL_PROVENANCE_ENGINE_VERSION,
    STRUCTURAL_PROVENANCE_PATH_RELATIVE,
    STRUCTURAL_PROVENANCE_SCHEMA_VERSION,
    load_and_validate_structural_provenance_outputs,
)
from post_entry_research.universal_5m import (
    UNIVERSAL_5M_ENGINE_VERSION,
    UNIVERSAL_5M_PATH_RELATIVE,
    UNIVERSAL_5M_SCHEMA_VERSION,
    load_and_validate_universal_5m_outputs,
)
from post_entry_research.version import (
    POST_ENTRY_ENGINE_VERSION,
    POST_ENTRY_SCHEMA_VERSION,
)


PHASE11_QUALITY_ATTESTATION_SCHEMA_VERSION = "1.0"
PHASE11_QUALITY_ATTESTATION_ENGINE_VERSION = "1.0-source-native-reprojection"
PHASE11_QUALITY_CONTRACT_VERSION = "1.0"

QUALITY_ATTESTATION_DIR = Path("quality_attestation")
QUALITY_ATTESTATION_PATH_RELATIVE = QUALITY_ATTESTATION_DIR / "phase11_quality_attestation.jsonl"
QUALITY_ATTESTATION_SUMMARY_RELATIVE = QUALITY_ATTESTATION_DIR / "phase11_quality_attestation_summary.json"

DOMAIN_CAUSAL_CONTEXT = "CAUSAL_CONTEXT"
DOMAIN_FUTURE_LABEL_QUALITY = "FUTURE_LABEL_QUALITY"
DOMAIN_EXECUTION_SIMULATION = "EXECUTION_SIMULATION"
DEPENDENCY_DOMAINS = frozenset({
    DOMAIN_CAUSAL_CONTEXT,
    DOMAIN_FUTURE_LABEL_QUALITY,
    DOMAIN_EXECUTION_SIMULATION,
})

FAMILY_STAGE4 = "STAGE4_FEATURE"
FAMILY_STAGE5 = "STAGE5_DERIVED"
FAMILY_UNIVERSAL5M = "UNIVERSAL5M"
FAMILY_PHASE3_OUTCOME = "PHASE3_CANONICAL_OUTCOME"
FAMILY_PHASE4_V1_EVALUATION = "PHASE4_V1_EVALUATION"
FAMILY_PHASE4_V1_TRIGGER = "PHASE4_V1_TRIGGER"
FAMILY_PHASE4_MICRO = "PHASE4_MICRO_1M"
FAMILY_PHASE5_EXECUTION_LABEL = "PHASE5_EXECUTION_LABEL"
FAMILY_PHASE6_EXECUTION_SIMULATION = "PHASE6_EXECUTION_SIMULATION"
FAMILY_Q10_CAUSAL = "Q10_CAUSAL"
FAMILY_Q10_OUTCOME = "Q10_OUTCOME"
FAMILY_PHASE8_STRUCTURAL = "PHASE8_STRUCTURAL_PROVENANCE"
FAMILY_MARKET_CONTEXT = "PHASE2_MARKET_CONTEXT"

AUTHORITY_FAMILY_ORDER = (
    FAMILY_STAGE4,
    FAMILY_STAGE5,
    FAMILY_UNIVERSAL5M,
    FAMILY_PHASE3_OUTCOME,
    FAMILY_PHASE4_V1_EVALUATION,
    FAMILY_PHASE4_V1_TRIGGER,
    FAMILY_PHASE4_MICRO,
    FAMILY_PHASE5_EXECUTION_LABEL,
    FAMILY_PHASE6_EXECUTION_SIMULATION,
    FAMILY_Q10_CAUSAL,
    FAMILY_Q10_OUTCOME,
    FAMILY_PHASE8_STRUCTURAL,
    FAMILY_MARKET_CONTEXT,
)

# A5: source adapter expectations are themselves part of the frozen Phase-11
# contract.  Unsupported/stale source semantic identities fail closed.
_SOURCE_ADAPTER_EXPECTATIONS = {
    FAMILY_STAGE4: {
        "path": FEATURE_PATH_FILENAME,
        "schemaVersions": [POST_ENTRY_SCHEMA_VERSION],
        "engineVersions": [POST_ENTRY_ENGINE_VERSION],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "source-native dataQuality/qualityByFamily/reasons; spot applicability copied only",
    },
    FAMILY_STAGE5: {
        "path": DERIVED_PATH_FILENAME,
        "schemaVersions": [POST_ENTRY_DERIVED_SCHEMA_VERSION],
        "engineVersions": [POST_ENTRY_DERIVED_ENGINE_VERSION],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "source-native dataQuality/derivedQuality/missingDerivedFeatures",
    },
    FAMILY_UNIVERSAL5M: {
        "path": UNIVERSAL_5M_PATH_RELATIVE.as_posix(),
        "schemaVersions": [UNIVERSAL_5M_SCHEMA_VERSION],
        "engineVersions": [UNIVERSAL_5M_ENGINE_VERSION],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "source-native qualityByFamily/reasons/historyComplete/scheduled row presence",
    },
    FAMILY_PHASE3_OUTCOME: {
        "path": CANONICAL_LIFECYCLE_OUTCOMES_FILENAME,
        "schemaVersions": [CANONICAL_OUTCOME_SCHEMA_VERSION],
        "engineVersions": [CANONICAL_OUTCOME_ENGINE_VERSION],
        "semanticVersions": [CANONICAL_OUTCOME_LABEL_DEFINITION_VERSION],
        "domain": DOMAIN_FUTURE_LABEL_QUALITY,
        "projection": "metric-specific resolution/threshold/barrier quality and exact coverage counts",
    },
    FAMILY_PHASE4_V1_EVALUATION: {
        "path": DERIVED_PATH_FILENAME,
        "schemaVersions": [POST_ENTRY_DERIVED_SCHEMA_VERSION],
        "engineVersions": [POST_ENTRY_DERIVED_ENGINE_VERSION],
        "semanticVersions": [V1_STATE_VERSION],
        "specHashes": [V1_STATE_SPEC_HASH],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "pure evaluate_v1_stage5_row tri-state over validated Stage5 source record",
    },
    FAMILY_PHASE4_V1_TRIGGER: {
        "path": V1_TRIGGER_FILENAME,
        "schemaVersions": [V1_TRIGGER_SCHEMA_VERSION],
        "engineVersions": [V1_TRIGGER_ENGINE_VERSION],
        "semanticVersions": [V1_STATE_VERSION],
        "specHashes": [V1_STATE_SPEC_HASH],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "persisted exact-positive first-touch trigger only",
    },
    FAMILY_PHASE4_MICRO: {
        "path": V1_MICRO_PATH_RELATIVE.as_posix(),
        "schemaVersions": [V1_MICRO_SCHEMA_VERSION],
        "engineVersions": [V1_MICRO_ENGINE_VERSION],
        "semanticVersions": [V1_STATE_VERSION],
        "specHashes": [V1_STATE_SPEC_HASH],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "source-native micro qualityByFamily/reasons and exact 1m boundary presence",
    },
    FAMILY_PHASE5_EXECUTION_LABEL: {
        "path": LABEL_PATH_RELATIVE.as_posix(),
        "schemaVersions": [LABEL_SCHEMA_VERSION],
        "engineVersions": [LABEL_ENGINE_VERSION],
        "semanticVersions": [LABEL_DEFINITION_VERSION],
        "specHashes": [POLICY_SPEC_HASH],
        "domain": DOMAIN_FUTURE_LABEL_QUALITY,
        "projection": "source-native hybrid execution quality/counts; no touch repair",
    },
    FAMILY_PHASE6_EXECUTION_SIMULATION: {
        "path": POLICY_SIMULATIONS_FILENAME,
        "schemaVersions": [POST_ENTRY_POLICY_LEGACY_SCHEMA_VERSION, POST_ENTRY_POLICY_EXTENDED_SCHEMA_VERSION],
        "engineVersions": [POST_ENTRY_POLICY_LEGACY_ENGINE_VERSION, POST_ENTRY_POLICY_EXTENDED_ENGINE_VERSION],
        "domain": DOMAIN_EXECUTION_SIMULATION,
        "optional": True,
        "projection": "source-native simulationQuality/error/unresolvedReason only when producer artifact exists",
    },
    FAMILY_Q10_CAUSAL: {
        "path": Q10_CAUSAL_PATH_RELATIVE.as_posix(),
        "schemaVersions": [Q10_CAUSAL_SCHEMA_VERSION],
        "engineVersions": [Q10_CAUSAL_ENGINE_VERSION],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "source-native Q10 causal quality; chosenEntry status copied without new applicability mapping",
    },
    FAMILY_Q10_OUTCOME: {
        "path": Q10_OUTCOME_PATH_RELATIVE.as_posix(),
        "schemaVersions": [Q10_OUTCOME_SCHEMA_VERSION],
        "engineVersions": [Q10_OUTCOME_ENGINE_VERSION],
        "semanticVersions": [Q10_OUTCOME_LABEL_DEFINITION_VERSION],
        "domain": DOMAIN_FUTURE_LABEL_QUALITY,
        "projection": "source-native short outcome horizon quality only",
    },
    FAMILY_PHASE8_STRUCTURAL: {
        "path": STRUCTURAL_PROVENANCE_PATH_RELATIVE.as_posix(),
        "schemaVersions": [STRUCTURAL_PROVENANCE_SCHEMA_VERSION],
        "engineVersions": [STRUCTURAL_PROVENANCE_ENGINE_VERSION],
        "semanticVersions": [STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION],
        "specHashes": [STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": (
            "source-bound binding-mode-aware sr/roleLifecycle/target/genesis qualities; "
            "quality reasons are copied only when the Phase8 source shape carries them; no selector rerun"
        ),
    },
    FAMILY_MARKET_CONTEXT: {
        "path": "research_market_context/market_context_summary.jsonl",
        "schemaVersions": [CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION],
        "engineVersions": [CANONICAL_MARKET_CONTEXT_ENGINE_VERSION],
        "domain": DOMAIN_CAUSAL_CONTEXT,
        "projection": "source-native market context family qualities/reasons; no zero imputation",
    },
}

_PHASE11_QUALITY_SEMANTIC_MANIFEST = {
    "qualityContractVersion": PHASE11_QUALITY_CONTRACT_VERSION,
    "granularity": "ONE_ROW_PER_CANONICAL_SOURCE_RECORD_PER_AUTHORITY_FAMILY",
    "stableIdentity": "SHA256(datasetId|authorityFamily|sourceRecordId); no float identity inputs",
    "nativeApplicabilityOnly": True,
    "noGlobalQualityScore": True,
    "noWorstFamilyAggregation": True,
    "sourceRewrite": False,
    "marketDataFetch": False,
    "missingnessRepair": False,
    "summaryAuthority": False,
    "sourceAdapterExpectations": _SOURCE_ADAPTER_EXPECTATIONS,
    "recordLocalTemporalProjection": [
        "attestationRecordId", "authorityFamily", "dependencyDomain",
        "sourceRecordId", "sourceRecordCanonicalSha256", "sourceTimeMs",
        "sourceSchemaVersion", "sourceEngineVersion", "sourceSemanticVersion", "sourceSpecHash",
        "qualityProjection", "reasonProjection", "coverageProjection", "applicabilityEvidence",
    ],
    "wholeArtifactShaRole": "SNAPSHOT_INTEGRITY_ONLY_NOT_RECORD_LOCAL_TEMPORAL_SEMANTICS",
    "dependencyDomains": sorted(DEPENDENCY_DOMAINS),
    "futureYIsolation": "Y mutation may affect only FUTURE_LABEL_QUALITY or EXECUTION_SIMULATION rows that bind that Y source",
    "mandatorySourceRule": "required adapter missing => hard failure; optional adapter absence creates no attestation row and no NOT_APPLICABLE claim",
    "staleSourceRule": "unsupported schema/engine/semantic/spec identity => fail closed",
}
PHASE11_QUALITY_CONTRACT_SPEC_HASH = hashlib.sha256(
    json.dumps(
        _PHASE11_QUALITY_SEMANTIC_MANIFEST,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
).hexdigest()


class Phase11QualityAttestationError(RuntimeError):
    pass


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _canonical_sha(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase11QualityAttestationError(f"JSON source okunamadı: {path}: {error}") from error
    if not isinstance(value, dict):
        raise Phase11QualityAttestationError(f"JSON source dict olmalıdır: {path}")
    return value


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with open_artifact_text(path) as handle:
            for line_no, raw in enumerate(handle, 1):
                if not raw.strip():
                    continue
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise TypeError(f"row {line_no} dict değil")
                rows.append(value)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as error:
        raise Phase11QualityAttestationError(f"JSONL source okunamadı: {path}: {error}") from error
    return rows


def _dataset_id(root: Path) -> str:
    metadata = _read_json(root / "run_metadata.json")
    value = metadata.get("datasetId")
    if not isinstance(value, str) or not value.strip():
        raise Phase11QualityAttestationError("Phase11 run_metadata.datasetId non-empty olmalıdır")
    return value


def _attestation_id(dataset_id: str, authority_family: str, source_record_id: str) -> str:
    # A2: explicit string-only identity inputs; no float representation can enter.
    if not all(isinstance(value, str) and value for value in (dataset_id, authority_family, source_record_id)):
        raise Phase11QualityAttestationError("attestationRecordId inputs non-empty str olmalıdır")
    return hashlib.sha256(f"{dataset_id}|{authority_family}|{source_record_id}".encode("utf-8")).hexdigest()


def _assert_no_floats(value: Any, path: str = "$") -> None:
    if isinstance(value, float):
        raise Phase11QualityAttestationError(f"Phase11 attestation float taşıyamaz: {path}")
    if isinstance(value, Mapping):
        for key, child in value.items():
            _assert_no_floats(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _assert_no_floats(child, f"{path}[{index}]")


def _copy_native_string_list_field(
    source: Mapping[str, Any], field: str, *, authority: str,
) -> list[str]:
    """Copy an already-valid native reason list without repair or normalization.

    Phase-11 is an attestation layer, not a repair layer.  For every source
    authority currently adapted here, the projected reason-list fields are
    required by that authority's frozen schema.  Absence, null, scalar/object
    values, non-string elements, or duplicate strings therefore fail closed.
    Element order is preserved exactly.
    """
    if field not in source:
        raise Phase11QualityAttestationError(
            f"PHASE11_NATIVE_REASON_FIELD_MISSING authority={authority} field={field}"
        )
    value = source[field]
    if not isinstance(value, list):
        raise Phase11QualityAttestationError(
            f"PHASE11_NATIVE_REASON_FIELD_TYPE authority={authority} field={field} expected=list actual={type(value).__name__}"
        )
    if any(type(item) is not str for item in value):
        raise Phase11QualityAttestationError(
            f"PHASE11_NATIVE_REASON_ELEMENT_TYPE authority={authority} field={field}"
        )
    if len(value) != len(set(value)):
        raise Phase11QualityAttestationError(
            f"PHASE11_NATIVE_REASON_DUPLICATE authority={authority} field={field}"
        )
    return list(value)


def _required_exact_bool(source: Mapping[str, Any], field: str, *, authority: str) -> bool:
    if field not in source:
        raise Phase11QualityAttestationError(
            f"PHASE11_NATIVE_BOOLEAN_FIELD_MISSING authority={authority} field={field}"
        )
    value = source[field]
    if type(value) is not bool:
        raise Phase11QualityAttestationError(
            f"PHASE11_NATIVE_BOOLEAN_FIELD_TYPE authority={authority} field={field} expected=bool actual={type(value).__name__}"
        )
    return value


def _source_identity_string_field(
    source: Mapping[str, Any], field: str, *, family: str, kind: str,
) -> str | None:
    """Read a persisted semantic identity without string coercion.

    Missing identities are returned as None so _source_identity applies the
    existing family expectation and fails closed.  Present non-string values
    are stale/malformed identities and are rejected immediately.
    """
    if field not in source or source[field] is None:
        return None
    value = source[field]
    if not isinstance(value, str) or not value:
        code = "PHASE11_STALE_SOURCE_SPEC" if kind == "spec" else "PHASE11_STALE_SOURCE_SEMANTIC"
        raise Phase11QualityAttestationError(
            f"{code} family={family} field={field} actual={value!r}"
        )
    return value


def _source_identity(
    row: Mapping[str, Any], *, family: str,
    semantic_version: str | None = None, spec_hash: str | None = None,
) -> tuple[str, str, str | None, str | None]:
    expectation = _SOURCE_ADAPTER_EXPECTATIONS[family]
    schema = row.get("schemaVersion")
    engine = row.get("engineVersion")
    if family == FAMILY_PHASE8_STRUCTURAL:
        semantic_version = _source_identity_string_field(
            row, "bindingDefinitionVersion", family=family, kind="semantic"
        )
        spec_hash = _source_identity_string_field(
            row, "bindingSpecHash", family=family, kind="spec"
        )
    if schema not in expectation.get("schemaVersions", []):
        raise Phase11QualityAttestationError(
            f"PHASE11_STALE_SOURCE_SCHEMA family={family} actual={schema!r} expected={expectation.get('schemaVersions')}"
        )
    if engine not in expectation.get("engineVersions", []):
        raise Phase11QualityAttestationError(
            f"PHASE11_STALE_SOURCE_ENGINE family={family} actual={engine!r} expected={expectation.get('engineVersions')}"
        )
    expected_semantic = expectation.get("semanticVersions")
    if expected_semantic is not None and semantic_version not in expected_semantic:
        raise Phase11QualityAttestationError(
            f"PHASE11_STALE_SOURCE_SEMANTIC family={family} actual={semantic_version!r} expected={expected_semantic}"
        )
    expected_hashes = expectation.get("specHashes")
    if expected_hashes is not None and spec_hash not in expected_hashes:
        raise Phase11QualityAttestationError(
            f"PHASE11_STALE_SOURCE_SPEC family={family} actual={spec_hash!r} expected={expected_hashes}"
        )
    return str(schema), str(engine), semantic_version, spec_hash


def _build_row(
    *, dataset_id: str, family: str, source_path: str, source_artifact_sha: str,
    source_record: Mapping[str, Any], source_record_id: str, source_time_ms: int | None,
    source_schema_version: str, source_engine_version: str,
    source_semantic_version: str | None, source_spec_hash: str | None,
    quality_projection: Mapping[str, Any], reason_projection: Mapping[str, Any],
    coverage_projection: Mapping[str, Any], applicability_evidence: Mapping[str, Any],
) -> dict[str, Any]:
    if source_time_ms is not None and (
        isinstance(source_time_ms, bool) or not isinstance(source_time_ms, int) or source_time_ms < 0
    ):
        raise Phase11QualityAttestationError(f"sourceTimeMs invalid: {family}:{source_record_id}")
    domain = str(_SOURCE_ADAPTER_EXPECTATIONS[family]["domain"])
    row = {
        "schemaVersion": PHASE11_QUALITY_ATTESTATION_SCHEMA_VERSION,
        "engineVersion": PHASE11_QUALITY_ATTESTATION_ENGINE_VERSION,
        "qualityContractVersion": PHASE11_QUALITY_CONTRACT_VERSION,
        "qualityContractSpecHash": PHASE11_QUALITY_CONTRACT_SPEC_HASH,
        "attestationRecordId": _attestation_id(dataset_id, family, source_record_id),
        "datasetId": dataset_id,
        "authorityFamily": family,
        "dependencyDomain": domain,
        "sourceArtifactLogicalPath": source_path,
        "sourceArtifactLogicalSha256": source_artifact_sha,
        "sourceRecordId": source_record_id,
        "sourceRecordCanonicalSha256": _canonical_sha(dict(source_record)),
        "sourceTimeMs": source_time_ms,
        "sourceSchemaVersion": source_schema_version,
        "sourceEngineVersion": source_engine_version,
        "sourceSemanticVersion": source_semantic_version,
        "sourceSpecHash": source_spec_hash,
        "qualityProjection": copy.deepcopy(dict(quality_projection)),
        "reasonProjection": copy.deepcopy(dict(reason_projection)),
        "coverageProjection": copy.deepcopy(dict(coverage_projection)),
        "applicabilityEvidence": copy.deepcopy(dict(applicability_evidence)),
    }
    validate_phase11_quality_attestation_record(row)
    return row


def validate_phase11_quality_attestation_record(row: Mapping[str, Any]) -> None:
    required = {
        "schemaVersion", "engineVersion", "qualityContractVersion", "qualityContractSpecHash",
        "attestationRecordId", "datasetId", "authorityFamily", "dependencyDomain",
        "sourceArtifactLogicalPath", "sourceArtifactLogicalSha256", "sourceRecordId",
        "sourceRecordCanonicalSha256", "sourceTimeMs", "sourceSchemaVersion", "sourceEngineVersion",
        "sourceSemanticVersion", "sourceSpecHash", "qualityProjection", "reasonProjection",
        "coverageProjection", "applicabilityEvidence",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("Phase11 attestation exact row schema bozuk")
    if row["schemaVersion"] != PHASE11_QUALITY_ATTESTATION_SCHEMA_VERSION or row["engineVersion"] != PHASE11_QUALITY_ATTESTATION_ENGINE_VERSION:
        raise ValueError("Phase11 attestation schema/engine version bozuk")
    if row["qualityContractVersion"] != PHASE11_QUALITY_CONTRACT_VERSION or row["qualityContractSpecHash"] != PHASE11_QUALITY_CONTRACT_SPEC_HASH:
        raise ValueError("Phase11 quality contract version/hash bozuk")
    for key in (
        "attestationRecordId", "datasetId", "authorityFamily", "dependencyDomain",
        "sourceArtifactLogicalPath", "sourceArtifactLogicalSha256", "sourceRecordId",
        "sourceRecordCanonicalSha256", "sourceSchemaVersion", "sourceEngineVersion",
    ):
        if not isinstance(row[key], str) or not row[key]:
            raise ValueError(f"Phase11 {key} non-empty str olmalıdır")
    if row["authorityFamily"] not in AUTHORITY_FAMILY_ORDER:
        raise ValueError("Phase11 authorityFamily unsupported")
    if row["dependencyDomain"] not in DEPENDENCY_DOMAINS:
        raise ValueError("Phase11 dependencyDomain unsupported")
    if row["dependencyDomain"] != _SOURCE_ADAPTER_EXPECTATIONS[row["authorityFamily"]]["domain"]:
        raise ValueError("Phase11 dependencyDomain family contract ile uyuşmuyor")
    for key in ("sourceArtifactLogicalSha256", "sourceRecordCanonicalSha256", "qualityContractSpecHash"):
        if len(row[key]) != 64:
            raise ValueError(f"Phase11 {key} SHA256 olmalıdır")
    source_time = row["sourceTimeMs"]
    if source_time is not None and (
        isinstance(source_time, bool) or not isinstance(source_time, int) or source_time < 0
    ):
        raise ValueError("Phase11 sourceTimeMs non-negative int/null olmalıdır")
    for key in ("sourceSemanticVersion", "sourceSpecHash"):
        if row[key] is not None and (not isinstance(row[key], str) or not row[key]):
            raise ValueError(f"Phase11 {key} non-empty str/null olmalıdır")
    for key in ("qualityProjection", "reasonProjection", "coverageProjection", "applicabilityEvidence"):
        if not isinstance(row[key], Mapping):
            raise ValueError(f"Phase11 {key} mapping olmalıdır")
    expected_id = _attestation_id(row["datasetId"], row["authorityFamily"], row["sourceRecordId"])
    if row["attestationRecordId"] != expected_id:
        raise ValueError("Phase11 attestationRecordId deterministic identity ile uyuşmuyor")
    _assert_no_floats(dict(row))
    _canonical_json(dict(row))


class Phase11QualityAttestationStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="attestationRecordId", validator=validate_phase11_quality_attestation_record)


def record_local_semantic_projection(row: Mapping[str, Any]) -> dict[str, Any]:
    """A3 temporal anchor: deliberately excludes whole-artifact logical SHA."""
    validate_phase11_quality_attestation_record(row)
    keys = _PHASE11_QUALITY_SEMANTIC_MANIFEST["recordLocalTemporalProjection"]
    return {key: copy.deepcopy(row[key]) for key in keys}


def _stage4_rows(dataset_id: str, root: Path, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_STAGE4)
        qbf = source.get("qualityByFamily") if isinstance(source.get("qualityByFamily"), Mapping) else {}
        features = source.get("features") if isinstance(source.get("features"), Mapping) else {}
        summary = source.get("marketStructureSummary") if isinstance(source.get("marketStructureSummary"), Mapping) else {}
        bar = source.get("latestClosed15mBar") if isinstance(source.get("latestClosed15mBar"), Mapping) else {}
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_STAGE4, source_path=FEATURE_PATH_FILENAME,
            source_artifact_sha=source_sha, source_record=source, source_record_id=str(source["pathSnapshotId"]),
            source_time_ms=int(source["analysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"dataQuality": source.get("dataQuality"), "qualityByFamily": copy.deepcopy(dict(qbf))},
            reason_projection={
                "qualityReasons": _copy_native_string_list_field(source, "qualityReasons", authority=FAMILY_STAGE4),
                "missingFeatures": _copy_native_string_list_field(source, "missingFeatures", authority=FAMILY_STAGE4),
            },
            coverage_projection={
                "latestClosed15mBarOpenTimeMs": bar.get("openTimeMs"),
                "latestClosed15mBarCloseTimeMs": bar.get("closeTimeMs"),
                "marketStructureStatus": summary.get("status"),
            },
            applicability_evidence={
                "spotDataQuality": features.get("spotDataQuality"),
                "spotFamilyQuality": qbf.get("spot"),
                "nativeOnly": True,
            },
        ))
    return output


def _stage5_rows(dataset_id: str, root: Path, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_STAGE5)
        running = source.get("runningState") if isinstance(source.get("runningState"), Mapping) else {}
        phase = source.get("temporalMarketPhase") if isinstance(source.get("temporalMarketPhase"), Mapping) else {}
        deltas = source.get("deltas") if isinstance(source.get("deltas"), Mapping) else {}
        delta_availability = {
            str(window): bool(payload.get("available"))
            for window, payload in sorted(deltas.items()) if isinstance(payload, Mapping)
        }
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_STAGE5, source_path=DERIVED_PATH_FILENAME,
            source_artifact_sha=source_sha, source_record=source, source_record_id=str(source["pathSnapshotId"]),
            source_time_ms=int(source["analysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"dataQuality": source.get("dataQuality"), "derivedQuality": copy.deepcopy(dict(source.get("derivedQuality") or {}))},
            reason_projection={
                "missingDerivedFeatures": _copy_native_string_list_field(source, "missingDerivedFeatures", authority=FAMILY_STAGE5),
                "marketPhaseReasonCodes": _copy_native_string_list_field(phase, "reasonCodes", authority=FAMILY_STAGE5),
            },
            coverage_projection={
                "runningStateHistoryComplete": running.get("runningStateHistoryComplete"),
                "marketPhaseHistoryComplete": phase.get("marketPhaseHistoryComplete"),
                "deltaAvailability": delta_availability,
            },
            applicability_evidence={"nativeOnly": True},
        ))
    return output


def _universal_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_UNIVERSAL5M)
        running = source.get("runningState") if isinstance(source.get("runningState"), Mapping) else {}
        context = source.get("latestKnown15mContext") if isinstance(source.get("latestKnown15mContext"), Mapping) else {}
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_UNIVERSAL5M,
            source_path=UNIVERSAL_5M_PATH_RELATIVE.as_posix(), source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["pathSnapshotId"]),
            source_time_ms=int(source["analysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"dataQuality": source.get("dataQuality"), "qualityByFamily": copy.deepcopy(dict(source.get("qualityByFamily") or {}))},
            reason_projection={
                "qualityReasons": _copy_native_string_list_field(source, "qualityReasons", authority=FAMILY_UNIVERSAL5M),
                "missingFeatures": _copy_native_string_list_field(source, "missingFeatures", authority=FAMILY_UNIVERSAL5M),
            },
            coverage_projection={
                "scheduledBoundaryMs": int(source["analysisTimeMs"]),
                "closed5mBarPresent": source.get("closed5mBar") is not None,
                "runningStateHistoryComplete": running.get("runningStateHistoryComplete"),
                "stage4ContextSourceAnalysisTimeMs": context.get("sourceAnalysisTimeMs"),
                "oiObservedAtMs": context.get("oiObservedAtMs"),
            },
            applicability_evidence={"nativeOnly": True},
        ))
    return output


def _phase3_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        semantic_version = _source_identity_string_field(
            source, "labelDefinitionVersion", family=FAMILY_PHASE3_OUTCOME, kind="semantic"
        )
        schema, engine, semantic, spec = _source_identity(
            source, family=FAMILY_PHASE3_OUTCOME, semantic_version=semantic_version
        )
        quality: dict[str, Any] = {}
        reasons: dict[str, Any] = {}
        coverage: dict[str, Any] = {}
        for key in ("outcome15m", "outcome5m", "outcome1m"):
            value = source[key]
            quality[key] = {
                "coverageQuality": value.get("coverageQuality"),
                "endpointQuality": value.get("endpointQuality"),
                "excursionQuality": value.get("excursionQuality"),
                "thresholdQuality": copy.deepcopy(dict(value.get("thresholdQuality") or {})),
                "barrierQuality": copy.deepcopy(dict(value.get("barrierQuality") or {})),
            }
            reasons[key] = {"missingReason": value.get("missingReason")}
            coverage[key] = {
                "expectedBarCount": value.get("expectedBarCount"),
                "observedBarCount": value.get("observedBarCount"),
                "missingBarBoundariesMs": copy.deepcopy(list(value.get("missingBarBoundariesMs") or [])),
            }
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE3_OUTCOME,
            source_path=CANONICAL_LIFECYCLE_OUTCOMES_FILENAME, source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["outcomeRecordId"]),
            source_time_ms=int(source["outcomeHorizonEndMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection=quality, reason_projection=reasons, coverage_projection=coverage,
            applicability_evidence={
                "nativeOnly": True,
                "sourceResolutionMissingReason": {"1m": source["outcome1m"].get("missingReason")},
                "noPhase11ApplicabilityRemap": True,
            },
        ))
    return output


def _phase4_evaluation_rows(dataset_id: str, source_sha: str, stage5_rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in stage5_rows:
        # The source row semantic identity is Stage5; V1 state identity is the
        # adapter semantic contract because evaluate_v1_stage5_row is a pure
        # projection over that durable record.
        schema, engine, _semantic, _spec = _source_identity(source, family=FAMILY_PHASE4_V1_EVALUATION,
                                                             semantic_version=V1_STATE_VERSION, spec_hash=V1_STATE_SPEC_HASH)
        status = evaluate_v1_stage5_row(source)
        if status not in {TRIGGERED, NOT_TRIGGERED, NOT_EVALUABLE}:
            raise Phase11QualityAttestationError("Phase4 V1 evaluation native status invalid")
        derived_quality = source.get("derivedQuality") if isinstance(source.get("derivedQuality"), Mapping) else {}
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE4_V1_EVALUATION,
            source_path=DERIVED_PATH_FILENAME, source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["pathSnapshotId"]),
            source_time_ms=int(source["analysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=V1_STATE_VERSION, source_spec_hash=V1_STATE_SPEC_HASH,
            quality_projection={"evaluationStatus": status},
            reason_projection={
                "marketPhaseReasonCodes": _copy_native_string_list_field(
                    source.get("temporalMarketPhase") if isinstance(source.get("temporalMarketPhase"), Mapping) else {},
                    "reasonCodes", authority=FAMILY_PHASE4_V1_EVALUATION,
                )
            },
            coverage_projection={"derivedQuality": copy.deepcopy(dict(derived_quality))},
            applicability_evidence={"nativeTriStateAuthority": "evaluate_v1_stage5_row", "nativeOnly": True},
        ))
    return output


def _phase4_trigger_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        semantic_version = _source_identity_string_field(
            source, "stateVersion", family=FAMILY_PHASE4_V1_TRIGGER, kind="semantic"
        )
        spec_hash = _source_identity_string_field(
            source, "stateSpecHash", family=FAMILY_PHASE4_V1_TRIGGER, kind="spec"
        )
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_PHASE4_V1_TRIGGER,
                                                          semantic_version=semantic_version, spec_hash=spec_hash)
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE4_V1_TRIGGER,
            source_path=V1_TRIGGER_FILENAME, source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["canonicalV1DecisionId"]),
            source_time_ms=int(source["v1FirstTouchAnalysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"triggerStatus": source.get("triggerStatus"), "requiredFeatureQuality": source.get("requiredFeatureQuality")},
            reason_projection={}, coverage_projection={"firstTouchAnalysisTimeMs": source.get("v1FirstTouchAnalysisTimeMs")},
            applicability_evidence={"persistedPositiveFirstTouchOnly": True, "nativeOnly": True},
        ))
    return output


def _phase4_micro_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        semantic_version = _source_identity_string_field(
            source, "stateVersion", family=FAMILY_PHASE4_MICRO, kind="semantic"
        )
        spec_hash = _source_identity_string_field(
            source, "stateSpecHash", family=FAMILY_PHASE4_MICRO, kind="spec"
        )
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_PHASE4_MICRO,
                                                          semantic_version=semantic_version, spec_hash=spec_hash)
        running = source.get("runningState") if isinstance(source.get("runningState"), Mapping) else {}
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE4_MICRO,
            source_path=V1_MICRO_PATH_RELATIVE.as_posix(), source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["microSnapshotId"]),
            source_time_ms=int(source["analysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"qualityByFamily": copy.deepcopy(dict(source.get("qualityByFamily") or {}))},
            reason_projection={
                "qualityReasons": _copy_native_string_list_field(source, "qualityReasons", authority=FAMILY_PHASE4_MICRO),
                "missingFeatures": _copy_native_string_list_field(source, "missingFeatures", authority=FAMILY_PHASE4_MICRO),
            },
            coverage_projection={
                "scheduledBoundaryMs": int(source["analysisTimeMs"]),
                "closed1mBarPresent": source.get("closed1mBar") is not None,
                "runningStateHistoryComplete": running.get("runningStateHistoryComplete"),
                "oiObservedAtMs": source.get("oiObservedAtMs"),
                "marketPhaseSourceAnalysisTimeMs": source.get("marketPhaseSourceAnalysisTimeMs"),
                "marketContextSourceAnalysisTimeMs": source.get("marketContextSourceAnalysisTimeMs"),
            },
            applicability_evidence={"canonicalV1DecisionId": source.get("canonicalV1DecisionId"), "nativeOnly": True},
        ))
    return output


def _phase5_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        semantic_version = _source_identity_string_field(
            source, "labelDefinitionVersion", family=FAMILY_PHASE5_EXECUTION_LABEL, kind="semantic"
        )
        spec_hash = _source_identity_string_field(
            source, "policySpecHash", family=FAMILY_PHASE5_EXECUTION_LABEL, kind="spec"
        )
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_PHASE5_EXECUTION_LABEL,
                                                          semantic_version=semantic_version, spec_hash=spec_hash)
        touch = (source.get("staticPeakLock50") or {}).get("touch") if isinstance(source.get("staticPeakLock50"), Mapping) else {}
        if not isinstance(touch, Mapping):
            touch = {}
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE5_EXECUTION_LABEL,
            source_path=LABEL_PATH_RELATIVE.as_posix(), source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["labelRecordId"]),
            source_time_ms=int(source["decisionTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"qualityByFamily": copy.deepcopy(dict(source.get("qualityByFamily") or {})), "preTouchCountQuality": source.get("preTouchCountQuality")},
            reason_projection={
                "qualityReasons": _copy_native_string_list_field(source, "qualityReasons", authority=FAMILY_PHASE5_EXECUTION_LABEL),
                "staticTouchReason": touch.get("reason"),
            },
            coverage_projection={
                "expectedSourceIntervalCount": source.get("expectedSourceIntervalCount"),
                "observedSourceIntervalCount": source.get("observedSourceIntervalCount"),
                "preTouchObservationCount": source.get("preTouchObservationCount"),
                "preTouchMicroObservationCount": source.get("preTouchMicroObservationCount"),
                "preTouchCompletePriceObservationCount": source.get("preTouchCompletePriceObservationCount"),
                "preTouchCompleteFlowObservationCount": source.get("preTouchCompleteFlowObservationCount"),
            },
            applicability_evidence={"canonicalV1DecisionId": source.get("canonicalV1DecisionId"), "nativeOnly": True},
        ))
    return output


def _phase6_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_PHASE6_EXECUTION_SIMULATION)
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE6_EXECUTION_SIMULATION,
            source_path=POLICY_SIMULATIONS_FILENAME, source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["simulationId"]),
            source_time_ms=int(source.get("executionResolvedThroughMs", source["entryTimeMs"])),
            source_schema_version=schema, source_engine_version=engine,
            source_semantic_version=str(source.get("policyVersion")) if source.get("policyVersion") else semantic,
            source_spec_hash=str(source.get("policyConfigHash")) if source.get("policyConfigHash") else spec,
            quality_projection={"simulationQuality": source.get("simulationQuality"), "executionValidationStatus": source.get("executionValidationStatus")},
            reason_projection={"error": source.get("error"), "unresolvedReason": source.get("unresolvedReason")},
            coverage_projection={
                "sourceScheduleType": source.get("sourceScheduleType"),
                "executionResolvedThroughMs": source.get("executionResolvedThroughMs"),
                "eventCount": source.get("eventCount"),
                "decisionCount": source.get("decisionCount"),
            },
            applicability_evidence={"sourceArtifactPresent": True, "nativeOnly": True},
        ))
    return output


def _q10_causal_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_Q10_CAUSAL)
        chosen = source.get("chosenEntry") if isinstance(source.get("chosenEntry"), Mapping) else {}
        status = chosen.get("status")
        if status not in {RESOLVED, UNRESOLVED, NO_ENTRY}:
            raise Phase11QualityAttestationError("Q10 chosenEntry native status invalid")
        cutoff = chosen.get("featureCutoffTimeMs")
        if isinstance(cutoff, bool) or not isinstance(cutoff, int):
            cutoff = int(source["episodeTimeMs"])
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_Q10_CAUSAL,
            source_path=Q10_CAUSAL_PATH_RELATIVE.as_posix(), source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["q10EpisodeId"]),
            source_time_ms=int(cutoff), source_schema_version=schema, source_engine_version=engine,
            source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"qualityByFamily": copy.deepcopy(dict(source.get("qualityByFamily") or {}))},
            reason_projection={
                "qualityReasons": _copy_native_string_list_field(source, "qualityReasons", authority=FAMILY_Q10_CAUSAL),
                "missingFeatures": _copy_native_string_list_field(source, "missingFeatures", authority=FAMILY_Q10_CAUSAL),
            },
            coverage_projection={"featureCutoffTimeMs": int(cutoff)},
            # A1: do not map NO_ENTRY/UNRESOLVED to invented NOT_APPLICABLE.
            applicability_evidence={"chosenEntryStatus": status, "nativeOnly": True, "noPhase11ApplicabilityRemap": True},
        ))
    return output


def _q10_outcome_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        semantic_version = _source_identity_string_field(
            source, "labelDefinitionVersion", family=FAMILY_Q10_OUTCOME, kind="semantic"
        )
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_Q10_OUTCOME,
                                                          semantic_version=semantic_version)
        outcome = source.get("outcome") if isinstance(source.get("outcome"), Mapping) else {}
        horizons = outcome.get("horizons") if isinstance(outcome.get("horizons"), Mapping) else {}
        horizon_quality = {
            str(key): (value.get("quality") if isinstance(value, Mapping) else None)
            for key, value in sorted(horizons.items())
        }
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_Q10_OUTCOME,
            source_path=Q10_OUTCOME_PATH_RELATIVE.as_posix(), source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["q10OutcomeRecordId"]),
            source_time_ms=int(source["entryTimeMs"]), source_schema_version=schema, source_engine_version=engine,
            source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"horizonQuality": horizon_quality},
            reason_projection={},
            coverage_projection={"apiRequestCount": source.get("apiRequestCount")},
            applicability_evidence={"entryFamily": source.get("entryFamily"), "nativeOnly": True},
        ))
    return output


def _phase8_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_PHASE8_STRUCTURAL)
        genesis = source.get("genesis") if isinstance(source.get("genesis"), Mapping) else {}
        structural = source.get("structural") if isinstance(source.get("structural"), Mapping) else {}
        quality: dict[str, Any] = {
            "marketStructureQuality": structural.get("marketStructureQuality"),
        }
        # Phase8 has two frozen structural source shapes.  Full Stage4 bindings
        # carry source-native marketStructureQualityReasons; later-consumer
        # pointer bindings intentionally do not.  Phase11 must attest the exact
        # source shape rather than fabricating an empty reason list or requiring
        # a field that Phase8 explicitly forbids on pointer rows.
        binding_mode = structural.get("bindingMode")
        reasons: dict[str, Any] = {}
        if binding_mode == "STAGE4_FULL_SOURCE_CONTEXT":
            reasons["marketStructureQualityReasons"] = _copy_native_string_list_field(
                structural, "marketStructureQualityReasons", authority=FAMILY_PHASE8_STRUCTURAL
            )
        elif binding_mode != "STAGE4_BINDING_POINTER":
            raise Phase11QualityAttestationError(
                f"Phase8 structural bindingMode unsupported: {binding_mode!r}"
            )
        coverage: dict[str, Any] = {
            "boundStage4AnalysisTimeMs": structural.get("boundStage4AnalysisTimeMs"),
        }
        applicability: dict[str, Any] = {
            "genesisApplicability": genesis.get("applicability"),
            "nativeOnly": True,
        }
        if genesis.get("applicability") not in {GENESIS_BOUND, GENESIS_NOT_APPLICABLE}:
            raise Phase11QualityAttestationError("Phase8 Genesis applicability unsupported")
        quality["genesis"] = genesis.get("genesisQuality")
        reasons["genesisReasonCodes"] = _copy_native_string_list_field(
            genesis, "genesisReasonCodes", authority=FAMILY_PHASE8_STRUCTURAL
        )
        reasons["genesisMissingReason"] = genesis.get("genesisMissingReason")
        if binding_mode == "STAGE4_FULL_SOURCE_CONTEXT":
            for name in ("sr15m", "sr1h"):
                family = structural.get(name) if isinstance(structural.get(name), Mapping) else {}
                quality[name] = family.get("quality")
                reasons[f"{name}Reason"] = family.get("reason")
            role = structural.get("roleLifecycle") if isinstance(structural.get("roleLifecycle"), Mapping) else {}
            corrected = role.get("correctedSupport") if isinstance(role.get("correctedSupport"), Mapping) else {}
            target = structural.get("targetAware") if isinstance(structural.get("targetAware"), Mapping) else {}
            tp2 = target.get("tp2") if isinstance(target.get("tp2"), Mapping) else {}
            tp3 = target.get("tp3") if isinstance(target.get("tp3"), Mapping) else {}
            quality["correctedSupport"] = corrected.get("quality")
            quality["roleLifecycle"] = role.get("quality")
            quality["targetTp2"] = tp2.get("quality")
            quality["targetTp3"] = tp3.get("quality")
            reasons["correctedSupportReason"] = corrected.get("reason")
            reasons["roleLifecycleReason"] = role.get("reason")
            reasons["targetTp2Reason"] = tp2.get("reason")
            reasons["targetTp3Reason"] = tp3.get("reason")
            coverage["correctedSupportCandidateCount"] = corrected.get("candidateCount")
            coverage["correctedSupportSourceTimeMs"] = corrected.get("sourceTimeMs")
            applicability["correctedSupportSelectorOutcome"] = corrected.get("selectorOutcome")
        else:
            applicability["structuralBindingMode"] = structural.get("bindingMode")
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_PHASE8_STRUCTURAL,
            source_path=STRUCTURAL_PROVENANCE_PATH_RELATIVE.as_posix(), source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["bindingRecordId"]),
            source_time_ms=int(source["featureCutoffTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection=quality, reason_projection=reasons, coverage_projection=coverage,
            applicability_evidence=applicability,
        ))
    return output


def _market_context_rows(dataset_id: str, source_sha: str, rows: Sequence[Mapping[str, Any]], manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    output = []
    for source in rows:
        schema, engine, semantic, spec = _source_identity(source, family=FAMILY_MARKET_CONTEXT)
        output.append(_build_row(
            dataset_id=dataset_id, family=FAMILY_MARKET_CONTEXT,
            source_path="research_market_context/market_context_summary.jsonl", source_artifact_sha=source_sha,
            source_record=source, source_record_id=str(source["marketContextRowId"]),
            source_time_ms=int(source["analysisTimeMs"]), source_schema_version=schema,
            source_engine_version=engine, source_semantic_version=semantic, source_spec_hash=spec,
            quality_projection={"dataQuality": source.get("dataQuality"), "qualityByFamily": copy.deepcopy(dict(source.get("qualityByFamily") or {}))},
            reason_projection={
                "qualityReasons": _copy_native_string_list_field(source, "qualityReasons", authority=FAMILY_MARKET_CONTEXT),
                "missingFeatures": _copy_native_string_list_field(source, "missingFeatures", authority=FAMILY_MARKET_CONTEXT),
            },
            coverage_projection={
                "scannerSummarySourceAnalysisTimeMs": source.get("scannerSummarySourceAnalysisTimeMs"),
                "activeSymbolsKnown": source.get("activeSymbols") is not None,
                "volumeCandidateSymbolsKnown": source.get("volumeCandidateSymbols") is not None,
                "phase1PassedSymbolsKnown": source.get("phase1PassedSymbols") is not None,
            },
            applicability_evidence={
                "preEntryBindingEnabled": _required_exact_bool(
                    manifest, "preEntryBindingEnabled", authority=FAMILY_MARKET_CONTEXT
                ),
                "preEntryContextVersion": manifest.get("preEntryContextVersion"),
                "nativeOnly": True,
            },
        ))
    return output


def _load_market_context(root: Path, dataset_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    context_path = root / "research_market_context" / "market_context_summary.jsonl"
    manifest_path = root / "research_market_context" / "manifest.json"
    if not artifact_exists(context_path) or not manifest_path.exists():
        raise Phase11QualityAttestationError("PHASE11_SOURCE_MISSING_REQUIRED: PHASE2_MARKET_CONTEXT")
    rows = _read_jsonl(context_path)
    manifest = _read_json(manifest_path)
    validate_canonical_market_context_rows(rows, require_dataset_id=True)
    if not rows or {str(row.get("datasetId")) for row in rows} != {dataset_id}:
        raise Phase11QualityAttestationError("Phase11 market-context dataset universe mismatch")
    if manifest.get("canonicalMarketContextSchemaVersion") != CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION:
        raise Phase11QualityAttestationError("PHASE11_STALE_SOURCE_SCHEMA family=PHASE2_MARKET_CONTEXT manifest")
    if manifest.get("canonicalMarketContextEngineVersion") != CANONICAL_MARKET_CONTEXT_ENGINE_VERSION:
        raise Phase11QualityAttestationError("PHASE11_STALE_SOURCE_ENGINE family=PHASE2_MARKET_CONTEXT manifest")
    if manifest.get("status") not in {"COMPLETE", "PARTIAL"}:
        raise Phase11QualityAttestationError("Phase11 market-context manifest not materialized")
    expected_sha = logical_artifact_sha256(context_path)
    if manifest.get("marketContextSummarySha256") != expected_sha:
        raise Phase11QualityAttestationError("Phase11 market-context manifest SHA mismatch")
    return rows, manifest


def _source_path_for_family(root: Path, family: str) -> Path:
    return root / str(_SOURCE_ADAPTER_EXPECTATIONS[family]["path"])


# Source artifacts consumed transitively by official family loaders.  They do
# not create additional Phase-11 attestation rows, but their logical SHA is
# included in the pre/post immutability snapshot when durable and present.
_DEPENDENCY_INTEGRITY_PATHS = (
    MARKET_STRUCTURE_RAW_FILENAME,
    "research_market_context/manifest.json",
    "role_policy_observations.jsonl",
    "research_market_context/candidate_context_features.jsonl",
)


def _source_sha_map(root: Path, *, include_optional_if_present: bool = True) -> dict[str, str]:
    paths: set[str] = set()
    for family in AUTHORITY_FAMILY_ORDER:
        expectation = _SOURCE_ADAPTER_EXPECTATIONS[family]
        relative = str(expectation["path"])
        path = root / relative
        if expectation.get("optional") and not artifact_exists(path):
            continue
        if not artifact_exists(path):
            # Some source paths (Stage5 shared by V1 evaluation) duplicate an
            # earlier family and will be rejected later by authoritative loader.
            raise Phase11QualityAttestationError(f"PHASE11_SOURCE_MISSING_REQUIRED: {family}:{relative}")
        paths.add(relative)
    for relative in _DEPENDENCY_INTEGRITY_PATHS:
        path = root / relative
        if artifact_exists(path):
            paths.add(relative)
    return {relative: logical_artifact_sha256(root / relative) for relative in sorted(paths)}


def _authoritative_projection(root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dataset_id = _dataset_id(root)

    # A4: every call below is a loader/validator or pure projection helper.
    # No producer, provider, refetch or source rebuild entry point is invoked.
    stage4_rows, _raw = load_and_validate_stage4_inputs(root / FEATURE_PATH_FILENAME, root / MARKET_STRUCTURE_RAW_FILENAME)
    stage5_rows, _stage5_summary = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _universal_summary = load_and_validate_universal_5m_outputs(root)
    phase3_rows, _phase3_summary = load_and_validate_canonical_lifecycle_outcome_outputs(run_dir=root)
    trigger_rows, _trigger_summary = load_and_validate_v1_trigger_outputs(root)
    micro_rows, _micro_summary = load_and_validate_v1_micro_1m_outputs(root)
    phase5_rows, _phase5_summary = load_and_validate_v1_micro_execution_label_outputs(root)
    _q10_tail_rows, q10_causal_rows, q10_outcome_rows = load_and_validate_q10_reversal_outputs(root)
    phase8_rows, _phase8_summary = load_and_validate_structural_provenance_outputs(root)
    market_rows, market_manifest = _load_market_context(root, dataset_id)

    optional_absent: list[str] = []
    phase6_rows: list[dict[str, Any]] = []
    phase6_path = root / POLICY_SIMULATIONS_FILENAME
    if artifact_exists(phase6_path):
        phase6_rows, _phase6_events, _phase6_summary = load_and_validate_policy_simulation_outputs(run_dir=root)
    else:
        # A1: absence of this optional producer is not converted to NOT_APPLICABLE.
        optional_absent.append(FAMILY_PHASE6_EXECUTION_SIMULATION)

    source_sha = _source_sha_map(root)
    projected: list[dict[str, Any]] = []
    projected.extend(_stage4_rows(dataset_id, root, source_sha[FEATURE_PATH_FILENAME], stage4_rows))
    projected.extend(_stage5_rows(dataset_id, root, source_sha[DERIVED_PATH_FILENAME], stage5_rows))
    projected.extend(_universal_rows(dataset_id, source_sha[UNIVERSAL_5M_PATH_RELATIVE.as_posix()], universal_rows))
    projected.extend(_phase3_rows(dataset_id, source_sha[CANONICAL_LIFECYCLE_OUTCOMES_FILENAME], phase3_rows))
    projected.extend(_phase4_evaluation_rows(dataset_id, source_sha[DERIVED_PATH_FILENAME], stage5_rows))
    projected.extend(_phase4_trigger_rows(dataset_id, source_sha[V1_TRIGGER_FILENAME], trigger_rows))
    projected.extend(_phase4_micro_rows(dataset_id, source_sha[V1_MICRO_PATH_RELATIVE.as_posix()], micro_rows))
    projected.extend(_phase5_rows(dataset_id, source_sha[LABEL_PATH_RELATIVE.as_posix()], phase5_rows))
    if phase6_rows:
        projected.extend(_phase6_rows(dataset_id, source_sha[POLICY_SIMULATIONS_FILENAME], phase6_rows))
    projected.extend(_q10_causal_rows(dataset_id, source_sha[Q10_CAUSAL_PATH_RELATIVE.as_posix()], q10_causal_rows))
    projected.extend(_q10_outcome_rows(dataset_id, source_sha[Q10_OUTCOME_PATH_RELATIVE.as_posix()], q10_outcome_rows))
    projected.extend(_phase8_rows(dataset_id, source_sha[STRUCTURAL_PROVENANCE_PATH_RELATIVE.as_posix()], phase8_rows))
    projected.extend(_market_context_rows(dataset_id, source_sha["research_market_context/market_context_summary.jsonl"], market_rows, market_manifest))

    order = {family: index for index, family in enumerate(AUTHORITY_FAMILY_ORDER)}
    projected.sort(key=lambda row: (order[row["authorityFamily"]], row["sourceRecordId"]))
    ids = [row["attestationRecordId"] for row in projected]
    if len(ids) != len(set(ids)):
        raise Phase11QualityAttestationError("Phase11 projected attestation duplicate IDs")
    return projected, {
        "datasetId": dataset_id,
        "sourceArtifactLogicalSha256ByPath": source_sha,
        "optionalAuthorityFamiliesAbsent": sorted(optional_absent),
    }


def _atomic_write_rows(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    store = Phase11QualityAttestationStore(temporary)
    store.append_many([dict(row) for row in rows])
    store.ensure_exists()
    os.replace(temporary, path)


def _summary_projection(rows: Sequence[Mapping[str, Any]], authority: Mapping[str, Any], attestation_sha: str) -> dict[str, Any]:
    family_counts = Counter(str(row["authorityFamily"]) for row in rows)
    domain_counts = Counter(str(row["dependencyDomain"]) for row in rows)
    ids = sorted(str(row["attestationRecordId"]) for row in rows)
    return {
        "schemaVersion": PHASE11_QUALITY_ATTESTATION_SCHEMA_VERSION,
        "engineVersion": PHASE11_QUALITY_ATTESTATION_ENGINE_VERSION,
        "qualityContractVersion": PHASE11_QUALITY_CONTRACT_VERSION,
        "qualityContractSpecHash": PHASE11_QUALITY_CONTRACT_SPEC_HASH,
        "datasetId": authority["datasetId"],
        "persistedAttestationCount": len(rows),
        "authorityFamilyCounts": {key: family_counts[key] for key in sorted(family_counts)},
        "dependencyDomainCounts": {key: domain_counts[key] for key in sorted(domain_counts)},
        "attestationUniverseHash": hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest(),
        "sourceArtifactLogicalSha256ByPath": dict(sorted(authority["sourceArtifactLogicalSha256ByPath"].items())),
        "optionalAuthorityFamiliesAbsent": list(authority["optionalAuthorityFamiliesAbsent"]),
        "attestationArtifactSha256": attestation_sha,
        "sourcePrePostShaParity": "PASS",
        "marketDataRequestCount": 0,
    }


def run_phase11_quality_attestation_artifacts(run_dir: str | Path) -> dict[str, Any]:
    root = Path(run_dir)
    before = _source_sha_map(root)
    rows, authority = _authoritative_projection(root)
    after_projection = _source_sha_map(root)
    if before != after_projection:
        raise Phase11QualityAttestationError("PHASE11_SOURCE_MUTATED_DURING_VALIDATION")
    path = root / QUALITY_ATTESTATION_PATH_RELATIVE
    _atomic_write_rows(path, rows)
    after_write = _source_sha_map(root)
    if before != after_write:
        raise Phase11QualityAttestationError("PHASE11_SOURCE_MUTATED_BY_ATTESTATION_WRITE")
    summary = _summary_projection(rows, authority, logical_artifact_sha256(path))
    write_json_atomic(root / QUALITY_ATTESTATION_SUMMARY_RELATIVE, summary)
    # Official re-read immediately after durable write.
    load_and_validate_phase11_quality_attestation_outputs(root)
    return summary


def load_and_validate_phase11_quality_attestation_outputs(run_dir: str | Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    root = Path(run_dir)
    path = root / QUALITY_ATTESTATION_PATH_RELATIVE
    if not artifact_exists(path):
        raise Phase11QualityAttestationError("Phase11 quality attestation artifact missing")

    # Source-first authoritative replay.  Persisted attestation and summary are
    # not consulted until the canonical expected universe is rebuilt.
    expected, authority = _authoritative_projection(root)
    actual = Phase11QualityAttestationStore(path).payloads_in_file_order()

    expected_ids = [str(row["attestationRecordId"]) for row in expected]
    actual_ids = [str(row["attestationRecordId"]) for row in actual]
    if len(actual_ids) != len(set(actual_ids)):
        raise Phase11QualityAttestationError("PHASE11_ATTESTATION_DUPLICATE_ID")
    if set(actual_ids) != set(expected_ids):
        missing = sorted(set(expected_ids) - set(actual_ids))
        extra = sorted(set(actual_ids) - set(expected_ids))
        raise Phase11QualityAttestationError(
            f"PHASE11_EXACT_ATTESTATION_UNIVERSE_MISMATCH missing={missing[:5]} extra={extra[:5]}"
        )

    actual_by_id = {str(row["attestationRecordId"]): row for row in actual}
    expected_by_id = {str(row["attestationRecordId"]): row for row in expected}
    for record_id in sorted(expected_by_id):
        if _canonical_json(actual_by_id[record_id]) != _canonical_json(expected_by_id[record_id]):
            raise Phase11QualityAttestationError(
                f"PHASE11_QUALITY_REPROJECTION_MISMATCH: {record_id}"
            )

    try:
        summary = json.loads((root / QUALITY_ATTESTATION_SUMMARY_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase11QualityAttestationError(f"Phase11 summary unreadable: {error}") from error
    if not isinstance(summary, dict):
        raise Phase11QualityAttestationError("Phase11 summary dict olmalıdır")
    expected_summary = _summary_projection(actual, authority, logical_artifact_sha256(path))
    if _canonical_json(summary) != _canonical_json(expected_summary):
        raise Phase11QualityAttestationError("PHASE11_SUMMARY_AUTHORITATIVE_REPROJECTION_MISMATCH")
    return actual, summary


__all__ = [
    "PHASE11_QUALITY_ATTESTATION_SCHEMA_VERSION",
    "PHASE11_QUALITY_ATTESTATION_ENGINE_VERSION",
    "PHASE11_QUALITY_CONTRACT_VERSION",
    "PHASE11_QUALITY_CONTRACT_SPEC_HASH",
    "QUALITY_ATTESTATION_PATH_RELATIVE",
    "QUALITY_ATTESTATION_SUMMARY_RELATIVE",
    "AUTHORITY_FAMILY_ORDER",
    "DEPENDENCY_DOMAINS",
    "DOMAIN_CAUSAL_CONTEXT",
    "DOMAIN_FUTURE_LABEL_QUALITY",
    "DOMAIN_EXECUTION_SIMULATION",
    "FAMILY_STAGE4", "FAMILY_STAGE5", "FAMILY_UNIVERSAL5M",
    "FAMILY_PHASE3_OUTCOME", "FAMILY_PHASE4_V1_EVALUATION",
    "FAMILY_PHASE4_V1_TRIGGER", "FAMILY_PHASE4_MICRO",
    "FAMILY_PHASE5_EXECUTION_LABEL", "FAMILY_PHASE6_EXECUTION_SIMULATION",
    "FAMILY_Q10_CAUSAL", "FAMILY_Q10_OUTCOME", "FAMILY_PHASE8_STRUCTURAL",
    "FAMILY_MARKET_CONTEXT",
    "Phase11QualityAttestationError",
    "Phase11QualityAttestationStore",
    "validate_phase11_quality_attestation_record",
    "record_local_semantic_projection",
    "run_phase11_quality_attestation_artifacts",
    "load_and_validate_phase11_quality_attestation_outputs",
]
