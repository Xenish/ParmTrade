"""Phase-12 deterministic research-readiness validator.

Phase-12 is a read-only gate over already engineered, durable evidence.  It never
fetches market data, repairs missingness, rebuilds producers, runs research, or
writes into the source run.  Readiness results are persisted in a separate
standalone workspace and are always reprojected from source/external evidence by
the official loader.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from artifact_catalog import (
    ARTIFACT_CODEC,
    ARTIFACT_CODEC_LEVEL,
    ARTIFACT_CODEC_VERSION_CONSTRAINT,
    ARTIFACT_LAYOUT_VERSION,
    ARTIFACT_MANIFEST_RELATIVE_PATH,
    ARTIFACT_MANIFEST_SCHEMA_VERSION,
    ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
    ARTIFACT_SIZE_REPORT_RELATIVE_PATH,
    ARTIFACT_SIZE_REPORT_SCHEMA_VERSION,
    artifact_exists,
    load_artifact_manifest,
    logical_artifact_sha256,
    logical_artifact_size,
    open_artifact_text,
    representation_conflicts,
)
from post_entry_research.analysis_lab.config import AnalysisConfig, stable_hash
from post_entry_research.analysis_lab.hypothesis import CONFIRMATORY, FROZEN, validate_hypothesis
from post_entry_research.analysis_lab.source_registry import (
    KNOWLEDGE_STATUSES as ANALYSIS_KNOWLEDGE_STATUSES,
    canonical_source_key,
    read_source_registry,
)
from post_entry_research.analysis_lab.splits import SPLIT_ROLES, SplitSpec
from post_entry_research.quality_attestation import (
    DOMAIN_CAUSAL_CONTEXT,
    DOMAIN_EXECUTION_SIMULATION,
    DOMAIN_FUTURE_LABEL_QUALITY,
    FAMILY_MARKET_CONTEXT,
    FAMILY_PHASE3_OUTCOME,
    FAMILY_PHASE4_MICRO,
    FAMILY_PHASE4_V1_EVALUATION,
    FAMILY_PHASE4_V1_TRIGGER,
    FAMILY_PHASE5_EXECUTION_LABEL,
    FAMILY_PHASE6_EXECUTION_SIMULATION,
    FAMILY_PHASE8_STRUCTURAL,
    FAMILY_Q10_CAUSAL,
    FAMILY_Q10_OUTCOME,
    FAMILY_STAGE4,
    FAMILY_STAGE5,
    FAMILY_UNIVERSAL5M,
    PHASE11_QUALITY_CONTRACT_SPEC_HASH,
    QUALITY_ATTESTATION_PATH_RELATIVE,
    load_and_validate_phase11_quality_attestation_outputs,
)
from post_entry_research.structural_provenance import (
    GENESIS_BOUND,
    STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
    STRUCTURAL_PROVENANCE_PATH_RELATIVE,
    load_and_validate_structural_provenance_outputs,
)


PHASE12_READINESS_SCHEMA_VERSION = "1.0"
PHASE12_READINESS_ENGINE_VERSION = "1.0-durable-readiness-reprojection"
PHASE12_READINESS_CONTRACT_VERSION = "1.0"

READINESS_DIR = Path("research_readiness")
READINESS_PATH_RELATIVE = READINESS_DIR / "phase12_research_readiness.jsonl"
READINESS_SUMMARY_RELATIVE = READINESS_DIR / "phase12_research_readiness_summary.json"
READINESS_MANIFEST_RELATIVE = READINESS_DIR / "phase12_research_readiness_manifest.json"

PROFILE_ENGINEERING_INTEGRITY = "ENGINEERING_INTEGRITY"
PROFILE_SEEN_DATE_REHEARSAL = "SEEN_DATE_REHEARSAL"
PROFILE_PRISTINE_OOS = "PRISTINE_OOS"
PROFILE_ORDER = (
    PROFILE_ENGINEERING_INTEGRITY,
    PROFILE_SEEN_DATE_REHEARSAL,
    PROFILE_PRISTINE_OOS,
)

CAP_ENGINEERING_CORE = "ENGINEERING_CORE"
CAP_Q02_GENESIS = "Q02_GENESIS_RESEARCH"
CAP_Q04_TARGET_CAPACITY = "Q04_TARGET_CAPACITY"
CAP_Q04_TARGET_AWARE = "Q04_TARGET_AWARE"
CAP_Q06_SR_STRUCTURAL = "Q06_SR_STRUCTURAL"
CAP_Q08_DYNAMIC_ORDERING = "Q08_DYNAMIC_ORDERING"
CAP_Q09_PROFIT_MANAGEMENT = "Q09_PROFIT_MANAGEMENT"
CAP_Q10_REVERSAL_NATIVE = "Q10_REVERSAL_NATIVE"
CAP_Q11_MARKET_REGIME = "Q11_MARKET_REGIME"
CAP_EXECUTION_SIMULATION = "EXECUTION_SIMULATION"
RESEARCH_CAPABILITY_ORDER = (
    CAP_Q02_GENESIS,
    CAP_Q04_TARGET_CAPACITY,
    CAP_Q04_TARGET_AWARE,
    CAP_Q06_SR_STRUCTURAL,
    CAP_Q08_DYNAMIC_ORDERING,
    CAP_Q09_PROFIT_MANAGEMENT,
    CAP_Q10_REVERSAL_NATIVE,
    CAP_Q11_MARKET_REGIME,
    CAP_EXECUTION_SIMULATION,
)
ALL_CAPABILITIES = (CAP_ENGINEERING_CORE, *RESEARCH_CAPABILITY_ORDER)

VERDICT_READY = "READY"
VERDICT_BLOCKED = "BLOCKED"
VERDICT_BLOCKED_EXTERNAL_GATE = "BLOCKED_EXTERNAL_GATE"
VERDICT_BLOCKED_EXTERNAL_PREREQUISITE = "BLOCKED_EXTERNAL_PREREQUISITE"
VERDICTS = frozenset({
    VERDICT_READY,
    VERDICT_BLOCKED,
    VERDICT_BLOCKED_EXTERNAL_GATE,
    VERDICT_BLOCKED_EXTERNAL_PREREQUISITE,
})

# Readiness-only reasons.  They are deliberately not scientific quality reasons.
R_SOURCE_VALIDATION_FAILED = "READINESS_SOURCE_VALIDATION_FAILED"
R_MANIFEST_INTEGRITY_FAILED = "READINESS_ARTIFACT_MANIFEST_INTEGRITY_FAILED"
R_PHASE8_FAILED = "READINESS_PHASE8_PROVENANCE_VALIDATION_FAILED"
R_PHASE11_FAILED = "READINESS_PHASE11_ATTESTATION_VALIDATION_FAILED"
R_OPTIONAL_PRODUCER_ABSENT = "READINESS_OPTIONAL_PRODUCER_ABSENT"
R_REQUIRED_NATIVE_APPLICABILITY_UNSATISFIED = "READINESS_REQUIRED_NATIVE_APPLICABILITY_UNSATISFIED"
R_M3_PENDING = "READINESS_PHASE0_M3_PENDING"
R_M3_NOT_PASSED = "READINESS_PHASE0_M3_NOT_PASSED"
R_M3_EVIDENCE_INVALID = "READINESS_PHASE0_M3_EVIDENCE_INVALID"
R_PRISTINE_DECLARATION_MISSING = "READINESS_PRISTINE_DECLARATION_MISSING"
R_PRISTINE_EVIDENCE_INVALID = "READINESS_PRISTINE_EXTERNAL_EVIDENCE_INVALID"
R_PRISTINE_CAPABILITY_DECLARATION_MISSING = "READINESS_PRISTINE_CAPABILITY_DECLARATION_MISSING"
R_HYPOTHESES_NOT_FROZEN = "READINESS_HYPOTHESES_NOT_FROZEN"
R_PROTOCOL_NOT_FROZEN = "READINESS_EVALUATION_PROTOCOL_NOT_FROZEN"
R_PRISTINE_RANGE_MISMATCH = "READINESS_PRISTINE_RANGE_NOT_DECLARED"
R_OOS_LEDGER_MISSING = "READINESS_OOS_LEDGER_MISSING"
R_OOS_LEDGER_INVALID = "READINESS_OOS_LEDGER_INVALID"
R_OOS_LEDGER_CURRENT_PRISTINE_MISSING = "READINESS_OOS_LEDGER_CURRENT_PRISTINE_MISSING"
R_OOS_LEDGER_NOT_PRISTINE = "READINESS_OOS_LEDGER_NOT_PRISTINE"
R_OOS_OVERLAP_PREVIOUSLY_SEEN = "READINESS_OOS_INTERVAL_PREVIOUSLY_SEEN_OR_CONSUMED"
R_SOURCE_REGISTRY_PREVIOUSLY_SEEN = "READINESS_OOS_SOURCE_REGISTRY_PREVIOUSLY_SEEN"
R_HOLDOUT_LEDGER_PREVIOUSLY_ACCESSED = "READINESS_OOS_HOLDOUT_PREVIOUSLY_ACCESSED"
R_LEGACY_ACCESS_INTERVAL_UNRESOLVED = "READINESS_OOS_LEGACY_ACCESS_INTERVAL_UNRESOLVED"
R_PRISTINE_HISTORY_INVALID = "READINESS_PRISTINE_HISTORY_EVIDENCE_INVALID"

REASON_ORDER = (
    R_SOURCE_VALIDATION_FAILED,
    R_MANIFEST_INTEGRITY_FAILED,
    R_PHASE8_FAILED,
    R_PHASE11_FAILED,
    R_OPTIONAL_PRODUCER_ABSENT,
    R_REQUIRED_NATIVE_APPLICABILITY_UNSATISFIED,
    R_M3_PENDING,
    R_M3_NOT_PASSED,
    R_M3_EVIDENCE_INVALID,
    R_PRISTINE_DECLARATION_MISSING,
    R_PRISTINE_EVIDENCE_INVALID,
    R_PRISTINE_CAPABILITY_DECLARATION_MISSING,
    R_HYPOTHESES_NOT_FROZEN,
    R_PROTOCOL_NOT_FROZEN,
    R_PRISTINE_RANGE_MISMATCH,
    R_OOS_LEDGER_MISSING,
    R_OOS_LEDGER_INVALID,
    R_OOS_LEDGER_CURRENT_PRISTINE_MISSING,
    R_OOS_LEDGER_NOT_PRISTINE,
    R_OOS_OVERLAP_PREVIOUSLY_SEEN,
    R_SOURCE_REGISTRY_PREVIOUSLY_SEEN,
    R_HOLDOUT_LEDGER_PREVIOUSLY_ACCESSED,
    R_LEGACY_ACCESS_INTERVAL_UNRESOLVED,
    R_PRISTINE_HISTORY_INVALID,
)
_REASON_RANK = {reason: index for index, reason in enumerate(REASON_ORDER)}

# A1: exact frozen PHASE-0 external gate.  Phase-12 does not define a new test set.
PHASE0_FROZEN_M3_NODE_IDS = (
    "test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance",
    "test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic",
)
PHASE0_FROZEN_M3_EXPECTED_PASSED = 2
PHASE0_FROZEN_M3_EXPECTED_SKIPPED = 0
PHASE0_FROZEN_M3_EXPECTED_FAILED = 0
PHASE0_FROZEN_TEST_FILE_SHA256 = "03e64d9d0816fdf86ac4e7b8b13581556f357097e989db69f3dcb1279c2cbc18"
PHASE0_FROZEN_RELEASE_NOTES_SHA256 = "4a38c0fcc4555012ebf0370221244875d72302044a0559d1653647cdd798dbe5"
PHASE0_FROZEN_M3_FIXTURE_IDENTITIES = (
    {
        "path": "fixtures/append_only_phase2_full_stage_v1.zip",
        "sha256": "a50f32168b9a0e2d26af2e42423dcafe141d8e012751e31cc921f650cc553468",
    },
)
PHASE0_M3_EVIDENCE_FILENAME = "phase0_m3_external_runtime.json"

PRISTINE_DECLARATION_FILENAME = "pristine_oos_prerequisites.json"
MINIMUM_OOS_LEDGER_FILENAME = "minimum_oos_consumption_ledger.jsonl"
M3_EVIDENCE_SCHEMA_VERSION = "1.1"
PRISTINE_DECLARATION_SCHEMA_VERSION = "1.0"
MINIMUM_OOS_LEDGER_SCHEMA_VERSION = "1.0"

KNOWLEDGE_PRISTINE = "PRISTINE"
KNOWLEDGE_SEEN = "SEEN"
KNOWLEDGE_CONSUMED = "CONSUMED"
MINIMUM_LEDGER_KNOWLEDGE_STATES = frozenset({KNOWLEDGE_PRISTINE, KNOWLEDGE_SEEN, KNOWLEDGE_CONSUMED})

# Required Phase11 authorities.  Presence/quality semantics stay Phase11-native;
# Phase12 only chooses which already-attested authorities a capability depends on.
CAPABILITY_REQUIREMENTS: dict[str, dict[str, Any]] = {
    CAP_Q02_GENESIS: {
        "families": (FAMILY_STAGE4, FAMILY_PHASE8_STRUCTURAL, FAMILY_PHASE3_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q04_TARGET_CAPACITY: {
        "families": (FAMILY_STAGE4, FAMILY_PHASE3_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q04_TARGET_AWARE: {
        "families": (FAMILY_STAGE4, FAMILY_PHASE8_STRUCTURAL, FAMILY_PHASE3_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q06_SR_STRUCTURAL: {
        "families": (FAMILY_STAGE4, FAMILY_PHASE8_STRUCTURAL, FAMILY_PHASE3_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q08_DYNAMIC_ORDERING: {
        "families": (FAMILY_STAGE5, FAMILY_UNIVERSAL5M, FAMILY_PHASE3_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q09_PROFIT_MANAGEMENT: {
        "families": (
            FAMILY_STAGE5, FAMILY_UNIVERSAL5M, FAMILY_PHASE4_V1_EVALUATION,
            FAMILY_PHASE4_V1_TRIGGER, FAMILY_PHASE4_MICRO,
            FAMILY_PHASE5_EXECUTION_LABEL, FAMILY_PHASE3_OUTCOME,
        ),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q10_REVERSAL_NATIVE: {
        "families": (FAMILY_Q10_CAUSAL, FAMILY_Q10_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_Q11_MARKET_REGIME: {
        "families": (FAMILY_MARKET_CONTEXT, FAMILY_STAGE4, FAMILY_PHASE3_OUTCOME),
        "domains": (DOMAIN_CAUSAL_CONTEXT, DOMAIN_FUTURE_LABEL_QUALITY),
    },
    CAP_EXECUTION_SIMULATION: {
        "families": (FAMILY_PHASE6_EXECUTION_SIMULATION,),
        "domains": (DOMAIN_EXECUTION_SIMULATION,),
        "optionalProducer": True,
    },
}

_PHASE12_SEMANTIC_MANIFEST = {
    "schemaVersion": PHASE12_READINESS_SCHEMA_VERSION,
    "engineVersion": PHASE12_READINESS_ENGINE_VERSION,
    "contractVersion": PHASE12_READINESS_CONTRACT_VERSION,
    "profiles": list(PROFILE_ORDER),
    "capabilityOrder": list(RESEARCH_CAPABILITY_ORDER),
    "exactUniverse": "1 ENGINEERING_CORE + 9 SEEN_DATE + 9 PRISTINE_OOS = 19",
    "verdicts": sorted(VERDICTS),
    "reasonOrder": list(REASON_ORDER),
    "capabilityRequirements": CAPABILITY_REQUIREMENTS,
    "phase11SpecHash": PHASE11_QUALITY_CONTRACT_SPEC_HASH,
    "phase8BindingSpecHash": STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
    "phase0FrozenM3NodeIds": list(PHASE0_FROZEN_M3_NODE_IDS),
    "phase0FrozenM3Counts": {
        "passed": PHASE0_FROZEN_M3_EXPECTED_PASSED,
        "skipped": PHASE0_FROZEN_M3_EXPECTED_SKIPPED,
        "failed": PHASE0_FROZEN_M3_EXPECTED_FAILED,
    },
    "phase0FrozenM3FixtureIdentities": list(PHASE0_FROZEN_M3_FIXTURE_IDENTITIES),
    "externalEvidenceSchemas": {
        "m3": M3_EVIDENCE_SCHEMA_VERSION,
        "pristineDeclaration": PRISTINE_DECLARATION_SCHEMA_VERSION,
        "minimumOosLedger": MINIMUM_OOS_LEDGER_SCHEMA_VERSION,
    },
    "phase0FrozenContractSourceIdentity": {
        "testFileSha256": PHASE0_FROZEN_TEST_FILE_SHA256,
        "releaseNotesSha256": PHASE0_FROZEN_RELEASE_NOTES_SHA256,
    },
    "m3RuntimeSemanticDomain": {
        "pythonImplementation": ["CPython", "PyPy"],
        "projectPythonMinimum": "3.11.0",
        "platformFamilies": ["linux", "darwin", "win32"],
        "platformRepresentation": "EXACT_SYS_PLATFORM_FAMILY",
        "pythonVersionRepresentation": "MAJOR.MINOR.PATCH_WITH_OPTIONAL_A_B_RC_PRERELEASE",
        "pythonExecutable": {
            "path": "ABSOLUTE_PATH",
            "CPythonBasenameGrammar": r"python(?:3(?:\.(?:0|[1-9]\d*))?)?(?:\.exe)?",
            "PyPyBasenameGrammar": r"pypy(?:3(?:\.(?:0|[1-9]\d*))?)?(?:\.exe)?",
            "fullStringMatch": True,
            "versionedBasenameMajorMinorMustMatchPythonVersion": True,
        },
        "zstandardBackend": ["cext", "cffi"],
        "pythonImplementationBackendCompatibility": {
            "CPython": ["cext", "cffi"],
            "PyPy": ["cffi"],
        },
        "zstandardVersionConstraint": ARTIFACT_CODEC_VERSION_CONSTRAINT,
        "libzstdVersion": "DOT_NUMERIC_MAJOR_GTE_1",
    },
    "externalFailureLocality": {
        "m3": [PROFILE_SEEN_DATE_REHEARSAL, PROFILE_PRISTINE_OOS],
        "pristineHistory": [PROFILE_PRISTINE_OOS],
    },
    "legacyHistoryIdentityBinding": [
        "analysisSourceRegistrySha256",
        "analysisHoldoutAccessLedgerSha256",
    ],
    "nativeQualityAuthority": "PHASE11_ONLY",
    "sourceRunReadOnly": True,
    "workspaceCatalog": "NONE_STANDALONE_MANIFEST_ONLY",
    "sealedWorkspaceClaim": False,
    "network": False,
    "repair": False,
    "backtest": False,
    "researchExecution": False,
    "fullPhase10": False,
    "phase9Required": False,
    "sampleSizeReadinessPolicy": "NONE_UNLESS_FROZEN_EXTERNAL_PROTOCOL_EXPLICITLY_ADDS_ONE;V1_ADDS_NONE",
    "strictExternalEvidence": "NO_TYPE_COERCION_NO_DEDUPE_NO_REPAIR",
    "oosAntiLaundering": "SAME_DATASET_ANY_SEEN_OR_CONSUMED_INTERVAL_OVERLAP_BLOCKS_PRISTINE",
    "summaryAuthority": False,
    "manifestAuthority": False,
}
PHASE12_READINESS_CONTRACT_SPEC_HASH = hashlib.sha256(
    json.dumps(_PHASE12_SEMANTIC_MANIFEST, ensure_ascii=False, sort_keys=True,
               separators=(",", ":"), allow_nan=False).encode("utf-8")
).hexdigest()


class Phase12ReadinessError(RuntimeError):
    pass


class Phase12ExternalEvidenceError(Phase12ReadinessError):
    pass


class Phase12SourceIdentityError(Phase12ReadinessError):
    pass


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _canonical_sha(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_exact_keys(value: Any, expected: set[str], *, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != expected:
        raise Phase12ExternalEvidenceError(f"{where} exact schema mismatch")
    return value


def _require_str(value: Any, *, where: str, allowed: set[str] | frozenset[str] | None = None) -> str:
    if type(value) is not str or not value:
        raise Phase12ExternalEvidenceError(f"{where} non-empty str required")
    if allowed is not None and value not in allowed:
        raise Phase12ExternalEvidenceError(f"{where} invalid value: {value!r}")
    return value


def _require_nullable_sha(value: Any, *, where: str) -> str | None:
    if value is None:
        return None
    return _require_sha(value, where=where)


def _require_sha(value: Any, *, where: str) -> str:
    value = _require_str(value, where=where)
    if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        raise Phase12ExternalEvidenceError(f"{where} lowercase SHA-256 required")
    return value


def _require_int(value: Any, *, where: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise Phase12ExternalEvidenceError(f"{where} int >= {minimum} required")
    return value


def _require_exact_bool(value: Any, *, where: str) -> bool:
    if type(value) is not bool:
        raise Phase12ExternalEvidenceError(f"{where} exact bool required")
    return value


def _require_unique_string_list(value: Any, *, where: str, allow_empty: bool = True) -> list[str]:
    if type(value) is not list:
        raise Phase12ExternalEvidenceError(f"{where} list required")
    if not allow_empty and not value:
        raise Phase12ExternalEvidenceError(f"{where} non-empty list required")
    if any(type(item) is not str or not item for item in value):
        raise Phase12ExternalEvidenceError(f"{where} every element must be non-empty str")
    if len(value) != len(set(value)):
        raise Phase12ExternalEvidenceError(f"{where} duplicate values forbidden")
    return list(value)


def _parse_utc(value: Any, *, where: str) -> datetime:
    text = _require_str(value, where=where)
    if not text.endswith("+00:00") and not text.endswith("Z"):
        raise Phase12ExternalEvidenceError(f"{where} explicit UTC timestamp required")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise Phase12ExternalEvidenceError(f"{where} invalid timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise Phase12ExternalEvidenceError(f"{where} UTC required")
    return parsed


def _validate_interval(start: Any, end: Any, *, where: str) -> tuple[str, str]:
    start_dt = _parse_utc(start, where=f"{where}.effectiveFromUtc")
    end_dt = _parse_utc(end, where=f"{where}.effectiveToUtc")
    if start_dt > end_dt:
        raise Phase12ExternalEvidenceError(f"{where} start > end")
    return str(start), str(end)


def _overlaps(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    a0 = datetime.fromisoformat(a_start.replace("Z", "+00:00"))
    a1 = datetime.fromisoformat(a_end.replace("Z", "+00:00"))
    b0 = datetime.fromisoformat(b_start.replace("Z", "+00:00"))
    b1 = datetime.fromisoformat(b_end.replace("Z", "+00:00"))
    return max(a0, b0) <= min(a1, b1)


def _read_json_strict(path: Path) -> Mapping[str, Any]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12ExternalEvidenceError(f"external JSON unreadable: {path}: {error}") from error
    if not isinstance(value, Mapping):
        raise Phase12ExternalEvidenceError(f"external JSON object required: {path}")
    return value


def _read_jsonl_strict(path: Path) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    try:
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                raise Phase12ExternalEvidenceError(f"external JSONL blank line: {path}:{line_no}")
            value = json.loads(line)
            if not isinstance(value, Mapping):
                raise Phase12ExternalEvidenceError(f"external JSONL object required: {path}:{line_no}")
            rows.append(value)
    except Phase12ExternalEvidenceError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12ExternalEvidenceError(f"external JSONL unreadable: {path}: {error}") from error
    return rows


def _source_file_hash_or_none(root: Path, relative: str | Path) -> str | None:
    path = root / relative
    if path.is_file():
        return _file_sha(path)
    sealed = path.with_name(path.name + ".zst") if str(path).endswith(".jsonl") else None
    if sealed is not None and sealed.is_file():
        return _file_sha(sealed)
    return None


def _logical_source_hash_or_none(root: Path, relative: str | Path) -> str | None:
    path = root / relative
    if not artifact_exists(path):
        return None
    try:
        return logical_artifact_sha256(path)
    except Exception as error:
        raise Phase12ReadinessError(f"logical prerequisite hash failed: {relative}: {error}") from error


def _validate_frozen_m3_contract_source(project_root: Path) -> dict[str, Any]:
    """Bind Phase12 to the already-frozen Phase0 external acceptance contract.

    Function-name presence alone is not authority.  The accepted Phase0 test
    source, release contract, exact node pair, and frozen fixture identity are
    all pinned here and are also covered by the Phase12 semantic spec hash.
    """
    test_path = project_root / "test_phase0_fix_audit.py"
    notes_path = project_root / "POST_ENTRY_RELEASE_NOTES.md"
    if not test_path.is_file() or not notes_path.is_file():
        raise Phase12SourceIdentityError("frozen Phase0 M3 contract source missing")
    if _file_sha(test_path) != PHASE0_FROZEN_TEST_FILE_SHA256:
        raise Phase12SourceIdentityError("frozen Phase0 test source identity mismatch")
    if _file_sha(notes_path) != PHASE0_FROZEN_RELEASE_NOTES_SHA256:
        raise Phase12SourceIdentityError("frozen Phase0 release contract identity mismatch")
    try:
        source_text = test_path.read_text(encoding="utf-8")
        tree = ast.parse(source_text)
    except (OSError, UnicodeError, SyntaxError) as error:
        raise Phase12SourceIdentityError(f"Phase0 test contract unreadable: {error}") from error
    functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    expected_names = [node_id.split("::", 1)[1] for node_id in PHASE0_FROZEN_M3_NODE_IDS]
    if any(name not in functions for name in expected_names):
        raise Phase12SourceIdentityError("frozen Phase0 M3 node function missing")

    # The paired M4 must be the frozen-fixture physical-determinism test and
    # must still consume the exact frozen fixture declared by Phase0.
    m4_name = PHASE0_FROZEN_M3_NODE_IDS[1].split("::", 1)[1]
    m4_body = ast.get_source_segment(source_text, functions[m4_name]) or ""
    if "_extract_frozen_fixture" not in m4_body:
        raise Phase12SourceIdentityError("frozen Phase0 paired M4 no longer consumes frozen fixture")
    fixture_assignment = next(
        (node for node in tree.body if isinstance(node, ast.Assign)
         and any(isinstance(target, ast.Name) and target.id == "FIXTURE_ZIP" for target in node.targets)),
        None,
    )
    if fixture_assignment is None:
        raise Phase12SourceIdentityError("Phase0 FIXTURE_ZIP declaration missing")
    assignment_text = ast.get_source_segment(source_text, fixture_assignment) or ""
    expected_rel = PHASE0_FROZEN_M3_FIXTURE_IDENTITIES[0]["path"]
    expected_name = Path(expected_rel).name
    if expected_name not in assignment_text:
        raise Phase12SourceIdentityError("Phase0 frozen fixture path declaration mismatch")

    fixtures: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    for identity in PHASE0_FROZEN_M3_FIXTURE_IDENTITIES:
        rel = identity["path"]
        if rel in seen_paths:
            raise Phase12SourceIdentityError("duplicate frozen fixture identity in Phase0 contract")
        seen_paths.add(rel)
        fixture = project_root / rel
        if not fixture.is_file():
            raise Phase12SourceIdentityError(f"frozen Phase0 fixture missing: {rel}")
        actual_sha = _file_sha(fixture)
        if actual_sha != identity["sha256"]:
            raise Phase12SourceIdentityError(f"frozen Phase0 fixture SHA mismatch: {rel}")
        fixtures.append({"path": rel, "sha256": actual_sha})

    notes = notes_path.read_text(encoding="utf-8")
    if "M3 + paired M4" not in notes and "M3 plus\npaired M4" not in notes:
        raise Phase12SourceIdentityError("Phase0 release contract no longer declares M3 + paired M4")
    if "2 passed / 0 skipped" not in notes:
        raise Phase12SourceIdentityError("Phase0 release contract 2 passed / 0 skipped missing")
    return {
        "nodeIds": list(PHASE0_FROZEN_M3_NODE_IDS),
        "phase0TestFileSha256": PHASE0_FROZEN_TEST_FILE_SHA256,
        "phase0ReleaseNotesSha256": PHASE0_FROZEN_RELEASE_NOTES_SHA256,
        "frozenFixtureIdentities": fixtures,
    }


def _version_tuple(text: str) -> tuple[int, ...]:
    parts = text.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        raise Phase12ExternalEvidenceError("zstandard version must be dot-separated numeric release")
    return tuple(int(part) for part in parts)


def _validate_zstandard_constraint(version: str) -> None:
    actual = _version_tuple(version)
    if actual < (0, 23) or actual >= (1,):
        raise Phase12ExternalEvidenceError(
            f"M3 zstandard version outside frozen constraint {ARTIFACT_CODEC_VERSION_CONSTRAINT}: {version}"
        )


def _validate_python_runtime(runtime: Mapping[str, Any]) -> dict[str, str]:
    """Semantic-strict external runtime provenance for the frozen M3 gate.

    The project requires Python 3.11+ and python-zstandard exposes the actual
    backend as ``cext`` or ``cffi``.  Evidence is from an external runtime, so
    paths/platforms are validated as representations rather than resolved on
    the local Phase12 host.
    """
    implementation = _require_str(
        runtime["pythonImplementation"], where="M3.runtime.pythonImplementation",
        allowed={"CPython", "PyPy"},
    )
    python_version = _require_str(runtime["pythonVersion"], where="M3.runtime.pythonVersion")
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:(?:a|b|rc)\d+)?", python_version)
    if match is None:
        raise Phase12ExternalEvidenceError("M3.runtime.pythonVersion valid Python release required")
    py_tuple = tuple(int(part) for part in match.groups())
    if py_tuple < (3, 11, 0):
        raise Phase12ExternalEvidenceError("M3.runtime.pythonVersion must satisfy project Python 3.11+")

    platform_value = _require_str(
        runtime["platform"], where="M3.runtime.platform",
        allowed={"linux", "darwin", "win32"},
    )

    executable = _require_str(runtime["pythonExecutable"], where="M3.runtime.pythonExecutable")
    posix = PurePosixPath(executable)
    windows = PureWindowsPath(executable)
    is_windows_abs = windows.is_absolute()
    is_posix_abs = posix.is_absolute()
    if not (is_posix_abs or is_windows_abs):
        raise Phase12ExternalEvidenceError(
            "M3.runtime.pythonExecutable absolute canonical interpreter path required"
        )
    name = windows.name if is_windows_abs else posix.name
    grammar = (
        r"python(?:3(?:\.(0|[1-9]\d*))?)?(?:\.exe)?"
        if implementation == "CPython"
        else r"pypy(?:3(?:\.(0|[1-9]\d*))?)?(?:\.exe)?"
    )
    executable_match = re.fullmatch(grammar, name)
    if executable_match is None:
        raise Phase12ExternalEvidenceError(
            "M3.runtime.pythonExecutable canonical basename incompatible with pythonImplementation"
        )
    executable_minor = executable_match.group(1)
    if executable_minor is not None:
        executable_minor_int = int(executable_minor)
        if py_tuple[0] != 3 or py_tuple[1] != executable_minor_int:
            raise Phase12ExternalEvidenceError(
                "M3.runtime.pythonExecutable version suffix must match pythonVersion major/minor"
            )

    package_version = _require_str(
        runtime["zstandardPythonPackageVersion"], where="M3.runtime.zstandardPythonPackageVersion"
    )
    _validate_zstandard_constraint(package_version)
    backend = _require_str(
        runtime["zstandardBackend"], where="M3.runtime.zstandardBackend",
        allowed={"cext", "cffi"},
    )
    if implementation == "PyPy" and backend != "cffi":
        raise Phase12ExternalEvidenceError("M3.runtime PyPy requires python-zstandard cffi backend")
    lib_version = _require_str(runtime["libzstdVersion"], where="M3.runtime.libzstdVersion")
    try:
        lib_tuple = _version_tuple(lib_version)
    except Phase12ExternalEvidenceError as error:
        raise Phase12ExternalEvidenceError("M3.runtime.libzstdVersion valid libzstd release required") from error
    if len(lib_tuple) < 3 or lib_tuple[0] < 1:
        raise Phase12ExternalEvidenceError("M3.runtime.libzstdVersion valid libzstd release required")
    return {
        "pythonImplementation": implementation,
        "pythonVersion": python_version,
        "platform": platform_value,
        "pythonExecutable": executable,
        "zstandardPythonPackageVersion": package_version,
        "zstandardBackend": backend,
        "libzstdVersion": lib_version,
    }


def _validate_m3_evidence(
    path: Path, *, run_metadata: Mapping[str, Any], source_package_sha256: str | None,
    project_root: Path,
) -> dict[str, Any]:
    raw = _read_json_strict(path)
    required = {
        "schemaVersion", "gateId", "status", "tests",
        "passedCount", "skippedCount", "failedCount", "runtime",
        "codeSourceHash", "packageSha256",
        "artifactCatalogImplementationVersion", "artifactLayoutVersion",
        "codecVersionConstraint", "phase0TestFileSha256", "phase0ReleaseNotesSha256",
        "frozenFixtureIdentities", "evidenceHash",
    }
    _require_exact_keys(raw, required, where="M3 evidence")
    if raw["schemaVersion"] != M3_EVIDENCE_SCHEMA_VERSION:
        raise Phase12ExternalEvidenceError("M3 evidence schemaVersion mismatch")
    if raw["gateId"] != "PHASE_0_RELEASE_GATE_M3":
        raise Phase12ExternalEvidenceError("M3 gateId mismatch")
    status = _require_str(raw["status"], where="M3.status", allowed={"PASS", "FAIL"})
    tests = raw["tests"]
    if type(tests) is not list or len(tests) != len(PHASE0_FROZEN_M3_NODE_IDS):
        raise Phase12ExternalEvidenceError("M3 tests exact frozen cardinality required")
    node_ids: list[str] = []
    outcomes: list[str] = []
    for index, item in enumerate(tests):
        item = _require_exact_keys(item, {"nodeId", "outcome"}, where=f"M3.tests[{index}]")
        node_ids.append(_require_str(item["nodeId"], where=f"M3.tests[{index}].nodeId"))
        outcomes.append(_require_str(item["outcome"], where=f"M3.tests[{index}].outcome", allowed={"PASSED", "FAILED", "SKIPPED"}))
    if len(node_ids) != len(set(node_ids)):
        raise Phase12ExternalEvidenceError("M3 duplicate node IDs forbidden")
    if tuple(node_ids) != PHASE0_FROZEN_M3_NODE_IDS:
        raise Phase12ExternalEvidenceError("M3 node IDs do not equal frozen Phase0 external acceptance nodes")
    passed = _require_int(raw["passedCount"], where="M3.passedCount")
    skipped = _require_int(raw["skippedCount"], where="M3.skippedCount")
    failed = _require_int(raw["failedCount"], where="M3.failedCount")
    if passed != outcomes.count("PASSED") or skipped != outcomes.count("SKIPPED") or failed != outcomes.count("FAILED"):
        raise Phase12ExternalEvidenceError("M3 counts do not match per-test outcomes")

    runtime_raw = _require_exact_keys(raw["runtime"], {
        "pythonImplementation", "pythonVersion", "platform", "pythonExecutable",
        "zstandardPythonPackageVersion", "zstandardBackend", "libzstdVersion",
    }, where="M3.runtime")
    runtime = _validate_python_runtime(runtime_raw)

    _require_sha(raw["codeSourceHash"], where="M3.codeSourceHash")
    if raw["codeSourceHash"] != run_metadata["codeSourceHash"]:
        raise Phase12ExternalEvidenceError("M3 codeSourceHash does not bind current source run")
    evidence_package = _require_nullable_sha(raw["packageSha256"], where="M3.packageSha256")
    if source_package_sha256 is None and evidence_package is not None:
        raise Phase12ExternalEvidenceError("M3 packageSha256 supplied without a verifiable source package anchor")
    if source_package_sha256 is not None and evidence_package != source_package_sha256:
        raise Phase12ExternalEvidenceError("M3 packageSha256 does not bind supplied source package")
    if raw["artifactCatalogImplementationVersion"] != ARTIFACT_CATALOG_IMPLEMENTATION_VERSION:
        raise Phase12ExternalEvidenceError("M3 artifactCatalogImplementationVersion stale")
    if raw["artifactLayoutVersion"] != ARTIFACT_LAYOUT_VERSION:
        raise Phase12ExternalEvidenceError("M3 artifactLayoutVersion stale")
    if raw["codecVersionConstraint"] != ARTIFACT_CODEC_VERSION_CONSTRAINT:
        raise Phase12ExternalEvidenceError("M3 codecVersionConstraint stale")

    frozen = _validate_frozen_m3_contract_source(project_root)
    _require_sha(raw["phase0TestFileSha256"], where="M3.phase0TestFileSha256")
    _require_sha(raw["phase0ReleaseNotesSha256"], where="M3.phase0ReleaseNotesSha256")
    if raw["phase0TestFileSha256"] != frozen["phase0TestFileSha256"]:
        raise Phase12ExternalEvidenceError("M3 Phase0 test file identity mismatch")
    if raw["phase0ReleaseNotesSha256"] != frozen["phase0ReleaseNotesSha256"]:
        raise Phase12ExternalEvidenceError("M3 Phase0 release contract identity mismatch")
    fixtures_raw = raw["frozenFixtureIdentities"]
    if type(fixtures_raw) is not list:
        raise Phase12ExternalEvidenceError("M3.frozenFixtureIdentities list required")
    fixtures: list[dict[str, str]] = []
    seen_fixture_paths: set[str] = set()
    for index, item in enumerate(fixtures_raw):
        item = _require_exact_keys(item, {"path", "sha256"}, where=f"M3.frozenFixtureIdentities[{index}]")
        fixture_path = _require_str(item["path"], where=f"M3.frozenFixtureIdentities[{index}].path")
        fixture_sha = _require_sha(item["sha256"], where=f"M3.frozenFixtureIdentities[{index}].sha256")
        if fixture_path in seen_fixture_paths:
            raise Phase12ExternalEvidenceError("M3 duplicate frozen fixture identity forbidden")
        seen_fixture_paths.add(fixture_path)
        fixtures.append({"path": fixture_path, "sha256": fixture_sha})
    if fixtures != frozen["frozenFixtureIdentities"]:
        raise Phase12ExternalEvidenceError("M3 frozen fixture identity set mismatch")

    evidence_hash = _require_sha(raw["evidenceHash"], where="M3.evidenceHash")
    unhashed = dict(raw); unhashed.pop("evidenceHash")
    if evidence_hash != _canonical_sha(unhashed):
        raise Phase12ExternalEvidenceError("M3 canonical evidenceHash mismatch")

    is_pass = (
        status == "PASS"
        and tuple(outcomes) == ("PASSED", "PASSED")
        and passed == PHASE0_FROZEN_M3_EXPECTED_PASSED
        and skipped == PHASE0_FROZEN_M3_EXPECTED_SKIPPED
        and failed == PHASE0_FROZEN_M3_EXPECTED_FAILED
    )
    # A1/A7: status=PASS with any wrong outcome/count is not a valid PASS claim.
    if status == "PASS" and not is_pass:
        raise Phase12ExternalEvidenceError("M3 PASS declaration does not satisfy frozen 2/0/0 execution contract")
    return {"present": True, "pass": is_pass, "evidenceHash": evidence_hash, "raw": dict(raw)}



def _strict_hypothesis(payload: Any, *, where: str) -> dict[str, Any]:
    """Strictly validate externally supplied frozen-hypothesis evidence.

    Stage8's native validator remains the semantic authority, but Phase12 must
    reject malformed native types before calling it because legacy validation
    has a feature-name ``str(...)`` conversion path.  This helper never repairs
    or normalizes external evidence.
    """
    required = {
        "hypothesisId", "revision", "title", "researchFamily", "researchQuestion",
        "mode", "status", "cohortSpec", "featureSpec", "labelSpec", "metricSpec",
        "splitSpec", "weightingSpec", "expectedDirection", "createdAt", "frozenAt",
        "sourceManifestHash", "configHash", "specHash",
    }
    payload = _require_exact_keys(payload, required, where=where)
    for key in ("hypothesisId", "title", "researchFamily", "researchQuestion", "mode",
                "status", "expectedDirection", "createdAt"):
        _require_str(payload[key], where=f"{where}.{key}")
    _require_int(payload["revision"], where=f"{where}.revision", minimum=1)
    for key in ("sourceManifestHash", "configHash", "specHash"):
        _require_sha(payload[key], where=f"{where}.{key}")
    if payload["frozenAt"] is not None:
        _require_str(payload["frozenAt"], where=f"{where}.frozenAt")
    for key in ("cohortSpec", "featureSpec", "labelSpec", "metricSpec", "splitSpec", "weightingSpec"):
        if type(payload[key]) is not dict:
            raise Phase12ExternalEvidenceError(f"{where}.{key} exact object required")
    features = payload["featureSpec"].get("features")
    if type(features) is not list or any(type(item) is not str or not item for item in features):
        raise Phase12ExternalEvidenceError(f"{where}.featureSpec.features native string list required")
    if type(payload["labelSpec"].get("label")) is not str or not payload["labelSpec"]["label"]:
        raise Phase12ExternalEvidenceError(f"{where}.labelSpec.label native str required")
    try:
        validate_hypothesis(payload)
    except Exception as error:
        raise Phase12ExternalEvidenceError(f"{where} native hypothesis invalid: {error}") from error
    return dict(payload)


def _strict_split_spec(payload: Any, *, where: str) -> dict[str, Any]:
    required = {
        "timezone", "devEndTimeMs", "validationEndTimeMs", "holdoutEndTimeMs",
        "embargoMinutes", "assignmentRuleVersion", "splitMode",
    }
    payload = _require_exact_keys(payload, required, where=where)
    _require_str(payload["timezone"], where=f"{where}.timezone")
    dev = _require_int(payload["devEndTimeMs"], where=f"{where}.devEndTimeMs", minimum=1)
    validation = _require_int(payload["validationEndTimeMs"], where=f"{where}.validationEndTimeMs", minimum=1)
    holdout = payload["holdoutEndTimeMs"]
    if holdout is not None:
        holdout = _require_int(holdout, where=f"{where}.holdoutEndTimeMs", minimum=1)
    embargo = _require_int(payload["embargoMinutes"], where=f"{where}.embargoMinutes", minimum=1)
    _require_str(payload["assignmentRuleVersion"], where=f"{where}.assignmentRuleVersion")
    _require_str(payload["splitMode"], where=f"{where}.splitMode")
    try:
        spec = SplitSpec(
            dev_end_time_ms=dev,
            validation_end_time_ms=validation,
            holdout_end_time_ms=holdout,
            embargo_minutes=embargo,
            timezone=payload["timezone"],
            assignment_rule_version=payload["assignmentRuleVersion"],
        )
    except Exception as error:
        raise Phase12ExternalEvidenceError(f"{where} native SplitSpec invalid: {error}") from error
    if spec.to_dict() != dict(payload):
        raise Phase12ExternalEvidenceError(f"{where} native SplitSpec representation mismatch")
    return dict(payload)


def _strict_split_manifest_shape(payload: Any) -> dict[str, Any]:
    required = {"splitSpec", "splitSpecHash", "assignments", "counts", "symbolsBySplit", "symbolOverlapCount", "leakageAudit", "splitHash"}
    payload = _require_exact_keys(payload, required, where="protocol.splitManifest")
    split_spec = _strict_split_spec(payload["splitSpec"], where="protocol.splitManifest.splitSpec")
    _require_sha(payload["splitSpecHash"], where="protocol.splitManifest.splitSpecHash")
    if payload["splitSpecHash"] != stable_hash(split_spec):
        raise Phase12ExternalEvidenceError("protocol splitSpecHash mismatch")
    assignments = payload["assignments"]
    if type(assignments) is not list:
        raise Phase12ExternalEvidenceError("protocol.splitManifest.assignments list required")
    lifecycle_ids: set[str] = set()
    for index, item in enumerate(assignments):
        item = _require_exact_keys(item, {
            "lifecycleId", "symbol", "entryTimeMs", "informationFootprintStartMs",
            "informationFootprintEndMs", "splitRole", "snapshotCount",
        }, where=f"protocol.splitManifest.assignments[{index}]")
        lifecycle_id = _require_str(item["lifecycleId"], where=f"split.assignments[{index}].lifecycleId")
        if lifecycle_id in lifecycle_ids:
            raise Phase12ExternalEvidenceError("protocol.splitManifest duplicate lifecycleId")
        lifecycle_ids.add(lifecycle_id)
        _require_str(item["symbol"], where=f"split.assignments[{index}].symbol")
        for key in ("entryTimeMs", "informationFootprintStartMs", "informationFootprintEndMs", "snapshotCount"):
            _require_int(item[key], where=f"split.assignments[{index}].{key}", minimum=0)
        _require_str(item["splitRole"], where=f"split.assignments[{index}].splitRole", allowed=set(SPLIT_ROLES))
    counts = _require_exact_keys(payload["counts"], set(SPLIT_ROLES), where="protocol.splitManifest.counts")
    symbols = _require_exact_keys(payload["symbolsBySplit"], set(SPLIT_ROLES), where="protocol.splitManifest.symbolsBySplit")
    role_symbol_sets: dict[str, set[str]] = {}
    for role in SPLIT_ROLES:
        count = _require_exact_keys(counts[role], {"lifecycleCount", "snapshotCount", "symbolCount"}, where=f"split.counts.{role}")
        for key in count:
            _require_int(count[key], where=f"split.counts.{role}.{key}", minimum=0)
        role_symbols = symbols[role]
        if type(role_symbols) is not list or any(type(item) is not str or not item for item in role_symbols):
            raise Phase12ExternalEvidenceError(f"split.symbolsBySplit.{role} native string list required")
        if role_symbols != sorted(set(role_symbols)):
            raise Phase12ExternalEvidenceError(f"split.symbolsBySplit.{role} must preserve native sorted-unique representation")
        role_rows = [item for item in assignments if item["splitRole"] == role]
        expected_symbols = sorted({item["symbol"] for item in role_rows})
        if role_symbols != expected_symbols:
            raise Phase12ExternalEvidenceError(f"split.symbolsBySplit.{role} does not match assignments")
        expected_count = {
            "lifecycleCount": len(role_rows),
            "snapshotCount": sum(item["snapshotCount"] for item in role_rows),
            "symbolCount": len(expected_symbols),
        }
        if dict(count) != expected_count:
            raise Phase12ExternalEvidenceError(f"split.counts.{role} does not match assignments")
        role_symbol_sets[role] = set(expected_symbols)
    overlap = len(
        (role_symbol_sets["DEV"] & role_symbol_sets["VALIDATION"])
        | (role_symbol_sets["DEV"] & role_symbol_sets["HOLDOUT"])
        | (role_symbol_sets["VALIDATION"] & role_symbol_sets["HOLDOUT"])
    )
    _require_int(payload["symbolOverlapCount"], where="protocol.splitManifest.symbolOverlapCount", minimum=0)
    if payload["symbolOverlapCount"] != overlap:
        raise Phase12ExternalEvidenceError("protocol.splitManifest symbolOverlapCount mismatch")
    leakage = _require_exact_keys(payload["leakageAudit"], {"lifecycleOverlapCount", "footprintBoundaryViolations"}, where="protocol.splitManifest.leakageAudit")
    for key in leakage:
        _require_int(leakage[key], where=f"split.leakageAudit.{key}", minimum=0)
    if leakage["lifecycleOverlapCount"] != 0 or leakage["footprintBoundaryViolations"] != 0:
        raise Phase12ExternalEvidenceError("protocol.splitManifest leakageAudit must preserve native zero-violation contract")
    _require_sha(payload["splitHash"], where="protocol.splitManifest.splitHash")
    unhashed = {key: payload[key] for key in payload if key != "splitHash"}
    if payload["splitHash"] != stable_hash(unhashed):
        raise Phase12ExternalEvidenceError("protocol splitHash mismatch")
    return dict(payload)


def _strict_source_run(payload: Any, *, where: str) -> dict[str, Any]:
    required = {
        "sourceOrdinal", "knowledgeStatus", "stage4FeatureSha256",
        "stage4MarketStructureSha256", "stage5DerivedSha256", "stage6FutureLabelSha256",
        "snapshotCount", "lifecycleCount", "schema", "sourceKey",
    }
    payload = _require_exact_keys(payload, required, where=where)
    _require_int(payload["sourceOrdinal"], where=f"{where}.sourceOrdinal", minimum=0)
    _require_str(payload["knowledgeStatus"], where=f"{where}.knowledgeStatus", allowed=set(ANALYSIS_KNOWLEDGE_STATUSES))
    hashes = {}
    for key in ("stage4FeatureSha256", "stage4MarketStructureSha256", "stage5DerivedSha256", "stage6FutureLabelSha256"):
        hashes[key] = _require_sha(payload[key], where=f"{where}.{key}")
    _require_int(payload["snapshotCount"], where=f"{where}.snapshotCount", minimum=0)
    _require_int(payload["lifecycleCount"], where=f"{where}.lifecycleCount", minimum=0)
    schema = _require_exact_keys(payload["schema"], {"stage4", "stage5", "stage6"}, where=f"{where}.schema")
    for stage in ("stage4", "stage5", "stage6"):
        pair = schema[stage]
        if pair is not None:
            if type(pair) is not list or len(pair) != 2 or any(type(item) is not str or not item for item in pair):
                raise Phase12ExternalEvidenceError(f"{where}.schema.{stage} native [schema,engine] required")
    source_key = _require_sha(payload["sourceKey"], where=f"{where}.sourceKey")
    if source_key != canonical_source_key(hashes):
        raise Phase12ExternalEvidenceError(f"{where}.sourceKey canonical source identity mismatch")
    return dict(payload)


def _strict_source_manifest(payload: Any) -> dict[str, Any]:
    required = {"sourceRuns", "lifecycleCount", "snapshotCount", "knowledgeStatus", "validatedSourceRuns", "sourceManifestHash"}
    payload = _require_exact_keys(payload, required, where="protocol.sourceManifest")
    source_runs = payload["sourceRuns"]
    if type(source_runs) is not list or not source_runs:
        raise Phase12ExternalEvidenceError("protocol.sourceManifest.sourceRuns non-empty list required")
    validated_source_runs = payload["validatedSourceRuns"]
    if type(validated_source_runs) is not list or len(validated_source_runs) != len(source_runs):
        raise Phase12ExternalEvidenceError("protocol.sourceManifest.validatedSourceRuns exact source-run cardinality required")
    ordinals: set[int] = set()
    source_by_ordinal: dict[int, dict[str, Any]] = {}
    for index, item in enumerate(source_runs):
        validated = _strict_source_run(item, where=f"protocol.sourceManifest.sourceRuns[{index}]")
        ordinal = validated["sourceOrdinal"]
        if ordinal in ordinals:
            raise Phase12ExternalEvidenceError("protocol.sourceManifest duplicate sourceOrdinal")
        ordinals.add(ordinal)
        source_by_ordinal[ordinal] = validated
    validated_ordinals: set[int] = set()
    for index, item in enumerate(validated_source_runs):
        required_validated = {
            "sourceOrdinal", "knowledgeStatus", "post_entry_feature_path.jsonl",
            "post_entry_market_structure_raw.jsonl", "post_entry_derived_path.jsonl",
            "post_entry_derived_summary.json", "post_entry_future_labels.jsonl",
            "post_entry_future_labels_summary.json",
        }
        item = _require_exact_keys(item, required_validated, where=f"protocol.sourceManifest.validatedSourceRuns[{index}]")
        ordinal = _require_int(item["sourceOrdinal"], where=f"validatedSourceRuns[{index}].sourceOrdinal", minimum=0)
        if ordinal in validated_ordinals or ordinal not in source_by_ordinal:
            raise Phase12ExternalEvidenceError("protocol.sourceManifest validatedSourceRuns ordinal mismatch")
        validated_ordinals.add(ordinal)
        status = _require_str(item["knowledgeStatus"], where=f"validatedSourceRuns[{index}].knowledgeStatus", allowed=set(ANALYSIS_KNOWLEDGE_STATUSES))
        for key in required_validated - {"sourceOrdinal", "knowledgeStatus"}:
            _require_sha(item[key], where=f"validatedSourceRuns[{index}].{key}")
        source = source_by_ordinal[ordinal]
        expected_bindings = {
            "post_entry_feature_path.jsonl": source["stage4FeatureSha256"],
            "post_entry_market_structure_raw.jsonl": source["stage4MarketStructureSha256"],
            "post_entry_derived_path.jsonl": source["stage5DerivedSha256"],
            "post_entry_future_labels.jsonl": source["stage6FutureLabelSha256"],
        }
        if status != source["knowledgeStatus"] or any(item[key] != value for key, value in expected_bindings.items()):
            raise Phase12ExternalEvidenceError("protocol.sourceManifest validated source identity mismatch")
    if validated_ordinals != ordinals:
        raise Phase12ExternalEvidenceError("protocol.sourceManifest validated source ordinal universe mismatch")
    lifecycle_count = _require_int(payload["lifecycleCount"], where="protocol.sourceManifest.lifecycleCount", minimum=0)
    snapshot_count = _require_int(payload["snapshotCount"], where="protocol.sourceManifest.snapshotCount", minimum=0)
    if lifecycle_count != sum(item["lifecycleCount"] for item in source_by_ordinal.values()):
        raise Phase12ExternalEvidenceError("protocol.sourceManifest lifecycleCount mismatch")
    if snapshot_count != sum(item["snapshotCount"] for item in source_by_ordinal.values()):
        raise Phase12ExternalEvidenceError("protocol.sourceManifest snapshotCount mismatch")
    aggregate = _require_str(payload["knowledgeStatus"], where="protocol.sourceManifest.knowledgeStatus")
    statuses = {item["knowledgeStatus"] for item in source_by_ordinal.values()}
    expected_aggregate = next(iter(statuses)) if len(statuses) == 1 else "MIXED"
    if aggregate != expected_aggregate:
        raise Phase12ExternalEvidenceError("protocol.sourceManifest aggregate knowledgeStatus mismatch")
    source_hash = _require_sha(payload["sourceManifestHash"], where="protocol.sourceManifest.sourceManifestHash")
    unhashed = dict(payload); unhashed.pop("sourceManifestHash")
    if source_hash != _canonical_sha(unhashed):
        raise Phase12ExternalEvidenceError("protocol sourceManifestHash mismatch")
    return dict(payload)


def _strict_analysis_config(payload: Any) -> dict[str, Any]:
    required = {
        "embargoMinutes", "minLifecycleSupport", "minPositiveCount", "minNegativeCount",
        "bootstrapResamples", "confidenceLevel", "weighting",
    }
    payload = _require_exact_keys(payload, required, where="protocol.analysisConfig")
    for key in ("embargoMinutes", "minLifecycleSupport", "minPositiveCount", "minNegativeCount", "bootstrapResamples"):
        _require_int(payload[key], where=f"protocol.analysisConfig.{key}", minimum=1)
    if type(payload["confidenceLevel"]) is not float or not 0.0 < payload["confidenceLevel"] < 1.0:
        raise Phase12ExternalEvidenceError("protocol.analysisConfig.confidenceLevel exact float in (0,1) required")
    _require_str(payload["weighting"], where="protocol.analysisConfig.weighting", allowed={"LIFECYCLE_EQUAL", "SNAPSHOT_EQUAL", "SYMBOL_EQUAL"})
    # Construction is validation-only and cannot persist or fetch anything.
    config = AnalysisConfig(
        embargo_minutes=payload["embargoMinutes"],
        min_lifecycle_support=payload["minLifecycleSupport"],
        min_positive_count=payload["minPositiveCount"],
        min_negative_count=payload["minNegativeCount"],
        bootstrap_resamples=payload["bootstrapResamples"],
        confidence_level=payload["confidenceLevel"],
        weighting=payload["weighting"],
    )
    if config.to_dict() != dict(payload):
        raise Phase12ExternalEvidenceError("protocol.analysisConfig native representation mismatch")
    return dict(payload)


def _validate_split_manifest_self(payload: Any) -> dict[str, Any]:
    return _strict_split_manifest_shape(payload)


def _validate_source_manifest_self(payload: Any) -> dict[str, Any]:
    return _strict_source_manifest(payload)


def _validate_pristine_declaration(
    path: Path, *, run_metadata: Mapping[str, Any], source_package_sha256: str | None,
) -> dict[str, Any]:
    raw = _read_json_strict(path)
    required = {
        "schemaVersion", "datasetId", "runId", "effectiveFromUtc", "effectiveToUtc",
        "timezone", "sourcePackageSha256", "capabilities", "hypotheses", "protocols",
        "declarationHash",
    }
    _require_exact_keys(raw, required, where="pristine declaration")
    if raw["schemaVersion"] != PRISTINE_DECLARATION_SCHEMA_VERSION:
        raise Phase12ExternalEvidenceError("pristine declaration schemaVersion mismatch")
    if _require_str(raw["datasetId"], where="pristine.datasetId") != run_metadata["datasetId"]:
        raise Phase12ExternalEvidenceError("pristine datasetId mismatch")
    if _require_str(raw["runId"], where="pristine.runId") != run_metadata["runId"]:
        raise Phase12ExternalEvidenceError("pristine runId mismatch")
    start, end = _validate_interval(raw["effectiveFromUtc"], raw["effectiveToUtc"], where="pristine")
    if start != run_metadata["effectiveFromUtc"] or end != run_metadata["effectiveToUtc"]:
        # A valid declaration may be semantically for another range. Keep it valid
        # evidence and let capability verdict expose the explicit range blocker.
        range_matches = False
    else:
        range_matches = True
    if raw["timezone"] != "UTC":
        raise Phase12ExternalEvidenceError("pristine timezone must be exact UTC")
    package_sha = _require_nullable_sha(raw["sourcePackageSha256"], where="pristine.sourcePackageSha256")
    if source_package_sha256 is None and package_sha is not None:
        raise Phase12ExternalEvidenceError("pristine package SHA supplied without a verifiable source package anchor")
    if source_package_sha256 is not None and package_sha != source_package_sha256:
        raise Phase12ExternalEvidenceError("pristine package SHA mismatch")

    capabilities = raw["capabilities"]
    if type(capabilities) is not list:
        raise Phase12ExternalEvidenceError("pristine.capabilities list required")
    cap_by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(capabilities):
        item = _require_exact_keys(item, {"capabilityId", "requiredHypothesisIds", "requiredProtocolRefs", "runPurpose"}, where=f"pristine.capabilities[{index}]")
        cap_id = _require_str(item["capabilityId"], where=f"pristine.capabilities[{index}].capabilityId", allowed=set(RESEARCH_CAPABILITY_ORDER))
        if cap_id in cap_by_id:
            raise Phase12ExternalEvidenceError("pristine duplicate capabilityId")
        cap_by_id[cap_id] = {
            "capabilityId": cap_id,
            "requiredHypothesisIds": _require_unique_string_list(item["requiredHypothesisIds"], where=f"pristine.{cap_id}.requiredHypothesisIds", allow_empty=False),
            "requiredProtocolRefs": _require_unique_string_list(item["requiredProtocolRefs"], where=f"pristine.{cap_id}.requiredProtocolRefs", allow_empty=False),
            "runPurpose": _require_str(item["runPurpose"], where=f"pristine.{cap_id}.runPurpose"),
        }

    hypotheses = raw["hypotheses"]
    if type(hypotheses) is not list:
        raise Phase12ExternalEvidenceError("pristine.hypotheses list required")
    hyp_by_id: dict[str, dict[str, Any]] = {}
    for index, hypothesis in enumerate(hypotheses):
        hypothesis = _strict_hypothesis(hypothesis, where=f"pristine.hypotheses[{index}]")
        hyp_id = hypothesis["hypothesisId"]
        if hyp_id in hyp_by_id:
            raise Phase12ExternalEvidenceError("pristine duplicate hypothesisId; exact capability binding would be ambiguous")
        hyp_by_id[hyp_id] = dict(hypothesis)

    protocols = raw["protocols"]
    if type(protocols) is not list:
        raise Phase12ExternalEvidenceError("pristine.protocols list required")
    protocol_by_ref: dict[str, dict[str, Any]] = {}
    for index, protocol in enumerate(protocols):
        protocol = _require_exact_keys(protocol, {
            "protocolRef", "hypothesisId", "hypothesisRevision", "hypothesisSpecHash",
            "splitManifest", "analysisConfig", "sourceManifest", "protocolHash",
        }, where=f"pristine.protocols[{index}]")
        ref = _require_str(protocol["protocolRef"], where=f"protocol[{index}].protocolRef")
        if ref in protocol_by_ref:
            raise Phase12ExternalEvidenceError("pristine duplicate protocolRef")
        hypothesis_id = _require_str(protocol["hypothesisId"], where=f"protocol[{index}].hypothesisId")
        revision = _require_int(protocol["hypothesisRevision"], where=f"protocol[{index}].hypothesisRevision", minimum=1)
        spec_hash = _require_sha(protocol["hypothesisSpecHash"], where=f"protocol[{index}].hypothesisSpecHash")
        split_manifest = _validate_split_manifest_self(protocol["splitManifest"])
        analysis_config = _strict_analysis_config(protocol["analysisConfig"])
        source_manifest = _validate_source_manifest_self(protocol["sourceManifest"])
        protocol_hash = _require_sha(protocol["protocolHash"], where=f"protocol[{index}].protocolHash")
        unhashed = dict(protocol); unhashed.pop("protocolHash")
        if protocol_hash != _canonical_sha(unhashed):
            raise Phase12ExternalEvidenceError("protocolHash mismatch")
        # Cross-object identity, even for unrelated protocols, must be semantically coherent.
        hypothesis = hyp_by_id.get(hypothesis_id)
        if hypothesis is None:
            raise Phase12ExternalEvidenceError("protocol references missing hypothesis")
        if hypothesis["revision"] != revision or hypothesis.get("specHash") != spec_hash:
            raise Phase12ExternalEvidenceError("protocol hypothesis revision/specHash mismatch")
        if stable_hash(hypothesis["splitSpec"]) != split_manifest["splitSpecHash"]:
            raise Phase12ExternalEvidenceError("protocol split identity does not match frozen hypothesis")
        if stable_hash(analysis_config) != hypothesis["configHash"]:
            raise Phase12ExternalEvidenceError("protocol config identity does not match frozen hypothesis")
        if source_manifest["sourceManifestHash"] != hypothesis["sourceManifestHash"]:
            raise Phase12ExternalEvidenceError("protocol source identity does not match frozen hypothesis")
        protocol_by_ref[ref] = {
            "protocolRef": ref,
            "hypothesisId": hypothesis_id,
            "hypothesisRevision": revision,
            "hypothesisSpecHash": spec_hash,
            "splitManifest": split_manifest,
            "analysisConfig": analysis_config,
            "sourceManifest": source_manifest,
            "protocolHash": protocol_hash,
        }

    declaration_hash = _require_sha(raw["declarationHash"], where="pristine.declarationHash")
    unhashed = dict(raw); unhashed.pop("declarationHash")
    if declaration_hash != _canonical_sha(unhashed):
        raise Phase12ExternalEvidenceError("pristine declarationHash mismatch")
    return {
        "present": True,
        "declarationHash": declaration_hash,
        "rangeMatches": range_matches,
        "effectiveFromUtc": start,
        "effectiveToUtc": end,
        "capabilities": cap_by_id,
        "hypotheses": hyp_by_id,
        "protocols": protocol_by_ref,
        "raw": dict(raw),
    }


def _ledger_consumption_key(record: Mapping[str, Any]) -> str:
    payload = {
        "datasetId": record["datasetId"],
        "effectiveFromUtc": record["effectiveFromUtc"],
        "effectiveToUtc": record["effectiveToUtc"],
        "timezone": record["timezone"],
        "capabilityId": record["capabilityId"],
        "hypothesisRefs": record["hypothesisRefs"],
        "runPurpose": record["runPurpose"],
    }
    return _canonical_sha(payload)


def _ledger_record_id(record: Mapping[str, Any]) -> str:
    payload = {
        "consumptionKey": record["consumptionKey"],
        "knowledgeStatus": record["knowledgeStatus"],
        "codeSourceHash": record["codeSourceHash"],
        "sourcePackageSha256": record["sourcePackageSha256"],
        "resultArtifactHash": record["resultArtifactHash"],
    }
    return _canonical_sha(payload)


def _validate_minimum_ledger(path: Path) -> dict[str, Any]:
    rows = _read_jsonl_strict(path)
    validated: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(rows):
        required = {
            "schemaVersion", "ledgerRecordId", "consumptionKey", "datasetId",
            "effectiveFromUtc", "effectiveToUtc", "timezone", "capabilityId",
            "hypothesisRefs", "runPurpose", "knowledgeStatus", "codeSourceHash",
            "sourcePackageSha256", "resultArtifactHash", "recordHash",
        }
        _require_exact_keys(raw, required, where=f"minimum ledger[{index}]")
        if raw["schemaVersion"] != MINIMUM_OOS_LEDGER_SCHEMA_VERSION:
            raise Phase12ExternalEvidenceError("minimum ledger schemaVersion mismatch")
        _require_sha(raw["ledgerRecordId"], where=f"ledger[{index}].ledgerRecordId")
        if raw["ledgerRecordId"] in seen_ids:
            raise Phase12ExternalEvidenceError("minimum ledger duplicate ledgerRecordId")
        seen_ids.add(raw["ledgerRecordId"])
        _require_sha(raw["consumptionKey"], where=f"ledger[{index}].consumptionKey")
        _require_str(raw["datasetId"], where=f"ledger[{index}].datasetId")
        start, end = _validate_interval(raw["effectiveFromUtc"], raw["effectiveToUtc"], where=f"ledger[{index}]")
        if raw["timezone"] != "UTC":
            raise Phase12ExternalEvidenceError("minimum ledger timezone must be exact UTC")
        _require_str(raw["capabilityId"], where=f"ledger[{index}].capabilityId", allowed=set(RESEARCH_CAPABILITY_ORDER))
        refs = raw["hypothesisRefs"]
        if type(refs) is not list or not refs:
            raise Phase12ExternalEvidenceError("minimum ledger hypothesisRefs non-empty list required")
        hyp_ids: set[str] = set()
        normalized_refs: list[dict[str, Any]] = []
        for ref_index, ref in enumerate(refs):
            ref = _require_exact_keys(ref, {"hypothesisId", "revision", "specHash"}, where=f"ledger[{index}].hypothesisRefs[{ref_index}]")
            hyp_id = _require_str(ref["hypothesisId"], where="ledger hypothesisId")
            if hyp_id in hyp_ids:
                raise Phase12ExternalEvidenceError("minimum ledger duplicate hypothesisId")
            hyp_ids.add(hyp_id)
            normalized_refs.append({
                "hypothesisId": hyp_id,
                "revision": _require_int(ref["revision"], where="ledger hypothesis revision", minimum=1),
                "specHash": _require_sha(ref["specHash"], where="ledger hypothesis specHash"),
            })
        _require_str(raw["runPurpose"], where=f"ledger[{index}].runPurpose")
        status = _require_str(raw["knowledgeStatus"], where=f"ledger[{index}].knowledgeStatus", allowed=MINIMUM_LEDGER_KNOWLEDGE_STATES)
        _require_sha(raw["codeSourceHash"], where=f"ledger[{index}].codeSourceHash")
        _require_nullable_sha(raw["sourcePackageSha256"], where=f"ledger[{index}].sourcePackageSha256")
        result_hash = _require_nullable_sha(raw["resultArtifactHash"], where=f"ledger[{index}].resultArtifactHash")
        if status == KNOWLEDGE_PRISTINE and result_hash is not None:
            raise Phase12ExternalEvidenceError("PRISTINE ledger row resultArtifactHash must be null")
        if status == KNOWLEDGE_CONSUMED and result_hash is None:
            raise Phase12ExternalEvidenceError("CONSUMED ledger row resultArtifactHash required")
        expected_key = _ledger_consumption_key({**raw, "hypothesisRefs": normalized_refs})
        if raw["consumptionKey"] != expected_key:
            raise Phase12ExternalEvidenceError("minimum ledger caller-supplied/noncanonical consumptionKey rejected")
        expected_id = _ledger_record_id(raw)
        if raw["ledgerRecordId"] != expected_id:
            raise Phase12ExternalEvidenceError("minimum ledgerRecordId canonical identity mismatch")
        record_hash = _require_sha(raw["recordHash"], where=f"ledger[{index}].recordHash")
        unhashed = dict(raw); unhashed.pop("recordHash")
        if record_hash != _canonical_sha(unhashed):
            raise Phase12ExternalEvidenceError("minimum ledger recordHash mismatch")
        validated.append({**dict(raw), "effectiveFromUtc": start, "effectiveToUtc": end, "hypothesisRefs": normalized_refs})
    return {"present": True, "rows": validated, "artifactSha256": _file_sha(path)}


def _load_external_evidence(
    evidence_root: Path | None, *, run_metadata: Mapping[str, Any],
    source_package_sha256: str | None, project_root: Path,
) -> dict[str, Any]:
    """Load external prerequisites with profile-local failure semantics.

    Malformed evidence is still semantically rejected; it simply cannot
    authorize profiles that depend on it.  Engineering integrity does not
    depend on these external declarations.
    """
    evidence_root = Path(evidence_root) if evidence_root is not None else None
    m3 = {"present": False, "valid": False, "pass": False, "evidenceHash": None, "artifactSha256": None, "error": None, "raw": None}
    pristine = {"present": False, "valid": False, "declarationHash": None, "artifactSha256": None, "error": None}
    ledger = {"present": False, "valid": False, "rows": [], "artifactSha256": None, "error": None}
    if evidence_root is not None:
        m3_path = evidence_root / PHASE0_M3_EVIDENCE_FILENAME
        pristine_path = evidence_root / PRISTINE_DECLARATION_FILENAME
        ledger_path = evidence_root / MINIMUM_OOS_LEDGER_FILENAME
        if m3_path.exists():
            if not m3_path.is_file():
                m3 = {**m3, "present": True, "error": "M3_EVIDENCE_PATH_NOT_FILE"}
            else:
                m3_sha = _file_sha(m3_path)
                try:
                    m3 = _validate_m3_evidence(
                        m3_path, run_metadata=run_metadata,
                        source_package_sha256=source_package_sha256, project_root=project_root,
                    )
                    m3 = {**m3, "valid": True, "artifactSha256": m3_sha, "error": None}
                except Phase12ExternalEvidenceError as error:
                    m3 = {**m3, "present": True, "artifactSha256": m3_sha, "error": f"{type(error).__name__}:{error}"}
        if pristine_path.exists():
            if not pristine_path.is_file():
                pristine = {**pristine, "present": True, "error": "PRISTINE_DECLARATION_PATH_NOT_FILE"}
            else:
                pristine_sha = _file_sha(pristine_path)
                try:
                    pristine = _validate_pristine_declaration(
                        pristine_path, run_metadata=run_metadata,
                        source_package_sha256=source_package_sha256,
                    )
                    pristine = {**pristine, "valid": True, "artifactSha256": pristine_sha, "error": None}
                except Phase12ExternalEvidenceError as error:
                    pristine = {**pristine, "present": True, "artifactSha256": pristine_sha, "error": f"{type(error).__name__}:{error}"}
        if ledger_path.exists():
            if not ledger_path.is_file():
                ledger = {**ledger, "present": True, "error": "MINIMUM_OOS_LEDGER_PATH_NOT_FILE"}
            else:
                ledger_sha = _file_sha(ledger_path)
                try:
                    ledger = _validate_minimum_ledger(ledger_path)
                    ledger = {**ledger, "valid": True, "artifactSha256": ledger_sha, "error": None}
                except Phase12ExternalEvidenceError as error:
                    ledger = {**ledger, "present": True, "artifactSha256": ledger_sha, "error": f"{type(error).__name__}:{error}"}
    return {"m3": m3, "pristine": pristine, "ledger": ledger}


def _read_run_metadata(root: Path) -> dict[str, Any]:
    path = root / "run_metadata.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12SourceIdentityError(f"run_metadata unreadable: {error}") from error
    if not isinstance(value, dict):
        raise Phase12SourceIdentityError("run_metadata object required")
    for key in ("runId", "datasetId", "datasetRole", "codeSourceHash", "effectiveFromUtc", "effectiveToUtc"):
        if type(value.get(key)) is not str or not value[key]:
            raise Phase12SourceIdentityError(f"run_metadata.{key} non-empty str required")
    if len(value["codeSourceHash"]) != 64 or any(ch not in "0123456789abcdef" for ch in value["codeSourceHash"]):
        raise Phase12SourceIdentityError("run_metadata.codeSourceHash SHA-256 required")
    # Source-native run timestamps may use +00:00; validate without coercion.
    try:
        start = datetime.fromisoformat(value["effectiveFromUtc"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(value["effectiveToUtc"].replace("Z", "+00:00"))
    except ValueError as error:
        raise Phase12SourceIdentityError("run_metadata effective range invalid") from error
    if start.tzinfo is None or end.tzinfo is None or start.utcoffset() != timezone.utc.utcoffset(start) or end.utcoffset() != timezone.utc.utcoffset(end) or start > end:
        raise Phase12SourceIdentityError("run_metadata effective range must be ordered UTC")
    return value


def _validate_manifest_integrity(root: Path, metadata: Mapping[str, Any]) -> dict[str, Any]:
    if representation_conflicts(root):
        raise Phase12ReadinessError("artifact representation conflict")
    manifest = load_artifact_manifest(root)
    if manifest is None:
        raise Phase12ReadinessError("artifact manifest missing")
    if manifest.get("schemaVersion") != ARTIFACT_MANIFEST_SCHEMA_VERSION:
        raise Phase12ReadinessError("artifact manifest schema stale")
    if manifest.get("implementationVersion") != ARTIFACT_CATALOG_IMPLEMENTATION_VERSION:
        raise Phase12ReadinessError("artifact catalog implementation stale")
    if manifest.get("artifactLayoutVersion") != ARTIFACT_LAYOUT_VERSION:
        raise Phase12ReadinessError("artifact layout stale")
    artifacts = manifest.get("artifacts")
    if type(artifacts) is not list or manifest.get("artifactCount") != len(artifacts):
        raise Phase12ReadinessError("artifact manifest count mismatch")
    logical_paths: set[str] = set(); physical_paths: set[str] = set()
    for index, entry in enumerate(artifacts):
        if not isinstance(entry, Mapping):
            raise Phase12ReadinessError(f"manifest artifact[{index}] object required")
        logical = entry.get("logicalPath"); physical = entry.get("physicalPath")
        if type(logical) is not str or not logical or type(physical) is not str or not physical:
            raise Phase12ReadinessError("manifest logical/physical path invalid")
        if logical in logical_paths or physical in physical_paths:
            raise Phase12ReadinessError("manifest duplicate logical/physical path")
        logical_paths.add(logical); physical_paths.add(physical)
        target = root / physical
        if not target.is_file():
            raise Phase12ReadinessError(f"manifest physical artifact missing: {physical}")
        stored_sha = entry.get("storedSha256")
        if type(stored_sha) is not str or len(stored_sha) != 64 or _file_sha(target) != stored_sha:
            raise Phase12ReadinessError(f"manifest stored SHA mismatch: {logical}")
        if type(entry.get("storedBytes")) is not int or target.stat().st_size != entry["storedBytes"]:
            raise Phase12ReadinessError(f"manifest stored bytes mismatch: {logical}")
        logical_path = root / logical
        if type(entry.get("sha256")) is not str or len(entry["sha256"]) != 64:
            raise Phase12ReadinessError(f"manifest logical SHA invalid: {logical}")
        if logical_artifact_sha256(logical_path) != entry["sha256"]:
            raise Phase12ReadinessError(f"manifest logical SHA mismatch: {logical}")
        if type(entry.get("uncompressedBytes")) is not int or logical_artifact_size(logical_path) != entry["uncompressedBytes"]:
            raise Phase12ReadinessError(f"manifest logical bytes mismatch: {logical}")
        if entry.get("artifactType") == "JSONL":
            rows = 0
            with open_artifact_text(logical_path) as handle:
                for raw in handle:
                    if raw.strip():
                        rows += 1
            if type(entry.get("rowCount")) is not int or entry["rowCount"] != rows:
                raise Phase12ReadinessError(f"manifest JSONL row count mismatch: {logical}")
    contract = manifest.get("contract")
    if not isinstance(contract, Mapping):
        raise Phase12ReadinessError("artifact contract missing")
    expected_contract = {
        "implementationVersion": ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
        "manifestSchemaVersion": ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "sizeReportSchemaVersion": ARTIFACT_SIZE_REPORT_SCHEMA_VERSION,
        "artifactLayoutVersion": ARTIFACT_LAYOUT_VERSION,
        "codec": ARTIFACT_CODEC,
        "codecVersionConstraint": ARTIFACT_CODEC_VERSION_CONSTRAINT,
        "compressionLevel": ARTIFACT_CODEC_LEVEL,
        "frameChecksum": True,
        "frameContentSize": True,
    }
    for key, expected in expected_contract.items():
        if contract.get(key) != expected:
            raise Phase12ReadinessError(f"artifact contract mismatch: {key}")
    size_path = root / ARTIFACT_SIZE_REPORT_RELATIVE_PATH
    try:
        size_report = json.loads(size_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12ReadinessError(f"artifact size report unreadable: {error}") from error
    if not isinstance(size_report, Mapping) or size_report.get("schemaVersion") != ARTIFACT_SIZE_REPORT_SCHEMA_VERSION or size_report.get("artifactLayoutVersion") != ARTIFACT_LAYOUT_VERSION:
        raise Phase12ReadinessError("artifact size report version mismatch")
    if size_report.get("codecImplementation") != contract.get("codecImplementation"):
        raise Phase12ReadinessError("artifact codec provenance manifest/report mismatch")

    finalization = metadata.get("finalization")
    if not isinstance(finalization, Mapping) or finalization.get("status") != "COMPLETED":
        raise Phase12ReadinessError("run finalization not COMPLETED")
    stages = finalization.get("stages")
    seal = stages.get("PHASE_0_ARTIFACT_SEAL") if isinstance(stages, Mapping) else None
    if not isinstance(seal, Mapping) or seal.get("status") != "COMPLETED" or not isinstance(seal.get("result"), Mapping):
        raise Phase12ReadinessError("Phase0 seal stage not completed")
    result = seal["result"]
    for key, expected in {
        "artifactCatalogImplementationVersion": ARTIFACT_CATALOG_IMPLEMENTATION_VERSION,
        "artifactManifestSchemaVersion": ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "artifactLayoutVersion": ARTIFACT_LAYOUT_VERSION,
    }.items():
        if result.get(key) != expected:
            raise Phase12ReadinessError(f"Phase0 seal result mismatch: {key}")
    if result.get("codecImplementation") != contract.get("codecImplementation"):
        raise Phase12ReadinessError("Phase0 seal codec provenance mismatch")
    precommit = result.get("precommitValidationResult")
    if not isinstance(precommit, Mapping) or type(precommit.get("validatedPayloadReferenceCount")) is not int or precommit["validatedPayloadReferenceCount"] < 0:
        raise Phase12ReadinessError("Phase0 seal payload reference validation evidence missing")
    if metadata.get("status") != "COMPLETED":
        raise Phase12ReadinessError("run status not COMPLETED")
    return dict(manifest)


def _raw_source_identity(root: Path, metadata: Mapping[str, Any], source_package_sha256: str | None) -> dict[str, Any]:
    manifest_path = root / ARTIFACT_MANIFEST_RELATIVE_PATH
    phase11_path = root / QUALITY_ATTESTATION_PATH_RELATIVE
    phase8_path = root / STRUCTURAL_PROVENANCE_PATH_RELATIVE
    return {
        "datasetId": metadata["datasetId"],
        "runId": metadata["runId"],
        "datasetRole": metadata["datasetRole"],
        "effectiveFromUtc": metadata["effectiveFromUtc"],
        "effectiveToUtc": metadata["effectiveToUtc"],
        "codeSourceHash": metadata["codeSourceHash"],
        "sourcePackageSha256": source_package_sha256,
        "runMetadataSha256": _file_sha(root / "run_metadata.json"),
        "artifactManifestSha256": _file_sha(manifest_path) if manifest_path.is_file() else None,
        "phase11AttestationLogicalSha256": (
            logical_artifact_sha256(phase11_path) if artifact_exists(phase11_path) else None
        ),
        "phase11QualityContractSpecHash": PHASE11_QUALITY_CONTRACT_SPEC_HASH,
        "phase8ProvenanceLogicalSha256": (
            logical_artifact_sha256(phase8_path) if artifact_exists(phase8_path) else None
        ),
        "phase8BindingSpecHash": STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH,
    }


def _source_snapshot(root: Path) -> dict[str, str]:
    """Read-only source parity anchor; output workspace is necessarily elsewhere."""
    result: dict[str, str] = {}
    manifest_path = root / ARTIFACT_MANIFEST_RELATIVE_PATH
    if manifest_path.is_file():
        result[ARTIFACT_MANIFEST_RELATIVE_PATH.as_posix()] = _file_sha(manifest_path)
        try:
            manifest = load_artifact_manifest(root)
        except Exception:
            manifest = None
        if isinstance(manifest, Mapping):
            for entry in manifest.get("artifacts", []):
                if isinstance(entry, Mapping) and isinstance(entry.get("physicalPath"), str):
                    path = root / entry["physicalPath"]
                    if path.is_file():
                        result[entry["physicalPath"]] = _file_sha(path)
    for relative in (
        "run_metadata.json", "progress.json", ARTIFACT_SIZE_REPORT_RELATIVE_PATH.as_posix(),
        "research_payload_store/manifest.json", "research_payload_store/manifest_journal.jsonl",
        "analysis_source_registry.jsonl", "analysis_holdout_access_ledger.jsonl",
        "analysis_source_registry.jsonl.zst", "analysis_holdout_access_ledger.jsonl.zst",
    ):
        path = root / relative
        if path.is_file():
            result[relative] = _file_sha(path)
    return dict(sorted(result.items()))


@dataclass(frozen=True)
class SourceAuthority:
    metadata: dict[str, Any]
    source_identity: dict[str, Any]
    source_identity_hash: str
    engineering_ready: bool
    engineering_reasons: tuple[str, ...]
    phase11_rows: tuple[dict[str, Any], ...]
    phase11_summary: dict[str, Any] | None
    phase8_row_count: int | None
    source_registry_rows: tuple[dict[str, Any], ...]
    holdout_ledger_rows: tuple[dict[str, Any], ...]
    source_registry_error: str | None = None
    holdout_ledger_error: str | None = None
    pristine_history_identity: dict[str, str | None] | None = None


def _ordered_reasons(reasons: Sequence[str]) -> tuple[str, ...]:
    if len(reasons) != len(set(reasons)):
        raise Phase12ReadinessError("duplicate readiness reasons")
    unknown = [reason for reason in reasons if reason not in _REASON_RANK]
    if unknown:
        raise Phase12ReadinessError(f"unknown readiness reason: {unknown}")
    return tuple(sorted(reasons, key=lambda reason: _REASON_RANK[reason]))



def _validate_source_registry_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    validated: list[dict[str, Any]] = []
    required_hash_keys = {
        "stage4FeatureSha256", "stage4MarketStructureSha256",
        "stage5DerivedSha256", "stage6FutureLabelSha256",
    }
    for index, row in enumerate(rows):
        row = _require_exact_keys(row, {"sourceKey", "sourceHashes", "knowledgeStatus", "registeredAt"}, where=f"sourceRegistry[{index}]")
        hashes = _require_exact_keys(row["sourceHashes"], required_hash_keys, where=f"sourceRegistry[{index}].sourceHashes")
        strict_hashes = {key: _require_sha(hashes[key], where=f"sourceRegistry[{index}].sourceHashes.{key}") for key in sorted(required_hash_keys)}
        source_key = _require_sha(row["sourceKey"], where=f"sourceRegistry[{index}].sourceKey")
        if source_key != canonical_source_key(strict_hashes):
            raise Phase12ReadinessError("source registry canonical sourceKey mismatch")
        status = _require_str(row["knowledgeStatus"], where=f"sourceRegistry[{index}].knowledgeStatus", allowed=set(ANALYSIS_KNOWLEDGE_STATUSES))
        registered = _require_str(row["registeredAt"], where=f"sourceRegistry[{index}].registeredAt")
        validated.append({"sourceKey": source_key, "sourceHashes": dict(hashes), "knowledgeStatus": status, "registeredAt": registered})
    return validated


def _validate_holdout_ledger_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate the current native Stage8 holdout-access ledger shape.

    The native ledger has no date interval.  Therefore an exact source-manifest
    match is treated conservatively as prior access regardless of date; Phase12
    never fabricates an interval for this legacy authority.
    """
    required = {
        "hypothesisId", "revision", "specHash", "holdoutSplitHash",
        "sourceManifestHash", "resultArtifactHash", "validationResultHash",
        "accessType", "validationResultArtifactSha256", "executedAt",
    }
    validated: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        row = _require_exact_keys(row, required, where=f"holdoutLedger[{index}]")
        _require_str(row["hypothesisId"], where=f"holdoutLedger[{index}].hypothesisId")
        _require_int(row["revision"], where=f"holdoutLedger[{index}].revision", minimum=1)
        for key in ("specHash", "holdoutSplitHash", "sourceManifestHash", "resultArtifactHash", "validationResultHash", "validationResultArtifactSha256"):
            _require_sha(row[key], where=f"holdoutLedger[{index}].{key}")
        _require_str(row["accessType"], where=f"holdoutLedger[{index}].accessType", allowed={"FIRST_ACCESS", "RERUN_SAME_SPEC"})
        _require_str(row["executedAt"], where=f"holdoutLedger[{index}].executedAt")
        validated.append(dict(row))
    return validated


