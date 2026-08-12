# ParmTrade — Post-Entry Research Engine Stage 1 Implementation Report

## Result

**Stage 1 implemented as schema/config/domain-model only. Runtime behavior changed: NO.**

The legacy LONG scanner, lifecycle behavior, candidate variants, MFE/MAE, TP/SL, MarketStructure and historical/backtest execution are unchanged. No real post-entry tracking or feature collection starts in this stage.

## Added files

- `post_entry_research/__init__.py`
- `post_entry_research/version.py`
- `post_entry_research/config.py`
- `post_entry_research/models.py`
- `post_entry_research/analysis_contract.py`
- `test_post_entry_stage1.py`
- `fixtures/post_entry_stage1_contract_v1.json`
- `docs/POST_ENTRY_01_Schema_Domain_Models.md`
- `CHANGELOG_POST_ENTRY_STAGE_1.md`
- `IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_1.md`
- `TEST_REPORT_POST_ENTRY_STAGE_1.txt`

`SHA256SUMS.txt` is regenerated after the final verification.

## Public contract

### Versions

```text
POST_ENTRY_SCHEMA_VERSION = 1.0
POST_ENTRY_ENGINE_VERSION = 1.0-shadow
POST_ENTRY_RESEARCH_MODE = SHADOW
```

### Public classes

- `PostEntryConfig`
- `PostEntryLifecyclePlan`
- `PostEntrySnapshotIdentity`

### Public functions

- `post_entry_config_hash()`
- `planned_snapshot_offsets_minutes()`
- `planned_snapshot_times_ms()`
- `build_lifecycle_plan()`
- `build_path_snapshot_id()`
- `build_snapshot_identity()`
- `find_forbidden_future_paths()`
- `assert_future_safe_live_contract()`

## Default PostEntryConfig

```json
{
  "enabled": true,
  "intervalMinutes": 15,
  "horizonMinutes": 240,
  "includeEntrySnapshot": true,
  "sourceDirections": ["LONG"]
}
```

Post-entry config hash:

```text
1329cce0f5fbe85e2140430b185a765eb924884fbacd9b1948ab010823e8af7d
```

`enabled` is represented and hashed in Stage 1, but because runtime integration is explicitly out of scope, the pure planning utilities still describe the configured schedule when called. Runtime enforcement of the enabled flag belongs to the tracker/integration stage.

## Planned snapshot contract

Default lifecycle produces exactly 17 identities:

```text
0, 15, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180, 195, 210, 225, 240 minutes
```

Entry example:

```json
{
  "lifecycleId": "TESTUSDT-1785947400000",
  "symbol": "TESTUSDT",
  "sourceDirection": "LONG",
  "entryTimeMs": 1785947400000,
  "entryPrice": 100.0,
  "endTimeMs": 1785961800000,
  "plannedSnapshotCount": 17,
  "plannedSnapshotTimesMs": [
    1785947400000,
    1785948300000,
    1785949200000,
    1785950100000,
    1785951000000,
    1785951900000,
    1785952800000,
    1785953700000,
    1785954600000,
    1785955500000,
    1785956400000,
    1785957300000,
    1785958200000,
    1785959100000,
    1785960000000,
    1785960900000,
    1785961800000
  ]
}
```

### Identity examples

T0:

```json
{"pathSnapshotId":"TESTUSDT-1785947400000:1785947400000","lifecycleId":"TESTUSDT-1785947400000","symbol":"TESTUSDT","sourceDirection":"LONG","entryTimeMs":1785947400000,"entryPrice":100.0,"analysisTimeMs":1785947400000,"minutesSinceEntry":0,"barsSinceEntry":0,"isEntrySnapshot":true}
```

T+45:

```json
{"pathSnapshotId":"TESTUSDT-1785947400000:1785950100000","lifecycleId":"TESTUSDT-1785947400000","symbol":"TESTUSDT","sourceDirection":"LONG","entryTimeMs":1785947400000,"entryPrice":100.0,"analysisTimeMs":1785950100000,"minutesSinceEntry":45,"barsSinceEntry":3,"isEntrySnapshot":false}
```

T+240:

```json
{"pathSnapshotId":"TESTUSDT-1785947400000:1785961800000","lifecycleId":"TESTUSDT-1785947400000","symbol":"TESTUSDT","sourceDirection":"LONG","entryTimeMs":1785947400000,"entryPrice":100.0,"analysisTimeMs":1785961800000,"minutesSinceEntry":240,"barsSinceEntry":16,"isEntrySnapshot":false}
```

## Factory-only domain hardening

