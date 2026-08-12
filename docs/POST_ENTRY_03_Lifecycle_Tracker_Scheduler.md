# ParmTrade Post-Entry Research — Stage 3
## Lifecycle Tracker & Scheduler

## Purpose

Stage 3 adds only the persistent lifecycle scheduling layer for post-entry research. It answers one question:

> Which MAIN LONG lifecycle must be observed at which analysis times?

It does **not** collect market features, call Binance/market APIs, recompute MarketStructure, calculate running MFE/MAE, create future labels, simulate dynamic exits, or ACK due observations automatically.

## Registration boundary

Only MAIN lifecycle results satisfying both conditions are eligible:

- `signalEvent == "NEW"`
- `signalDirection == "LONG"`

Candidate variants never start their own tracker. `UPDATED`, `UPGRADED`, `DOWNGRADED`, `UNCHANGED`, and `EXPIRED` do not create another tracker.

An already-created tracker is independent from the scanner lifecycle after registration. If the scanner lifecycle expires, the tracker remains ACTIVE until all planned observations are ACKed or it is explicitly marked INCOMPLETE.

## Schedule source of truth

Stage 3 reuses Stage 1 `build_lifecycle_plan()` and `build_snapshot_identity()`. No second schedule/ID formula is implemented.

Default contract:

- interval: 15 minutes
- horizon: 240 minutes
- T0 included
- total obligations: 17
- T0 `barsSinceEntry = 0`
- T+240 `barsSinceEntry = 16`
- `pathSnapshotId = lifecycleId:analysisTimeMs`

## Runtime state

`PostEntryTrackerState` contains only identity, schedule and completion state:

- lifecycle identity
- source direction
- entry time/price
- immutable Stage 1 plan
- completed planned times
- derived pending planned times
- next pending time
- ACTIVE / COMPLETED / INCOMPLETE
- config/schema/engine versions
- optional incomplete reason

It deliberately contains no market feature, outcome, MFE/MAE, S/R, FVG, TP/SL or future-label values.

Public state mutation is restricted. Completed times are exposed as a tuple and status/version fields are read-only. Valid state transitions go through repository ACK/incomplete APIs.

## Registration idempotency

The same `lifecycleId` with the same immutable identity returns `ALREADY_REGISTERED` and creates no second tracker.

The same `lifecycleId` with changed symbol, direction, entry time, entry price, plan or config is a hard `TrackerIdentityConflict`.

Same-symbol overlapping lifecycles are valid because repository identity is lifecycle-based, not symbol-based.

## Scheduler

`get_due_snapshot_obligations(repository, as_of_time_ms)` returns every ACTIVE planned observation satisfying:

`plannedTime <= asOfTime AND plannedTime not completed`

Therefore resume/catch-up is lossless. Example: at T+45 with no ACK, T0/T15/T30/T45 are all due.

Due ordering is frozen as:

1. `analysisTimeMs ASC`
2. `symbol ASC`
3. `lifecycleId ASC`

`PostEntryDueSnapshot` identity is created through the Stage 1 snapshot builder.

## ACK semantics

`acknowledge_snapshot(lifecycleId, analysisTimeMs, pathSnapshotId=None)`:

- accepts only a planned time for the named lifecycle;
- optionally validates the exact deterministic pathSnapshotId;
- first ACK moves that time from pending to completed;
- repeated ACK is idempotent and returns `ALREADY_COMPLETED`;
- unknown lifecycle or non-planned time fails explicitly;
- after all 17 planned times are ACKed, status becomes COMPLETED.

Stage 3 orchestration does not call ACK. ACK is reserved for tests and Stage 4 collector execution.

## Persistence

`PostEntryTrackerStateStore(path, config)` uses an explicit state path. Batch integration uses:

`RUN_OUTPUT_DIR/post_entry_tracker_state.json`

State is deterministic JSON with sorted keys and compact separators.

Writes are atomic:

1. write `.tmp`;
2. flush and `fsync`;
3. `os.replace` target;
4. directory fsync best-effort.

On failure, the previous target state remains valid and temporary output is cleaned where possible.

Corrupt JSON is never silently converted to an empty state. Config, schema, and engine mismatches hard-fail; automatic migration is outside Stage 3.

## Batch integration

The historical batch flow is:

1. load/create tracker repository for the run directory;
2. rebuild the existing main lifecycle timeline;
3. reconstruct missing MAIN NEW registrations from completed timeline rows (resume/backfill safety);
4. after each point's existing lifecycle rebuild assigns `signalId`/`signalEvent`, register that row's MAIN lifecycle results;
5. persist only when registration changes tracker state.

No tracker side effect is embedded inside the legacy lifecycle engine itself.

Stage 3 integration is limited to historical batch orchestration. A live tracker-state location/failure policy is intentionally deferred; the domain/registration APIs are already reusable for it.

## Tail replay planning

`required_tail_replay_end_ms(repository, scan_end_ms)` returns the maximum end time among ACTIVE trackers whose plan extends past normal scan end. COMPLETED and INCOMPLETE trackers are ignored.

This helper only plans the required tail. It does not execute market-data replay. Tail execution belongs to Stage 4.

## Stage 4 preparation

`group_due_obligations_by_symbol_and_time()` groups obligations by `(symbol, analysisTimeMs)`. This allows Stage 4 to calculate/fetch one market observation and apply it to multiple overlapping lifecycle obligations without sharing lifecycle state.

## Regression guarantees

Stage 3 preserves:

- Stage 0 semantic hash;
- Stage 1 schema/config/domain contract;
- Stage 2 shared feature core and eight-case scanner/request parity fixture;
- legacy scores and WATCH/CONFIRMED;
- lifecycle business semantics;
- candidate variants;
- MFE/MAE and TP/SL;
- MarketStructure behavior;
- market API request counts.

## Explicitly not implemented

- feature collection;
- post-entry feature JSONL;
- market-data tail replay execution;
- MarketStructure path calculation;
- running MFE/MAE or giveback;
- delta features;
- future labels;
- reversal-short decisions/outcomes;
- dynamic TP/SL/trailing;
- LONG exit/SHORT flip policy;
- automatic ACK.

## Stage 3 v1.1 persisted-state hardening

Terminal-state reconstruction is strict. `COMPLETED` requires every planned snapshot to be completed, while `ACTIVE` and `INCOMPLETE` are both invalid when the completed set already equals the full Stage-1 plan. Therefore a persisted `INCOMPLETE + 17/17 completed` payload is treated as state corruption rather than accepted as a logically impossible terminal state.

Resume validates existing tracker state before it can be silently ignored by disabled-mode orchestration. If a run directory already contains `post_entry_tracker_state.json`, the state is loaded against the current `PostEntryConfig` even when `enabled=False`. A state created under `enabled=True` has a different config hash and therefore raises `PostEntryStateConfigMismatch`. Discarding an existing research state is intentionally not implicit; a future explicit operator action would be required for that policy.

A brand-new run with `enabled=False` still creates no tracker repository artifact and performs no tracker persistence.