def _collect_source_authority(root: Path, *, source_package_sha256: str | None) -> SourceAuthority:
    metadata = _read_run_metadata(root)
    source_identity = _raw_source_identity(root, metadata, source_package_sha256)
    reasons: list[str] = []
    try:
        _validate_manifest_integrity(root, metadata)
    except Exception:
        reasons.append(R_MANIFEST_INTEGRITY_FAILED)

    phase8_rows: list[dict[str, Any]] = []
    try:
        phase8_rows, _ = load_and_validate_structural_provenance_outputs(root)
    except Exception:
        reasons.append(R_PHASE8_FAILED)

    phase11_rows: list[dict[str, Any]] = []
    phase11_summary: dict[str, Any] | None = None
    try:
        phase11_rows, phase11_summary = load_and_validate_phase11_quality_attestation_outputs(root)
    except Exception:
        reasons.append(R_PHASE11_FAILED)

    # Any run-level completion anomaly is a global source validation failure.
    if metadata.get("status") != "COMPLETED" or not isinstance(metadata.get("finalization"), Mapping) or metadata["finalization"].get("status") != "COMPLETED":
        reasons.append(R_SOURCE_VALIDATION_FAILED)

    source_registry_rows: list[dict[str, Any]] = []
    source_registry_error: str | None = None
    source_registry_path = root / "analysis_source_registry.jsonl"
    source_registry_sha = _logical_source_hash_or_none(root, "analysis_source_registry.jsonl")
    if artifact_exists(source_registry_path):
        try:
            # Stage8 history is a pristine-only prerequisite authority.  It is
            # deliberately NOT promoted into global engineering readiness merely
            # because the optional append-only file happens to exist.
            if source_registry_path.is_file():
                source_registry_rows = read_source_registry(source_registry_path)
            else:
                with open_artifact_text(source_registry_path) as handle:
                    text = handle.read()
                for line_no, line in enumerate(text.splitlines(), 1):
                    if not line.strip():
                        raise Phase12ReadinessError(f"source registry blank line {line_no}")
                    value = json.loads(line)
                    if not isinstance(value, Mapping):
                        raise Phase12ReadinessError("source registry object required")
                    source_registry_rows.append(dict(value))
            source_registry_rows = _validate_source_registry_rows(source_registry_rows)
        except Exception as error:
            source_registry_error = f"{type(error).__name__}:{error}"
            source_registry_rows = []

    holdout_rows: list[dict[str, Any]] = []
    holdout_error: str | None = None
    holdout_path = root / "analysis_holdout_access_ledger.jsonl"
    holdout_sha = _logical_source_hash_or_none(root, "analysis_holdout_access_ledger.jsonl")
    if artifact_exists(holdout_path):
        try:
            with open_artifact_text(holdout_path) as handle:
                for line_no, line in enumerate(handle, 1):
                    if not line.strip():
                        raise Phase12ReadinessError(f"holdout ledger blank line {line_no}")
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise Phase12ReadinessError("holdout ledger object required")
                    holdout_rows.append(row)
            holdout_rows = _validate_holdout_ledger_rows(holdout_rows)
        except Exception as error:
            holdout_error = f"{type(error).__name__}:{error}"
            holdout_rows = []

    pristine_history_identity = {
        "analysisSourceRegistrySha256": source_registry_sha,
        "analysisHoldoutAccessLedgerSha256": holdout_sha,
    }

    ordered = _ordered_reasons(list(dict.fromkeys(reasons)))
    source_identity_hash = _canonical_sha(source_identity)
    return SourceAuthority(
        metadata=dict(metadata), source_identity=source_identity,
        source_identity_hash=source_identity_hash,
        engineering_ready=not ordered, engineering_reasons=ordered,
        phase11_rows=tuple(dict(row) for row in phase11_rows),
        phase11_summary=dict(phase11_summary) if phase11_summary is not None else None,
        phase8_row_count=len(phase8_rows) if not any(reason == R_PHASE8_FAILED for reason in ordered) else None,
        source_registry_rows=tuple(source_registry_rows),
        holdout_ledger_rows=tuple(holdout_rows),
        source_registry_error=source_registry_error,
        holdout_ledger_error=holdout_error,
        pristine_history_identity=pristine_history_identity,
    )


