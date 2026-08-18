# PHASE 8 Corrected-Support Provenance Fix Handoff

Date: 2026-08-18
Scope: targeted PHASE 8 corrected-support provenance repair only. PHASE 9 was not started.

## Root fix

`role_policy_observations.jsonl` now receives selector-decision telemetry through the existing selector -> role-policy observation -> policy path-event pipeline. Phase8 no longer fills absent selector identity from current runtime constants. The durable role-policy source event is authoritative for what was selected at source time; current frozen constants are used only to validate persisted semantic identity.

### Exact durable source telemetry

For current complete selector evaluations the source event persists and Phase8 requires:

- `rolePolicyObservationSchemaVersion`
- `selectedSupportId`
- `selectedTimeframe`
- `selectedDistancePct`
- `selectedSignedDistancePct`
- `selectedInsideZone`
- `candidateCount`
- `selectorOutcome`
- `geometricSupportSelectorVersion`
- `geometricSupportSelectorSemanticManifestHash`
- `roleLifecycleKernelVersion`
- `roleLifecycleKernelSemanticManifestHash`
- `policyVersion` (legacy identity retained)
- `rolePolicyVersion` (explicit corrected-support provenance identity)
- `rolePolicySemanticManifestHash`
- `candidateObservationId`
- `timeMs`

All added selector values are copied from telemetry already produced by the existing selector/kernel/policy path. No selector rerun, reselection, selector semantic change, role-policy decision change, or new S/R/Genesis rule was introduced.

## Source schema/version decision

A dedicated additive durable observation schema identity was introduced:

`ROLE_POLICY_OBSERVATION_SCHEMA_VERSION = role-policy-observation-v1.1.0`

This is a source-event telemetry schema identity, not a selector/kernel/policy semantic version. `ROLE_POLICY_EPISODE_SCHEMA_VERSION` remains `role-policy-episode-v1.4.0`: policy path events are an additive/extensible payload in the existing episode contract and existing readers consume named fields rather than enforcing an exact event-key set. The standalone observation row now self-identifies the richer durable telemetry contract.

The Phase8 persisted binding shape changed because `correctedSupport` now contains the complete source-bound provenance object, so:

- `STRUCTURAL_PROVENANCE_SCHEMA_VERSION`: `1.0 -> 1.1`
- `STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION`: `1.0 -> 1.1`
- engine remains `1.0-provenance-only`

Frozen semantic identities remain unchanged:

- selector version: `SIGNED_DOWNSIDE_SUPPORT_V3_PARAMETRIC_COUNT`
- selector semantic manifest hash: `c3f89e25959a176c74f07b7b72c28933b6c4e10338bf7afe87a1e979336ce304`
- role lifecycle kernel version: `1.0.0-observe`
- role lifecycle kernel semantic manifest hash: `5424a6c9b741b3aa89523637aa0f15cc8ec6f1d1e2ab230f6fcca0f1a179deb6`
- role policy version: `role-lifecycle-policy-observe-v1.1`
- role policy semantic manifest hash: `bfefe9cdee280fd04ae3521df13163fd50a45ceab9e0a1a31a072af2e4ca0c3e`

## Legacy source readability

Legacy `role_policy_observations.jsonl` rows remain parseable/readable by the source reader. They are not reinterpreted or migrated in place. If a legacy row lacking the v1.1 corrected-support telemetry is used to claim current COMPLETE corrected-support provenance, Phase8 rejects it fail-closed with `PROVENANCE_INCOMPLETE`. A genuinely missing role-policy source remains `UNAVAILABLE`; a source row marked `researchDataError` remains `PARTIAL` and Phase8 never fabricates its missing selector fields.

## NONE vs UNAVAILABLE

Complete selector evaluation with no applicable support is preserved as:

- `selectedSupportId = null`
- `selectorOutcome = NO_APPLICABLE_SUPPORT`
- `candidateCount = 0`
- `quality = COMPLETE`
- `reason = NO_APPLICABLE_SUPPORT`

Missing durable role-policy source is distinct:

- `selectedSupportId = null`
- `selectorOutcome = null`
- `candidateCount = null`
- `quality = UNAVAILABLE`
- `reason = ROLE_LIFECYCLE_SOURCE_NOT_PERSISTED_AT_T0`

The two states are regression-tested and cannot collapse.

## Durable reprojection and tamper rejection

The official Phase8 loader now re-loads the exact durable role-policy observation, reads persisted selector telemetry, verifies selector/kernel/policy semantic identities, reconstructs `correctedSupport`, and canonical-compares the persisted Phase8 binding. It never reruns the selector to manufacture missing provenance.

Phase8-row + rebound-summary tamper tests independently mutate:

`selectedSupportId`, `selectedTimeframe`, `selectedDistancePct`, `selectedSignedDistancePct`, `selectedInsideZone`, `candidateCount`, `selectorOutcome`, `geometricSupportSelectorVersion`, `geometricSupportSelectorSemanticManifestHash`.

Every mutation is rejected by official durable reprojection.

Source-side tamper tests independently mutate:

`geometricSupportSelectorVersion`, `geometricSupportSelectorSemanticManifestHash`, `selectedTimeframe`, `selectedDistancePct`, `candidateCount`, `selectorOutcome`.

Every mutation causes the old Phase8 provenance binding to be rejected.

## Validation

- `test_structural_provenance_phase8.py`: 22/22 PASS.
- `test_role_policy_core.py`: 62/62 PASS.
- New runtime source-producer test verifies exact selector telemetry survives into durable policy path events.
- New current-source/legacy-source regression verifies legacy readability plus fail-closed current provenance claims.
- New NONE-vs-UNAVAILABLE regression verifies the semantic distinction.
- New Phase8 row-tamper matrix and source-tamper matrix verify official-loader rejection.
- Local container lacks a working Python `zstandard` binary module; Phase8/role-policy tests were therefore executed with a test-only adapter backed by the installed `/usr/bin/zstd`. This does not alter project code or the package. Separate Phase0 codec acceptance remains an external-runtime gate as before.

`PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

```text
PHASE_8_FIX_COMPLETE

M1 = FIXED
M2 = FIXED

CORRECTED_SUPPORT_SOURCE_PROVENANCE = PASS
NO_APPLICABLE_SUPPORT_PRESERVATION = PASS
DURABLE_REPROJECTION = PASS

A1 = unchanged PASS
A2 = unchanged PASS
A3 = unchanged PASS
A4 = unchanged PASS
A5 = unchanged PASS
A6 = unchanged PASS
A7 = unchanged PASS

PHASE_9_NOT_STARTED
```
