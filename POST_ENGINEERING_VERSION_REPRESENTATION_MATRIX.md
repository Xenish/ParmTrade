# POST-ENGINEERING VERSION / REPRESENTATION MATRIX

Baseline: `PHASE8_TARGET_AWARE_REMAINING_GEOMETRY_COMPAT_FIX_COMPLETE`.

This matrix is source-driven. It combines (a) identities actually persisted by the deterministic all-flags/FULL_TRACE offline fixture, (b) current producer constants, and (c) exact official downstream adapter expectations. `N/A` means the consumer does not directly own that identity; an upstream official loader/validator remains authoritative.

Hard rule used by the hardening sweep:

- a current producer representation must be accepted by every legitimate consumer;
- stale/arbitrary current-source identities must fail closed;
- historical readability is not equivalent to current-source authority;
- representation qualifiers never silently become semantic versions.

## Core artifact / phase matrix

| Layer / artifact | Persisted identity / representation | Current producer value | Official loader / validator expectation | Phase8 expectation | Phase11 expectation | Phase12 expectation | Representation / stale rule |
|---|---|---|---|---|---|---|---|
| Artifact Catalog | `implementationVersion` | `1.1.6` | exact current catalog contract | indirect resolver | source logical-SHA authority | engineering-integrity dependency | unsupported catalog/layout rejected |
| Artifact Catalog | manifest `schemaVersion` | `1.0` | exact | indirect resolver | indirect resolver | exact engineering integrity | stale/arbitrary rejected |
| Artifact Catalog | `artifactLayoutVersion` | `1.1` | exact | indirect resolver | indirect resolver | exact engineering integrity | stale/arbitrary rejected |
| Artifact Catalog | size report `schemaVersion` | `1.0` | exact | N/A | N/A | engineering evidence | stale/arbitrary rejected |
| Artifact codec | `codecVersionConstraint` | `>=0.23,<1` | exact frozen constraint | N/A | N/A | M3 evidence pins same contract | real external acceptance remains pending |
| Stage4 feature path | `schemaVersion` | `1.0` | exact Stage4 validator | exact source row | exact adapter: `1.0` | indirect via Phase11 | stale current Stage4 rejected |
| Stage4 feature path | `engineVersion` | `1.0-shadow` | exact | exact source row | exact adapter: `1.0-shadow` | indirect via Phase11 | stale current Stage4 rejected |
| MarketStructure raw | `schemaVersion` | `1.16` | exact raw contract | exact `1.16` | via Stage4/Phase8 | via Phase8/11 | stale current raw source rejected |
| MarketStructure raw | `engineVersion` | `1.5.9` | exact raw contract | exact `1.5.9` | via Stage4/Phase8 | via Phase8/11 | stale current raw source rejected |
| MarketStructure raw | `data.projectionVersion` non-entry | `2.7-shadow` | current base representation | accepted, semantic identity=`2.7-shadow` | indirect | indirect | arbitrary suffix / 2.6 / 2.8 rejected |
| MarketStructure raw | `data.projectionVersion` entry | `2.7-shadow+entry-telemetry` | bounded entry representation | accepted **only** when `isEntrySnapshot=true`; semantic identity normalized to `2.7-shadow` | indirect | indirect | qualifier on non-entry or extra suffix rejected |
| Stage4 MarketStructure summary | `summaryVersion` | `3.4-semantic-sr-decision` | summary validator can read frozen older semantic summaries; current producer emits 3.4 | **current-source requires exact 3.4** | source-native Stage4 / Phase8 validation | indirect | legacy-readable != current Phase8 authority |
| Stage5 derived | `schemaVersion` | `1.4` | exact | valid later-consumer source | exact adapter `1.4` | indirect | stale rejected |
| Stage5 derived | `engineVersion` | `1.4-shadow` | exact | valid later-consumer source | exact adapter `1.4-shadow` | indirect | stale rejected |
| Universal5m | `schemaVersion` | `1.0` | exact | valid later-consumer source | exact adapter `1.0` | indirect | stale rejected |
| Universal5m | `engineVersion` | `1.0-closed-bar-causal` | exact | valid later-consumer source | exact adapter | indirect | stale rejected |
| Stage6 future labels | `schemaVersion` | `1.1` | exact Stage6 validator | N/A | source family not Phase11 primary authority | capability-dependent only through canonical outputs/execution | stale rejected by Stage6 |
| Stage6 future labels | `engineVersion` | `1.1-research` | exact | N/A | N/A | N/A direct | stale rejected by Stage6 |
| Phase3 canonical outcomes | `schemaVersion` | `1.0` | exact | N/A | exact adapter `1.0` | capability requirements through Phase11 | stale rejected |
| Phase3 canonical outcomes | `engineVersion` | `1.0-research` | exact | N/A | exact adapter | indirect | stale rejected |
| Phase3 canonical outcomes | `labelDefinitionVersion` | `1.0` | exact | N/A | exact semantic version | indirect | missing/stale rejected |
| Phase4 V1 state | `stateVersion` | `1.0.0` | exact | N/A | exact evaluation/trigger/micro semantic version | indirect | missing/stale rejected |
| Phase4 V1 state | `stateSpecHash` | `a0fe14ef1bdc33d5f9640f0139013a6dd4a178e22a28642f24c9801e0afa07a4` | exact | N/A | exact adapter spec hash | indirect | tamper/stale rejected |
| Phase4 trigger | `schemaVersion` | `1.0` | exact | consumer source when rows exist | exact adapter | indirect | stale rejected |
| Phase4 trigger | `engineVersion` | `1.0-stage5-first-touch` | exact | consumer source when rows exist | exact adapter | indirect | stale rejected |
| Phase4 micro | `schemaVersion` | `1.0` | exact | exact consumer source | exact adapter | indirect | stale rejected |
| Phase4 micro | `engineVersion` | `1.0-v1-triggered-causal` | exact | exact consumer source | exact adapter | indirect | stale rejected |
| Phase5 execution labels | `schemaVersion` | `1.1` | exact | N/A | exact adapter `1.1` | capability-dependent | stale rejected |
| Phase5 execution labels | `engineVersion` | `1.0-static-peaklock50-y` | exact | N/A | exact adapter | indirect | stale rejected |
| Phase5 execution labels | `labelDefinitionVersion` | `1.0` | exact | N/A | exact semantic identity | indirect | stale rejected |
| Phase5 execution labels | `policySpecHash` | `966c1d815de0797273174776919dcce5592b3bae3c93fb88e0f9a4f63754b0ca` | exact | N/A | exact adapter hash | indirect | tamper/stale rejected |
| Phase6 execution simulation (legacy) | `schemaVersion/engineVersion` | `1.0 / 1.0-research` | exact legacy supported | N/A | optional adapter supported | optional capability only | absence is optional; malformed present source rejects |
| Phase6 execution simulation (extended) | `schemaVersion/engineVersion` | `1.1 / 1.1-research` | exact extended supported | N/A | optional adapter supported | optional capability only | no global blocking from safe absence |
| Q10 tail | `schemaVersion/engineVersion` | `1.0 / 1.0-canonical-market-bar-tail` | exact | N/A | tail validates before causal/outcome projection | indirect | stale rejected |
| Q10 causal | `schemaVersion/engineVersion` | `1.0 / 1.0-native-q10-completeness` | exact | exact when Q10 consumer rows exist | exact adapter | indirect | stale rejected |
| Q10 outcome | `schemaVersion/engineVersion` | `1.0 / 1.0-existing-short-outcome` | exact | N/A | exact adapter | indirect | stale rejected |
| Q10 outcome | `labelDefinitionVersion` | `1.0-existing-5m-short-outcome` | exact | N/A | exact semantic version | indirect | stale rejected |
| Phase2 market context | `schemaVersion/engineVersion` | `1.0 / 1.0.1-causal-15m` | exact | Genesis applicability/source binding uses manifest | exact adapter | indirect | malformed current source rejects |
| Phase2 analysis | `analysisVersion` | `2.5.1` | current Phase2 analysis authority | N/A | source manifest context | external identity where required | not substituted by runtime defaults |
| Phase8 structural provenance | `schemaVersion` | `1.1` | exact official Phase8 loader | self | exact adapter | exact prerequisite validation | stale rejected |
| Phase8 structural provenance | `engineVersion` | `1.0-provenance-only` | exact | self | exact adapter | exact prerequisite validation | stale rejected |
| Phase8 structural provenance | `bindingDefinitionVersion` | `1.1` | exact | self | exact semantic version | exact dependency | stale rejected |
| Phase8 structural provenance | `bindingSpecHash` | `0651f1dbc39255437b8d3b3cbc96484384d70feb24048871905b80e88bdb3527` | exact canonical reprojection | self | exact spec hash | exact dependency pin | tamper/stale rejected |
| Phase11 quality attestation | `schemaVersion` | `1.0` | exact official Phase11 loader | N/A | self | exact prerequisite validation | stale rejected |
| Phase11 quality attestation | `engineVersion` | `1.0-source-native-reprojection` | exact | N/A | self | exact prerequisite validation | stale rejected |
| Phase11 quality contract | `qualityContractVersion` | `1.0` | exact | N/A | self | exact dependency pin | stale rejected |
| Phase11 quality contract | `qualityContractSpecHash` | `6d8bd3172216fa345c4435f7fa9077bc50e143692b8060d0fafd63e81cfb06ad` | exact | N/A | self | pinned in Phase12 spec/source identity | pre-hardening `824277...` stale |
| Phase12 readiness | `schemaVersion` | `1.0` | exact official Phase12 loader | N/A | N/A | self | stale rejected |
| Phase12 readiness | `engineVersion` | `1.0-durable-readiness-reprojection` | exact | N/A | N/A | self | stale rejected |
| Phase12 readiness | `contractVersion` | `1.0` | exact | N/A | N/A | self | stale rejected |
| Phase12 readiness | `readinessContractSpecHash` | `af94d56e45f7ad06e51a203113fd3d48aefbb338c95f765d00dc3f392cb3ccb3` | exact | N/A | N/A | self | pre-hardening `4580aa...` stale because it pins old Phase11 spec |
| Phase12 M3 external evidence | `schemaVersion` | `1.1` | exact strict external parser | N/A | N/A | exact external gate evidence schema | actual M3/M4 pair not executed in this hardening |
| API quota FULL_TRACE | `telemetryVersion` | `1.1` | exact telemetry artifact contract | not a MarketStructure semantic version | N/A | N/A | FULL_TRACE adds telemetry artifact/fields, not research semantics |
| Tracker state | `schemaVersion/engineVersion` | `1.0 / 1.0-shadow` | exact tracker loader | N/A | N/A | N/A | stale tracker state rejected by tracker contract |
| Micro reversal comparison | `schemaVersion/engineVersion` | `1.2 / 1.2-full-outer-all-outcomes-analysis-only` | exact analysis-only artifact contract | N/A | N/A | N/A direct | no causal promotion |
| Reversal v0.2 path | `schemaVersion/engineVersion/ruleVersion` | `1.1 / character-reversal-entry-v0.2-shadow / 0.2-shadow` | exact own validator | N/A | N/A | N/A direct | analysis/research-only identity retained |

