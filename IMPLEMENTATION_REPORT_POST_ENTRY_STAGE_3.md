# ParmTrade — Post-Entry Research Stage 3 Implementation Report
## Lifecycle Tracker & Scheduler

## Completion status

**Implementation result: PASS (pending independent user review).**

Stage 3 implements only lifecycle registration, deterministic scheduling obligations, ACK/completion state, persistence/resume, and tail-replay planning. It does not collect a post-entry feature snapshot and it does not make a trading decision.

## 1. Changed / added files

### Added runtime/domain modules

- `post_entry_research/tracker.py`
- `post_entry_research/registration.py`
- `post_entry_research/scheduler.py`
- `post_entry_research/state_store.py`

### Added tests/fixture/docs

- `test_post_entry_stage3_tracker.py`
- `test_post_entry_stage3_scheduler.py`
- `test_post_entry_stage3_state_store.py`
- `test_post_entry_stage3_regression.py`
- `fixtures/post_entry_stage3_tracker_state_v1.json`
- `docs/POST_ENTRY_03_Lifecycle_Tracker_Scheduler.md`
- `CHANGELOG_POST_ENTRY_STAGE_3.md`
- `IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_3.md`
- `TEST_REPORT_POST_ENTRY_STAGE_3.txt`

### Changed integration/test files

- `main.py`
  - historical batch-only tracker state load/reconstruction/NEW registration/save
- `test_post_entry_stage1.py`
  - obsolete Stage-1 prohibition on `main -> post_entry_research` updated for the intended Stage-3 dependency; reverse dependency protection remains
- `test_post_entry_stage2.py`
  - obsolete “no post-entry runtime at all” assertion narrowed to protect Feature Core independence and absence of Stage-4+ runtime

No Stage-1 core domain file and no Stage-2 feature/parity fixture was modified.

## 2. Main public capabilities

### Tracker

- `PostEntryTrackerState.from_plan(...)`
- `PostEntryTrackerState.from_dict(...)`
- `PostEntryTrackerRepository(...)`
- `repository.register_plan(...)`
- `repository.acknowledge_snapshot(...)`
- `repository.mark_tracker_incomplete(...)`
- `repository.get(...)`
- `repository.all()`

Errors:

- `TrackerIdentityConflict`
- `InvalidSnapshotAcknowledgement`
- `UnknownPostEntryLifecycle`

### Registration

- `register_post_entry_lifecycle(...)`
- `register_main_lifecycle_results(...)`
- `register_main_lifecycles_from_timeline(...)`

Registration statuses:

- `REGISTERED`
- `ALREADY_REGISTERED`
- `SKIPPED_DISABLED`
- `SKIPPED_NOT_NEW`
- `SKIPPED_NOT_LONG`
- `SKIPPED_CANDIDATE_VARIANT`

### Scheduler

- `get_due_snapshot_obligations(...)`
- `group_due_obligations_by_symbol_and_time(...)`
- `required_tail_replay_end_ms(...)`
- `get_tracking_summary(...)`

### Persistence

- `build_tracker_state_payload(...)`
- `serialize_tracker_state(...)`
- `PostEntryTrackerStateStore.load()`
- `PostEntryTrackerStateStore.save()`

## 3. Registration contract

Production registration accepts only MAIN lifecycle records where:

```text
signalEvent == NEW
signalDirection == LONG
```

Candidate variants do not create trackers. UPDATED / UPGRADED / DOWNGRADED / UNCHANGED / EXPIRED do not create trackers.

A PARTIAL NEW lifecycle is allowed if immutable identity is valid. Missing/invalid identity fails explicitly.

Duplicate registration with the same immutable identity is idempotent. The same lifecycle ID with changed immutable identity hard-fails with `TrackerIdentityConflict`.

## 4. Tracker plan/schedule

Stage 1 remains the schedule and identity source of truth.

Default:

```text
interval       = 15 minutes
horizon        = 240 minutes
entry included = true
snapshot count = 17
T0..T+240
```

Scheduler does not duplicate schedule mathematics. It consumes `PostEntryLifecyclePlan.planned_snapshot_times_ms` and creates obligations through Stage 1 `build_snapshot_identity()`.

Due ordering is deterministic:

```text
analysisTimeMs ASC
symbol ASC
lifecycleId ASC
```

Catch-up semantics are preserved: at T+45 with zero ACKs, T0/T15/T30/T45 are all returned.

## 5. ACK / completion semantics

