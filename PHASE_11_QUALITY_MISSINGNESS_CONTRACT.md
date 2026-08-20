# Phase 11 — Quality / Missingness Contract

## Status

`PHASE_11_ENGINEERING_SCOPE = QUALITY_ATTESTATION_ONLY`

Phase 11 adds a read-only, source-native quality attestation layer. It does not rewrite Stage4–8/Q10/Genesis/MarketStructure sources, fetch market data, repair missingness, create a global quality score, or decide research readiness.

## Frozen invariants

- Family-specific quality vocabularies remain authoritative.
- `NOT_APPLICABLE` may be attested only when already present or explicitly implied by a frozen native source contract. Phase 11 does not create new applicability semantics.
- Exact zero/false/no-result values are scientific negatives only when the source-native contract is complete/evaluable.
- `PARTIAL` and `UNAVAILABLE` are never promoted merely because a sibling family is complete or a row exists.
- Mandatory expected source absence is an integrity failure, not an ordinary unavailable observation.
- Historical causal quality is record-local. Future rows may change whole-artifact SHA snapshots, but they cannot alter a durable historical record's local semantic projection.
- Causal context, future-label quality, and execution simulation are separate dependency domains.
- Phase 11 generation/revalidation uses loaders and pure reprojection helpers only.

## Durable artifacts

- `quality_attestation/phase11_quality_attestation.jsonl`
- `quality_attestation/phase11_quality_attestation_summary.json`

The JSONL is an explicit Phase-0 sealable artifact and belongs to logical group `QUALITY_ATTESTATION`.

## Exact attestation universe

Canonical granularity:

`one attestation row / canonical source record / authorityFamily`

Stable identity:

`attestationRecordId = SHA256(datasetId | authorityFamily | sourceRecordId)`

Identity inputs are strings. Persisted attestation rows contain no floating-point values. Family quality trees may remain nested inside one authority-family projection.

The official loader independently reprojects the expected universe and requires exact ID equality. Missing, extra, or duplicate IDs fail closed before summary acceptance.

## Record schema

Every row binds:

- Phase11 schema/engine/contract version and contract spec hash
- `attestationRecordId`
- `datasetId`
- `authorityFamily`
- `dependencyDomain`
- source logical path and whole-artifact logical SHA snapshot
- `sourceRecordId`
- `sourceRecordCanonicalSha256`
- `sourceTimeMs`
- supported source schema/engine/semantic/spec identities
- `qualityProjection`
- `reasonProjection`
- `coverageProjection`
- `applicabilityEvidence`

The Phase11 contract spec hash commits to source-adapter version expectations and projection rules. Unsupported/stale source schema, engine, semantic version, or spec hash fails closed where the authority exposes that identity.

## Record-local temporal semantics

The record-local semantic projection deliberately excludes `sourceArtifactLogicalSha256`.

Record-local anchor:

- `attestationRecordId`
- `authorityFamily`
- `dependencyDomain`
- `sourceRecordId`
- `sourceRecordCanonicalSha256`
- `sourceTimeMs`
- source semantic identities
- quality/reason/coverage/applicability projections

A future append may legitimately change whole-artifact logical SHA while leaving the historical local projection identical.

## Native applicability authorities

### Stage4 spot

Phase 11 copies the durable Stage4 `features.spotDataQuality` and `qualityByFamily.spot` values. It does not infer `NOT_APPLICABLE` from absence.

### Phase4 V1

The frozen tri-state evaluator `evaluate_v1_stage5_row` is the authority: `TRIGGERED`, `NOT_TRIGGERED`, `NOT_EVALUABLE`. Phase 11 does not translate these into a new applicability enum.

Persisted first-touch trigger rows remain positive exact first-touch records only.

### Phase5

Phase 11 copies native label quality/count evidence and canonical V1 decision binding. It does not add a new Phase5 `NOT_APPLICABLE` state.

### Phase6

`post_entry_policy_simulations.jsonl` is optional in the current run contract. If absent, Phase11 emits no simulation attestation rows and records the optional authority family as absent in its summary. Absence is not rewritten as `NOT_APPLICABLE`.

### Q10

`chosenEntry.status` remains the native authority: `RESOLVED`, `UNRESOLVED`, `NO_ENTRY`. Phase 11 copies the status as evidence and explicitly performs no applicability remap. Q10 source rows are not rewritten.

### Phase8 Genesis

Phase 11 copies Phase8's native `BOUND` / `NOT_APPLICABLE` Genesis applicability. No new Genesis applicability rule is introduced.

## None / zero / false vs unavailable

Examples protected by regression:

- complete corrected-support selector + no support: `quality=COMPLETE`, `candidateCount=0`, `selectorOutcome=NO_APPLICABLE_SUPPORT`
- role-policy/corrected-support source unavailable: `quality=UNAVAILABLE`, `candidateCount=null`, `selectorOutcome=null`
- Universal scheduled price gap remains an explicit row with unavailable/partial native evidence; no fake interpolation
- exact Phase4 known-false evaluation remains `NOT_TRIGGERED`; missing evaluability remains `NOT_EVALUABLE`
- Q10 `NO_ENTRY` and `UNRESOLVED` remain distinct native statuses and are not mapped to a Phase11-created applicability state