## Stage4 nested current identities observed in the all-flags fixture

These are current persisted producer identities, even when Phase11/12 delegate validation to the Stage4/source authority rather than individually pinning each nested value.

| Path | Current value | Authority / downstream rule |
|---|---|---|
| `features.featureCoreVersion` | `1.1-pre-entry-context` | Stage4 source-native feature contract |
| `features.marketPhaseVersion` | `1.0.1-shadow` | Stage4/Stage5 market-phase contract |
| `features.opportunityClassificationVersion` | `1.0-shadow` | Stage4 source-native |
| `features.scoreVersion` | `2.0-shadow` | Stage4 source-native |
| `features.decisionScoreVersion` | `1.x` | Stage4 source-native |
| `features.targetAwareStructure.version` | `1.1-research` | target-aware official producer/validator; Phase8 source-bound projection |
| `features.downsideTargetAwareStructure.version` | `1.2-research` | downside target-aware official producer/validator |
| `scannerEligibilityAtTime.candidateEligibilityVersion` | `candidate-prod-v2` | Stage4 scanner eligibility contract |
| `features.downsideTargetAwareStructure.supportSelector.kernelVersion` | `1.0.0-observe` | role-lifecycle kernel authority |
| `features.downsideTargetAwareStructure.supportSelector.selectorVersion` | `SIGNED_DOWNSIDE_SUPPORT_V3_PARAMETRIC_COUNT` | selector authority |

