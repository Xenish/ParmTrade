# POST_ENGINEERING_ALL_FLAGS_INTEGRATION_HARDENING — COMPLETION HANDOFF

## Scope

Baseline: `PHASE8_TARGET_AWARE_REMAINING_GEOMETRY_COMPAT_FIX_COMPLETE`.

This package performs offline integration hardening only. It adds no research hypothesis, trading policy, model, target semantics or production enforcement. Actual smoke, backtest, OOS and the frozen external Phase0 M3/M4 acceptance pair were not run.

## Outcome

Two concrete latent compatibility defects were found. Both were reproduced on the declared baseline with real current producer/source shapes before any production patch was accepted. No other production compatibility change was made speculatively.

## Discovered incompatibility I1 — Stage7 PolicyObservation future guard

### Root cause

`post_entry_research/policy_simulator/models.py::find_policy_observation_leakage` treated every `remaining*` key as future/Y. Current causal Stage4 rows already legitimately contain current structural geometry named `remaining*` in:

- `targetAwareStructure` bearish FVG/liquidity-void level geometry;
- `downsideTargetAwareStructure` bullish FVG/liquidity-void level geometry;
- MarketStructure semantic nearest bullish/bearish FVG current remaining geometry.

The Stage4 collector had already frozen these as causal path-scoped exceptions, but Stage7 independently re-rejected the same current producer representation.

### Baseline proof

`test_policy_observation_real_stage4_stage5_target_geometry_compatibility` fails on the untouched baseline with `PolicyObservation future-label leakage` paths sourced from real current Stage4/Stage5 fixtures.

### Frozen authority

Stage4 current causal producer + existing MarketStructure/target-aware temporal source validation. No Stage7 policy decision semantics changed.

### Minimum fix

Only `post_entry_research/policy_simulator/models.py` changed. Exact `re.fullmatch`-style path allow rules were added for the existing causal geometry paths. The generic `remaining*` deny family remains.

### Negative controls

The following still reject:

- `remainingFuturePath`
- `remainingLongMfePct`
- `remainingFuturePeak`
- arbitrary/nested `remaining*`
- valid field names outside the exact current causal path grammar

### Version decision

No Stage7 persisted schema/engine/policy version bump. Valid producer/simulation row shapes and policy mathematics are unchanged; this is consumer guard compatibility with an already-frozen causal source shape.

## Discovered incompatibility I2 — Phase11 vs Phase8 pointer binding source shape

### Root cause

Phase8 has two frozen structural source shapes:

1. `STAGE4_FULL_SOURCE_CONTEXT` — carries `marketStructureQualityReasons`.
2. `STAGE4_BINDING_POINTER` — intentionally omits that field and points to the exact Stage4 binding record.

Phase11 `_phase8_rows()` incorrectly required `marketStructureQualityReasons` for both, so a legitimate later-consumer Phase8 pointer row could fail Phase11 strict native-reason validation.

### Baseline proof

`test_phase11_phase8_pointer_binding_shape_is_native_and_not_repaired` fails on the untouched baseline with `PHASE11_NATIVE_REASON_FIELD_MISSING`.

### Frozen authority

Phase8 binding-mode schema. Phase11 M1 permits authority-specific absence only when that source shape explicitly defines absence; it must not fabricate `[]`.

### Minimum fix

Only `post_entry_research/quality_attestation.py` changed:

- full-source binding: strict native list copy remains mandatory;
- pointer binding: field is neither required nor fabricated;
- unknown binding mode: hard reject.

### Negative control

Malformed reason data on the full-source binding remains fail-closed; no generic absent-to-empty conversion was introduced.

### Version decision

Valid Phase11 persisted row schema remains `1.0`, engine remains `1.0-source-native-reprojection`, quality contract version remains `1.0`.

The semantic adapter manifest now explicitly freezes the binding-mode-aware source projection, so the Phase11 spec hash changed:

```text
old = 824277dda27e8767531dd153ff083fad517309824f9f24e626b3a25d838d2a56
new = 6d8bd3172216fa345c4435f7fa9077bc50e143692b8060d0fafd63e81cfb06ad
```

Phase12 code/policy did not change, but it pins the exact Phase11 spec. Therefore its spec hash changed transitively:

```text
old = 4580aae0bddbadbbb4bbbd622d06527b4a1284e072d555a527d635a883710f9a
new = af94d56e45f7ad06e51a203113fd3d48aefbb338c95f765d00dc3f392cb3ccb3
```

Phase12 schema `1.0`, engine `1.0-durable-readiness-reprojection`, contract `1.0`, M3 evidence schema `1.1`, exact 19-row universe and all readiness/M3/OOS policy remain unchanged.

Phase8 remains exactly:

