# PHASE 12 — Research Readiness Validator Contract V1

## Status and boundary

Phase12 is a deterministic, read-only readiness gate over already finalized ParmTrade engineering evidence. It does not fetch market data, repair missingness, rebuild any source producer, run a backtest/smoke/OOS evaluation, fit a model, mine thresholds, reinterpret Phase11 scientific quality, implement Phase9 costs, or implement the full Phase10 experiment ledger.

The source run is immutable. Phase12 results are written only to a separate standalone readiness workspace.

## Version identity

- `PHASE12_READINESS_SCHEMA_VERSION = 1.0`
- `PHASE12_READINESS_ENGINE_VERSION = 1.0-durable-readiness-reprojection`
- `PHASE12_READINESS_CONTRACT_VERSION = 1.0`
- `PHASE12_READINESS_CONTRACT_SPEC_HASH` is computed from the frozen semantic manifest in `post_entry_research/research_readiness.py`.

The spec hash binds the profile/capability universe, verdict/reason vocabulary, Phase8/Phase11 semantic identities, exact Phase0 M3 node set and expected counts, strict external-evidence policy, source-read-only policy, no-network/no-repair/no-backtest rules, and absence of a V1 sample-size readiness policy.

## Readiness profiles

1. `ENGINEERING_INTEGRITY`
2. `SEEN_DATE_REHEARSAL`
3. `PRISTINE_OOS`

`ENGINEERING_INTEGRITY` evaluates only the finalized engineering chain. Phase0 M3, Phase9, and Phase10 are not requirements for this profile.

`SEEN_DATE_REHEARSAL` additionally requires a valid external Phase0 M3 PASS attestation and capability-specific integrity-safe evidence.

`PRISTINE_OOS` additionally requires the capability-specific pristine declaration/protocol/hypothesis binding and minimum OOS consumption ledger evidence.

## Capability universe

Research capabilities are frozen to:

- `Q02_GENESIS_RESEARCH`
- `Q04_TARGET_CAPACITY`
- `Q04_TARGET_AWARE`
- `Q06_SR_STRUCTURAL`
- `Q08_DYNAMIC_ORDERING`
- `Q09_PROFIT_MANAGEMENT`
- `Q10_REVERSAL_NATIVE`
- `Q11_MARKET_REGIME`
- `EXECUTION_SIMULATION`

The exact persisted readiness universe is:

- one `ENGINEERING_INTEGRITY × ENGINEERING_CORE` row;
- nine `SEEN_DATE_REHEARSAL × capability` rows;
- nine `PRISTINE_OOS × capability` rows.

Total: **19 rows exactly**. Missing, extra, duplicate, or reordered IDs are rejected by the official loader.

## Verdict vocabulary

Phase12 V1 uses only:

- `READY`
- `BLOCKED`
- `BLOCKED_EXTERNAL_GATE`
- `BLOCKED_EXTERNAL_PREREQUISITE`

There is no readiness score and no Phase12-created `NOT_APPLICABLE` verdict. Native applicability remains owned by Phase11/upstream authorities.

## Global integrity vs capability isolation

Finalized mandatory source corruption is global. Artifact manifest/seal failure, Phase8 validation failure, Phase11 validation failure, or a declared mandatory source-integrity failure blocks `ENGINEERING_INTEGRITY` and all research profiles.

Capability isolation applies only to integrity-safe states such as optional producer absence, source-native applicability, or valid optional PARTIAL/UNAVAILABLE evidence.

`EXECUTION_SIMULATION` is the current optional producer capability. Its absence blocks only that capability.

For Genesis, Phase12 reuses Phase8/Phase11 native applicability. If Phase8 structural attestations exist but Genesis is native non-bound for every attested record, only `Q02_GENESIS_RESEARCH` is unavailable. This is an applicability requirement, not a minimum-N rule.

## Phase11 and Phase8 authority

Phase11 is the sole scientific quality/missingness authority. Phase12 calls the official Phase11 validator and uses its persisted/reprojected family/domain evidence. It does not translate PARTIAL/UNAVAILABLE into a global quality score and does not compute `worst(all families)`.

Phase8 corrected-support/Genesis/structural provenance remains source-bound and is validated through the official Phase8 loader before readiness projection.

## A1/A7 — Frozen Phase0 M3 external gate

