# Changelog — Post-Entry Stage 1

## Added

- `post_entry_research/` pure domain package.
- Independent post-entry version contract:
  - schema `1.0`
  - engine `1.0-shadow`
  - research mode `SHADOW`
- Immutable `PostEntryConfig` and canonical SHA-256 config hash.
- Deterministic snapshot offset/time planning (`T0..T+240`, 15m default).
- Immutable `PostEntryLifecyclePlan` and `PostEntrySnapshotIdentity` models.
- Deterministic `{lifecycleId}:{analysisTimeMs}` path snapshot identity.
- Recursive future-field leakage guard.
- Deterministic Stage-1 contract fixture.
- Stage-1 unit/regression suite including boundary/mutation/import-isolation tests.

## Explicitly unchanged

No runtime integration was added. The following Stage-0 protected files remain byte-identical:

- `main.py`
- `candidate_variants.py`
- `mfe_path.py`
- `tp_sl.py`
- `backtest_lab.py`
- `stage0_baseline.py`
- `fixtures/post_entry_stage0_baseline_v1_1.json`
- `test_post_entry_stage0.py`

No tracker, collector, running state, delta engine, labels, policy simulator or artifact writer was introduced.

## Validation

- Stage-1 tests: 44/44 PASS
- Stage-0 + Stage-1 targeted: 53/53 PASS
- Full suite: 624/624 PASS
- Python compile: 53 files, 0 errors
- Stage-0 semantic hash unchanged: `dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d`

## Stage-1 review hardening

- `PostEntryLifecyclePlan` and `PostEntrySnapshotIdentity` are now factory-only domain types.
- Direct zero-argument or field-supplied construction raises `TypeError`; public creation remains `build_lifecycle_plan(...)` / `build_snapshot_identity(...)`.
- Internal construction performs defense-in-depth invariant validation before returning an instance.
- Snapshot identity validates exact `pathSnapshotId`, non-negative minute-aligned elapsed time, exact `minutesSinceEntry`, and entry/non-entry identity semantics.
- Lifecycle plan validates minute alignment, schedule ordering/uniqueness/count and `endTimeMs == last planned snapshot`.
- Added direct-construction rejection, immutability, and internal-constructor mutation tests.
