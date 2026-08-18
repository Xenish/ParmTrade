# PHASE 12 — Engineering Completion Handoff

## Final engineering disposition

```
PHASE_12_ENGINEERING_COMPLETE
```

Phase12 implements only the deterministic Research Readiness Validator. It does not run a backtest, smoke evaluation, OOS evaluation, research analysis, model fitting, threshold mining, source repair, market-data fetch, Phase9 work, or the full Phase10 ledger.

The source run remains read-only. Phase12 output is a standalone external readiness workspace.

## Version / contract identity

```
PHASE12_READINESS_SCHEMA_VERSION   = 1.0
PHASE12_READINESS_ENGINE_VERSION   = 1.0-durable-readiness-reprojection
PHASE12_READINESS_CONTRACT_VERSION = 1.0
PHASE12_READINESS_CONTRACT_SPEC_HASH = e488e1f8695fc95212773c0bd9ae23b1e4494401fe7bca46d23153b2cba5849c
```

No Phase1–11 source schema/version was changed. `main.py` and `artifact_catalog.py` are unchanged.

---

## A1 — Frozen M3 node IDs = PASS

Phase12 did not define or execute a new M3 acceptance set.

Independent Phase0 code/release-contract verification binds the external gate to exactly:

```
test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance

test_phase0_fix_audit.py::test_m4_codec_provenance_is_attested_in_manifest_and_size_report
```

Frozen expected result:

```
passed  = 2
skipped = 0
failed  = 0
```

The separate node:

```
test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic
```

is not part of the frozen M3 external pair.

Current Phase0 frozen-contract source identities:

```
test_phase0_fix_audit.py
SHA256 = 03e64d9d0816fdf86ac4e7b8b13581556f357097e989db69f3dcb1279c2cbc18

POST_ENTRY_RELEASE_NOTES.md
SHA256 = 4a38c0fcc4555012ebf0370221244875d72302044a0559d1653647cdd798dbe5
```

Both actual M3-pair nodes were AST-inspected for frozen-fixture dependency. Neither uses `_extract_frozen_fixture`/`FIXTURE_ZIP`; therefore the external-gate fixture identity list is canonically:

```
frozenFixtureIdentities = []
```

Wrong test IDs with a nominal PASS are rejected.

**Important:** the external M3 tests were not run as part of Phase12 implementation. The external gate remains pending.

---

## A2 — External workspace integrity = PASS

Phase12 writes only outside the source run:

```
research_readiness/phase12_research_readiness.jsonl
research_readiness/phase12_research_readiness_summary.json
research_readiness/phase12_research_readiness_manifest.json
```

The standalone manifest is explicitly non-authoritative:

```
sourceRunReadOnly          = true
standaloneManifestAuthority = false
artifactCatalogSubsystem   = false
sealedWorkspaceParityClaim = false
```

No second Artifact Catalog was created and no sealed-workspace parity is claimed.

The manifest binds readiness JSONL and summary by deterministic SHA-256, byte counts and JSONL row count, and carries its own canonical `manifestHash`. The readiness workspace file universe is exactly the three files above; extra/untracked files are rejected.

Official validation order remains source-first:

```
canonical source + external evidence
→ fresh expected readiness rows
→ persisted JSONL exact compare
→ summary reprojection
→ workspace-manifest reprojection
```

Manifest/summary cannot authorize a mutated readiness result.

---

## A3 — Global integrity / capability isolation = PASS

Global finalized integrity failures remain global blockers.

At minimum:

```
artifact manifest / sealing integrity failure
Phase8 official validation failure
Phase11 official validation failure
run completion/finalization integrity failure
source-registry / holdout-ledger integrity failure
```

produce `ENGINEERING_INTEGRITY = BLOCKED`, and all Seen/Pristine capability rows inherit the engineering blocker.

Capability isolation is used only for integrity-safe conditions.

Current explicit optional producer:

```
PHASE6_EXECUTION_SIMULATION absent
→ EXECUTION_SIMULATION capability BLOCKED
→ unrelated research capabilities unaffected
```

Native Genesis applicability is also capability-local:

```
all Phase8 Genesis applicability = native NOT_APPLICABLE
→ Q02_GENESIS_RESEARCH blocked by native applicability
→ ENGINEERING_INTEGRITY remains valid
→ unrelated Q08/Q10/etc. unaffected
```

No corrupt mandatory Q10/Phase8/Phase11 artifact can be softened into an ordinary capability-level unavailable state because the finalized authority chain is validated globally first.

---

## A4 — Capability-specific pristine prerequisites = PASS