## Genesis / role-policy / selector semantic identities

| Identity | Current value | Current consumer behavior |
|---|---|---|
| Genesis classifier version | `GENESIS_V1` | Phase8/Genesis binding validates frozen source semantics |
| Genesis spec hash | `568bbc7e294d45bb6b72337845e5135825abbea38a95325b7f5b3b6d8659e63a` | stale/mismatched binding rejects |
| Role-policy observation schema | `role-policy-observation-v1.1.0` | Phase8 correctedSupport current provenance requires current telemetry shape |
| RoleLifecycle kernel version | `1.0.0-observe` | copied from source + exact validation |
| RoleLifecycle kernel semantic hash | `5424a6c9b741b3aa89523637aa0f15cc8ec6f1d1e2ab230f6fcca0f1a179deb6` | copied from source + exact validation |
| Geometric support selector version | `SIGNED_DOWNSIDE_SUPPORT_V3_PARAMETRIC_COUNT` | copied from source + exact validation |
| Geometric support selector semantic hash | `c3f89e25959a176c74f07b7b72c28933b6c4e10338bf7afe87a1e979336ce304` | copied from source + exact validation |
| Role policy version | `role-lifecycle-policy-observe-v1.1` | copied from source + exact validation |
| Role policy semantic hash | `bfefe9cdee280fd04ae3521df13163fd50a45ceab9e0a1a31a072af2e4ca0c3e` | copied from source + exact validation |