def _capability_counts(authority: SourceAuthority, capability_id: str) -> dict[str, int | None]:
    rows = authority.phase11_rows
    if capability_id == CAP_Q10_REVERSAL_NATIVE:
        causal = [row for row in rows if row.get("authorityFamily") == FAMILY_Q10_CAUSAL]
        resolved = sum(
            1 for row in causal
            if isinstance(row.get("applicabilityEvidence"), Mapping)
            and row["applicabilityEvidence"].get("chosenEntryStatus") == "RESOLVED"
        )
        return {"applicableRecordCount": len(causal), "resolvedRecordCount": resolved}
    if capability_id == CAP_Q02_GENESIS:
        phase8 = [row for row in rows if row.get("authorityFamily") == FAMILY_PHASE8_STRUCTURAL]
        applicable = sum(
            1 for row in phase8
            if isinstance(row.get("applicabilityEvidence"), Mapping)
            and row["applicabilityEvidence"].get("genesisApplicability") == GENESIS_BOUND
        )
        return {"applicableRecordCount": applicable, "resolvedRecordCount": None}
    primary = CAPABILITY_REQUIREMENTS[capability_id]["families"][0]
    count = sum(1 for row in rows if row.get("authorityFamily") == primary)
    return {"applicableRecordCount": count, "resolvedRecordCount": None}


