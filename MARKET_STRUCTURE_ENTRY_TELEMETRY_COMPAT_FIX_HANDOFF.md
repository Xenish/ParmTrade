# MarketStructure Entry-Telemetry Compatibility Fix Handoff

## Scope

Post-engineering runtime integration fix only. The all-flags seen-date smoke exposed a compatibility mismatch between the already-frozen MarketStructure entry-snapshot raw representation and Phase8 current-source validation.

No backtest, smoke, OOS, research, model fitting, threshold mining, new S/R policy, or new readiness policy was run or introduced.

## Root cause

The current Stage4 producer intentionally emits entry-snapshot raw MarketStructure as:

`2.7-shadow+entry-telemetry`

when `isEntrySnapshot == true`. Phase8 `_validate_current_sr_identity(...)` previously accepted only exact `2.7-shadow`, so the producer's valid bounded entry representation was incorrectly treated as stale semantic projection.

## Fix

Only `post_entry_research/structural_provenance.py` current-source validation changed.

Phase8 now accepts exactly two raw representations:

- `2.7-shadow`
- `2.7-shadow+entry-telemetry`, only when the validated Stage4 identity says `isEntrySnapshot == true`

Both project to the unchanged Phase8 scientific semantic identity:

`sourceSemanticIdentity.projectionVersion = 2.7-shadow`

The following remain hard-rejected:

- `2.7-shadow+anything`
- `2.7-shadow+entry-telemetry-extra`
- `2.6-shadow`
- `2.8-shadow`
- `2.7-shadow+entry-telemetry` on non-entry Stage4 rows

No startswith/endswith arbitrary-suffix compatibility path was added to Phase8 validation.

## Producer parity

Unchanged source SHA256 values relative to the input package:

- `post_entry_research/market_structure_snapshot.py`: `d1518106faeda088fc761482a66a4543a17187773142478b0d373c03d8d1c0cb`
- `post_entry_research/collector.py`: `920bca0a09e9635d1a1161dea31e24f13fc9226c9d92b07f676da735bf41f889`
- `market_structure/version.py`: `096c3ce12d3f18705b53e2a207a385bca5783f3bb02cbda02e3fd6f8151c7960`
- `market_structure/role_lifecycle_kernel.py`: `e59dae935a3266fb67c4ff36d8c874bb161dd3a6272808c418e6fa2a31bfbd27`
- `post_entry_research/target_aware_structure.py`: `c4c8db73b8d9b0f80217c180d19e0a4bd1cc55bc4021f8e742ff10f63fd319e8`

Entry telemetry producer behavior remains unchanged.

## Phase8 version decision

No Phase8 schema or binding-spec bump.

Before and after:

- `MARKET_STRUCTURE_PROJECTION_VERSION = 2.7-shadow`
- `STRUCTURAL_PROVENANCE_SCHEMA_VERSION = 1.1`
- `STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION = 1.1`
- `STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH = dc2b33a271d566a285d26aac9a7fd1dffa407a9e9b786f80ccb09d9302f10330`

Reason: no persisted Phase8 valid-row shape or scientific semantic identity changed. The fix only accepts the producer representation already defined by the existing entry-snapshot contract and normalizes it to the existing frozen base semantic projection.

## Regression evidence

Targeted/full relevant test run:

- Phase8 + MarketStructure producer semantics: `37/37 PASS`
- Combined Phase8 + producer + Phase11 + Phase12 regression: `150 PASS + 19 subtests PASS`

New regression coverage includes:

1. real collector Stage4 entry snapshot produces `2.7-shadow+entry-telemetry` and Phase8 accepts it;
2. Phase8 persists `sourceSemanticIdentity.projectionVersion = 2.7-shadow`;
3. non-entry Stage4 + entry-telemetry is rejected;
4. arbitrary suffix and stale projection versions are rejected;
5. raw entry telemetry remains present and is not mutated by Phase8 projection;
6. Phase8 durable write + official reload passes with entry-telemetry source;
7. projection tamper remains rejected;
8. Phase11 quality attestation regression passes;
9. Phase12 readiness regression passes.

Tests used a repository-external test-only `zstandard` CLI shim because the environment lacks the Python `zstandard` package. The shim is not included in the delivery and no external M3/M4 acceptance test was executed.

## Boundary

- Phase9 remains deferred.
- Phase10 remains deferred.
- Phase0 M3 external-runtime gate remains pending.
- Smoke was not rerun.

MARKET_STRUCTURE_ENTRY_TELEMETRY_COMPAT_FIX_COMPLETE

ENTRY_TELEMETRY_PRODUCER_PARITY = PASS
PHASE8_ENTRY_TELEMETRY_COMPATIBILITY = PASS
STALE_PROJECTION_REJECTION = PASS
PHASE8_DURABLE_REPROJECTION = PASS
PHASE11_REGRESSION = PASS
PHASE12_REGRESSION = PASS