## MarketStructure semantic version vs representation qualifier

The hardening fixture explicitly proves the intended distinction:

```text
entry Stage4 raw representation
= 2.7-shadow+entry-telemetry

non-entry Stage4 raw representation
= 2.7-shadow

Phase8 scientific sourceSemanticIdentity.projectionVersion
= 2.7-shadow
```

`+entry-telemetry` is not a new S/R semantic version. It is accepted only on the exact Stage4 entry snapshot. The following remain rejected:

```text
2.7-shadow+anything
2.7-shadow+entry-telemetry-extra
2.6-shadow
2.8-shadow
non-entry + 2.7-shadow+entry-telemetry
```

## Legacy readability vs current-source authority

`marketStructureSummary` can still read the frozen historical semantic summary set:

```text
3.4-semantic-sr-decision
3.3-semantic-telemetry
3.2-semantic-active-transitions
3.1-semantic-active-nearest
3.0-semantic-liquidity
2.1-semantic
2.0-semantic
```

This is backward readability only. Phase8 current-source provenance requires the current producer summary identity `3.4-semantic-sr-decision`; a legacy-readable summary is not silently promoted to current provenance.

## Matrix outcome

- Current producer/downstream version mismatches after hardening: **0**.
- Current producer/downstream schema mismatches after hardening: **0**.
- Current representation-qualifier false stale classifications after hardening: **0** in the exercised current source families.
- High-value source-bound identity runtime-backfill patterns found by static sweep: **0**.