Phase12 does not define or run a new M3 test set. The frozen Phase0 external acceptance pair is exactly:

1. `test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance`
2. `test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic`

Expected external result: `2 passed / 0 skipped / 0 failed`.

`test_m4_codec_provenance_is_attested_in_manifest_and_size_report` is **not** part of this external pair. Function-name presence is not sufficient authority: Phase12 pins and validates the accepted Phase0 test-file SHA and release-contract SHA.

The paired M4 consumes the frozen Phase0 fixture:

- path: `fixtures/append_only_phase2_full_stage_v1.zip`
- SHA-256: `a50f32168b9a0e2d26af2e42423dcafe141d8e012751e31cc921f650cc553468`

The fixture identity list is non-empty and exact. Missing, wrong-path, wrong-SHA, or duplicate fixture identities are rejected.

### M3 external evidence schema

The corrected external evidence schema is `M3_EVIDENCE_SCHEMA_VERSION = 1.1`. This narrow schema bump is explicit because the fixture-identity payload changed incompatibly from the pre-fix empty string-list contract to exact `{path, sha256}` identities. Phase12 readiness `schemaVersion = 1.0` and readiness `contractVersion = 1.0` remain unchanged; the Phase12 semantic spec hash is regenerated.

Final M2 representation-hardening does not change the persisted valid evidence shape, so the same schema/contract versions remain valid. It does change the frozen semantic grammar committed by the Phase12 manifest. The prior permissive spec hash `45dae1317402a42fcec6e9f6c22654c834a32f29be383c58ebb01838e1ed2b9f` is replaced by `cf920253bc2fa852ae31127d8d5717aa57cb4c06a7715c248271a12561a175a3`.

`phase0_m3_external_runtime.json` has exact fields:

- `schemaVersion`
- `gateId`
- `status`
- `tests`: exact frozen node IDs and per-test `outcome`
- `passedCount`
- `skippedCount`
- `failedCount`
- `runtime`
  - `pythonImplementation`: exact supported domain `CPython | PyPy`
  - `pythonVersion`: strict `MAJOR.MINOR.PATCH` with optional standard `aN|bN|rcN` prerelease, satisfying project Python `3.11+`
  - `platform`: exact `sys.platform` family only: `linux | darwin | win32`; no suffix or machine/architecture embedding is accepted
  - `pythonExecutable`: absolute path whose basename full-matches the canonical interpreter grammar for the declared implementation:
    - CPython: `python`, `python3`, `python3.X` and Windows `.exe` equivalents
    - PyPy: `pypy`, `pypy3`, `pypy3.X` and Windows `.exe` equivalents
    - no prefix-only acceptance or arbitrary suffix is permitted
    - CPython evidence cannot name a PyPy executable and vice versa
    - when the basename carries `3.X`, `X` must equal the `pythonVersion` minor component
  - `zstandardPythonPackageVersion`: valid release satisfying `>=0.23,<1`
  - `zstandardBackend`: exact python-zstandard backend domain `cext | cffi`; cross-field compatibility is `CPython -> cext|cffi`, `PyPy -> cffi`
  - `libzstdVersion`: valid dot-numeric libzstd release representation
- `codeSourceHash`
- `packageSha256` (nullable only when no package SHA was supplied to Phase12)
- `artifactCatalogImplementationVersion`
- `artifactLayoutVersion`
- `codecVersionConstraint`
- `phase0TestFileSha256`
- `phase0ReleaseNotesSha256`
- `frozenFixtureIdentities`: exact non-duplicate `{path, sha256}` list
- `evidenceHash`

`status=PASS` is insufficient by itself. PASS requires the exact frozen pair, both `PASSED`, exact `2/0/0` counts, semantically valid runtime provenance, matching current code/package identities, matching frozen Phase0 contract identities, exact fixture identities, and a correct canonical `evidenceHash`. Hash-valid fake runtime strings do not authorize the gate.

Malformed M3 evidence is profile-local: it cannot authorize `SEEN_DATE_REHEARSAL` or `PRISTINE_OOS`, but it does not by itself corrupt `ENGINEERING_INTEGRITY`. Phase12 never executes M3 and never changes `PHASE_0_RELEASE_GATE_M3` itself.

## A2 — Standalone readiness workspace

