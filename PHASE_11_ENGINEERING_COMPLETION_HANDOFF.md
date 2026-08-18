# PHASE 11 Engineering Completion Handoff

## Scope result

Phase11 implements an additive, pure quality/missingness attestation layer over existing durable ParmTrade authorities.

It does **not**:

- create a global quality score;
- aggregate by worst family;
- rewrite Stage4–8/Q10/Genesis/MarketStructure source rows;
- call market-data producers/providers/refetch paths;
- repair historical missingness;
- emit a Phase12 research-ready decision;
- perform Phase9 cost work;
- implement the full Phase10 experiment ledger.

## Durable artifacts

New runtime outputs:

- `quality_attestation/phase11_quality_attestation.jsonl`
- `quality_attestation/phase11_quality_attestation_summary.json`

Phase0 artifact catalog implementation is bumped from `1.1.5` to `1.1.6`. The Phase11 JSONL is an explicit sealable artifact in logical group `QUALITY_ATTESTATION`.

Phase11 contract:

```text
schemaVersion = 1.0
engineVersion = 1.0-source-native-reprojection
qualityContractVersion = 1.0
qualityContractSpecHash = e8800eb806615657028acb8304cdde86f82f94bdb7db0306e1ebe2d054cb47cb
```

## A1 — Native applicability

**PASS**

Phase11 does not invent `NOT_APPLICABLE`.

- Stage4 spot: copies durable `features.spotDataQuality` and `qualityByFamily.spot`.
- Phase4: authority is frozen `evaluate_v1_stage5_row` tri-state `TRIGGERED / NOT_TRIGGERED / NOT_EVALUABLE`; no Phase11 applicability translation.
- Persisted Phase4 first-touch rows remain positive exact first-touch records only.
- Phase5: copies native quality/count evidence and V1 binding; adds no Phase11 applicability state.
- Phase6: simulation artifact is optional in the current producer contract. If absent, Phase11 emits **no Phase6 attestation row** and summary records the optional authority family as absent. It does not claim `NOT_APPLICABLE`.
- Q10: copies native `chosenEntry.status = RESOLVED / UNRESOLVED / NO_ENTRY` and persists `noPhase11ApplicabilityRemap=true`. Q10 sources are unchanged.
- Phase8 Genesis: copies native `BOUND / NOT_APPLICABLE` only.

## A2 — Exact attestation universe

**PASS**

Granularity is exactly:

```text
one row / canonical source record / authorityFamily
```

Every row contains deterministic:

```text
attestationRecordId = SHA256(datasetId|authorityFamily|sourceRecordId)
```

Identity inputs are strings and attestation records reject floating-point fields.

Official loader behavior:

1. rebuild expected rows from canonical sources;
2. reject duplicate persisted IDs;
3. require exact expected/persisted ID universe equality;
4. reject missing or extra IDs;
5. canonical-compare each expected/persisted row.

Regression independently verifies missing, extra, and duplicate rejection.

## A3 — Temporal record-local stability

**PASS**

Two anchors are deliberately separated.

Record-local scientific anchor:

```text
attestationRecordId
sourceRecordId
sourceRecordCanonicalSha256
sourceTimeMs
source semantic identities
qualityProjection
reasonProjection
coverageProjection
applicabilityEvidence
dependencyDomain
```

Snapshot/integrity anchor:

```text
sourceArtifactLogicalSha256
```

`record_local_semantic_projection()` excludes whole-artifact SHA. Regression changes only the whole-artifact SHA (simulating future append) and proves the historical record-local projection remains identical.

## A4 — Pure / no-network validation

**PASS**

Phase11 generation/revalidation only calls existing official loaders/validators and pure reprojection helpers.

It does not call:

- `run_universal_5m_artifacts`;
- `run_v1_micro_1m_artifacts`;
- `run_q10_reversal_native_artifacts`;
- `market_breadth.run_analysis`;
- provider/refetch/rebuild paths.

Regression traps those producer/network entry points and Phase11 still completes.

Persisted summary:

```text
marketDataRequestCount = 0
```

Main finalization order is:

```text
GENESIS_SR_PROVENANCE
→ QUALITY_MISSINGNESS_ATTESTATION
→ PHASE_0_ARTIFACT_SEAL
```

## A5 — Source semantic version binding

**PASS**

Every attestation row binds source schema/engine identity. Where the source authority exposes a frozen semantic version/spec hash, those identities are persisted and validated as well.

Examples:

- Phase3 label definition version;
- Phase4 V1 state version/spec hash;
- Phase5 label definition/policy spec hash;
- Q10 outcome label definition version;
- Phase8 binding definition/spec hash.