Stage-1 review identified that `frozen=True` prevented mutation but did not prevent a caller from initially supplying impossible derived values. This was closed before Stage 1 PASS:

- `PostEntryLifecyclePlan(...)` direct construction is rejected; use `build_lifecycle_plan(...)`.
- `PostEntrySnapshotIdentity(...)` direct construction is rejected; use `build_snapshot_identity(...)`.
- Both types use `init=False` plus explicit rejecting public constructors; internal builders allocate through private construction helpers.
- Internal helpers call model invariant validation before returning objects.
- Snapshot defense-in-depth validates `pathSnapshotId == lifecycleId:analysisTimeMs`, elapsed time is non-negative/minute-aligned, and `minutesSinceEntry` matches elapsed time exactly.
- `barsSinceEntry` remains config-dependent and is derived only by `build_snapshot_identity(...)`; the model still enforces zero at T0 and positive after T0.
- Lifecycle schedule derived fields cannot be supplied by normal callers and are revalidated for ordering, uniqueness, count, minute alignment, and end-time consistency.
- Builder-created models remain frozen/immutable after construction.

The serialized Stage-1 contract fixture is unchanged because valid builder output semantics did not change.

## Validation and safety implemented

- interval/horizon must be positive plain integers; bool-as-int is rejected.
- horizon must be divisible by interval.
- source directions must be a non-empty immutable tuple, unique, and limited to LONG/SHORT.
- entry times must be non-negative plain integers.
- entry price must be numeric, finite and > 0; NaN/Inf/bool are rejected.
- path IDs are deterministic and lifecycle-scoped.
- snapshot builder accepts only exact planned times.
- same symbol may have multiple independent lifecycle plans without ID collision.
- `to_dict()` uses camelCase external keys and detached list copies.
- serialization passes `json.dumps(..., allow_nan=False)`.
- recursive future-safety guard detects forbidden keys in nested dict/list/tuple values.
- Stage-1 core package imports no scanner, TP/SL, MFE-path, backtest-lab, API quota, MarketStructure or `requests` modules.
- package import has no filesystem side effect.
- production files do not import `post_entry_research`.

## Stage 0 regression

Stage-0 semantic hash before/after:

```text
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

Protected SHA values remain identical:

```text
495be4fdaf5b677f81d15edbd1fd8cc9a0fa1423472cec9f42fa9f594d0f6930  main.py
40d417e0370a2ea8bbfda578c789fda0d4a04750f78f4f056940e89cd9920d9d  candidate_variants.py
f527333e30db379b79bfa8d16a610287a8ce67e67ffee64a0232a2f61cb607ac  mfe_path.py
baddab675c6c735e66a3f75d155bfecdacd986e376eca35a874ab7db91d74eac  tp_sl.py
e426d96243b96f7e531473dae95cbd8d8e815b9ce62daf5315c63c6e3ff60ada  backtest_lab.py
6e32d9a39b4a4f0fc9b5b7b08d7ad14426ab7284764deeefff467c203c3ca340  stage0_baseline.py
aa242801f6abfb7246c72204a7c36dd29e13814fb922ace5bf1f77737fa1ad80  fixtures/post_entry_stage0_baseline_v1_1.json
9060312aa19984327e4874c7a42bb406e7f1191b0ca167167ff41a0d47af04f9  test_post_entry_stage0.py
```

## Tests

```text
Stage-0 targeted:        9/9 PASS
Stage-1 targeted:       44/44 PASS
Stage-0 + Stage-1:      53/53 PASS
Full project suite:    624/624 PASS
Python files compiled:  53
Compile errors:           0
```

## Known limitations / intentionally deferred

Stage 1 does **not** implement:

- tracker state or scheduling runtime
- NEW lifecycle integration
- resume/idempotent tracking persistence
- historical tail replay
- market-data/API collection
- scanner-filter bypass
- S/R/FVG path calculation
- running MFE/MAE or giveback
- delta features
- future labels / short MFE-MAE
- TP/SL policy integration
- dynamic exit or LONG→SHORT flip
- JSONL artifact writing

A realistic/aligned scheduler fixture is intentionally deferred to Stage 3 as planned.

## Completion statement

Post-Entry Stage 1 yalnız schema/config/domain-model katmanı olarak uygulanmıştır. Legacy LONG scanner, lifecycle, candidate variants, MFE/MAE, TP/SL, MarketStructure ve backtest davranışı değişmemiştir. Gerçek post-entry tracking veya feature collection henüz başlatılmamıştır. Stage 0 v1.1 semantic baseline korunmuştur.