The output workspace contains:

- `research_readiness/phase12_research_readiness.jsonl`
- `research_readiness/phase12_research_readiness_summary.json`
- `research_readiness/phase12_research_readiness_manifest.json`

The workspace manifest is an integrity sidecar, not an authority. It contains deterministic SHA-256/byte/row-count bindings for JSONL and summary plus a canonical `manifestHash` over the manifest payload excluding that hash.

The workspace contract explicitly states:

- `sourceRunReadOnly = true`
- `standaloneManifestAuthority = false`
- `artifactCatalogSubsystem = false`
- `sealedWorkspaceParityClaim = false`

Phase12 does not create a second Artifact Catalog and does not claim unsupported sealed-workspace parity.

## A4 — Capability-specific pristine prerequisites

`pristine_oos_prerequisites.json` binds each capability independently through:

- `requiredHypothesisIds`
- `requiredProtocolRefs`
- `runPurpose`

Only hypotheses/protocols referenced by the capability determine that capability's pristine verdict. An unrelated DRAFT hypothesis does not block another capability.

Every required hypothesis must be existing Stage8-native `CONFIRMATORY + FROZEN` evidence with valid `specHash`.

Every required protocol must bind the exact hypothesis revision/spec hash and exact existing split/config/source identities:

- split manifest self-hash + `splitSpecHash`;
- analysis config native representation + `configHash`;
- source manifest self-hash + hypothesis `sourceManifestHash`.

Phase12 does not freeze hypotheses or protocols itself.

## A5 — Minimum OOS ledger and anti-laundering

`minimum_oos_consumption_ledger.jsonl` is prerequisite evidence only; Phase12 never writes it.

Each row carries exact:

- `schemaVersion`
- `ledgerRecordId`
- `consumptionKey`
- `datasetId`
- `effectiveFromUtc`
- `effectiveToUtc`
- `timezone`
- `capabilityId`
- `hypothesisRefs`
- `runPurpose`
- `knowledgeStatus = PRISTINE | SEEN | CONSUMED`
- `codeSourceHash`
- `sourcePackageSha256`
- `resultArtifactHash`
- `recordHash`

`consumptionKey` is recomputed by Phase12 from canonical dataset/range/timezone/capability/hypothesis/run-purpose identity. Caller-chosen keys are rejected.

Any historical `SEEN` or `CONSUMED` row on the same `datasetId` whose UTC interval overlaps the candidate pristine interval blocks the pristine claim, regardless of `consumptionKey` or capability.

The existing Stage8 source registry and holdout ledger are also consulted. Those legacy native authorities contain exact source identities but no source date-interval field. Phase12 therefore does **not** invent dates for them: exact prior source-key or source-manifest access is conservatively treated as prior access and blocks pristine. If legacy seen/holdout history exists but its source identity does not match the current capability source, its interval cannot be proven disjoint; Phase12 fails closed with `READINESS_OOS_LEGACY_ACCESS_INTERVAL_UNRESOLVED` rather than assuming non-overlap. True date-overlap logic is applied where an interval is actually durably available—the minimum OOS ledger.

Stage8 history is a **pristine-local external prerequisite**, not a global engineering authority merely because the append-only files happen to exist. Semantic malformed/missing/ambiguous history blocks Pristine fail-closed but leaves Engineering/Seen unaffected unless a separate finalized engineering contract declares that artifact mandatory.

Whenever present/consulted, Phase12 binds the logical content bytes directly into readiness identity as:

- `analysisSourceRegistrySha256`
- `analysisHoldoutAccessLedgerSha256`

These hashes participate in `readinessEvaluationId` and in the source pre/post immutability snapshot. Changing either history file makes old readiness output stale even when the resulting verdict/reason is coincidentally unchanged.

## A6 — Strict external evidence

All Phase12 external prerequisite JSON/JSONL is parsed fail-closed with exact native JSON types.

Forbidden:

- bool coercion;
- str coercion;
- int parsing/coercion;
- truthiness;
- dedupe/normalization repair;
- caller-selected canonical IDs.

Duplicate capability IDs, hypothesis IDs, protocol refs, M3 node IDs, ledger record IDs, and per-ledger hypothesis IDs are rejected where those IDs are defined by the contract.