## Dependency domains

- `CAUSAL_CONTEXT`
- `FUTURE_LABEL_QUALITY`
- `EXECUTION_SIMULATION`

Future/Y source mutation may alter only attestations bound to that future-label/simulation source. It cannot alter the record-local causal attestation projection.

## Pure validation / no network

Phase11 may call official source loaders/validators and pure reprojection helpers. It may not call source producers, provider APIs, refetch paths, resampling/interpolation repairs, or source rebuild entry points.

`marketDataRequestCount = 0` is persisted in the Phase11 summary.

## Source immutability

Generation captures a logical SHA snapshot of all mandatory authority artifacts plus durable transitive dependencies that are present. SHA maps are compared:

1. before authoritative projection,
2. after projection,
3. after Phase11 durable write.

Any source mutation fails closed. Whole-source SHA is an integrity snapshot, not a record-local temporal semantic field.

## Durable reprojection

Official loader order:

1. load/revalidate canonical durable source authorities;
2. rebuild expected Phase11 rows;
3. load persisted Phase11 rows;
4. reject duplicate IDs;
5. require exact expected/persisted ID universe equality;
6. canonical-compare every row;
7. recompute summary from validated rows and source bindings;
8. canonical-compare persisted summary.

A coordinated row tamper plus summary/hash rebound therefore cannot bypass source-derived reprojection.

## Packaging hygiene

Final delivery must contain none of:

- `.venv`
- `__pycache__`
- `.pytest_cache`
- `__MACOSX`
- `.DS_Store`
- `*.pyc`
- generated caches
- duplicate ZIP members

Existing opaque `#U...` paths are not guessed back into Unicode names. The gate is `no NEW unrelated path drift`; Phase11 performs no source-tree semantic rename.

## Explicit non-goals

- no global quality score
- no worst-family aggregation
- no source rewrite
- no market-data fetch
- no missingness repair
- no Phase12 research-ready decision
- no Phase9 cost work
- no full Phase10 ledger work

## Independent audit fix — strict native evidence validation

This section clarifies enforcement already required by the frozen `source-native` / `native applicability only` intent. It does not introduce a new quality policy, applicability state, persisted valid-row shape, schema version, or quality-contract version.

### Native reason-list evidence

For every Phase11 adapter that projects a source-native reason-list field, the source authority's required field is copied only after strict validation:

- the field must be present when the native authority requires it;
- the persisted value must already be a JSON list;
- every element must already be a string;
- duplicate strings are invalid;
- source element order is preserved exactly;
- Phase11 performs no stringification, sorting, deduplication, dropping, normalization, or repair.

A present `null`, scalar, string, object, or list containing non-string elements is malformed source evidence and fails closed. Field absence is never generically mapped to `[]`; an authority-specific absence rule would have to be explicit in that adapter. The currently projected reason-list fields are required by their frozen source authorities, so absence is a hard failure.

### Exact boolean applicability evidence

`research_market_context/manifest.json.preEntryBindingEnabled` is required Phase2 applicability evidence. Phase11 accepts only exact JSON booleans (`true` or `false`) and copies that exact value into the attestation. Strings, numbers, null, arrays, objects, missing keys, truthiness conversion, candidate-artifact inference, and runtime-default fallback are forbidden.

### Source semantic identity

Existing A5 bindings remain fail-closed. Persisted semantic version/spec fields used by Phase3, Phase4, Phase5, Q10 outcome, and Phase8 binding are read as persisted strings; Phase11 does not stringify malformed numeric/boolean/object identities before comparison with the frozen adapter expectations.

### Version decision

`schemaVersion = 1.0`, `qualityContractVersion = 1.0`, and the existing `qualityContractSpecHash` remain unchanged. The fix changes only invalid-input handling so implementation conforms to the already frozen source-native/no-coercion/native-applicability intent. All valid attestation row shapes and values are unchanged, and the frozen in-code semantic manifest itself is unchanged.

## Post-engineering all-flags integration hardening compatibility note

The finalized Phase8 structural provenance producer has two native source shapes:

- `STAGE4_FULL_SOURCE_CONTEXT`, which carries `marketStructureQualityReasons`;
- `STAGE4_BINDING_POINTER`, whose frozen pointer contract intentionally omits that field.

Phase11 must attest the source-native shape. It therefore strictly copies and validates
`marketStructureQualityReasons` only for the full-source binding mode and does not
fabricate or require an empty reason list for pointer bindings. Unknown binding modes
remain fail-closed. This is an adapter compatibility correction, not a new quality or
applicability policy.

Valid attestation row shape remains `schemaVersion = 1.0` and
`qualityContractVersion = 1.0`. Because the in-code semantic adapter manifest now
explicitly freezes this binding-mode-aware projection rule, the current spec hash is:

`6d8bd3172216fa345c4435f7fa9077bc50e143692b8060d0fafd63e81cfb06ad`

The immediately preceding baseline hash
`824277dda27e8767531dd153ff083fad517309824f9f24e626b3a25d838d2a56`
is stale under this compatibility correction.