The Phase11 quality contract semantic manifest contains the source adapter/version expectations and projection rules. It is committed by `qualityContractSpecHash`.

Unsupported/stale schema, engine, semantic identity or spec hash fails closed where frozen source identity exists. Regression covers stale schema and stale spec rejection.

## A6 — Causal / Y isolation

**PASS**

Each row has explicit dependency domain:

```text
CAUSAL_CONTEXT
FUTURE_LABEL_QUALITY
EXECUTION_SIMULATION
```

Regression mutates only Q10 Y/outcome quality:

- Q10 outcome record-local attestation changes;
- Q10 causal record-local attestation is unchanged.

The sidecar remains single-artifact, but dependency provenance is not collapsed.

## A7 — Packaging hygiene

Implementation includes a hard packaging-hygiene validator for:

```text
.venv
__pycache__
.pytest_cache
__MACOSX
.DS_Store
*.pyc
generated caches
duplicate ZIP members
```

Existing opaque `#U...` paths are deliberately left unchanged. No guessed Unicode repair/rename is performed.

Release acceptance compares the final tree against the input ZIP at path level after excluding known hygiene artifacts. Existing non-cache source paths must remain present; only the explicit Phase11 new files are allowed additions.

Final packaging acceptance:

```text
release tree hygiene = PASS
no new unrelated path drift = PASS
existing #U... paths preserved = PASS
duplicate ZIP members = 0
delivery ZIP hygiene = PASS
packaging acceptance tests = 5 PASS
```

## None / zero / false vs unavailable

**PASS**

Regression contains the corrected-support hard pair:

### Complete selector, no applicable support

```text
correctedSupport.quality = COMPLETE
candidateCount = 0
selectorOutcome = NO_APPLICABLE_SUPPORT
reason = NO_APPLICABLE_SUPPORT
```

### Source unavailable

```text
correctedSupport.quality = UNAVAILABLE
candidateCount = null
selectorOutcome = null
reason = ROLE_POLICY_SOURCE_UNAVAILABLE
```

The two source states produce distinct attestation projections and cannot collapse.

Additional source-native negative/evaluability semantics continue to be validated by existing Stage4/5, Universal5m, Phase4/5, market-context and Q10 regression suites.

## Mandatory-source rejection

**PASS**

Required authority absence is never converted to ordinary `UNAVAILABLE`.

- Missing required durable authority path: `PHASE11_SOURCE_MISSING_REQUIRED`.
- Required official loader integrity failure propagates as a hard failure.
- Optional Phase6 absence is the explicit exception and creates no attestation record.

## Source pre/post SHA parity

**PASS**

Phase11 captures source logical-SHA maps:

```text
before projection
after projection
after Phase11 durable write
```

Any mismatch rejects. Present transitive durable dependencies such as raw MarketStructure, market-context manifest, role-policy observations and Genesis candidate-context source are included in the immutability snapshot.

Whole-artifact SHA remains a snapshot integrity anchor and is not treated as record-local temporal semantics.

## Coordinated row + summary tamper rejection

**PASS**

Tested attack:

1. mutate persisted Phase11 `qualityProjection`;
2. recompute/rebind persisted Phase11 summary `attestationArtifactSha256` to the tampered JSONL;
3. run official loader.

Result:

```text
PHASE11_QUALITY_REPROJECTION_MISMATCH
```

The summary is not authority. Expected rows are reconstructed from canonical source authorities first.

## Source parity / regression result

Completed Phase11/authority/packaging matrix after final packaging acceptance:

```text
470 / 470 PASS
```

The three packaging cases that require a concrete release root/baseline ZIP/final delivery ZIP were rerun after package construction and passed.

Additional targeted main finalization regression:

```text
5 PASS
316 deselected
```

Covered authorities include Stage4, Stage5, Universal5m, canonical outcomes, Phase4 trigger/micro, Phase5 labels, execution simulation semantics, Q10, Phase8, role-policy and Phase2 market context.

## External runtime gate

The execution container does not have the required Python `zstandard` runtime. Codec-dependent local tests used a **test-only** shim backed by the installed system `zstd` CLI. That shim is outside the repository and is not included in delivery.

Therefore:

```text
PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

remains unchanged.

## Final state

```text
PHASE_11_ENGINEERING_COMPLETE

PHASE_12_NOT_STARTED

PHASE_9 = DEFERRED_NONBLOCKING
PHASE_10 = DEFERRED_IMPLEMENTATION

PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```