```text
schemaVersion = 1.1
engineVersion = 1.0-provenance-only
bindingDefinitionVersion = 1.1
bindingSpecHash = 0651f1dbc39255437b8d3b3cbc96484384d70feb24048871905b80e88bdb3527
```

## Version / representation hardening

See `POST_ENGINEERING_VERSION_REPRESENTATION_MATRIX.md`.

Key result:

```text
current producer/downstream version mismatches = 0
current producer/downstream schema mismatches = 0
```

The MarketStructure distinction remains:

```text
entry raw representation = 2.7-shadow+entry-telemetry
non-entry raw representation = 2.7-shadow
Phase8 semantic identity = 2.7-shadow
```

Entry qualifier is exact and entry-only. Arbitrary suffixes and stale projections reject.

## Future-guard collision hardening

See `POST_ENGINEERING_FUTURE_GUARD_COLLISION_AUDIT.md`.

After the Stage7 path-scoped fix and the already-baseline Phase8 target-aware geometry fix:

```text
legitimate current causal field accidentally rejected by guard = 0
```

across the exercised current Stage4/Stage5/target-aware/Q10/micro producer schemas.

## Entry / non-entry / structural shape matrix

Offline real-code fixtures covered:

- T0 entry Stage4 snapshot;
- non-entry Stage4 snapshot;
- PARTIAL Stage4 snapshot;
- UNAVAILABLE structural snapshot;
- current entry-only MarketStructure raw representation;
- target-aware TP2 and TP3;
- bearish resistance;
- bearish FVG;
- bearish liquidity void synthetic canonical source where real fixture had zero voids;
- obstruction exists;
- exact zero obstruction;
- PARTIAL target source;
- UNAVAILABLE target source.

Entry-only telemetry on non-entry is rejected. Valid entry representation is accepted by Phase8 and preserved as semantic projection `2.7-shadow` downstream.

## Quality / missingness matrix

Phase8/11/12 plus Phase4/5/6/Q10 regression suites preserve:

- COMPLETE
- PARTIAL
- UNAVAILABLE
- native NOT_APPLICABLE
- exact zero
- exact false
- no-result / NO_ENTRY / NOT_TRIGGERED

No tested transition promoted PARTIAL to COMPLETE, converted UNAVAILABLE to zero, or converted native NOT_APPLICABLE into UNAVAILABLE.

## Full producer / downstream fixture

A deterministic all-flags/FULL_TRACE offline fixture uses real official producer/finalization functions on a single run directory with all market/network access trapped.

Final checkpoint report:

```json
{"marketDataRequestCount":0,"phase11Attestations":192,"phase12ReadinessRows":19,"phase8Bindings":83,"plainSealedLogicalParity":true,"sealedArtifactCount":15,"sealedCompressedBytes":140903,"sealedUncompressedBytes":4910928,"stage4Rows":17,"status":"PASS","universalRows":49}
```

The same run exercised:

```text
Stage4
→ Universal5m
→ Stage5
→ Phase3 canonical outcomes
→ Phase2 market context
→ Phase4 evaluation/micro
→ Stage6 future labels
→ Phase5 execution labels
→ Q10
→ Phase8
→ Phase11
→ Phase0 seal
→ Phase12 official readiness validation
```

No exact Phase4 trigger occurred in this deterministic source, so zero micro/execution-label rows were the native valid outcome; the dedicated micro/Phase5 suites independently cover non-zero and partial paths.

The container showed controller-process orchestration stalls when a long-lived test controller chained some stages. The same official stages on the same run directory completed deterministically as checkpointed fresh-process calls. This was not reproducible as a source/loader contract failure and no production orchestration patch was made.

## Flag matrix

Validated:

- all five research flags OFF;
- all five ON;
- each single flag ON;
- relevant native dependency behavior.

All-OFF does not turn core MarketStructure into missing data. Disabled research subfamilies remain native `DISABLED`/absence states. Enabled source flags persist exact bool state. Role-policy OBSERVE collection remains its frozen collection behavior and is not redefined as a flag-dependent source.

## FULL_TRACE compatibility

FULL_TRACE adds API quota telemetry and MarketStructure entry telemetry without changing semantic S/R identity. Real fixture enumeration found 16,653 additional MarketStructure summary paths, all under telemetry. No additional current telemetry field was rejected by Phase8/11/12 after hardening.

## Source-bound vs runtime-constant sweep

Static and adversarial sweeps found no high-value identity backfill pattern where a missing persisted source version/hash is replaced by a current constant.

Current contract remains:

```text
source identity present → copy + validate
mandatory identity missing/stale → reject
runtime constant → expected identity comparator only
```

## Durable replay / tamper

Phase8/11/12 existing coordinated tamper suites remain PASS, including row mutation + summary rebound and source mutation + old downstream artifact. Summary remains non-authoritative.

## Plain / sealed matrix

Same fixture:

