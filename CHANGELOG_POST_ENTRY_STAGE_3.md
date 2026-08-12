# Changelog — Post-Entry Stage 3

## Added

- `post_entry_research/tracker.py`
  - lifecycle-local mutable completion state over immutable Stage 1 plans
  - ACTIVE / COMPLETED / INCOMPLETE status
  - idempotent snapshot ACK
  - explicit invalid-ACK / identity-conflict / unknown-lifecycle errors
  - read-only public completion/status surface
- `post_entry_research/registration.py`
  - MAIN LONG NEW-only registration contract
  - candidate-variant / non-NEW / SHORT / disabled skip statuses
  - idempotent registration and hard identity conflict
  - timeline reconstruction helper for resume
- `post_entry_research/scheduler.py`
  - catch-up due-obligation scheduling
  - deterministic ordering
  - symbol/time grouping for Stage 4 reuse
  - tail replay end planning
  - tracking summary helper
- `post_entry_research/state_store.py`
  - deterministic versioned state serialization
  - atomic temp/fsync/replace persistence
  - corrupt/config/schema/engine mismatch hard failures
- `fixtures/post_entry_stage3_tracker_state_v1.json`
  - realistic 2026-08-05 16:30 UTC schedule fixture
- four Stage 3 test modules covering tracker/scheduler/state/persistence/integration/resume.
- `docs/POST_ENTRY_03_Lifecycle_Tracker_Scheduler.md`.

## Main integration

Historical batch orchestration now creates/loads `post_entry_tracker_state.json`, reconstructs MAIN NEW registrations from completed timeline rows on resume, registers newly materialized MAIN NEW lifecycle results after the existing lifecycle rebuild, and persists new registrations.

No ACK, feature collection, scheduler execution loop, or market API request was added to production flow.

## Compatibility test updates

Two older stage-specific assertions were updated because their former scope restriction became intentionally obsolete in Stage 3:

- Stage 1 test now permits the designed dependency `main.py -> post_entry_research` while retaining the reverse-dependency prohibition.
- Stage 2 test now protects Shared Feature Core independence and verifies Stage-4+ runtime modules/artifacts remain absent, instead of asserting that no post-entry runtime of any kind may exist.

Stage 1 core files/fixture and Stage 2 parity fixture remain byte-identical.

## Unchanged

- scanner thresholds and decision math
- WATCH / CONFIRMED
- legacy/shadow scores
- opportunityType / marketPhase
- candidate variants
- Feature Snapshot Core
- MarketStructure V1.1 math
- MFE/MAE
- TP/SL
- market request ordering/counts

## Stage 3 v1.1 contract hardening

- Persisted tracker reconstruction now rejects `INCOMPLETE` when all planned snapshots are already completed. A 17/17 tracker may only be `COMPLETED`.
- Batch resume now validates an existing `post_entry_tracker_state.json` even when the current `POST_ENTRY_CONFIG.enabled` is `False`. Existing state created under a different config therefore hard-fails with `PostEntryStateConfigMismatch` instead of being silently ignored.
- New-run disabled behavior is unchanged: no tracker state file is created.
- Added direct reconstruction, state-store corruption, and batch-resume enabled→disabled mismatch regression tests.
- Legacy scanner/request behavior remains unchanged; no market API path was added.