Every pristine capability declaration carries its own:

```
requiredHypothesisIds
requiredProtocolRefs
runPurpose
```

Only those references affect that capability's pristine verdict.

Required hypothesis contract:

```
mode   = CONFIRMATORY
status = FROZEN
revision/specHash valid
```

Required protocol binds exact existing frozen identities:

```
hypothesis revision/specHash
splitManifest + splitSpecHash + splitHash
analysisConfig + hypothesis configHash
sourceManifest + hypothesis sourceManifestHash
```

The external split/config/source evidence is strict-type validated before identity comparison. Unrelated DRAFT hypotheses do not block unrelated capabilities. A targeted regression changes only Q02 to an unrelated DRAFT reference: Q02 blocks while Q08 remains READY under otherwise valid prerequisites.

---

## A5 — Overlap-aware OOS anti-laundering = PASS

Caller-selected `consumptionKey` is not accepted.

Phase12 recomputes it from canonical:

```
datasetId
UTC effective range
capabilityId
hypothesis refs
runPurpose
```

Any historical minimum-ledger row satisfying:

```
same datasetId
AND date interval overlap
AND knowledgeStatus in {SEEN, CONSUMED}
```

blocks a PRISTINE claim even when its `consumptionKey`, capability, or run purpose differs.

The check is interval-aware and inclusive at interval boundaries.

Existing Stage8 `analysis_source_registry.jsonl` and `analysis_holdout_access_ledger.jsonl` do not contain a native source date-range field. Phase12 does not fabricate one. Their exact native source identities are used conservatively:

```
prior DEVELOPMENT / VALIDATION / PREVIOUSLY_SEEN exact sourceKey
→ pristine blocked

prior holdout access with exact sourceManifestHash
→ pristine blocked

legacy seen/holdout history exists but does not match the current exact source identity
and therefore cannot be proven date-disjoint
→ READINESS_OOS_LEGACY_ACCESS_INTERVAL_UNRESOLVED
→ pristine blocked fail-closed
```

This closes the different-key/hash laundering path: minimum OOS history receives true interval-overlap evaluation, while interval-less legacy history is never assumed non-overlapping.

---

## A6 — Strict external evidence = PASS

External M3/pristine/minimum-ledger evidence is fail-closed.

No:

```
bool coercion
str coercion
int parsing/coercion
truthiness
normalization repair
dedupe repair
caller-selected canonical IDs
```

Strict adversarial coverage includes hash-rebound malformed evidence.

Examples rejected:

```
passedCount = "2"
passedCount = true
unknown zstandard backend
hypothesis feature = 123
split devEndTimeMs = true
sourceOrdinal = true
duplicate capabilityId
noncanonical consumptionKey
```

Duplicate M3 node IDs, capability IDs, hypothesis IDs, protocol refs, ledger record IDs and per-ledger hypothesis IDs are rejected where those IDs are defined.

A relevant upstream issue was handled without changing upstream Stage8: legacy `validate_hypothesis()` internally calls `str(feature)` for feature lookup. Phase12 performs strict native feature-list type validation before invoking that semantic validator, so malformed external evidence cannot exploit that coercion path.

---

## A7 — M3 execution provenance = PASS

M3 PASS evidence must carry and validate all of:

```
exact frozen node IDs
per-test PASSED/FAILED/SKIPPED outcomes
2/0/0 counts for PASS
Python implementation/version/platform/executable
zstandard Python package version
zstandard backend
libzstd version
codeSourceHash
package SHA when a package SHA is supplied to Phase12
Artifact Catalog implementation version
artifact layout version
frozen codec version constraint
Phase0 test-file SHA
Phase0 release-contract SHA
required frozen fixture identities
canonical evidenceHash
```

`UNKNOWN` zstandard provenance is rejected. The package version must satisfy the frozen `>=0.23,<1` constraint.

When a source package SHA is supplied to Phase12, M3/pristine/current-ledger evidence must bind that exact SHA. When no package SHA anchor is supplied, an unverified non-null package claim is rejected rather than trusted.

`status=PASS` alone is never sufficient.

Phase12 validates this as an external attestation; it never executes the M3 gate itself.

---

## A8 — No sample-size readiness policy = PASS

Phase12 V1 implements no:

```
minimum N
minimum positive count readiness gate
minimum negative count readiness gate
minimum resolved entry count
Q10 resolved-entry threshold
```

`applicableRecordCount` and `resolvedRecordCount` are evidence only.

Regression:

