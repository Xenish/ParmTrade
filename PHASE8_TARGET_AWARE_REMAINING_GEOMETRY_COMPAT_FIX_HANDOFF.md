# Phase8 Target-Aware `remaining*` Geometry Compatibility Fix Handoff

## Scope

Post-engineering all-flags runtime integration fix only.

No smoke, backtest, OOS, model fitting, threshold mining, S/R semantic change,
RoleLifecycle semantic change, target-aware math change, Phase11 policy change, or
Phase12 readiness policy change was performed.

The source package for this fix was:

`ParmTrade_MARKET_STRUCTURE_ENTRY_TELEMETRY_COMPAT_FIX_COMPLETE.zip`

## Root cause

Phase8 `post_entry_research/structural_provenance.py::_forbidden_paths(...)`
classified every key beginning with `remaining` as future/Y evidence.

The frozen target-aware producer already persists four causal, entry-relative
MarketStructure geometry fields in TP2/TP3 bearish FVG / bearish liquidity-void
level payloads:

- `remainingLower`
- `remainingUpper`
- `remainingDistancePct`
- `remainingDistanceAtr`

These fields are current unmitigated geometry at the analysis cutoff. The
producer validates source temporal fields with `_assert_causal_entity(...)`
before compacting them.

## Minimum fix

Only Phase8 future-guard compatibility was changed.

The generic `remaining*` deny family remains frozen and active. Phase8 now
permits the four exact causal geometry names only at these exact path families:

- `$.structural.targetAware.tp2.payload.bearishFvg.levels[*]`
- `$.structural.targetAware.tp3.payload.bearishFvg.levels[*]`
- `$.structural.targetAware.tp2.payload.bearishLiquidityVoid.levels[*]`
- `$.structural.targetAware.tp3.payload.bearishLiquidityVoid.levels[*]`

The implementation uses an exact full-path regular expression. No arbitrary
`remaining*`, arbitrary target-aware nested remaining field, or same field name
outside these level contexts is allowed.

## Negative controls retained

The following remain forbidden, including when the structural row is otherwise
valid:

- `structural.remainingTrackedPath`
- `structural.remainingLongMfePct`
- `structural.remainingLongMaePct`
- `structural.remainingShortMfePct`
- `structural.remainingExcursion`
- `structural.remainingFromV1Decision`
- `targetAware.tp2.payload.remainingFuturePath`
- `arbitrary.remainingDistancePct`
- `remainingLongMfePct` inside an otherwise allowed FVG level
- `remainingFuturePeak` inside an otherwise allowed FVG level

## Temporal causality

No timestamp exception was added.

The existing target-aware producer still rejects causal entity timestamps after
`analysisTimeMs`. Regression coverage explicitly verifies both:

- `availableAtMs > analysisTimeMs` -> reject
- `firstTouchAtMs > analysisTimeMs` -> reject

Therefore the field-name compatibility exception cannot authorize future source
entities.

## Durable reprojection

A real `build_target_aware_structure(...)` fixture is projected through Phase8.
For both TP2 and TP3, and for both `bearishFvg` and
`bearishLiquidityVoid`, the four geometry fields are preserved exactly from the
source target-aware payload.

The official Phase8 loader reprojects the same durable source and canonical
compares the persisted binding.

A persisted `remainingLower` mutation plus rebound non-authoritative summary is
rejected with durable reprojection mismatch. The same source-binding mechanism
protects the other three allowed geometry fields.

## Producer parity

The target-aware producer and MarketStructure producer were not modified.
Baseline/current SHA256 equality was confirmed:

- `post_entry_research/target_aware_structure.py`
  - `c4c8db73b8d9b0f80217c180d19e0a4bd1cc55bc4021f8e742ff10f63fd319e8`
- `post_entry_research/market_structure_snapshot.py`
  - `d1518106faeda088fc761482a66a4543a17187773142478b0d373c03d8d1c0cb`

The prior MarketStructure entry-telemetry compatibility semantics therefore
remain intact.

## Phase8 version / spec-hash decision

Persisted Phase8 row shape and binding-definition version do not change:

- `STRUCTURAL_PROVENANCE_SCHEMA_VERSION = 1.1`
- `STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION = 1.1`

No schema or binding-definition bump was made.

However, the binding semantic manifest previously froze `remaining*` as a
blanket forbidden family without documenting the already-existing causal
geometry exception. The corrected manifest now freezes the exact bounded
allowlist while retaining the generic deny family.

Therefore the binding spec hash was intentionally regenerated:

- old: `dc2b33a271d566a285d26aac9a7fd1dffa407a9e9b786f80ccb09d9302f10330`
- new: `0651f1dbc39255437b8d3b3cbc96484384d70feb24048871905b80e88bdb3527`

Old Phase8 persisted bindings carrying the old spec hash are stale under this
corrected validator and must not be silently accepted as current bindings.

## Tests

Targeted source-native / durable tests:

- `test_target_aware_structure.py`: 19 passed, 17 subtests passed
- `test_structural_provenance_phase8.py`: 29 passed, 19 subtests passed
- `test_phase11_quality_attestation.py`: 42 passed
- `test_phase12_research_readiness.py`: 71 passed

Combined: 161 passed, 36 subtests passed.

The structural-provenance test includes the requested real target-aware producer
fixture, exact path-scoped allowlist/negative controls, temporal causality,
source-value parity, official durable reprojection, and rebound-summary tamper
rejection.

## Modified implementation surface

Compared with the source ZIP before documentation/checksum refresh:

- modified: `post_entry_research/structural_provenance.py`
- modified: `test_structural_provenance_phase8.py`
- producer files modified: none

## Status

```
PHASE8_TARGET_AWARE_REMAINING_GEOMETRY_COMPAT_FIX_COMPLETE

CAUSAL_REMAINING_GEOMETRY = PASS
REAL_FUTURE_REMAINING_FIELDS_REJECT = PASS
TEMPORAL_CAUSALITY = PASS
PHASE8_DURABLE_REPROJECTION = PASS
PHASE11_REGRESSION = PASS
PHASE12_REGRESSION = PASS
```

## Final packaging verification

The completed delivery archive was independently extracted and checked:

- ZIP members: 2807
- unique members: 2807
- duplicate members: 0
- banned cache/venv/macOS metadata members: 0
- internal `SHA256SUMS.txt`: 2806 entries, 0 failures
- extracted targeted regression: 161 passed, 36 subtests passed

The real all-flags smoke was not rerun.