def _capability_integrity_safe(authority: SourceAuthority, capability_id: str) -> tuple[bool, tuple[str, ...]]:
    if not authority.engineering_ready:
        return False, authority.engineering_reasons
    requirement = CAPABILITY_REQUIREMENTS[capability_id]
    if requirement.get("optionalProducer"):
        families = {row.get("authorityFamily") for row in authority.phase11_rows}
        if FAMILY_PHASE6_EXECUTION_SIMULATION not in families:
            return False, (R_OPTIONAL_PRODUCER_ABSENT,)
    if capability_id == CAP_Q02_GENESIS:
        phase8 = [row for row in authority.phase11_rows if row.get("authorityFamily") == FAMILY_PHASE8_STRUCTURAL]
        if phase8 and not any(
            isinstance(row.get("applicabilityEvidence"), Mapping)
            and row["applicabilityEvidence"].get("genesisApplicability") == GENESIS_BOUND
            for row in phase8
        ):
            # Native Phase11/Phase8 applicability only: this is not a minimum-N
            # policy.  If Genesis is explicitly N/A for every attested record,
            # the Genesis-specific capability is not available on this run.
            return False, (R_REQUIRED_NATIVE_APPLICABILITY_UNSATISFIED,)
    # A8: zero resolved records are evidence only, never a V1 blocker.
    return True, ()


