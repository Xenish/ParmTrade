# PHASE 12 Targeted Fix Completion Handoff

## Status

```text
PHASE_12_FIX_COMPLETE

M1 = FIXED
M2 = FIXED
M3 = FIXED
M4 = FIXED

M3_FROZEN_CONTRACT_BINDING = PASS
M3_RUNTIME_PROVENANCE_STRICTNESS = PASS
GLOBAL_INTEGRITY_ISOLATION = PASS
LEGACY_HISTORY_IDENTITY_BINDING = PASS
DURABLE_REPROJECTION = PASS
SOURCE_IMMUTABILITY = PASS

A1 = PASS
A2 = unchanged PASS
A3 = PASS
A4 = unchanged PASS
A5 = unchanged PASS
A6 = PASS
A7 = PASS
A8 = unchanged PASS

PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

No backtest, smoke, OOS, market-data fetch, Phase9 work, or full Phase10 work was run.

## M1 — exact frozen Phase0 M3/M4 pair

Phase12 now binds the frozen external acceptance pair exactly to:

```text
test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance

test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic
```

The previously accepted-by-Phase12 node:

```text
test_phase0_fix_audit.py::test_m4_codec_provenance_is_attested_in_manifest_and_size_report
```

is explicitly rejected as a substitute second node.

Function-name existence is not treated as authority. Phase12 freezes the current accepted Phase0 contract source identities:

```text
Phase0 test file SHA256
03e64d9d0816fdf86ac4e7b8b13581556f357097e989db69f3dcb1279c2cbc18

Phase0 release notes SHA256
4a38c0fcc4555012ebf0370221244875d72302044a0559d1653647cdd798dbe5
```

Phase12 verifies these identities before an M3 declaration can authorize readiness.

### Frozen fixture identity

The paired M4 uses the exact frozen Phase0 fixture:

```text
path = fixtures/append_only_phase2_full_stage_v1.zip
SHA256 = a50f32168b9a0e2d26af2e42423dcafe141d8e012751e31cc921f650cc553468
```

`frozenFixtureIdentities` is now a non-empty exact list of `{path, sha256}` objects. Missing identity, wrong path, wrong SHA, and duplicate identity are rejected.

## M2 — semantic-strict M3 runtime provenance

M3 runtime evidence no longer accepts arbitrary non-empty strings.

Strict validation now covers:

```text
pythonImplementation
  CPython | PyPy

pythonVersion
  valid Python release representation
  project minimum >= 3.11

platform
  supported linux/darwin/win32 representation

pythonExecutable
  absolute Python/PyPy executable-path representation

zstandardPythonPackageVersion
  valid dot-numeric release
  >=0.23,<1

zstandardBackend
  cext | cffi
  PyPy -> cffi

libzstdVersion
  valid dot-numeric libzstd release
```

Hash-valid evidence carrying values such as `FAKE_RUNTIME`, `totally-not-python`, `FAKE`, relative executable garbage, `banana`, or `fake-lib` is rejected semantically.

Existing M3 provenance requirements remain mandatory:

```text
exact frozen node IDs
per-test outcomes
2 passed / 0 skipped / 0 failed
runtime provenance
codeSourceHash
packageSha256 when anchored
artifactCatalogImplementationVersion
artifactLayoutVersion
codecVersionConstraint
Phase0 test-file SHA
Phase0 release-contract SHA
frozen fixture identities
evidenceHash
```

Phase12 still does not execute M3 itself.

## M3 — Stage8 history failure locality

`analysis_source_registry.jsonl` and `analysis_holdout_access_ledger.jsonl` are no longer semantically promoted to global Engineering authority merely because optional Stage8 history files exist.

When their bytes are integrity-valid but their Stage8 semantic content is malformed:

```text
ENGINEERING_INTEGRITY
  unaffected

SEEN_DATE_REHEARSAL
  unaffected by Stage8 history itself

PRISTINE_OOS
  BLOCKED_EXTERNAL_PREREQUISITE
  READINESS_PRISTINE_HISTORY_EVIDENCE_INVALID