- valid planned time: first ACK completes exactly one obligation
- duplicate ACK: idempotent `ALREADY_COMPLETED`
- non-planned time: hard error
- unknown lifecycle: hard error
- optional pathSnapshotId must equal Stage-1 deterministic identity
- after 17/17 ACK: tracker becomes `COMPLETED`
- COMPLETED tracker has no pending/next time and is never due again

Stage 3 main integration does **not** ACK obligations automatically.

## 6. State safety

Tracker state deliberately contains only identity/schedule/completion/version information.

It contains no:

- market features
- S/R / FVG
- MFE / MAE / giveback
- outcomes
- future labels
- TP / SL
- LONG/SHORT decision state

Mutable internals are encapsulated. Public completed times are immutable tuples and status/config/version properties are read-only. Tracker completion is intended to move only through ACK/incomplete APIs.

## 7. Persistence / resume

Historical batch state path:

```text
RUN_OUTPUT_DIR/post_entry_tracker_state.json
```

Properties:

- explicit state path
- deterministic `sort_keys=True` JSON
- atomic `.tmp -> flush/fsync -> os.replace`
- old state preserved if replace/write fails
- corrupt JSON hard-fails
- config mismatch hard-fails
- schema mismatch hard-fails
- engine mismatch hard-fails
- disabled config writes no state file

At batch resume, an existing state is loaded. Then completed timeline rows are inspected and any missing MAIN NEW tracker is reconstructed idempotently. This also supports a run whose timeline exists but Stage-3 state had not yet been materialized.

## 8. Interrupted batch resume test

Deterministic integration test:

1. batch contains T0 and T+15;
2. T0 produces one MAIN LONG NEW lifecycle;
3. process is interrupted before T+15 completes;
4. persisted state contains exactly one ACTIVE tracker;
5. on resume at T+15, due obligations are T0 and T+15 because Stage 3 never auto-ACKed them;
6. batch resumes and still contains exactly one tracker (no duplicate registration).

## 9. EXPIRED independence

Regression scenario:

```text
T0     MAIN NEW
T+15   missing
T+30   missing -> legacy lifecycle becomes EXPIRED after continuity behavior
```

The independent post-entry tracker stays ACTIVE with the full T0..T+240 plan. At T+30 its due obligations remain T0/T15/T30.

This freezes the distinction:

```text
scanner lifecycle state != post-entry tracking state
```

## 10. Same-symbol overlapping lifecycle

Two lifecycle IDs for the same symbol may coexist with independent:

- entry time
- entry price
- schedule
- completed set
- status

ACK on lifecycle A cannot change lifecycle B. Scheduler may group identical symbol/time obligations only for future Stage-4 market-data reuse.

## 11. Tail replay planning

`required_tail_replay_end_ms()` returns the latest `endTimeMs` among ACTIVE trackers extending beyond `scan_end_ms`.

COMPLETED and INCOMPLETE trackers are excluded.

This is planning only. Stage 3 makes no tail market-data requests and does not execute the tail loop.

## 12. Runtime/API behavior

Stage-3 domain modules import no `main`, `requests`, `market_structure`, MFE/TP-SL or market acquisition layer.

The existing Stage-2 frozen eight scanner cases remain exact for both output and logical request contract. Therefore Stage-3 registration/scheduling adds **zero market API calls**.

## 13. Stage 0 invariant

Stage-0 semantic hash before/after:

```text
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

Verification: PASS.

## 14. Stage 1 invariant

Stage-1 core/fixture SHA values remain exact:

```text
a3fa3f266451ca08c336c4f838b4c3fabaa76a22b64c7ead1c70295313fd3dab  post_entry_research/__init__.py
c03a22662c78499817afbeab703132a9c435f848f3d15cd2b74213fb01574ff8  post_entry_research/version.py
c04893047389bf68430b4072e97009eb84cf115d96bc16fa3f7f5c57ba7e83a1  post_entry_research/config.py
cd1d6a9e109473711eb0b526b03f923dedbce034d8e3443b000d48a97cef8399  post_entry_research/models.py
124d09f884a29b4ab9b0ef3623ec2d65ed8f9d077a1dc033459c497d36592d43  post_entry_research/analysis_contract.py
08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a  fixtures/post_entry_stage1_contract_v1.json
```

Stage-1 post-entry config hash remains:

```text
1329cce0f5fbe85e2140430b185a765eb924884fbacd9b1948ab010823e8af7d
```

## 15. Stage 2 invariant

Stage-2 scanner parity fixture SHA remains:

```text
fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c
```

Feature core SHA remains:

```text
f5110718250a29f935858405c0f648e08dcffb20e60977ed84cd6c9b3087a3c4
```

Eight-case scanner output parity: PASS.
Eight-case logical request parity: PASS.

## 16. Other major engines unchanged vs Stage 2

```text
40d417e0370a2ea8bbfda578c789fda0d4a04750f78f4f056940e89cd9920d9d  candidate_variants.py
f527333e30db379b79bfa8d16a610287a8ce67e67ffee64a0232a2f61cb607ac  mfe_path.py
baddab675c6c735e66a3f75d155bfecdacd986e376eca35a874ab7db91d74eac  tp_sl.py
e426d96243b96f7e531473dae95cbd8d8e815b9ce62daf5315c63c6e3ff60ada  backtest_lab.py
09bcfc0a7fc9887e09cfc5579071aaec07699859bf493acb3be20147f5cab9af  api_quota.py
```

## 17. New Stage-3 fixture

`fixtures/post_entry_stage3_tracker_state_v1.json`

SHA-256:

```text
8cecaca1d7d2becabb7859b2ddef4ea5067d84542306773b07cd09cdbe0126e8
```

It uses real aligned epoch time:

```text
2026-08-05T16:30:00Z
1785947400000
```

and freezes the 17-point plan, T+45 catch-up identities, ACTIVE state, and tail-end calculation.

## 18. Test results

Stage-3 tests:

```text
tracker                 20 / 20 PASS
scheduler               12 / 12 PASS
state store              9 / 9 PASS
regression/integration  12 / 12 PASS
--------------------------------
Stage 3                 53 / 53 PASS
```

Combined Stage 0/1/2/3 targeted:

```text
156 / 156 PASS
```

Full project:

```text
727 / 727 PASS
```

Python compile:

```text
64 / 64 Python files PASS
```

Final package verification:

```text
SHA256SUMS      454 / 454 PASS
targeted suite  156 / 156 PASS
full suite      727 / 727 PASS
Python compile   64 / 64 PASS
```


## 18A. Stage 3 v1.1 persisted-state hardening

Two review blockers were closed without changing market/scanner behavior.

### Terminal-state invariant

Persisted reconstruction now rejects a logically impossible tracker where:

```text
status = INCOMPLETE
completedSnapshotTimesMs = all planned snapshots (17/17)
```

A tracker with all planned obligations completed may only be `COMPLETED`. The direct domain reconstruction raises `ValueError`; the state store wraps persisted violations as `PostEntryStateCorruptionError`.

### Resume enabled/disabled config validation

When resuming a historical run, an existing `post_entry_tracker_state.json` is now loaded and contract-validated even if the current `POST_ENTRY_CONFIG.enabled` is `False`. Therefore a state created under `enabled=True` cannot be silently ignored by resuming under `enabled=False`; its config hash mismatch raises `PostEntryStateConfigMismatch`. The existing state file is left unchanged.

Brand-new disabled runs still do not create tracker state. There is still no implicit discard/migration behavior.

### Added mutation coverage

- direct `PostEntryTrackerState.from_dict()` rejects `INCOMPLETE + 17/17`
- persisted state-store load converts that invariant violation into corruption error
- batch resume with existing enabled state + current disabled config hard-fails and preserves state bytes

## 19. Known limitations / intentionally deferred

1. Main integration is historical-batch only. Live tracker-state path and live research-failure policy are deferred; Stage-3 domain APIs are reusable for future live integration.
2. Scheduler due obligations are not automatically processed or ACKed.
3. Tail replay is calculated but not executed.
4. No feature snapshot is written.
5. No MarketStructure path is calculated.
6. No running MFE/MAE/giveback/delta is calculated.
7. No future label or reversal-short result is calculated.
8. No dynamic TP/SL or exit policy exists.
9. Stage-2 `future` vs legitimate `futures*` guard follow-up remains intentionally outside Stage 3, per Stage-3 scope plan.
10. OI-window PARTIAL semantics for collector execution remains Stage 4 work.

## 20. Runtime behavior changed?

**Legacy trading/scanner decision behavior: NO.**

Additive historical research behavior: **YES** — a MAIN LONG NEW lifecycle now creates/persists an unacked post-entry tracking schedule in the batch run directory.

No existing score, signal status, candidate threshold, lifecycle business event, market request, MFE/MAE, TP/SL or MarketStructure decision was changed.

## Final statement

Post-Entry Stage 3 has been implemented as the lifecycle tracking, persistence and scheduling obligation layer only. The system now knows, deterministically and resumably, which MAIN LONG lifecycle must be observed at each T0..T+240 time. It still does not know what the market features were at those times; that collection remains Stage 4.