def _protocols_for_capability(pristine: Mapping[str, Any], capability_id: str) -> tuple[bool, tuple[str, ...], list[dict[str, Any]]]:
    cap = pristine["capabilities"].get(capability_id)
    if cap is None:
        return False, (R_PRISTINE_CAPABILITY_DECLARATION_MISSING,), []
    hypotheses: list[dict[str, Any]] = []
    for hyp_id in cap["requiredHypothesisIds"]:
        hypothesis = pristine["hypotheses"].get(hyp_id)
        if hypothesis is None or hypothesis.get("mode") != CONFIRMATORY or hypothesis.get("status") != FROZEN:
            return False, (R_HYPOTHESES_NOT_FROZEN,), []
        hypotheses.append(hypothesis)
    protocol_refs = cap["requiredProtocolRefs"]
    if len(protocol_refs) != len(cap["requiredHypothesisIds"]):
        return False, (R_PROTOCOL_NOT_FROZEN,), hypotheses
    seen_hypotheses: set[str] = set()
    for ref in protocol_refs:
        protocol = pristine["protocols"].get(ref)
        if protocol is None or protocol["hypothesisId"] not in cap["requiredHypothesisIds"]:
            return False, (R_PROTOCOL_NOT_FROZEN,), hypotheses
        if protocol["hypothesisId"] in seen_hypotheses:
            return False, (R_PROTOCOL_NOT_FROZEN,), hypotheses
        seen_hypotheses.add(protocol["hypothesisId"])
        hypothesis = pristine["hypotheses"][protocol["hypothesisId"]]
        if protocol["hypothesisRevision"] != hypothesis["revision"] or protocol["hypothesisSpecHash"] != hypothesis.get("specHash"):
            return False, (R_PROTOCOL_NOT_FROZEN,), hypotheses
        # Exact split/config/source identities were already validated in parsing.
    if seen_hypotheses != set(cap["requiredHypothesisIds"]):
        return False, (R_PROTOCOL_NOT_FROZEN,), hypotheses
    return True, (), hypotheses