- plain Phase8/11 validation PASS;
- Phase0 sealed 15 JSONLs;
- representation conflicts = 0;
- logical SHA pre/post seal parity = PASS;
- sealed Phase8 loader = 83 rows PASS;
- sealed Phase11 loader = 192 rows PASS;
- sealed Phase12 loader = 19 rows PASS.

No artifact is accepted only in plain form while rejected as the legitimate sealed representation in the exercised chain.

## Artifact expectedness

Final fixture manifest:

- 38 cataloged artifacts;
- 38 unique physical paths;
- 15 sealable JSONLs sealed;
- optional Phase6 simulation absent without unrelated blocking;
- Phase11 records Phase6 as an optional absent authority;
- Phase12 engineering integrity remains READY.

## Size regression baseline

All-flags deterministic fixture:

```text
totalStoredBytesCatalogued = 409117
totalLogicalBytesCatalogued = 5179142
compressedJsonlStoredBytes = 140903
compressedJsonlLogicalBytes = 4910928
compressionSavedBytes = 4770025
contentAddressedStoreBytes = 0
non-empty duplicate physical payload groups = 0
```

Separate two-row real Stage4 Storage2 fixture:

```text
uniqueBlobCount = 6
blob files = 6
dedupHitCount = 0
rawBytesTotal = 695303
compressedBytesTotal = 63275
observed two-point bytes = 150312
projected385PointBytes = 28935060 (~0.02695 GiB)
```

This is deliberately a regression baseline, not an 800 MB long-run proof.

## Files changed

Production:

```text
post_entry_research/policy_simulator/models.py
post_entry_research/quality_attestation.py
```

Contract documentation updated only to bind the resulting spec identities:

```text
PHASE_11_QUALITY_MISSINGNESS_CONTRACT.md
PHASE_12_RESEARCH_READINESS_CONTRACT.md
```

New offline hardening support/tests/evidence:

```text
integration_hardening_offline_stage.py
test_post_engineering_all_flags_integration_hardening.py
POST_ENGINEERING_VERSION_REPRESENTATION_MATRIX.md
POST_ENGINEERING_FUTURE_GUARD_COLLISION_AUDIT.md
POST_ENGINEERING_ALL_FLAGS_INTEGRATION_HARDENING_HANDOFF.md
TEST_REPORT_POST_ENGINEERING_ALL_FLAGS_INTEGRATION_HARDENING.txt
```

Unchanged by hardening:

- `main.py`
- `artifact_catalog.py`
- Phase8 implementation/spec
- MarketStructure producer/engine
- target-aware/downside-target-aware producer math
- Q10 semantics
- Phase12 readiness policy / M3 pair / OOS policy

## Exact regression evidence

Executed segmented suites total:

```text
648 top-level tests PASS
173 subtests PASS
```

Frozen external Phase0 pair explicitly not run:

```text
test_phase0_fix_audit.py::test_m3_actual_python_zstandard_codec_acceptance
test_phase0_fix_audit.py::test_m4_frozen_fixture_two_fresh_compressions_are_physically_deterministic
```

Syntax/py_compile on changed production/test harness files: PASS.

## Remaining risks not testable offline here

1. Actual seen-date all-flags runtime smoke still needs to be rerun externally; this hardening intentionally did not consume it.
2. Real provider/network behavior was not exercised; all provider paths were trapped.
3. Real Python `zstandard` external-runtime M3/M4 acceptance remains pending. The test-only shim used for ordinary sealed fixture tests is not evidence for that gate and will not be packaged.
4. The storage baseline is deterministic and catches copying/CAS regressions, but it is not a hard full-duration 800 MB proof.
5. The offline finalization chain was checkpointed across fresh processes on one run directory because this container intermittently stalls a long-lived controller process. Official stage functions and durable boundaries were exercised; actual `main.py` orchestration as a single live process remains part of the real smoke risk surface.

## Acceptance status

```text
legitimate causal-field guard collisions = 0
current producer/downstream version mismatches = 0
current producer/downstream schema mismatches = 0
all-flags offline integration fixture = PASS
full-trace compatibility fixture = PASS
quality/missingness matrix = PASS
source-bound provenance sweep = PASS
durable replay = PASS
Phase11 = PASS
Phase12 = PASS
plain/sealed parity = PASS
```

Packaging is verified on the final delivery ZIP after this handoff is written.

`PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME` remains unchanged.

## Final delivery packaging evidence

Final source tree after cleanup:

```text
baseline existing non-cache paths removed = 0
intentional new hardening paths = 6
banned cache/venv/macOS artifacts = 0
```

Final ZIP acceptance is performed after checksum refresh with:

```text
ZIP members = 2813
unique ZIP members = 2813
duplicate members = 0
banned members = 0
SHA256SUMS entries = 2812
SHA256SUMS failures after extraction = 0
```

Existing opaque/non-ASCII source paths were not renamed by hardening.