Hash-valid but type-malformed evidence is rejected before it can become readiness evidence.

Because legacy Stage8 `validate_hypothesis()` contains an internal feature-name string conversion, Phase12 performs strict hypothesis native-type validation **before** invoking that existing semantic validator. Upstream Stage8 code is unchanged.

## A8 — No sample-size readiness policy

Phase12 V1 defines no:

- minimum N;
- minimum positive/negative sample count for readiness;
- minimum resolved-entry count;
- arbitrary Q10 resolution threshold.

`applicableRecordCount` and `resolvedRecordCount` are evidence only. Q10 `NO_ENTRY`/zero resolved records do not by themselves fail Engineering or Seen-Date readiness.

If a future frozen hypothesis/protocol explicitly creates a sample-size prerequisite, that would require a separately reviewed contract change. V1 does not infer one.

## Readiness dependency domains

Capability rows preserve Phase11 dependency domains:

- `CAUSAL_CONTEXT`
- `FUTURE_LABEL_QUALITY`
- `EXECUTION_SIMULATION`

A Y-side mutation may affect Y-dependent readiness evidence but cannot silently redefine causal source integrity.

## Dataset/run/source identity

Readiness binds to:

- datasetId/runId/datasetRole/range;
- `codeSourceHash`;
- optional supplied `sourcePackageSha256`;
- run metadata SHA;
- artifact manifest SHA;
- Phase11 attestation logical SHA + Phase11 spec hash;
- Phase8 provenance logical SHA + Phase8 binding spec hash;
- Phase12 validator contract spec hash;
- external evidence identity hashes, including direct Stage8 registry/holdout logical SHA bindings when present.

Old readiness output is rejected after source/external identity changes.

## Durable reprojection

The official loader never trusts readiness output as source-of-truth.

It performs:

1. read-only source identity/integrity validation;
2. official Phase8 validation;
3. official Phase11 validation;
4. strict external prerequisite validation;
5. fresh exact 19-row readiness projection;
6. exact persisted readiness ID comparison;
7. canonical persisted-row comparison;
8. summary reprojection/comparison;
9. standalone manifest reprojection/comparison;
10. source pre/post SHA snapshot parity.

A coordinated readiness-row + reason + summary + workspace-manifest/hash rebound therefore cannot bypass source-first reprojection.

## Network and source immutability

`marketDataRequestCount = 0` by contract.

Phase12 uses only loaders/validators/hashers/pure projection. It does not invoke market-data providers or producer/rebuild functions.

Readiness workspace must be outside the source run. The source-run snapshot is checked before projection, after projection, after workspace writes, and during official reload. Any detected source mutation is a hard failure.

## Packaging

Delivery must contain no `.venv`, `__pycache__`, `.pytest_cache`, `__MACOSX`, `.DS_Store`, `*.pyc`, generated caches, or duplicate ZIP members. Existing opaque `#U...` paths are retained; Phase12 does not guess Unicode renames. No unrelated path drift is allowed.

## Deferred boundaries

- `PHASE_9 = DEFERRED_NONBLOCKING`
- `PHASE_10 = DEFERRED_IMPLEMENTATION`
- `PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME`

Phase12 engineering completion means only that the readiness validator implementation is complete. It does not imply that any actual seen-date or pristine-OOS evaluation is currently READY.

## Post-engineering all-flags integration hardening dependency-pin note

Phase12 readiness semantics, row schema, exact 19-row universe, verdict policy, and
external prerequisite contracts are unchanged. Phase12 continues to pin the exact
Phase11 quality-contract spec hash and Phase8 binding spec hash rather than
reinterpreting either authority.

The Phase11 binding-mode compatibility correction changes that pinned dependency
identity only. Therefore `schemaVersion = 1.0`, readiness `contractVersion = 1.0`,
and `M3_EVIDENCE_SCHEMA_VERSION = 1.1` remain unchanged, while the current Phase12
readiness contract spec hash becomes:

`af94d56e45f7ad06e51a203113fd3d48aefbb338c95f765d00dc3f392cb3ccb3`

The immediately preceding baseline hash
`4580aae0bddbadbbb4bbbd622d06527b4a1284e072d555a527d635a883710f9a`
is stale because it pins the pre-hardening Phase11 spec identity. No readiness policy
or M3 gate semantics changed.