def _current_pristine_ledger_match(
    authority: SourceAuthority, pristine: Mapping[str, Any], ledger: Mapping[str, Any],
    capability_id: str, hypotheses: Sequence[Mapping[str, Any]], source_package_sha256: str | None,
) -> tuple[bool, tuple[str, ...]]:
    cap = pristine["capabilities"][capability_id]
    expected_refs = [
        {"hypothesisId": hypothesis["hypothesisId"], "revision": hypothesis["revision"], "specHash": hypothesis["specHash"]}
        for hypothesis in hypotheses
    ]
    current_matches: list[Mapping[str, Any]] = []
    overlap_seen = False
    for row in ledger["rows"]:
        if row["datasetId"] == authority.metadata["datasetId"] and _overlaps(
            row["effectiveFromUtc"], row["effectiveToUtc"],
            authority.metadata["effectiveFromUtc"], authority.metadata["effectiveToUtc"],
        ):
            if row["knowledgeStatus"] in {KNOWLEDGE_SEEN, KNOWLEDGE_CONSUMED}:
                overlap_seen = True
        if (
            row["datasetId"] == authority.metadata["datasetId"]
            and row["effectiveFromUtc"] == authority.metadata["effectiveFromUtc"]
            and row["effectiveToUtc"] == authority.metadata["effectiveToUtc"]
            and row["capabilityId"] == capability_id
            and row["hypothesisRefs"] == expected_refs
            and row["runPurpose"] == cap["runPurpose"]
            and row["knowledgeStatus"] == KNOWLEDGE_PRISTINE
        ):
            current_matches.append(row)
    if overlap_seen:
        return False, (R_OOS_OVERLAP_PREVIOUSLY_SEEN,)
    if not current_matches:
        return False, (R_OOS_LEDGER_CURRENT_PRISTINE_MISSING,)
    if len(current_matches) != 1:
        return False, (R_OOS_LEDGER_NOT_PRISTINE,)
    row = current_matches[0]
    if row["codeSourceHash"] != authority.metadata["codeSourceHash"]:
        return False, (R_OOS_LEDGER_NOT_PRISTINE,)
    if source_package_sha256 is None and row["sourcePackageSha256"] is not None:
        return False, (R_OOS_LEDGER_NOT_PRISTINE,)
    if source_package_sha256 is not None and row["sourcePackageSha256"] != source_package_sha256:
        return False, (R_OOS_LEDGER_NOT_PRISTINE,)
    return True, ()


