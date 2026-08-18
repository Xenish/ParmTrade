# PHASE 12 Final Targeted Fix Completion Handoff

## Scope

Only M2 — M3 runtime provenance representation strictness — was changed.

No new readiness policy, M3 gate definition, OOS logic, capability architecture, sample-size policy, or source-run mutation was introduced. The real frozen external M3/M4 acceptance pair was **not executed**. No backtest, smoke, or OOS run was executed.

## Final status

```text
PHASE_12_FINAL_FIX_COMPLETE

M1 = CLOSED
M2 = FIXED
M3 = CLOSED
M4 = CLOSED

M3_FROZEN_CONTRACT_BINDING = PASS
M3_RUNTIME_PROVENANCE_STRICTNESS = PASS
GLOBAL_INTEGRITY_ISOLATION = PASS
LEGACY_HISTORY_IDENTITY_BINDING = PASS
DURABLE_REPROJECTION = PASS
SOURCE_IMMUTABILITY = PASS

A1 = PASS
A2 = PASS
A3 = PASS
A4 = PASS
A5 = PASS
A6 = PASS
A7 = PASS
A8 = PASS

EXACT_19_ROW_UNIVERSE = PASS
WORKSPACE_INTEGRITY = PASS
ZERO_NETWORK = PASS
PACKAGING_HYGIENE = PASS

PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

## M2 root fix

### Platform representation

Previous fail-open grammar accepted a valid platform-family prefix followed by arbitrary suffix text.

The validator now accepts only the exact frozen V1 `sys.platform` families:

```text
linux
darwin
win32
```

The implementation uses exact membership validation. No machine/architecture suffix is accepted.

Correctly re-hashed evidence is rejected for examples including:

```text
linux-FAKE_RUNTIME
linux-x86_64-anything-goes
darwin-arm64-garbage
win32-anything
```

### Python executable representation

Absolute path remains mandatory. The basename is now parsed with full-string regular-expression matching; prefix matching is not used.

CPython canonical basename grammar:

```text
python
python3
python3.X
python.exe
python3.exe
python3.X.exe
```

PyPy canonical basename grammar:

```text
pypy
pypy3
pypy3.X
pypy.exe
pypy3.exe
pypy3.X.exe
```

`X` is a canonical non-negative integer representation without arbitrary trailing text. Evidence such as the following is rejected even when the evidence hash is correctly rebound:

```text
/tmp/python-malware
/opt/pypy-evil
/usr/bin/python3.11-hacked
/usr/bin/pypy3evil
```

### Cross-field consistency

The executable family must match `pythonImplementation`:

```text
CPython + pypy* executable -> reject
PyPy    + python* executable -> reject
```

Existing backend compatibility is unchanged:

```text
CPython -> cext | cffi
PyPy    -> cffi
PyPy + cext -> reject
```

When the executable basename contains an explicit `3.X` suffix, `X` must equal the minor component of `pythonVersion`.

Examples:

```text
pythonVersion=3.12.4 + python3.12 -> accept
pythonVersion=3.12.4 + python3.11 -> reject
pythonVersion=3.11.9 + pypy3.11  -> accept
```

Versionless canonical forms such as `python`, `python3`, `pypy`, and `pypy3` do not impose a basename minor-version equality rule.

## M1 contract remains closed

The frozen external pair is unchanged:

```text
test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance

test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic
```

Frozen fixture remains unchanged:

```text
fixtures/append_only_phase2_full_stage_v1.zip
SHA256 = a50f32168b9a0e2d26af2e42423dcafe141d8e012751e31cc921f650cc553468
```

The actual external pair was not executed by this fix.

## M3 / M4 remain closed

Unchanged behavior:

- optional Stage8 history is pristine-local, not a global Engineering/Seen authority;
- malformed Stage8 pristine history blocks only the dependent pristine prerequisite path when it is not a mandatory finalized producer;
- `analysis_source_registry.jsonl` and `analysis_holdout_access_ledger.jsonl` bytes remain bound to readiness external-evidence identity when consulted;
- changing those bytes makes the old readiness workspace stale even when verdict/reasons remain semantically identical;
- consulted history participates in source/external-evidence immutability snapshots.

## Spec-hash decision

Persisted valid evidence shape did not change. Therefore:

```text
PHASE12_READINESS_SCHEMA_VERSION = 1.0
PHASE12_READINESS_CONTRACT_VERSION = 1.0
M3_EVIDENCE_SCHEMA_VERSION = 1.1
```

remain unchanged.

The runtime semantic grammar is part of the frozen Phase12 semantic manifest, so the spec hash was regenerated:

```text
old PHASE12_READINESS_CONTRACT_SPEC_HASH
= 45dae1317402a42fcec6e9f6c22654c834a32f29be383c58ebb01838e1ed2b9f

new PHASE12_READINESS_CONTRACT_SPEC_HASH
= cf920253bc2fa852ae31127d8d5717aa57cb4c06a7715c248271a12561a175a3
```

Old readiness workspaces bound to the old spec hash are stale/rejected.

## Regression evidence

Phase12 targeted suite:

```text
71 passed
```

This includes the strict negative and positive platform/executable matrices, implementation/executable cross-field rejection, explicit executable-version consistency, M1 frozen contract/fixture tests, M3/M4 history-locality/identity tests, exact 19-row universe, workspace integrity, deterministic replay, no-sample-size policy, zero-network, and source-immutability tests.

Phase11 + Phase8 + role-policy/kernel + Artifact Catalog regression:

```text
162 passed
19 subtests passed
```

Phase0 audit excluding exactly the two real frozen external acceptance nodes:

```text
8 passed
2 deselected
```

The two deselected tests are exactly the M3/M4 external pair and were intentionally not executed.

The current Python environment still lacks the required real `zstandard` runtime. A repository-external test-only shim was used only for codec-dependent non-M3 regressions and is excluded from the delivery package. It cannot satisfy the external M3 gate.

## Final packaging / workspace acceptance

Final delivery-tree acceptance after cleanup:

```text
banned cache/venv/macOS/generated artifacts = 0
baseline existing non-cache paths removed = 0
new unrelated paths = 0
existing opaque #U... paths preserved
```

Final delivery ZIP acceptance:

```text
members = 2803
unique members = 2803
duplicate members = 0
banned members = 0
```

The extracted package's `SHA256SUMS.txt` validates every listed payload (`2802/2802`). The extracted final package reruns the Phase12 targeted suite at `71 passed` and the tree/ZIP hygiene acceptance checks at `2 passed`.

The exact 19-row universe, standalone three-file workspace integrity, deterministic output, zero-network/no-backtest producer traps, source-run/output separation, and source-immutability checks are all exercised by the Phase12 targeted suite and remain PASS.