```
Q10 chosenEntryStatus = NO_ENTRY
resolvedRecordCount = 0
sampleSizePolicyApplied = false
valid M3 + otherwise valid source
→ SEEN_DATE_REHEARSAL / Q10 can remain READY
```

Native `NO_ENTRY` is not an engineering failure.

The only capability-local block added for applicability is source-native Genesis applicability for the Genesis-specific capability; it is not a sample-count threshold.

---

## Exact 19-row universe = PASS

Persisted universe:

```
1 × ENGINEERING_INTEGRITY / ENGINEERING_CORE
9 × SEEN_DATE_REHEARSAL / research capability
9 × PRISTINE_OOS / research capability
-------------------------------------------
19 rows exactly
```

`readinessRecordId` is deterministic from the evaluation identity + profile + capability.

Official loader hard-rejects:

```
missing row
extra row
duplicate readinessRecordId
wrong order / expected ID mismatch
```

---

## Source immutability = PASS

Readiness output and external prerequisite roots are outside the source run.

Source SHA snapshot is captured:

```
before validation
after expected projection
after workspace write
during official reload
```

The snapshot binds the artifact manifest and its physical artifacts plus current source control/integrity files. Deliberate source mutation during validation is rejected with `PHASE12_SOURCE_MUTATED_DURING_VALIDATION`.

Baseline-package path/hash audit:

```
missing existing non-cache paths = 0
modified existing semantic/project files excluding SHA256SUMS.txt = 0
```

`SHA256SUMS.txt` is the one intentional existing-file metadata refresh so the six new Phase12 delivery files are covered by the package checksum manifest. Phase12 does not modify `main.py`, `artifact_catalog.py`, Phase8, Phase11, producer code, or the existing opaque `#U...` path.

---

## Zero network / pure validation = PASS

Phase12 calls existing official loaders/validators plus pure hashing/projection helpers only.

Producer/network traps were installed in tests for representative Universal5m, Q10 and market-context producer entry points. Readiness generation completed without touching them.

```
marketDataRequestCount = 0
```

No refetch, rebuild, missingness repair, backtest, smoke, OOS, research run, model fitting or threshold mining was performed.

---

## Deterministic output = PASS

No wall-clock timestamp is persisted in readiness output.

For the same source identity + external evidence identity + Phase12 contract:

```
readinessEvaluationId stable
19 readinessRecordIds stable
readiness JSONL bytes stable
summary stable
standalone manifest stable
```

Two independent writes under the same projected inputs produced identical readiness JSONL bytes in the targeted regression.

---

## Readiness tamper / rebound rejection = PASS

Coordinated adversarial test:

```
readiness verdict tamper
+ blocker reason tamper
+ summary recomputation
+ workspace manifest/hash recomputation
```

is still rejected because the official loader first reprojects the expected row from canonical source + external evidence and performs canonical row comparison.

The loader also rejects missing/extra/duplicate readiness rows before trusting summary/manifest data.

---

## Test evidence

Targeted Phase12 contract/adversarial suite:

```
25 passed
```

Combined non-M3 regression matrix:

```
Phase12 readiness
Artifact Catalog standard unit contract
Phase11 quality attestation
Phase8 structural provenance
Role-policy core
Role-lifecycle kernel
Phase12 packaging detector

189 passed
3 packaging acceptance tests skipped before final package/root injection
19 subtests passed
```

The skipped packaging tests are environment-parameterized acceptance checks. They were then executed against the final delivery tree/ZIP:

```
Phase12 packaging acceptance = 5 passed
final ZIP members            = 2801
unique ZIP members           = 2801
duplicate ZIP members        = 0
banned ZIP members           = 0
extracted SHA256SUMS         = PASS
extracted Phase12 targeted   = 25 passed
```

No frozen external M3 acceptance node was executed.

---

## Packaging hygiene

Final acceptance requires and is tested for:

```
.venv = 0
__pycache__ = 0
.pytest_cache = 0
__MACOSX = 0
.DS_Store = 0
*.pyc = 0
generated caches = 0
duplicate ZIP members = 0
missing baseline non-cache paths = 0
unrelated new paths = 0
```

Existing opaque `#U...` path is preserved byte/path-wise; Phase12 performs no guessed Unicode rename.

---

## Deferred / external states

```
PHASE_12_ENGINEERING_COMPLETE

PHASE_9 = DEFERRED_NONBLOCKING
PHASE_10 = DEFERRED_IMPLEMENTATION

PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

Phase12 engineering completion does **not** claim that current Seen-Date or Pristine-OOS readiness is READY. Those verdicts depend on actual durable external M3/pristine evidence supplied to the validator.