def _analysis_anti_laundering(
    authority: SourceAuthority, pristine: Mapping[str, Any], capability_id: str,
) -> tuple[bool, tuple[str, ...]]:
    if authority.source_registry_error is not None or authority.holdout_ledger_error is not None:
        return False, (R_PRISTINE_HISTORY_INVALID,)
    cap = pristine["capabilities"][capability_id]
    required_hypotheses = [pristine["hypotheses"][hyp_id] for hyp_id in cap["requiredHypothesisIds"]]
    source_keys: set[str] = set()
    source_manifest_hashes: set[str] = set()
    for ref in cap["requiredProtocolRefs"]:
        protocol = pristine["protocols"].get(ref)
        if protocol is None:
            continue
        source_manifest_hashes.add(protocol["sourceManifest"]["sourceManifestHash"])
        runs = protocol["sourceManifest"].get("sourceRuns")
        if isinstance(runs, list):
            for item in runs:
                if isinstance(item, Mapping) and type(item.get("sourceKey")) is str:
                    source_keys.add(item["sourceKey"])
    unresolved_legacy_access = False
    for row in authority.source_registry_rows:
        if row.get("knowledgeStatus") not in {"DEVELOPMENT", "VALIDATION", "PREVIOUSLY_SEEN"}:
            continue
        if row.get("sourceKey") in source_keys:
            return False, (R_SOURCE_REGISTRY_PREVIOUSLY_SEEN,)
        # Native source-registry V1 has no dataset interval. A nonmatching seen
        # source therefore cannot be proven disjoint from the candidate range.
        # Fail closed instead of laundering by assuming non-overlap.
        unresolved_legacy_access = True
    for row in authority.holdout_ledger_rows:
        if row.get("sourceManifestHash") in source_manifest_hashes:
            return False, (R_HOLDOUT_LEDGER_PREVIOUSLY_ACCESSED,)
        # Native holdout ledger likewise has no source date interval.
        unresolved_legacy_access = True
    if unresolved_legacy_access:
        return False, (R_LEGACY_ACCESS_INTERVAL_UNRESOLVED,)
    # Do not use counts/minimum-N here. Existing analysis ledgers are only
    # historical-access evidence.
    _ = required_hypotheses
    return True, ()


def _external_identity(external: Mapping[str, Any], authority: SourceAuthority) -> dict[str, Any]:
    history = authority.pristine_history_identity or {}
    return {
        "m3EvidenceHash": external["m3"].get("evidenceHash") if external["m3"].get("valid") else None,
        "m3EvidenceArtifactSha256": external["m3"].get("artifactSha256") if external["m3"].get("present") else None,
        "pristineDeclarationHash": external["pristine"].get("declarationHash") if external["pristine"].get("valid") else None,
        "pristineDeclarationArtifactSha256": external["pristine"].get("artifactSha256") if external["pristine"].get("present") else None,
        "minimumOosLedgerSha256": external["ledger"].get("artifactSha256") if external["ledger"].get("present") else None,
        "analysisSourceRegistrySha256": history.get("analysisSourceRegistrySha256"),
        "analysisHoldoutAccessLedgerSha256": history.get("analysisHoldoutAccessLedgerSha256"),
    }


def _evaluation_id(source_identity_hash: str, external_identity: Mapping[str, Any]) -> str:
    return _canonical_sha({
        "sourceIdentityHash": source_identity_hash,
        "externalEvidenceIdentity": dict(external_identity),
        "validatorSpecHash": PHASE12_READINESS_CONTRACT_SPEC_HASH,
    })


def _record_id(evaluation_id: str, profile_id: str, capability_id: str) -> str:
    if any(type(value) is not str or not value for value in (evaluation_id, profile_id, capability_id)):
        raise Phase12ReadinessError("readinessRecordId inputs must be non-empty strings")
    return hashlib.sha256(f"{evaluation_id}|{profile_id}|{capability_id}".encode("utf-8")).hexdigest()