```

Global blockers remain unchanged for actual finalized engineering corruption:

```text
artifact manifest/seal corruption
Phase8 official validation failure
Phase11 official validation failure
mandatory finalized source corruption
run completion/finalization corruption
```

Malformed M3 external evidence is similarly local: Engineering may remain READY, while Seen/Pristine are `BLOCKED_EXTERNAL_GATE` with `READINESS_PHASE0_M3_EVIDENCE_INVALID`.

No malformed external evidence is converted into scientific `UNAVAILABLE`.

## M4 — legacy Stage8 history identity binding

When present, the exact logical bytes of the two legacy anti-laundering authorities are now bound into readiness identity:

```text
analysisSourceRegistrySha256
analysisHoldoutAccessLedgerSha256
```

They appear in `externalEvidenceIdentity`, participate in `readinessEvaluationId`, and are included in source pre/post immutability snapshots.

Required stale-workspace property is enforced:

```text
history A -> readinessEvaluationId A
history B -> readinessEvaluationId B

A != B
```

This remains true even if the resulting verdict and blocker reason happen to be semantically identical.

Mutation of either history file during projection/write/official reload is a hard source-immutability rejection.

## A4/A5/A8 preserved

Unchanged:

- capability-specific `requiredHypothesisIds`;
- capability-specific `requiredProtocolRefs`;
- unrelated DRAFT hypothesis isolation;
- canonical caller-independent `consumptionKey`;
- same-dataset inclusive interval-overlap anti-laundering;
- `[T0,T1]` and `[T1,T2]` share `T1` and overlap;
- no minimum N or minimum resolved-entry policy;
- Q10 zero-resolved can remain Seen READY when frozen prerequisites otherwise permit it.

## Exact universe / workspace

Unchanged exact readiness universe:

```text
1 Engineering
9 Seen
9 Pristine
= 19 rows
```

Standalone workspace architecture remains unchanged:

```text
research_readiness/phase12_research_readiness.jsonl
research_readiness/phase12_research_readiness_summary.json
research_readiness/phase12_research_readiness_manifest.json
```

Summary and workspace manifest remain non-authoritative. Official load still performs source/external-evidence reprojection first, exact 19-row ID comparison, canonical row comparison, summary comparison, then manifest comparison.

## Version / spec-hash decision

Phase12 readiness valid top-level row architecture and 19-row contract remain pre-acceptance V1:

```text
PHASE12_READINESS_SCHEMA_VERSION = 1.0
PHASE12_READINESS_CONTRACT_VERSION = 1.0
```

The M3 external evidence fixture payload changed incompatibly from the erroneous empty string-list contract to exact `{path, sha256}` fixture identities. Therefore the external M3 evidence schema is explicitly bumped:

```text
M3_EVIDENCE_SCHEMA_VERSION = 1.1
```

The corrected semantic manifest regenerates:

```text
PHASE12_READINESS_CONTRACT_SPEC_HASH = 45dae1317402a42fcec6e9f6c22654c834a32f29be383c58ebb01838e1ed2b9f
```

The pre-fix Phase12 spec hash is not retained. Old readiness workspaces are stale because source/external identity requirements and the spec hash differ.

## Test evidence

Targeted Phase12 M1–M4 suite:

```text
43 passed
```

Phase11 + Phase8 + role-policy/kernel + Artifact Catalog non-M3 regression:

```text
162 passed
19 subtests passed
```

Additional Phase0 audit tests excluding both frozen external acceptance nodes:

```text
8 passed
2 deselected
```

The two deselected nodes are exactly the frozen external M3/M4 pair. They were not executed.

Local codec-dependent non-M3 unit tests used a repository-external test-only system-zstd shim because the current Python environment lacks the required real `zstandard` runtime. The shim is not part of the repository or delivery package and does not close M3.

## Final boundary

```text
PHASE_12_FIX_COMPLETE

M1 = FIXED
M2 = FIXED
M3 = FIXED
M4 = FIXED

M3_FROZEN_CONTRACT_BINDING = PASS
M3_RUNTIME_PROVENANCE_STRICTNESS = PASS
GLOBAL_INTEGRITY_ISOLATION = PASS
LEGACY_HISTORY_IDENTITY_BINDING = PASS
DURABLE_REPROJECTION = PASS
SOURCE_IMMUTABILITY = PASS

A1 = PASS
A2 = unchanged PASS
A3 = PASS
A4 = unchanged PASS
A5 = unchanged PASS
A6 = PASS
A7 = PASS
A8 = unchanged PASS

PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```