def _row(
    *, evaluation_id: str, authority: SourceAuthority, external_identity: Mapping[str, Any],
    profile_id: str, capability_id: str, verdict: str, reasons: Sequence[str],
    required_families: Sequence[str], required_domains: Sequence[str],
    capability_evidence: Mapping[str, Any], pristine_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if verdict not in VERDICTS:
        raise Phase12ReadinessError("invalid readiness verdict")
    ordered = _ordered_reasons(list(reasons))
    result = {
        "schemaVersion": PHASE12_READINESS_SCHEMA_VERSION,
        "engineVersion": PHASE12_READINESS_ENGINE_VERSION,
        "readinessContractVersion": PHASE12_READINESS_CONTRACT_VERSION,
        "readinessContractSpecHash": PHASE12_READINESS_CONTRACT_SPEC_HASH,
        "readinessEvaluationId": evaluation_id,
        "readinessRecordId": _record_id(evaluation_id, profile_id, capability_id),
        "datasetId": authority.metadata["datasetId"],
        "runId": authority.metadata["runId"],
        "profileId": profile_id,
        "capabilityId": capability_id,
        "verdict": verdict,
        "blockerReasons": list(ordered),
        "requiredAuthorityFamilies": list(required_families),
        "requiredDependencyDomains": list(required_domains),
        "sourceIdentity": dict(authority.source_identity),
        "sourceIdentityHash": authority.source_identity_hash,
        "externalEvidenceIdentity": dict(external_identity),
        "capabilityEvidence": dict(capability_evidence),
        "pristineBinding": dict(pristine_binding) if pristine_binding is not None else None,
        "sampleSizePolicyApplied": False,
    }
    return result


def _project_readiness_rows(
    authority: SourceAuthority, external: Mapping[str, Any], *, source_package_sha256: str | None,
) -> list[dict[str, Any]]:
    external_identity = _external_identity(external, authority)
    evaluation_id = _evaluation_id(authority.source_identity_hash, external_identity)
    rows: list[dict[str, Any]] = []

    engineering_verdict = VERDICT_READY if authority.engineering_ready else VERDICT_BLOCKED
    rows.append(_row(
        evaluation_id=evaluation_id, authority=authority, external_identity=external_identity,
        profile_id=PROFILE_ENGINEERING_INTEGRITY, capability_id=CAP_ENGINEERING_CORE,
        verdict=engineering_verdict, reasons=authority.engineering_reasons,
        required_families=(), required_domains=(),
        capability_evidence={
            "phase8Validated": authority.phase8_row_count is not None,
            "phase11Validated": authority.phase11_summary is not None,
            "phase11AttestationRecordCount": len(authority.phase11_rows) if authority.phase11_summary is not None else None,
        },
    ))

    for capability_id in RESEARCH_CAPABILITY_ORDER:
        requirement = CAPABILITY_REQUIREMENTS[capability_id]
        safe, capability_reasons = _capability_integrity_safe(authority, capability_id)
        counts = _capability_counts(authority, capability_id) if authority.engineering_ready else {"applicableRecordCount": None, "resolvedRecordCount": None}
        if not authority.engineering_ready:
            verdict = VERDICT_BLOCKED; reasons = authority.engineering_reasons
        elif not safe:
            verdict = VERDICT_BLOCKED; reasons = capability_reasons
        elif not external["m3"].get("present"):
            verdict = VERDICT_BLOCKED_EXTERNAL_GATE; reasons = (R_M3_PENDING,)
        elif not external["m3"].get("valid"):
            verdict = VERDICT_BLOCKED_EXTERNAL_GATE; reasons = (R_M3_EVIDENCE_INVALID,)
        elif not external["m3"].get("pass"):
            verdict = VERDICT_BLOCKED_EXTERNAL_GATE; reasons = (R_M3_NOT_PASSED,)
        else:
            verdict = VERDICT_READY; reasons = ()
        rows.append(_row(
            evaluation_id=evaluation_id, authority=authority, external_identity=external_identity,
            profile_id=PROFILE_SEEN_DATE_REHEARSAL, capability_id=capability_id,
            verdict=verdict, reasons=reasons,
            required_families=requirement["families"], required_domains=requirement["domains"],
            capability_evidence=counts,
        ))

    for capability_id in RESEARCH_CAPABILITY_ORDER:
        requirement = CAPABILITY_REQUIREMENTS[capability_id]
        safe, capability_reasons = _capability_integrity_safe(authority, capability_id)
        counts = _capability_counts(authority, capability_id) if authority.engineering_ready else {"applicableRecordCount": None, "resolvedRecordCount": None}
        pristine_binding: dict[str, Any] | None = None
        if not authority.engineering_ready:
            verdict = VERDICT_BLOCKED; reasons = authority.engineering_reasons
        elif not safe:
            verdict = VERDICT_BLOCKED; reasons = capability_reasons
        elif not external["m3"].get("present"):
            verdict = VERDICT_BLOCKED_EXTERNAL_GATE; reasons = (R_M3_PENDING,)
        elif not external["m3"].get("valid"):
            verdict = VERDICT_BLOCKED_EXTERNAL_GATE; reasons = (R_M3_EVIDENCE_INVALID,)
        elif not external["m3"].get("pass"):
            verdict = VERDICT_BLOCKED_EXTERNAL_GATE; reasons = (R_M3_NOT_PASSED,)
        elif not external["pristine"].get("present"):
            verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = (R_PRISTINE_DECLARATION_MISSING,)
        elif not external["pristine"].get("valid"):
            verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = (R_PRISTINE_EVIDENCE_INVALID,)
        elif not external["pristine"].get("rangeMatches"):
            verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = (R_PRISTINE_RANGE_MISMATCH,)
        else:
            pristine = external["pristine"]
            protocols_ok, protocol_reasons, hypotheses = _protocols_for_capability(pristine, capability_id)
            if not protocols_ok:
                verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = protocol_reasons
            elif not external["ledger"].get("present"):
                verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = (R_OOS_LEDGER_MISSING,)
            elif not external["ledger"].get("valid"):
                verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = (R_OOS_LEDGER_INVALID,)
            else:
                ledger_ok, ledger_reasons = _current_pristine_ledger_match(
                    authority, pristine, external["ledger"], capability_id, hypotheses, source_package_sha256,
                )
                if not ledger_ok:
                    verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = ledger_reasons
                else:
                    access_ok, access_reasons = _analysis_anti_laundering(authority, pristine, capability_id)
                    if not access_ok:
                        verdict = VERDICT_BLOCKED_EXTERNAL_PREREQUISITE; reasons = access_reasons
                    else:
                        verdict = VERDICT_READY; reasons = ()
                if capability_id in pristine["capabilities"]:
                    cap = pristine["capabilities"][capability_id]
                    pristine_binding = {
                        "requiredHypothesisIds": list(cap["requiredHypothesisIds"]),
                        "requiredProtocolRefs": list(cap["requiredProtocolRefs"]),
                        "runPurpose": cap["runPurpose"],
                    }
            if capability_id in pristine["capabilities"] and pristine_binding is None:
                cap = pristine["capabilities"][capability_id]
                pristine_binding = {
                    "requiredHypothesisIds": list(cap["requiredHypothesisIds"]),
                    "requiredProtocolRefs": list(cap["requiredProtocolRefs"]),
                    "runPurpose": cap["runPurpose"],
                }
        rows.append(_row(
            evaluation_id=evaluation_id, authority=authority, external_identity=external_identity,
            profile_id=PROFILE_PRISTINE_OOS, capability_id=capability_id,
            verdict=verdict, reasons=reasons,
            required_families=requirement["families"], required_domains=requirement["domains"],
            capability_evidence=counts, pristine_binding=pristine_binding,
        ))

    expected_pairs = [
        (PROFILE_ENGINEERING_INTEGRITY, CAP_ENGINEERING_CORE),
        *[(PROFILE_SEEN_DATE_REHEARSAL, cap) for cap in RESEARCH_CAPABILITY_ORDER],
        *[(PROFILE_PRISTINE_OOS, cap) for cap in RESEARCH_CAPABILITY_ORDER],
    ]
    actual_pairs = [(row["profileId"], row["capabilityId"]) for row in rows]
    if actual_pairs != expected_pairs or len(rows) != 19:
        raise Phase12ReadinessError("Phase12 exact 19-row universe violated")
    ids = [row["readinessRecordId"] for row in rows]
    if len(ids) != len(set(ids)):
        raise Phase12ReadinessError("Phase12 duplicate readinessRecordId")
    return rows


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(payload); handle.flush(); os.fsync(handle.fileno())
        os.replace(tmp, path)
        directory_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        tmp.unlink(missing_ok=True)


def _rows_bytes(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(_canonical_json(dict(row)) + "\n" for row in rows).encode("utf-8")


def _summary_projection(rows: Sequence[Mapping[str, Any]], *, rows_sha: str, source_pre_post: str) -> dict[str, Any]:
    if len(rows) != 19:
        raise Phase12ReadinessError("summary requires exact 19 rows")
    profile_counts: dict[str, dict[str, int]] = {}
    for profile in PROFILE_ORDER:
        counter = Counter(row["verdict"] for row in rows if row["profileId"] == profile)
        profile_counts[profile] = {verdict: counter[verdict] for verdict in sorted(counter)}
    return {
        "schemaVersion": PHASE12_READINESS_SCHEMA_VERSION,
        "engineVersion": PHASE12_READINESS_ENGINE_VERSION,
        "readinessContractVersion": PHASE12_READINESS_CONTRACT_VERSION,
        "readinessContractSpecHash": PHASE12_READINESS_CONTRACT_SPEC_HASH,
        "readinessEvaluationId": rows[0]["readinessEvaluationId"],
        "datasetId": rows[0]["datasetId"],
        "runId": rows[0]["runId"],
        "readinessRowCount": len(rows),
        "readinessUniverseHash": hashlib.sha256("\n".join(row["readinessRecordId"] for row in rows).encode("utf-8")).hexdigest(),
        "profileVerdictCounts": profile_counts,
        "readinessArtifactSha256": rows_sha,
        "sourceIdentityHash": rows[0]["sourceIdentityHash"],
        "externalEvidenceIdentity": dict(rows[0]["externalEvidenceIdentity"]),
        "sourcePrePostShaParity": source_pre_post,
        "marketDataRequestCount": 0,
    }


def _workspace_manifest_projection(rows_bytes: bytes, summary_bytes: bytes, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    manifest = {
        "schemaVersion": PHASE12_READINESS_SCHEMA_VERSION,
        "engineVersion": PHASE12_READINESS_ENGINE_VERSION,
        "readinessContractVersion": PHASE12_READINESS_CONTRACT_VERSION,
        "readinessContractSpecHash": PHASE12_READINESS_CONTRACT_SPEC_HASH,
        "readinessEvaluationId": rows[0]["readinessEvaluationId"],
        "workspaceContract": {
            "sourceRunReadOnly": True,
            "standaloneManifestAuthority": False,
            "artifactCatalogSubsystem": False,
            "sealedWorkspaceParityClaim": False,
        },
        "artifacts": [
            {
                "logicalPath": READINESS_PATH_RELATIVE.name,
                "artifactType": "JSONL",
                "sha256": hashlib.sha256(rows_bytes).hexdigest(),
                "bytes": len(rows_bytes),
                "rowCount": len(rows),
            },
            {
                "logicalPath": READINESS_SUMMARY_RELATIVE.name,
                "artifactType": "JSON",
                "sha256": hashlib.sha256(summary_bytes).hexdigest(),
                "bytes": len(summary_bytes),
                "rowCount": None,
            },
        ],
        "sourceIdentityHash": rows[0]["sourceIdentityHash"],
        "externalEvidenceIdentity": dict(rows[0]["externalEvidenceIdentity"]),
    }
    manifest["manifestHash"] = _canonical_sha(manifest)
    return manifest



def _validate_workspace_file_universe(output_root: Path, *, allow_missing: bool = False) -> None:
    root = output_root / READINESS_DIR
    expected = {
        READINESS_PATH_RELATIVE.name,
        READINESS_SUMMARY_RELATIVE.name,
        READINESS_MANIFEST_RELATIVE.name,
    }
    if not root.exists():
        if allow_missing:
            return
        raise Phase12ReadinessError("PHASE12_WORKSPACE_MISSING")
    if not root.is_dir():
        raise Phase12ReadinessError("PHASE12_WORKSPACE_ROOT_NOT_DIRECTORY")
    actual: set[str] = set()
    for path in root.rglob("*"):
        if path.is_dir():
            continue
        rel = path.relative_to(root).as_posix()
        actual.add(rel)
    if actual != expected:
        raise Phase12ReadinessError(
            f"PHASE12_WORKSPACE_FILE_UNIVERSE_MISMATCH: expected={sorted(expected)} actual={sorted(actual)}"
        )


def _read_workspace_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                raise Phase12ReadinessError(f"readiness JSONL blank line {line_no}")
            row = json.loads(line)
            if not isinstance(row, dict):
                raise Phase12ReadinessError("readiness row object required")
            rows.append(row)
    except Phase12ReadinessError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12ReadinessError(f"readiness JSONL unreadable: {error}") from error
    return rows


def _evaluate_expected(
    source_run: Path, *, evidence_root: Path | None, source_package_sha256: str | None,
    project_root: Path,
) -> tuple[list[dict[str, Any]], SourceAuthority, dict[str, Any]]:
    if source_package_sha256 is not None:
        _require_sha(source_package_sha256, where="source_package_sha256")
    authority = _collect_source_authority(source_run, source_package_sha256=source_package_sha256)
    external = _load_external_evidence(
        evidence_root, run_metadata=authority.metadata,
        source_package_sha256=source_package_sha256, project_root=project_root,
    )
    rows = _project_readiness_rows(authority, external, source_package_sha256=source_package_sha256)
    return rows, authority, external


def run_phase12_research_readiness(
    source_run: str | Path, *, output_root: str | Path,
    evidence_root: str | Path | None = None,
    source_package_sha256: str | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    source = Path(source_run).resolve()
    output = Path(output_root).resolve()
    if source == output or source in output.parents or output in source.parents:
        raise Phase12ReadinessError("Phase12 output workspace must be outside source run")
    project = Path(project_root).resolve() if project_root is not None else Path(__file__).resolve().parents[1]
    evidence = Path(evidence_root).resolve() if evidence_root is not None else None
    if evidence is not None and (evidence == source or source in evidence.parents):
        raise Phase12ReadinessError("Phase12 external evidence root must be outside source run")
    before = _source_snapshot(source)
    rows, _authority, _external = _evaluate_expected(
        source, evidence_root=evidence,
        source_package_sha256=source_package_sha256, project_root=project,
    )
    after_projection = _source_snapshot(source)
    if before != after_projection:
        raise Phase12ReadinessError("PHASE12_SOURCE_MUTATED_DURING_VALIDATION")

    root = output / READINESS_DIR
    if root.exists():
        _validate_workspace_file_universe(output)
    rows_bytes = _rows_bytes(rows)
    rows_path = output / READINESS_PATH_RELATIVE
    _atomic_write_bytes(rows_path, rows_bytes)
    summary = _summary_projection(rows, rows_sha=hashlib.sha256(rows_bytes).hexdigest(), source_pre_post="PASS")
    summary_bytes = (_canonical_json(summary) + "\n").encode("utf-8")
    _atomic_write_bytes(output / READINESS_SUMMARY_RELATIVE, summary_bytes)
    manifest = _workspace_manifest_projection(rows_bytes, summary_bytes, rows)
    manifest_bytes = (_canonical_json(manifest) + "\n").encode("utf-8")
    _atomic_write_bytes(output / READINESS_MANIFEST_RELATIVE, manifest_bytes)
    after_write = _source_snapshot(source)
    if before != after_write:
        raise Phase12ReadinessError("PHASE12_SOURCE_MUTATED_BY_WORKSPACE_WRITE")
    load_and_validate_phase12_research_readiness(
        source, output_root=output, evidence_root=evidence,
        source_package_sha256=source_package_sha256, project_root=project,
    )
    return summary


def load_and_validate_phase12_research_readiness(
    source_run: str | Path, *, output_root: str | Path,
    evidence_root: str | Path | None = None,
    source_package_sha256: str | None = None,
    project_root: str | Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    source = Path(source_run).resolve()
    output = Path(output_root).resolve()
    project = Path(project_root).resolve() if project_root is not None else Path(__file__).resolve().parents[1]
    evidence = Path(evidence_root).resolve() if evidence_root is not None else None
    if evidence is not None and (evidence == source or source in evidence.parents):
        raise Phase12ReadinessError("Phase12 external evidence root must be outside source run")
    before = _source_snapshot(source)
    expected, _authority, _external = _evaluate_expected(
        source, evidence_root=evidence,
        source_package_sha256=source_package_sha256, project_root=project,
    )
    _validate_workspace_file_universe(output)
    actual = _read_workspace_rows(output / READINESS_PATH_RELATIVE)
    expected_ids = [row["readinessRecordId"] for row in expected]
    actual_ids = [row.get("readinessRecordId") for row in actual]
    if len(actual_ids) != len(set(actual_ids)):
        raise Phase12ReadinessError("PHASE12_READINESS_DUPLICATE_ID")
    if actual_ids != expected_ids:
        raise Phase12ReadinessError("PHASE12_EXACT_19_ROW_UNIVERSE_MISMATCH")
    for exp, got in zip(expected, actual):
        if _canonical_json(exp) != _canonical_json(got):
            raise Phase12ReadinessError(f"PHASE12_READINESS_REPROJECTION_MISMATCH:{exp['readinessRecordId']}")

    rows_bytes = _rows_bytes(actual)
    expected_summary = _summary_projection(actual, rows_sha=hashlib.sha256(rows_bytes).hexdigest(), source_pre_post="PASS")
    try:
        summary_raw = (output / READINESS_SUMMARY_RELATIVE).read_bytes()
        summary = json.loads(summary_raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12ReadinessError(f"Phase12 summary unreadable: {error}") from error
    if _canonical_json(summary) != _canonical_json(expected_summary):
        raise Phase12ReadinessError("PHASE12_SUMMARY_REPROJECTION_MISMATCH")
    canonical_summary_bytes = (_canonical_json(expected_summary) + "\n").encode("utf-8")
    expected_manifest = _workspace_manifest_projection(rows_bytes, canonical_summary_bytes, actual)
    try:
        manifest = json.loads((output / READINESS_MANIFEST_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise Phase12ReadinessError(f"Phase12 workspace manifest unreadable: {error}") from error
    if _canonical_json(manifest) != _canonical_json(expected_manifest):
        raise Phase12ReadinessError("PHASE12_WORKSPACE_MANIFEST_REPROJECTION_MISMATCH")
    after = _source_snapshot(source)
    if before != after:
        raise Phase12ReadinessError("PHASE12_SOURCE_MUTATED_DURING_OFFICIAL_LOAD")
    return actual, dict(summary), dict(manifest)


__all__ = [
    "PHASE12_READINESS_SCHEMA_VERSION", "PHASE12_READINESS_ENGINE_VERSION",
    "PHASE12_READINESS_CONTRACT_VERSION", "PHASE12_READINESS_CONTRACT_SPEC_HASH",
    "READINESS_PATH_RELATIVE", "READINESS_SUMMARY_RELATIVE", "READINESS_MANIFEST_RELATIVE",
    "PROFILE_ENGINEERING_INTEGRITY", "PROFILE_SEEN_DATE_REHEARSAL", "PROFILE_PRISTINE_OOS",
    "CAP_ENGINEERING_CORE", "RESEARCH_CAPABILITY_ORDER", "CAPABILITY_REQUIREMENTS",
    "VERDICT_READY", "VERDICT_BLOCKED", "VERDICT_BLOCKED_EXTERNAL_GATE",
    "VERDICT_BLOCKED_EXTERNAL_PREREQUISITE", "PHASE0_FROZEN_M3_NODE_IDS",
    "PHASE0_FROZEN_M3_FIXTURE_IDENTITIES", "PHASE0_M3_EVIDENCE_FILENAME",
    "PRISTINE_DECLARATION_FILENAME", "MINIMUM_OOS_LEDGER_FILENAME",
    "Phase12ReadinessError", "Phase12ExternalEvidenceError", "Phase12SourceIdentityError",
    "run_phase12_research_readiness", "load_and_validate_phase12_research_readiness",
]
